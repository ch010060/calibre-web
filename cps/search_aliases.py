"""Reviewed multilingual publication terms shared by indexing and AI ranking.

Only activate a forward rule when its target exists in the right namespace.
Source spellings are kept intact for Meilisearch settings comparisons.
"""
import re
import unicodedata


# canonical label, permitted namespaces (or an unqualified label), query forms
_RULES = (
    ("全彩", ("其他", "色彩"), ("フルカラー", "full color", "full-color")),
    ("畫集", ("其他", "作品"), ("イラスト集", "artbook", "art book", "插畫集", "畫冊")),
    ("漫畫", ("分類", "出版"), ("マンガ", "manga")),
    ("同人誌", ("分類",), ("同人本", "doujinshi", "同人志")),
    ("泳裝", ("女性", "男性"), ("水着", "swimsuit")),
    ("單行本", ("其他",), ("単行本", "collected volume")),
    ("原創", ("原作",), ("オリジナル", "original work")),
    ("漢語", ("語言",), ("中文", "中国語", "Chinese-language")),
)


def normalize(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def active_synonyms(tags):
    """Derive only explicitly reviewed mappings, never publish raw metadata."""
    present = {re.sub(r"\s*:\s*", ":", normalize(tag)) for tag in tags}
    active = {}
    for label, scopes, forms in _RULES:
        if label in present or any(scope + ":" + label in present for scope in scopes):
            active.update({form: [label] for form in forms})
    return dict(sorted(active.items()))


def _query_forms():
    # Extra orthographic variants stay local to the ranker.
    hira = str.maketrans({c: c - 0x60 for c in range(0x30A1, 0x30F7)})
    for label, _, forms in _RULES:
        for spelling in (label,) + forms:
            term = normalize(spelling)
            yield term, label
            yield term.translate(hira), label
            yield term.replace("-", " "), label
            yield term.replace("-", "").replace(" ", ""), label


TAG_CANONICAL = dict(_query_forms())
_SCOPES = {label: scopes for label, scopes, _ in _RULES}
_NAMESPACES = frozenset(name for scopes in _SCOPES.values() for name in scopes)


def canonical_label(leaf):
    term = normalize(leaf)
    return TAG_CANONICAL.get(term, term)


def ranking_label(tag):
    """Return an unqualified concept for a normalized label, or None for a scope collision."""
    scope, separator, leaf = tag.partition(":")
    if not separator:
        leaf = tag
    elif ":" in leaf and leaf.partition(":")[0] in _NAMESPACES:
        # A nested label must not impersonate a reviewed namespace.
        return None
    concept = TAG_CANONICAL.get(leaf, leaf)
    if separator and concept in _SCOPES and scope not in _SCOPES[concept]:
        return None
    return concept


# Prefer longer forms such as 插畫集. Allow adjacent CJK but avoid matching
# an English term inside an unrelated Latin word.
_QUERY_TERM = re.compile("|".join(
    r"(?<![a-z0-9_])" + re.escape(term) + r"(?![a-z0-9_])"
    if term.isascii() else re.escape(term)
    for term in sorted(TAG_CANONICAL, key=len, reverse=True)
))
_KANA = re.compile(r"[ぁ-ゖァ-ヺー]")
_PARTICLES = frozenset("のはもをにとへやがでか")


def normalize_query(text):
    """Use on unquoted metadata text only. Never rewrite the embedding input."""
    text = normalize(text)
    previous_end = 0

    def replace(match):
        nonlocal previous_end
        word = match.group()
        start, end = match.span()
        # A kana alias can abut another reviewed term or a particle but
        # should not consume the middle of an unrelated kana word.
        if start > previous_end and _KANA.match(word[0]) and _KANA.match(text[start - 1]):
            if text[start - 1] not in _PARTICLES:
                return word
        if end < len(text) and _KANA.match(word[-1]) and _KANA.match(text[end]):
            if text[end] not in _PARTICLES and not _QUERY_TERM.match(text, end):
                return word
        previous_end = end
        return TAG_CANONICAL[word]

    return _QUERY_TERM.sub(replace, text)
