"""Reviewed multilingual publication terms shared by indexing and AI ranking.

Only activate a forward rule when its target exists in the right namespace.
Source spellings are kept intact for Meilisearch settings comparisons.
"""
import re
import unicodedata


# canonical label, permitted namespaces (or an unqualified label), query forms
_RULES = (
    ("全彩", ("其他",), ("フルカラー", "full color", "full-color")),
    ("畫集", ("其他",), ("イラスト集", "artbook", "art book", "插畫集", "畫冊")),
    ("漫畫", ("分類",), ("マンガ", "manga")),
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


def canonical_label(leaf):
    term = normalize(leaf)
    return TAG_CANONICAL.get(term, term)


# Prefer longer forms such as 插畫集. Allow adjacent CJK but avoid matching
# an English term inside an unrelated Latin word.
_QUERY_TERM = re.compile("|".join(
    r"(?<![a-z0-9_])" + re.escape(term) + r"(?![a-z0-9_])"
    if term.isascii() else re.escape(term)
    for term in sorted(TAG_CANONICAL, key=len, reverse=True)
))


def normalize_query(text):
    """Use on unquoted metadata text only. Never rewrite the embedding input."""
    return _QUERY_TERM.sub(lambda m: TAG_CANONICAL[m.group()], normalize(text))
