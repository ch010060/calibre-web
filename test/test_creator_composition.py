"""Offline banner quality regressions. Fixtures do not contain library data."""
import unittest
from io import BytesIO

from PIL import Image

from scripts.creator_composition import compose, cover_score, crop_center


class CreatorCompositionTest(unittest.TestCase):
    def setUp(self):
        self.boxes = dict(rects=[[.5, .5, .7, .7]], faces=[], text=[])
        self.cover = Image.new('RGB', (200, 300), 'navy')
        self.cover.paste('orange', (50, 0, 150, 300))

    def test_subject_beats_blank_or_text_heavy_cover(self):
        score = cover_score(self.cover, self.boxes)
        self.assertGreater(score, cover_score(Image.new('RGB', (200, 300), 'white'), self.boxes))
        text = [[.5, .2, .8, .15]]
        self.assertGreater(score, cover_score(self.cover, dict(self.boxes, text=text)))

    def test_avoid_text_without_losing_the_face(self):
        boxes = dict(self.boxes, text=[[.5, .30, .8, .065]])
        self.assertGreater(crop_center(boxes, .3), .48)
        boxes['faces'] = [[.65, .28, .17, .13]]
        self.assertLessEqual(abs(crop_center(boxes, .3) - .28) + .065, .15)
        self.assertEqual(crop_center(boxes, 1.1), .5)

    def test_three_books_have_distinct_layouts_and_keep_their_order(self):
        covers = [self.cover, Image.new('RGB', (200, 300), 'teal'), Image.new('RGB', (200, 300), 'red')]
        for mobile, size in ((False, (1800, 504)), (True, (900, 536))):
            spread = compose(covers, self.boxes, 'B', mobile)
            stack = compose(covers, self.boxes, 'D', mobile)
            self.assertNotEqual(spread, stack)
            self.assertNotEqual(stack, compose(covers[::-1], self.boxes, 'D', mobile))
            for raw in (spread, stack):
                with Image.open(BytesIO(raw)) as img:
                    self.assertEqual(img.size, size)
                    img.load()
