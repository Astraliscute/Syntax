from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main as syntax
from PIL import Image, ImageDraw, ImageFont


def fonts():
    result = [ImageFont.load_default(size=size) for size in (10, 17)]
    for name in ('DejaVuSans.ttf', '/usr/share/fonts/TTF/Hack-Regular.ttf', 'DejaVuSerif.ttf', 'C:/Windows/Fonts/arial.ttf'):
        try:
            result.append(ImageFont.truetype(name, 19))
            break
        except OSError:
            continue
    return result


def draw_labels(font, offset=(0, 0), stroke=1, anchor=None):
    image = Image.new('RGBA', (160, 90), (17, 23, 31, 37))
    draw = ImageDraw.Draw(image)
    draw.rectangle((10, 10, 130, 55), fill=(53, 81, 123, 119), outline=(177, 17, 33, 223), width=3)
    draw.text((offset[0] + 2.25, offset[1] + 8.75), 'Player 17', font=font, fill=(71, 202, 123, 175),
        stroke_width=stroke, stroke_fill=(0, 0, 0, 235), anchor=anchor)
    draw.rectangle((30, 12, 100, 42), fill=(190, 76, 53, 89), outline=(33, 56, 78, 214))
    draw.text((offset[0] + 7.5, offset[1] + 11.125), '217 studs', font=font, fill=(222, 223, 232, 235),
        stroke_width=stroke, stroke_fill=(0, 0, 0, 235), anchor=anchor)
    draw.text((offset[0] - 4.25, offset[1] + 16.5), 'Gökyüzü / AV', font=font, fill=(233, 87, 31, 210),
        stroke_width=stroke, stroke_fill=(0, 0, 0, 235), anchor=anchor)
    return image


class ExternalLabelTests(unittest.TestCase):

    def setUp(self):
        syntax._external_label_fonts.clear()
        self.addCleanup(syntax._external_label_fonts.clear)

    def test_rgba_overlap_subpixel_and_clipping_match(self):
        for font in fonts():
            cached = syntax.external_label_font(font)
            for offset in ((0, 0), (.125, .625), (-.75, -.25), (-35.5, -22.75), (139.875, 67.5)):
                for stroke in (0, 1, 2):
                    for anchor in (None, 'mm'):
                        with self.subTest(size=font.size, offset=offset, stroke=stroke, anchor=anchor):
                            expected = draw_labels(font, offset, stroke, anchor).tobytes()
                            self.assertEqual(draw_labels(cached, offset, stroke, anchor).tobytes(), expected)
                            self.assertEqual(draw_labels(cached, offset, stroke, anchor).tobytes(), expected)

    def test_warm_labels_skip_source_rasterization(self):
        font = ImageFont.load_default(size=14)
        cached = syntax.external_label_font(font)
        expected = draw_labels(font).tobytes()
        with patch.object(font, 'getmask2', wraps=font.getmask2) as render:
            self.assertEqual(draw_labels(cached).tobytes(), expected)
            self.assertEqual(render.call_count, 6)
            render.reset_mock()
            for _ in range(5):
                self.assertEqual(draw_labels(cached).tobytes(), expected)
            render.assert_not_called()

    def test_mask_keys_preserve_raster_parameters(self):
        font = ImageFont.load_default(size=14)
        cached = syntax.external_label_font(font)
        cases = []
        for start in ((0, 0), (.125, .625), (-.75, -.25)):
            for stroke in (0, 1, 2):
                for anchor in (None, 'mm'):
                    for ink in (0, 1234):
                        options = {'stroke_width': stroke, 'anchor': anchor, 'ink': ink, 'start': start, 'stroke_filled': True}
                        result = font.getmask2('AV 17', 'L', **options)
                        cases.append((options, (bytes(result[0]), result[1])))
        with patch.object(font, 'getmask2', wraps=font.getmask2) as render:
            for options, expected in cases:
                result = cached.getmask2('AV 17', 'L', **options)
                self.assertEqual((bytes(result[0]), result[1]), expected)
            self.assertEqual(render.call_count, len(cases))
            render.reset_mock()
            for options, expected in cases:
                result = cached.getmask2('AV 17', 'L', **options)
                self.assertEqual((bytes(result[0]), result[1]), expected)
            render.assert_not_called()

    def test_font_instances_keep_separate_masks(self):
        first = ImageFont.load_default(size=10)
        second = ImageFont.load_default(size=17)
        a = syntax.external_label_font(first)
        b = syntax.external_label_font(second)
        self.assertIsNot(a, b)
        self.assertIs(syntax.external_label_font(first), a)
        self.assertEqual(draw_labels(a).tobytes(), draw_labels(first).tobytes())
        self.assertEqual(draw_labels(b).tobytes(), draw_labels(second).tobytes())
        self.assertNotEqual(draw_labels(a).tobytes(), draw_labels(b).tobytes())

    def test_dynamic_distances_keep_cache_bounded(self):
        font = ImageFont.load_default(size=14)
        cached = syntax.external_label_font(font)
        with patch.object(syntax, 'EXTERNAL_LABEL_CACHE_MASKS', 12), patch.object(syntax, 'EXTERNAL_LABEL_CACHE_BYTES', 4096):
            for distance in range(300):
                text = str(distance) + ' studs'
                start = (distance % 8 / 8, distance % 4 / 4)
                expected = font.getmask2(text, 'L', start=start, stroke_width=1)
                actual = cached.getmask2(text, 'L', start=start, stroke_width=1)
                self.assertEqual((bytes(actual[0]), actual[1]), (bytes(expected[0]), expected[1]))
                self.assertLessEqual(len(cached.masks), 12)
                self.assertLessEqual(cached.mask_bytes, 4096)
            self.assertEqual(cached.mask_bytes, sum(value[1] for value in cached.masks.values()))
        with patch.object(syntax, 'EXTERNAL_LABEL_CACHE_FONTS', 2):
            for size in range(10, 20):
                syntax.external_label_font(ImageFont.load_default(size=size))
                self.assertLessEqual(len(syntax._external_label_fonts), 2)

    def test_color_masks_are_not_reused(self):
        font = ImageFont.load_default(size=14)
        cached = syntax.external_label_font(font)
        with patch.object(font, 'getmask2', wraps=font.getmask2) as render:
            first = cached.getmask2('Color', 'RGBA', ink=1234)
            second = cached.getmask2('Color', 'RGBA', ink=1234)
        self.assertEqual(list(first[0]), list(second[0]))
        self.assertEqual(render.call_count, 2)
        self.assertFalse(cached.masks)

    def test_default_font_and_multiline_match(self):
        cached = syntax.external_label_font()
        for text in ('Player 3', 'Player\n217 studs', '', 'Gökyüzü'):
            expected = Image.new('RGBA', (160, 90))
            actual = Image.new('RGBA', (160, 90))
            ImageDraw.Draw(expected).text((-.25, .75), text, fill=(33, 71, 123, 179), stroke_width=1, stroke_fill=(0, 0, 0, 235))
            ImageDraw.Draw(actual).text((-.25, .75), text, font=cached, fill=(33, 71, 123, 179), stroke_width=1, stroke_fill=(0, 0, 0, 235))
            self.assertEqual(actual.tobytes(), expected.tobytes())

    def test_bitmap_font_is_unchanged(self):
        loader = getattr(ImageFont, 'load_default_imagefont', None)
        if loader is None:
            self.skipTest('Bitmap font unavailable')
        font = loader()
        self.assertIs(syntax.external_label_font(font), font)

    def test_oversized_mask_is_not_cached(self):
        font = ImageFont.load_default(size=32)
        cached = syntax.external_label_font(font)
        with patch.object(syntax, 'EXTERNAL_LABEL_CACHE_BYTES', 1):
            expected = font.getmask2('Large player name', 'L')
            actual = cached.getmask2('Large player name', 'L')
        self.assertEqual(bytes(actual[0]), bytes(expected[0]))
        self.assertFalse(cached.masks)

    def test_overlay_labels_match_overlapping_boxes(self):
        settings = syntax.default_external_settings()
        settings['esp'].update(skeleton=False, radar=False, tools=True, fill=True, tracers=True, team_color=True)
        entities = [{'id': index, 'health': 100, 'max_health': 100, 'ignored': False, 'distance': 20.25 + index,
            'same_team': False, 'visible': True, 'team': index * 8, 'display': 'Gökyüzü ' + str(index),
            'tools': ('Sword', 'Tool AV'), 'parts': {}, 'corners': ()} for index in (1, 2)]
        snapshot = {'state': 'ready', 'matrix': (), 'entities': entities}
        for font in (None, ImageFont.load_default(size=17)):
            for left in (-12.75, 20.125, 139.875):
                edges = (((left, 10.75), (left + 50.5, 10.75)), ((left + 50.5, 10.75), (left + 50.5, 45.125)),
                    ((left + 50.5, 45.125), (left, 45.125)), ((left, 45.125), (left, 10.75)))
                with patch.object(syntax.ExternalGeometry, 'box_edges', return_value=edges):
                    for mode in ('off', 'corner', '2d', '3d'):
                        settings['esp']['boxes'] = mode
                        with patch.object(syntax, 'external_label_font', side_effect=lambda source: source):
                            expected = syntax.render_external_overlay(snapshot, settings, (160, 90), (80, 45), font).tobytes()
                        for _ in range(2):
                            actual = syntax.render_external_overlay(snapshot, settings, (160, 90), (80, 45), font).tobytes()
                            self.assertEqual(actual, expected)


if __name__ == '__main__':
    unittest.main()
