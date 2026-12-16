"""Use only synthetic publication metadata here."""
import importlib.util
from pathlib import Path
import unittest


spec = importlib.util.spec_from_file_location(
    "aliases", Path(__file__).resolve().parents[1] / "cps/search_aliases.py")
aliases = importlib.util.module_from_spec(spec)
spec.loader.exec_module(aliases)


class PublicationAliasesTest(unittest.TestCase):
    def test_kana_aliases_respect_word_and_compound_boundaries(self):
        for term in ("まんがいち", "マンガン", "マンガン電池", "ロマンガイド"):
            with self.subTest(term=term):
                self.assertEqual(aliases.normalize_query(term), term)
        for term, normalized in (
                ("まんがの本", "漫畫の本"), ("おすすめのマンガを探す", "おすすめの漫畫を探す"),
                ("フルカラーマンガイラスト集", "全彩漫畫畫集"),
                ("想看collectedvolume中国語", "想看單行本漢語"),
                ("ふるからーまんが中文", "全彩漫畫漢語")):
            with self.subTest(term=term):
                self.assertEqual(aliases.normalize_query(term), normalized)

    def test_publication_scopes_are_explicit_and_not_suffix_matches(self):
        valid = aliases.active_synonyms(["色彩:全彩", "作品:畫集", "出版:漫畫"])
        self.assertEqual(valid["full color"], ["全彩"])
        self.assertEqual(valid["artbook"], ["畫集"])
        self.assertEqual(valid["manga"], ["漫畫"])
        self.assertEqual(aliases.active_synonyms(
            ["翻譯者:單行本", "翻譯者:漢語", "自訂:其他:單行本", ":漢語"]), {})

    def test_only_known_scopes_activate_forward_rules(self):
        active = aliases.active_synonyms(iter(["分類：漫畫", "其他: 全彩", "翻譯:單行本",
                                               "自訂:分類:漫畫", "Foo", "全彩", "漫畫"]))
        self.assertEqual(active["manga"], ["漫畫"])
        self.assertEqual(active["full color"], ["全彩"])
        self.assertNotIn("漫畫", active)
        self.assertNotIn("単行本", active)
        self.assertNotIn("Foo", active)
        self.assertEqual(aliases.active_synonyms(["原作:漫畫", "manga", "畫冊"]), {})
        self.assertEqual(aliases.active_synonyms([]), {})

    def test_repeatable_without_shared_mutable_state(self):
        source = ["畫集", "漫畫", "單行本"]
        original = aliases.active_synonyms(source)
        self.assertEqual(list(original), list(aliases.active_synonyms(reversed(source))))
        original["artbook"].append("custom")
        self.assertEqual(aliases.active_synonyms(source)["artbook"], ["畫集"])

    def test_query_matches_whole_latin_words_and_joined_cjk(self):
        for q in ("ＦＵＬＬ　ＣＯＬＯＲｲﾗｽﾄ集", "フルカラー插畫集", "fullcolor畫冊",
                  "ふるからーイラスト集", "Full-Color畫集"):
            self.assertEqual(aliases.normalize_query(q), "全彩畫集")
        self.assertEqual(aliases.normalize_query("mangaka & myartbook"), "mangaka & myartbook")
        self.assertEqual(aliases.normalize_query("MANGA, collectedvolume"), "漫畫, 單行本")
        self.assertEqual(aliases.canonical_label(" Chinese-language "), "漢語")
        self.assertEqual(aliases.canonical_label("Other"), "other")

    def test_index_targets_and_query_concepts_agree(self):
        for source, targets in aliases.active_synonyms(aliases.TAG_CANONICAL.values()).items():
            self.assertEqual(targets, [aliases.normalize_query(source)])
            self.assertEqual(targets, [aliases.canonical_label(source)])
            self.assertLessEqual(len(source.split()), 3)
            self.assertNotRegex(source, "[:：&]")
