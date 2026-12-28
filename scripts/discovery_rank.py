"""Offline candidate selection. A vector is never proof of an original work."""
from collections import defaultdict
from hashlib import sha256
from itertools import combinations
import json
import math
from pathlib import Path
import re

import numpy as np

from .discovery_cache import book_kind, normalize


_TOPICS = {'角色', '女性', '男性', '混合', '主題', '場景', '畫風',
           'character', 'female', 'male', 'mixed'}
_GENERIC = {'畫集', '設定集', '同人誌', '原創', '單行本', 'original', '其他', '雜誌'}
_VERSION = '4'


def _fold(text):
    return re.sub(r'[\s・!·☆]+', '', normalize(text))


def _origins(tags):
    with Path(__file__).with_name('discovery_origins.json').open(encoding='utf8') as source:
        vocab = {_fold(k): _fold(row[0]) for row in json.load(source) for k in row}
    for label in tags:
        prefix, _, value = label.partition(':')
        if prefix in ('原作', 'parody') and value and value not in _GENERIC and value != '偶像大師':
            vocab.setdefault(_fold(value), _fold(value))
    return vocab


def _named(text, vocab):
    name = _fold(text)
    hits = {t for t in vocab if len(t) >= 5 and t in name}
    return {vocab[t] for t in hits if not any(t != x and t in x for x in hits)}


def _declared(labels, vocab):
    values = {_fold(t.removeprefix('原作:').removeprefix('parody:')) for t in labels}
    return {vocab[k] for k in values if k in vocab}


def _digest(*parts):
    return sha256(json.dumps(parts, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def _vector(value):
    if value is None:
        return None
    v = np.asarray(value, dtype=np.float32)
    length = np.linalg.norm(v)
    if v.ndim != 1 or not np.isfinite(length) or not length:
        raise ValueError('Invalid vector')
    return v / length


class Catalog:
    def __init__(self, books, vectors, *, hidden_tags=(), include_ai=True):
        self.ids = sorted(books)
        self.pos = {k: i for i, k in enumerate(self.ids)}
        self.books = books
        hide = set(map(normalize, hidden_tags))
        manual = {k: set(map(normalize, b['manual'])) - hide for k, b in books.items()}
        vocab = _origins(set().union(*manual.values()))
        self.origin, self.inferred, self.kind, self.authors = {}, {}, {}, {}
        self.conflicts, self.tags, self.series = set(), {}, {}
        self.stamp, self.geometry, self.near = {}, {}, {}
        self.groups = defaultdict(set)
        valid = {}
        for k in self.ids:
            b = books[k]
            if not b['uuid']:
                raise ValueError('Missing book UUID')
            labels = manual[k]
            self.kind[k] = book_kind(labels, b['title'])
            self.authors[k] = set(b['authors'])
            self.origin[k] = _declared(labels, vocab)
            names = [_named(text, vocab) for text in (b['title'], *b['series'])]
            claims = [x for x in [self.origin[k], *names] if x]
            if any(a.isdisjoint(c) for a, c in combinations(claims, 2)):
                self.conflicts.add(k)
            inferred = set().union(*names)
            self.inferred[k] = inferred if len(inferred) == 1 else set()
            ai = set(map(normalize, b['ai'])) - hide - labels if include_ai else set()
            self.tags[k] = {t: 1.0 if t in labels else .55 for t in labels | ai
                            if t.partition(':')[0] in _TOPICS and t.partition(':')[2].strip()}
            self.series[k] = set(map(normalize, b['series'])) - _GENERIC - {''}
            if k not in self.conflicts:
                for key in self._keys(k):
                    self.groups[key].add(k)
            vector = _vector(vectors.get(k))
            if vector is not None:
                valid[k] = vector
            self.geometry[k] = _digest(sorted(self.authors[k]), k in self.conflicts,
                                       None if vector is None else sha256(vector.tobytes()).hexdigest())
            self.stamp[k] = _digest(_VERSION, b['uuid'], self.geometry[k], self.kind[k],
                                    sorted(self.origin[k]), sorted(self.inferred[k]),
                                    sorted(self.series[k]), sorted(self.tags[k].items()))
        self.groups = {key: members for key, members in self.groups.items()
                       if len(members) >= 2 and (key[0] == 'work' or
                          len(members) <= (40 if key[0] == 'series' else max(6, len(books) // 10)))}
        self.valid = set(valid) - self.conflicts
        self.matrix = np.zeros((len(books), len(next(iter(valid.values()), ()))), dtype=np.float32)
        for k, v in valid.items():
            if len(v) != self.matrix.shape[1]:
                raise ValueError('Mixed vector dimensions')
            self.matrix[self.pos[k]] = v

    def _keys(self, k):
        for kind, values in (('work', self.origin[k] or self.inferred[k]),
                             ('series', self.series[k]), ('tag', self.tags[k])):
            for item in values:
                yield kind, item

    def _eligible(self, k, j):
        return k != j and self.authors[k].isdisjoint(self.authors[j]) and j not in self.conflicts

    def _cosines(self, k, ids):
        return np.einsum('ij,j->i', self.matrix[[self.pos[j] for j in ids]], self.matrix[self.pos[k]])

    def prepare(self, previous=None, guard=None):
        """A new embedding can enter any top six. Rescan only rows that lose a neighbor."""
        old = previous or {}
        changed = {k for k in self.ids if old.get(k, {}).get('geometry') != self.geometry[k]}
        removed = old.keys() - self.pos.keys()
        fresh = sorted(changed & self.valid)
        count = 0
        for index, k in enumerate(self.ids):
            if guard and index % 64 == 0:
                guard()
            prior = old.get(k, {}).get('near', [])
            if k not in self.valid:
                self.near[k] = []
                continue
            if k in changed or any(j in changed or j in removed for j, _ in prior):
                scores = np.einsum('ij,j->i', self.matrix, self.matrix[self.pos[k]])
                top = []
                for p in np.argsort(-scores, kind='stable'):
                    j = self.ids[p]
                    if j in self.valid and self._eligible(k, j):
                        top.append([j, float(scores[p])])
                        if len(top) == 6:
                            break
                count += 1
            elif fresh:
                additions = [[j, float(s)] for j, s in zip(fresh, self._cosines(k, fresh))
                             if self._eligible(k, j)]
                top = sorted(prior + additions, key=lambda x: (-x[1], x[0]))[:6]
            else:
                top = prior
            self.near[k] = top
        self.mutual = {k: {j for j, _ in row if any(i == k for i, _ in self.near[j])}
                       for k, row in self.near.items()}
        return count

    def _pool(self, k):
        return {j for j, _ in self.near[k]}.union(*(self.groups.get(key, ()) for key in self._keys(k)))

    def state(self, k):
        # Fingerprint the actual candidate pool, including frequency cutoffs and reverse neighbors.
        deps = _digest(self.stamp[k], sorted(self.mutual[k]), self.near[k],
                       sorted((key, len(self.groups.get(key, ()))) for key in self._keys(k)),
                       [(j, self.stamp[j]) for j in sorted(self._pool(k))])
        return dict(input=self.stamp[k], geometry=self.geometry[k], near=self.near[k], dependencies=deps)

    def rank(self, k):
        grouped = {'same': [], 'similar': []}
        if k in self.conflicts:
            return grouped
        pool = sorted(j for j in self._pool(k) if self._eligible(k, j))
        kind = self.kind[k]
        refs = self.origin[k] or self.inferred[k]
        nearest = {j for j, score in self.near[k] if score > 0}
        # Independent neighboring artists can support exploration, never an original-work claim.
        votes = defaultdict(list)
        if not refs:
            for j in nearest:
                if len(self.origin[j]) == 1 and self.authors[j]:
                    votes[next(iter(self.origin[j]))].append(self.authors[j])
        supported = {work for work, credits in votes.items()
                     if any(a.isdisjoint(b) for a, b in combinations(credits, 2))}
        if len(supported) != 1:
            supported.clear()
        for j, cosine in zip(pool, self._cosines(k, pool)):
            other = self.origin[j] or self.inferred[j]
            if refs and other and refs.isdisjoint(other):
                continue
            same = bool(self.origin[k] & self.origin[j])
            named = bool(refs & other)
            series = any(('series', s) in self.groups for s in self.series[k] & self.series[j])
            reference_book = self.kind[j] in ('畫集', '設定集')
            if kind == '設定集' and not (reference_book or named or series):
                continue
            common = sorted(t for t in self.tags[k].keys() & self.tags[j].keys() if ('tag', t) in self.groups)
            # In a small library even unrelated books can be each other's nearest neighbors.
            mutual = j in self.mutual[k] and cosine > 0
            reference = kind == self.kind[j] == '設定集' and j in nearest
            corroborated = j in nearest and not refs and (common or supported & self.origin[j])
            if not (named or series or len(common) >= 2 or mutual or reference or corroborated):
                continue
            if refs and not other and not (series or len(common) >= 2 or (mutual and common) or reference):
                continue
            evidence = sum(min(self.tags[k][t], self.tags[j][t]) *
                           math.log1p(100 / len(self.groups['tag', t])) for t in common)
            affinity = float(cosine) + .02 * mutual
            if kind == '設定集' and reference_book:
                affinity += .12
            if not same:
                affinity += .15 * named + .06 * bool(self.origin[j] & supported)
            affinity += (.08 if kind == '單行本' else .035) * math.log1p(evidence)
            affinity += (.12 if kind in ('畫集', '設定集') else .05) * series
            affinity += .07 * (kind == self.kind[j] != '其他')
            if kind == '同人誌' and any(t.startswith(('角色:', 'character:')) for t in common):
                affinity += .08
            reason = ('同原作' if same else '同系列' if series else '作品名稱相近' if named else
                      '設定資料相近' if reference else '共同題材' if common else
                      '雙向相似' if mutual else '相近作品延伸')
            grouped['same' if same else 'similar'].append((-affinity, j, reason))
        for group, rows in grouped.items():
            # Keep the first six varied without discarding more books by the same artist.
            seen, first, rest = set(), [], []
            for _, j, reason in sorted(rows):
                if len(first) < 6 and seen.isdisjoint(self.authors[j]):
                    first.append((j, reason))
                    seen.update(self.authors[j])
                else:
                    rest.append((j, reason))
            grouped[group] = first + rest
        return grouped
