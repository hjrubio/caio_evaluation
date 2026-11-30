"""Spec: refuse a PDF page before rasterizing it when the 1.6-scale bitmap
would exceed a fixed pixel budget.

These tests fail while pdf_text calls Page.get_pixmap without that cap.
They pass once every page is refused before get_pixmap when
scaled width * scaled height is greater than PIXEL_BUDGET. The same
pdf_text path serves PDFs opened directly and PDFs yielded by the
Office conversion.
"""
import math
import tempfile
import unittest
from pathlib import Path

import pymupdf

from caio_moe.core import corpus
from caio_moe.extractors import extract, pdf_text, pptx_text

# Remediation budget: refuse when the 1.6-scale raster exceeds this many pixels.
PIXEL_BUDGET = 8_000_000
ZOOM = 1.6
# Stop the suite from satisfying a missing cap by actually allocating
# a pixmap large enough to threaten the machine. Product code must refuse
# before get_pixmap, so this ceiling is only a backstop.
SAFETY_PIXELS = 40_000_000


def scaled_pixels(rect, zoom_x=ZOOM, zoom_y=ZOOM):
    """Pixel count MuPDF 1.28.2 allocates for this page rectangle.

    fz_transform_point_xy applies the matrix, then fz_round_rect expands
    each edge by a thousandth of a point before flooring or ceiling.
    Page.rect is already the crop box (or media box) after UserUnit and rotation.
    """
    x0 = rect.x0 * zoom_x
    y0 = rect.y0 * zoom_y
    x1 = rect.x1 * zoom_x
    y1 = rect.y1 * zoom_y
    width = math.ceil(x1 - 0.001) - math.floor(x0 + 0.001)
    height = math.ceil(y1 - 0.001) - math.floor(y0 + 0.001)
    return width * height


def page_pixels(path):
    doc = pymupdf.open(path)
    try:
        return [scaled_pixels(page.rect) for page in doc]
    finally:
        doc.close()


def write_pdf(path, sizes, user_unit=None):
    """sizes is a list of (width, height) in PDF points."""
    doc = pymupdf.open()
    for width, height in sizes:
        page = doc.new_page(width=width, height=height)
        if user_unit is not None:
            doc.xref_set_key(page.xref, 'UserUnit', str(user_unit))
    doc.save(path)
    doc.close()


class PdfPixmapBudgetTests(unittest.TestCase):
    def setUp(self):
        self.pixmap_pixels = []
        self.vision_sources = []
        self._orig_get_pixmap = pymupdf.Page.get_pixmap

        def wrapped(page, *args, **kwargs):
            matrix = kwargs.get('matrix')
            if matrix is None and args:
                matrix = args[0]
            if matrix is None:
                zoom_x = zoom_y = 1.0
            else:
                zoom_x = float(matrix.a)
                zoom_y = float(matrix.d)
            pixels = scaled_pixels(page.rect, zoom_x, zoom_y)
            self.pixmap_pixels.append(pixels)
            if pixels > SAFETY_PIXELS:
                raise RuntimeError(
                    f'refusing a {pixels}-pixel pixmap in the test process'
                )
            return self._orig_get_pixmap(page, *args, **kwargs)

        pymupdf.Page.get_pixmap = wrapped

    def tearDown(self):
        pymupdf.Page.get_pixmap = self._orig_get_pixmap

    def vision(self, data_url, source):
        self.vision_sources.append(source)
        self.assertTrue(data_url.startswith('data:image/jpeg;base64,'))
        return 'VISION'

    def over_budget_rasters(self):
        return [n for n in self.pixmap_pixels if n > PIXEL_BUDGET]

    def assert_refused_before_raster(self, call):
        raised = None
        try:
            call()
        except ValueError as exc:
            raised = exc
        self.assertIsNotNone(
            raised,
            'oversized page was accepted; pixmap pixels '
            f'{self.pixmap_pixels}, vision {self.vision_sources}',
        )
        self.assertEqual(
            self.over_budget_rasters(),
            [],
            'get_pixmap ran for a page over the pixel budget before refusal: '
            f'{self.pixmap_pixels}',
        )

    def test_direct_pdf_over_pixel_budget_refuses_before_pixmap(self):
        # 1768pt * 1.6 rounds to 2829px; 2829*2829 = 8_003_241 > 8_000_000.
        # The file is only the page box, so the raster is not justified by content.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'bomb.pdf'
            write_pdf(path, [(1768, 1768)])
            self.assertLess(path.stat().st_size, 8192)
            pixels = page_pixels(path)
            self.assertGreater(pixels[0], PIXEL_BUDGET)
            self.assert_refused_before_raster(
                lambda: extract(path, self.vision, [5])
            )
            self.assertEqual(self.vision_sources, [])

    def test_pdf_text_refuses_the_same_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'bomb.pdf'
            write_pdf(path, [(2000, 2000)])
            self.assertGreater(page_pixels(path)[0], PIXEL_BUDGET)
            self.assertLess(path.stat().st_size, 8192)
            self.assert_refused_before_raster(
                lambda: pdf_text(path, self.vision, [5])
            )
            self.assertEqual(self.vision_sources, [])

    def test_userunit_uses_the_page_rectangle_not_the_raw_media_box(self):
        # Media box stays US Letter. UserUnit 4 makes the page rectangle,
        # and therefore the 1.6-scale bitmap, exceed the budget.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'unit.pdf'
            write_pdf(path, [(612, 792)], user_unit=4)
            doc = pymupdf.open(path)
            try:
                self.assertEqual(tuple(doc[0].mediabox), (0.0, 0.0, 612.0, 792.0))
                self.assertGreater(scaled_pixels(doc[0].rect), PIXEL_BUDGET)
                self.assertLess(
                    scaled_pixels(doc[0].mediabox),
                    PIXEL_BUDGET,
                )
            finally:
                doc.close()
            self.assert_refused_before_raster(
                lambda: extract(path, self.vision, [5])
            )

    def test_later_page_over_budget_is_not_rasterized(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'mixed.pdf'
            write_pdf(path, [(612, 792), (1768, 1768)])
            counts = page_pixels(path)
            self.assertLessEqual(counts[0], PIXEL_BUDGET)
            self.assertGreater(counts[1], PIXEL_BUDGET)
            self.assert_refused_before_raster(
                lambda: extract(path, self.vision, [5])
            )
            self.assertEqual(self.over_budget_rasters(), [])

    def test_under_budget_page_is_still_rendered(self):
        # 1767pt * 1.6 rounds to 2828px; 2828*2828 = 7_997_584 <= 8_000_000.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'ok.pdf'
            write_pdf(path, [(1767, 1767)])
            self.assertLessEqual(page_pixels(path)[0], PIXEL_BUDGET)
            text = extract(path, self.vision, [5])
            self.assertIn('VISION', text)
            self.assertEqual(self.vision_sources, ['ok.pdf página 1'])
            self.assertEqual(len(self.pixmap_pixels), 1)
            self.assertLessEqual(self.pixmap_pixels[0], PIXEL_BUDGET)
            self.assertGreater(self.pixmap_pixels[0], 0)

    def test_letter_page_is_still_rendered(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'letter.pdf'
            write_pdf(path, [(612, 792)])
            self.assertLessEqual(page_pixels(path)[0], PIXEL_BUDGET)
            text = pdf_text(path, self.vision, [1])
            self.assertIn('VISION', text)
            self.assertEqual(len(self.pixmap_pixels), 1)
            self.assertLessEqual(self.pixmap_pixels[0], PIXEL_BUDGET)

    def test_corpus_folder_reaches_the_uncapped_raster(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            write_pdf(folder / 'proyecto.pdf', [(1768, 1768)])
            self.assertGreater(page_pixels(folder / 'proyecto.pdf')[0], PIXEL_BUDGET)
            self.assert_refused_before_raster(
                lambda: corpus(folder, max_chars=100_000, max_images=5)
            )
            self.assertEqual(self.over_budget_rasters(), [])

    def _with_converted_pdf(self, call):
        # LibreOffice is not invoked. office_to_pdf is replaced only so the
        # real Office branches pass a crafted PDF into pdf_text, the shared raster.
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            converted = folder / 'converted.pdf'
            write_pdf(converted, [(1768, 1768)])
            self.assertGreater(page_pixels(converted)[0], PIXEL_BUDGET)

            def yield_converted(_path):
                yield converted

            import caio_moe.extractors as extractors
            original = extractors.office_to_pdf
            extractors.office_to_pdf = yield_converted
            try:
                call(folder, converted)
            finally:
                extractors.office_to_pdf = original

    def test_pptx_refuses_before_rasterizing_the_converted_pdf(self):
        def call(folder, _converted):
            from pptx import Presentation
            pres_path = folder / 'slides.pptx'
            pres = Presentation()
            pres.slides.add_slide(pres.slide_layouts[5])
            pres.save(pres_path)
            self.assert_refused_before_raster(
                lambda: pptx_text(pres_path, self.vision, [5])
            )
            self.assertEqual(self.vision_sources, [])
        self._with_converted_pdf(call)

    def test_legacy_office_refuses_before_rasterizing_the_converted_pdf(self):
        def call(folder, _converted):
            for ext in ('.doc', '.ppt', '.xls'):
                legacy = folder / f'legacy{ext}'
                legacy.write_bytes(b'legacy-office-bytes')
                self.pixmap_pixels.clear()
                self.vision_sources.clear()
                self.assert_refused_before_raster(
                    lambda legacy=legacy: extract(legacy, self.vision, [5])
                )
                self.assertEqual(self.vision_sources, [])
        self._with_converted_pdf(call)


if __name__ == '__main__':
    unittest.main()
