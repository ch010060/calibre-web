"""Recommendation contracts using only synthetic in-memory metadata."""
from unittest import TestCase

from cps.home_ranking import Index, is_generic_author


def book(title, *authors, publisher=None, tags=(), types=()):
    return {'title': title, 'authors': authors, 'publishers': [publisher] if publisher else [],
            'tags': tags, 'types': types}


class HomeRankingTests(TestCase):
    def test_periodical_rolls_year_even_when_credit_is_generic(self):
        catalog = Index({
            1: book('Atlas Journal　２０２６年１２月号', 'Magazine'),
            2: book('Atlas Journal 2027年01月號', 'Periodical'),
            3: book('Beacon Journal 2027年01月號', 'Magazine'),
            4: book('Atlas Journal 2027年03月號', 'Magazine'),
        })
        self.assertEqual(catalog.recommend([1], set()), [
            (2, '同刊下一期', 85), (3, '換個口味', 0)
        ])
        self.assertNotIn(2, [q for q, _, _ in catalog.recommend([1], {2})])

    def test_numbered_magazine_uses_title_not_category(self):
        catalog = Index({
            1: book('Sky Almanac Vol.09', 'Magazine', types=['Periodical']),
            2: book('Other Almanac Vol.10', 'Magazine', types=['Periodical']),
            3: book('Sky Almanac Vol.10', 'Magazine', types=['Periodical']),
        })
        self.assertEqual(catalog.recommend([1], set())[0], (3, '同刊下一期', 85))

    def test_numbered_books_require_shared_author_and_unambiguous_match(self):
        source = {1: book('River Lights ０９', 'Writer A'), 2: book('River Lights 10', 'Writer B')}
        self.assertEqual(Index(source).recommend([1], set())[0][2], 0)
        source[3] = book('River Lights 10', 'Writer A')
        self.assertEqual(Index(source).recommend([1], set())[0], (3, '同名下一號', 100))
        source[4] = book('River Lights 10', 'Writer A')
        self.assertLess(Index(source).recommend([1], set())[0][2], 100)

    def test_ranges_and_years_are_not_issue_numbers(self):
        for base, following in [('Folio 01-02', 'Folio 01-03'), ('Folio 2031', 'Folio 2032')]:
            catalog = Index({1: book(base, 'Writer A'), 2: book(following, 'Writer A')})
            self.assertEqual(catalog.recommend([1], set())[0][1], '同作者')

    def test_generic_credits_never_earn_creator_or_publisher_points(self):
        for label in ('Magazine', ' ARTBOOK ', 'unknown', ''):
            self.assertTrue(is_generic_author(label))
            catalog = Index({i: book(str(i), label, publisher='範例代理') for i in range(3)})
            self.assertTrue(all(score == 0 for _, _, score in catalog.recommend([1], set())))
        self.assertFalse(is_generic_author('Writer B'))

    def test_tags_use_meaningful_topics_and_types_only_as_categories(self):
        catalog = Index({
            1: book('Alpha', tags=['parody:orion', 'jade', 'winter', 'language:en', 'other:ink'], types=['Album']),
            2: book('Beta', tags=['language:en', 'other:ink']),
            3: book('Gamma', tags=['jade', 'winter']),
            4: book('Delta', types=['Album']),
            5: book('Theta', tags=['parody:orion']),
        })
        scores = {q: s for q, _, s in catalog.recommend([1], set())}
        self.assertEqual(scores, {5: 60, 4: 45, 3: 40, 2: 0})

    def test_eligibility_diversity_and_cold_start(self):
        source = {k: book('Title ' + chr(65+k), 'Writer ' + str(k % 8), publisher='House ' + str(k % 5))
                  for k in range(25)}
        catalog = Index(source)
        for seeds in ([], [1, 2, 3], [1000]):
            out = catalog.recommend(seeds, {0, 5, 8}, offset=2)
            self.assertEqual(len(out), 6)
            self.assertFalse({q for q, _, _ in out} & (set(seeds) | {0, 5, 8}))
            self.assertEqual(len({q % 8 for q, _, _ in out}), 6)
            self.assertLessEqual(max(sum(q % 5 == p for q, _, _ in out) for p in range(5)), 2)
        self.assertEqual(catalog.recommend([], set(source)), [])
        self.assertEqual(catalog.recommend([], set(), limit=0), [])

    def test_feedback_exposure_and_exclusions_are_per_request(self):
        catalog = Index({
            1: book('Oak', 'Writer A'), 2: book('Pine', 'Writer B'),
            3: book('Lime', 'Writer A'), 4: book('Elm', 'Writer B'), 5: book('Ash', 'Writer A'),
        })
        def top(**params):
            return catalog.recommend([1, 2], set(), limit=1, **params)[0][0]

        self.assertEqual(top(), 3)
        self.assertEqual(top(exposures={3: 4}), 5)
        self.assertEqual(top(reduced={3}), 4)
        self.assertEqual(top(), 3)
        self.assertEqual(catalog.recommend([1], {3}, limit=1)[0][0], 5)


class RecommendationRotationTests(TestCase):
    def test_type_grace_expires_after_two_impressions(self):
        catalog = Index({i: book(name, types=['Atlas']) for i, name in enumerate(['Map', 'Lake', 'Dune'])})
        for count, expected in ((0, 1), (1, 1), (2, 1), (3, 2)):
            out = catalog.recommend([0], set(), exposures={1: count}, limit=1)
            self.assertEqual(out[0][0], expected)

    def test_explore_prefers_related_then_unseen_and_keeps_exclusions(self):
        catalog = Index({
            1: book('River', tags=['canoe']), 2: book('Meadow'), 3: book('Pier', tags=['canoe']),
            4: book('Forest'), 5: book('Snow'),
        })
        self.assertEqual(catalog.recommend([1], set(), limit=1)[0][0], 3)
        result = catalog.recommend([1], {4}, exposures={3: 2, 2: 1})
        self.assertEqual([q for q, _, _ in result], [5, 2, 3])
        self.assertEqual(catalog.recommend([], set(), offset=2, limit=1)[0][0], 3)


class IssueParsingTests(TestCase):
    def test_volume_marker_on_either_side_of_month(self):
        catalog = Index({
            1: book('Skylight 2030年11月號 Vol.8', 'Magazine'),
            2: book('Skylight Vol.9 2030年12月號', 'Magazine'),
            3: book('Skylight 2031年02月號 Vol.10', 'Magazine'),
        })
        self.assertEqual(catalog.recommend([1], set())[0], (2, '同刊下一期', 85))
        self.assertEqual(catalog.recommend([2], set())[0][2], 0)

    def test_words_ending_in_no_do_not_become_volume_markers(self):
        catalog = Index({1: book('Piano 01', 'Magazine'), 2: book('Pia 02', 'Magazine')})
        self.assertEqual(catalog.recommend([1], set())[0][2], 0)
