"""Exercise the offline scorer using a synthetic vocabulary and native float32 buffers."""
from array import array
from unittest import TestCase

from scripts.local_tags_policy import score


def matrix(*pages):
    values = array("f", (x for page in pages for x in page))
    return memoryview(values).cast("B").cast("f", (len(pages), len(pages[0])))


class LocalTagsPolicyTest(TestCase):
    def setUp(self):
        labels = "abcdef"
        self.catalog = {i: "X:" + word for i, word in enumerate(labels, 1)}
        self.policy = dict(version=1, width=len(labels), medians=[["collection", 6]],
                           aliases={"X": {word: word for word in labels}, "Y": {"a": "a"}, "": {"alpha": "a"}},
                           terms={word: dict(column=i, threshold=0.75, minimum=1, votes={}, panel=word == "f")
                                  for i, word in enumerate(labels)})

    def test_unambiguous_repeated_or_high_score_and_manual_alias(self):
        raw = matrix([1, 0.8, 0.81, 0.5, 0.49, 0.76], [0, 0.5, 0, 0.5, 0.49, 0])
        original = raw.tobytes()
        rows = score(raw, self.policy, self.catalog, set())
        self.assertEqual([r["concept"] for r in rows], list("abfcd"))
        self.assertEqual([r["state"] for r in rows], ["accepted"] * 2 + ["pending"] * 3)
        self.assertEqual([r["primary"] for r in rows], [True] * 4 + [False])
        self.assertEqual(rows[-1]["support"], 2)
        self.assertFalse(rows[-1]["fit"])
        for label in ("Ｘ：Ａ", "Y:a", "Al_pha"):
            rows = score(raw, self.policy, self.catalog, {label})
            self.assertEqual((rows[-1]["concept"], rows[-1]["state"]), ("a", "manual"))
        self.assertEqual(original, raw.tobytes())

    def test_density_only_changes_priority(self):
        raw = matrix([0.91, 0.90, 0.89, 0.88, 0.87, 0.86])
        for i, term in enumerate(self.policy["terms"].values()):
            term["panel"] = i >= 3
        for manual, count in [({"collection"}, 4), ({"collection", "m", "n", "o", "p"}, 3)]:
            rows = score(raw, self.policy, self.catalog, manual)
            self.assertEqual([r["concept"] for r in rows], list("defabc"))
            self.assertEqual(sum(r["primary"] for r in rows), count)
            self.assertTrue(all(r["state"] == "pending" for r in rows))

    def test_current_catalog_and_prefix_vote_never_auto_accept_guesses(self):
        raw = matrix([1, 0, 0, 0, 0, 0])
        for n, m, state in [(2, 0, "unresolved"), (3, 1, "unresolved"), (4, 1, "pending")]:
            self.policy["terms"]["a"]["votes"] = {"X": n, "Y": m}
            row, = score(raw, self.policy, {4: "Y:a", 17: "X:a"}, set())
            self.assertEqual(row["state"], state)
            self.assertEqual(row["tag_id"], 17 if state == "pending" else None)
        row, = score(raw, self.policy, {17: "X:renamed"}, set())
        self.assertEqual((row["state"], row["tag_name"]), ("unresolved", None))

    def test_reject_invalid_input(self):
        for raw in (matrix([1]), matrix([float("nan")] * 6), matrix([-0.1] * 6), matrix([2] * 6)):
            with self.assertRaises(ValueError):
                score(raw, self.policy, self.catalog, set())
        self.policy["terms"]["a"]["column"] = -1
        with self.assertRaises(ValueError):
            score(matrix([1] * 6), self.policy, self.catalog, set())
