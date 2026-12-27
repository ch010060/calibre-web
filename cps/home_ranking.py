"""In-memory comic recommendations. No reader preferences are stored in the index."""
from collections import Counter, defaultdict
from itertools import chain, islice
import math
import re
import unicodedata


_PERIODICAL = {'magazine', 'periodical', '雜誌', '雑誌', '杂志', '月刊', '週刊'}
_GENERIC = _PERIODICAL | {
    '', 'unknown', 'anonymous', 'various', 'various artists', 'anthology', 'artbook',
    '未知', '不詳', '佚名', '多人', '合集', '畫冊', '畫集', '画集', '同人誌', '漫畫',
}
_WORK = ('角色:', '原作:', 'character:', 'parody:')
_FORMAT = ('分類:', '類型:', 'category:', 'format:')
_METADATA = _FORMAT + ('語言:', '翻譯者:', '其他:', '雜誌:', 'language:', 'translator:', 'other:')
_MONTH = re.compile(r'(?<!\d)((?:19|20)\d{2})\s*(?:年|[-./]|\s)\s*(0?[1-9]|1[0-2])\s*(?:月[号號]?)?$')
_NUMBER = re.compile(r'(?<!\d)(\d{1,3})\s*(?:巻|卷|話|集|期|[号號])?$')
_MARKER = r'(?:(?<![a-z])(?:vol(?:ume)?|no)\.?|#|第)'
_VOLUME = re.compile(_MARKER + r'\s*\d+$')


def _normal(value):
    return ' '.join(unicodedata.normalize('NFKC', value or '').casefold().split())


def is_generic_author(name):
    return _normal(name) in _GENERIC


def _sequence(title, magazine):
    """Identify explicit numbers only. Library series labels are unrelated categories."""
    # Some periodicals print both a calendar month and a separate issue number.
    dated_title = _VOLUME.sub('', title).strip()
    month = _MONTH.search(dated_title)
    if month:
        name = _VOLUME.sub('', dated_title[:month.start()].strip())
        number = 12 * int(month[1]) + int(month[2])
        kind = 'month'
    else:
        match = _NUMBER.search(title)
        if not match:
            return title, None, None
        prefix = title[:match.start()].strip()
        if re.search(r'\d\s*[-~/\.]$|(?:19|20)\d{2}\s*年', prefix):
            return title, None, None
        name = re.sub(_MARKER + '$', '', prefix)
        number = int(match[1])
        kind = 'issue' if magazine or title.endswith(('期', '号', '號')) else 'volume'
    name = name.strip(' .-_').replace(' ', '')
    if len(name) < 2:
        return title, None, None
    return name, kind, number


class Index:
    """Build once per catalogue revision, given a newest-first id to metadata mapping."""

    def __init__(self, books):
        self.ids = tuple(books)
        self.authors = {}
        self.publishers = {}
        self.tags = {}
        self.types = {}
        self.sequence = {}
        self.by_author = defaultdict(list)
        self.by_publisher = defaultdict(list)
        self.by_tag = defaultdict(list)
        self.by_type = defaultdict(list)
        self.by_number = defaultdict(list)
        for key, book in books.items():
            authors = set(map(_normal, book.get('authors', ())))
            publishers = set(map(_normal, book.get('publishers', ())))
            types = set(map(_normal, book.get('types', ()))) - {''}
            tags = set(map(_normal, book.get('tags', ()))) - {''}
            magazine = bool((authors | types) & _PERIODICAL)
            title = _normal(book['title'])
            seq = self.sequence[key] = _sequence(title, magazine)
            if seq[1]:
                self.by_number[seq].append(key)

            # Display names can collide. Only a per-book credit or a Calibre ID links works.
            if 'author_ids' in book:
                self.authors[key] = set(book.get('author_keys') or (f'a{i}' for i in book['author_ids']))
            else:
                self.authors[key] = authors - _GENERIC
            self.publishers[key] = {p for p in publishers - _GENERIC if not p.endswith('代理')}
            self.tags[key] = {t for t in tags if not t.startswith(_METADATA)}
            self.types[key] = types | {t for t in tags if t.startswith(_FORMAT)}
            for values, lookup in ((self.authors, self.by_author), (self.publishers, self.by_publisher),
                                   (self.tags, self.by_tag), (self.types, self.by_type)):
                for value in values[key]:
                    lookup[value].append(key)

    def _successor(self, seed, blocked):
        name, kind, number = self.sequence[seed]
        if not kind:
            return None
        candidates = [q for q in self.by_number.get((name, kind, number + 1), ())
                      if q not in blocked and (kind != 'volume' or self.authors[seed] & self.authors[q])]
        return candidates[0] if len(candidates) == 1 else None

    def _topics(self, seed):
        # Broad tags contribute little for large collections. In a small library
        # avoid making all topic matches impossible.
        def frequency(tag):
            return len(self.by_tag[tag])

        tags = [t for t in self.tags[seed] if t.startswith(_WORK) or frequency(t) <= max(6, len(self.ids) * .12)]
        return sorted(tags, key=lambda t: (not t.startswith(_WORK), frequency(t), t))[:6]

    def _matches(self, seed, blocked):
        def recent(pool, count):
            return islice((q for q in pool if q not in blocked), count)

        successor = self._successor(seed, blocked)
        if successor is not None:
            if self.sequence[seed][1] == 'volume':
                yield successor, 100, '同名下一號'
            else:
                yield successor, 85, '同刊下一期'
        for author in sorted(self.authors[seed]):
            for q in recent(self.by_author[author], 24):
                yield q, 75, '同作者'
        for publisher in sorted(self.publishers[seed]):
            for q in recent(self.by_publisher[publisher], 24):
                yield q, 25, '同社團／出版社'
        topics = set(self._topics(seed))
        candidates = {q for tag in topics for q in recent(self.by_tag[tag], 36)}
        for q in sorted(candidates, reverse=True):
            common = topics & self.tags[q]
            if any(t.startswith(_WORK) for t in common):
                yield q, min(70, 55 + 5 * len(common)), '同原作或角色'
            elif len(common) >= 2:
                yield q, min(55, 30 + 5 * len(common)), '相似題材'
            else:
                yield q, 0, '換個口味'
        for label in sorted(self.types[seed]):
            for q in recent(self.by_type[label], 20):
                yield q, 45, '相近類型'

    def recommend(self, seeds, exclude, *, exposures=None, reduced=None, offset=0, limit=6, weights=None):
        """Return (id, display reason, score) for distinct books from permitted seeds.

        The caller must exclude inaccessible books and any previously shown batches.
        Offset changes tie breaks and discovery order without overriding exclusions.
        """
        if limit <= 0:
            return []
        seeds = list(dict.fromkeys(k for k in seeds if k in self.sequence))[:5]
        blocked = set(exclude) | set(seeds)
        exposures = exposures or {}
        muted = set().union(*(self.authors[k] for k in reduced or () if k in self.authors))
        scores = {}

        related = set()
        for pos, seed in enumerate(seeds):
            for q, points, reason in self._matches(seed, blocked):
                if not points:
                    related.add(q)
                    continue
                strength = weights[seed] if weights is not None else 1 - pos * .1
                score = points * strength
                if q not in scores or scores[q][0] < score:
                    scores[q] = (score, reason)

        def penalized(q, score):
            count = max(0, exposures.get(q, 0))
            # Type matches tie on recency. Give a new arrival two impressions
            # before displacing it with an older book from the same category.
            if q in scores and scores[q][1] == '相近類型':
                count = max(0, count - 2)
            return score * (.25 if self.authors[q] & muted else 1) / (1 + .18 * math.log2(1 + count))

        ranked = list(scores)
        if offset and ranked:
            start = offset % len(ranked)
            ranked = ranked[start:] + ranked[:start]
        ranked.sort(key=lambda q: -penalized(q, scores[q][0]))
        selected = []
        used_authors, families = set(), set()
        counts, publishers = Counter(), Counter()

        def pick(q, score, reason):
            name = self.sequence[q][0]
            if q in blocked or name in families or self.authors[q] & used_authors:
                return
            if any(publishers[p] >= 2 for p in self.publishers[q]):
                return
            group = 'number' if reason in ('同名下一號', '同刊下一期') else reason
            if group != '探索書庫' and counts[group] >= (1 if group == 'number' else 2):
                return
            selected.append((q, reason, round(penalized(q, score), 2)))
            used_authors.update(self.authors[q])
            families.add(name)
            publishers.update(self.publishers[q])
            counts[group] += 1
            blocked.add(q)

        candidates = iter(ranked)
        for q in candidates:
            pick(q, *scores[q])
            if len(selected) >= max(1, limit - 1):
                break

        # Explore adjacent topics before filling sparse profiles from the catalogue.
        discovery = sorted(related - scores.keys(), key=lambda k: (-penalized(k, 1), -k))
        start = offset % max(1, len(self.ids))
        cold = chain(islice(self.ids, start, None), islice(self.ids, start))
        deferred = {}
        for q in chain(discovery, cold):
            if len(selected) >= limit:
                break
            if q in blocked or q in scores or self.authors[q] & muted:
                continue
            if exposures.get(q, 0) > 0:
                deferred[q] = exposures[q]
            else:
                pick(q, 0, '換個口味' if scores and counts['換個口味'] < 2 else '探索書庫')
        if len(selected) < limit:
            for q in sorted(deferred, key=deferred.get):
                pick(q, 0, '探索書庫')
                if len(selected) == limit:
                    break
        # If every remaining title matches the profile, keep the next best result.
        if len(selected) < limit:
            for q in candidates:
                pick(q, *scores[q])
                if len(selected) == limit:
                    break
        return selected
