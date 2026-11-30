"""Office zip members must be refused before they are inflated.

A project folder supplied to corpus() is attacker-controlled input. These tests
fail while extraction decompresses a member and only afterwards applies the
character budget. They pass when every Office zip read refuses a member whose
uncompressed size is above 32 MiB, or whose compression ratio is above 100,
without allocating the uncompressed bytes and without starting a conversion.
"""
import gc
import shutil
import tempfile
import tracemalloc
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from docx import Document
from PIL import Image
from pptx import Presentation

from caio_moe.core import corpus
import caio_moe.extractors as extractors

CAP_BYTES = 32 * 1024 * 1024
CAP_RATIO = 100
# Under the size cap, larger than the peak ceiling, and highly compressible.
RATIO_BYTES = 12 * 1024 * 1024
# Over the size cap, but compressed well under the ratio cap and the peak ceiling.
OVER_BYTES = 36 * 1024 * 1024
# Above a normal package load, below one copy of either bomb payload.
PEAK_CEILING = 8 * 1024 * 1024
POST_READ = {
    'ParseError',
    'XMLSyntaxError',
    'UnidentifiedImageError',
    'FileNotFoundError',
}


def _moderate(n):
    """Deterministic payload that deflates to a ratio well under 100."""
    window = 32 * 1024
    seed_len = 900
    out = bytearray()
    seed = 0xC0FFEE
    while len(out) < n:
        block = bytearray(seed_len)
        value = seed
        for i in range(seed_len):
            value = (1103515245 * value + 12345 + i) & 0x7FFFFFFF
            block[i] = (value >> 16) & 0xFF
        seed = value + 1
        repeated = (bytes(block) * ((window // seed_len) + 1))[:window]
        out.extend(repeated)
    return bytes(out[:n])


def _bomb(kind):
    if kind == 'ratio':
        return b'A' * RATIO_BYTES, zipfile.ZIP_DEFLATED, 9
    if kind == 'oversize':
        return _moderate(OVER_BYTES), zipfile.ZIP_DEFLATED, 1
    raise AssertionError(kind)


def _write(path, items):
    with zipfile.ZipFile(path, 'w') as archive:
        for name, data, compress_type, level in items:
            archive.writestr(name, data, compress_type=compress_type, compresslevel=level)


def _copy_items(path):
    with zipfile.ZipFile(path) as archive:
        return [
            (info.filename, archive.read(info.filename), info.compress_type, 6)
            for info in archive.infolist()
            if not info.is_dir()
        ]


def _replace(path, name, payload, compress_type, level):
    items = [(n, d, c, lv) for n, d, c, lv in _copy_items(path) if n != name]
    items.append((name, payload, compress_type, level))
    _write(path, items)


def _xlsx_items(sheet, shared=None, rels=None, extras=None):
    if rels is None:
        rels = (
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Target="worksheets/sheet1.xml" Type="x"/>'
            '</Relationships>'
        )
    items = [
        ('xl/workbook.xml', (
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="Finanzas" sheetId="1" r:id="rId1"/></sheets></workbook>'
        ).encode(), zipfile.ZIP_DEFLATED, 6),
        ('xl/_rels/workbook.xml.rels', rels.encode(), zipfile.ZIP_DEFLATED, 6),
        ('xl/worksheets/sheet1.xml', sheet.encode(), zipfile.ZIP_DEFLATED, 6),
    ]
    if shared is not None:
        items.append(('xl/sharedStrings.xml', shared.encode(), zipfile.ZIP_DEFLATED, 6))
    if extras:
        items.extend(extras)
    return items


_SHEET = (
    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
    '<sheetData><row r="1"><c r="A1" t="s"><v>0</v></c>'
    '<c r="B1"><f>100+20</f><v>120</v></c></row></sheetData></worksheet>'
)
_SHARED = (
    '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="1" uniqueCount="1">'
    '<si><t>Acme</t></si></sst>'
)


class OfficeZipLimitTests(unittest.TestCase):
    def _folder(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return Path(directory.name)

    def _assert_fixture(self, path, member, kind):
        with zipfile.ZipFile(path) as archive:
            info = archive.getinfo(member)
        self.assertGreater(info.compress_size, 0)
        ratio = info.file_size / info.compress_size
        self.assertLess(path.stat().st_size, PEAK_CEILING, 'fixture is large on disk; the test would measure the file read')
        self.assertLess(info.compress_size, PEAK_CEILING)
        if kind == 'ratio':
            self.assertLessEqual(info.file_size, CAP_BYTES)
            self.assertGreater(info.file_size, PEAK_CEILING)
            self.assertGreater(ratio, CAP_RATIO)
        else:
            self.assertGreater(info.file_size, CAP_BYTES)
            self.assertGreater(ratio, 10)
            self.assertLess(ratio, CAP_RATIO)
        return info

    def _exercise(self, folder):
        temps = []
        commands = []
        real_temp = extractors.tempfile.TemporaryDirectory
        real_run = extractors.subprocess.run

        def spy_temp(*args, **kwargs):
            temps.append(kwargs.get('prefix'))
            return real_temp(*args, **kwargs)

        def spy_run(*args, **kwargs):
            commands.append(args[0] if args else kwargs.get('args'))
            return real_run(*args, **kwargs)

        gc.collect()
        tracemalloc.start()
        caught = None
        try:
            with patch.object(extractors.tempfile, 'TemporaryDirectory', spy_temp), patch.object(
                extractors.subprocess, 'run', spy_run
            ):
                try:
                    corpus(folder, max_chars=80_000, max_images=3)
                except Exception as exc:
                    caught = exc
        finally:
            _current, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
        return caught, peak, temps, commands

    def _assert_blocked(self, folder, path, member, kind):
        self._assert_fixture(path, member, kind)
        caught, peak, temps, commands = self._exercise(folder)
        self.assertLess(
            peak, PEAK_CEILING,
            f'{member} was inflated ({peak} bytes traced; compressed file is {path.stat().st_size} bytes)',
        )
        self.assertIsNotNone(caught, f'{member} was extracted instead of refused')
        self.assertNotIn('límite de contexto', str(caught))
        seen = set()
        current = caught
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            self.assertNotIn(
                type(current).__name__, POST_READ,
                f'{member} was read and failed afterwards: {current!r}',
            )
            if isinstance(current, RuntimeError) and 'OPENAI_API_KEY' in str(current):
                self.fail(f'{member} was inflated and passed to vision')
            current = current.__cause__
        self.assertEqual(temps, [], f'{member} started an Office conversion before refusal')
        self.assertEqual(commands, [], f'{member} spawned a process before refusal')

    def _xlsx(self, kind, member):
        folder = self._folder()
        path = folder / 'book.xlsx'
        payload, compress_type, level = _bomb(kind)
        sheet = _SHEET
        shared = _SHARED
        rels = None
        extras = []
        if member == 'xl/sharedStrings.xml':
            if kind == 'ratio':
                shared = (
                    '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                    '<si><t>' + payload.decode('ascii') + '</t></si></sst>'
                )
                payload, compress_type, level = shared.encode(), zipfile.ZIP_DEFLATED, 9
            else:
                shared = None
        elif member == 'xl/worksheets/sheet1.xml':
            if kind == 'ratio':
                sheet = (
                    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                    '<sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>'
                    + payload.decode('ascii') + '</t></is></c></row></sheetData></worksheet>'
                )
                payload, compress_type, level = sheet.encode(), zipfile.ZIP_DEFLATED, 9
            # oversize: the worksheet member itself is the incompressible-enough payload
        elif member == 'xl/workbook.xml':
            pass
        elif member == 'xl/_rels/workbook.xml.rels':
            pass
        elif member == 'xl/charts/chart1.xml':
            extras.append((member, b'<c/>', zipfile.ZIP_DEFLATED, 6))
        elif member == 'xl/media/bomb.bin':
            extras.append((member, b'not-an-image', zipfile.ZIP_DEFLATED, 6))
        else:
            raise AssertionError(member)
        _write(path, _xlsx_items(sheet, shared, rels, extras))
        _replace(path, member, payload if isinstance(payload, bytes) else payload.encode(), compress_type, level)
        return folder, path

    def test_xlsx_members_over_ratio_are_refused_before_inflation(self):
        for member in (
            'xl/sharedStrings.xml',
            'xl/worksheets/sheet1.xml',
            'xl/workbook.xml',
            'xl/_rels/workbook.xml.rels',
            'xl/charts/chart1.xml',
            'xl/media/bomb.bin',
        ):
            with self.subTest(member=member):
                folder, path = self._xlsx('ratio', member)
                self._assert_blocked(folder, path, member, 'ratio')

    def test_xlsx_members_over_size_are_refused_before_inflation(self):
        for member in (
            'xl/sharedStrings.xml',
            'xl/worksheets/sheet1.xml',
            'xl/workbook.xml',
            'xl/_rels/workbook.xml.rels',
            'xl/charts/chart1.xml',
            'xl/media/bomb.bin',
        ):
            with self.subTest(member=member):
                folder, path = self._xlsx('oversize', member)
                self._assert_blocked(folder, path, member, 'oversize')

    def _docx(self, kind, target):
        folder = self._folder()
        path = folder / 'note.docx'
        sidecar = self._folder()
        document = Document()
        document.add_paragraph('HELLO')
        if target == 'word/media/image1.png':
            image = sidecar / 'pixel.png'
            Image.new('RGB', (8, 8), 'red').save(image)
            document.add_picture(str(image))
        document.save(path)
        payload, compress_type, level = _bomb(kind)
        if target == 'word/document.xml' and kind == 'ratio':
            xml = zipfile.ZipFile(path).read('word/document.xml')
            self.assertIn(b'>HELLO<', xml)
            payload = xml.replace(b'>HELLO<', b'>' + payload + b'<', 1)
        elif target == 'word/media/bomb.bin':
            self.assertNotIn('word/media/bomb.bin', zipfile.ZipFile(path).namelist())
        elif target == 'word/media/image1.png':
            self.assertIn('word/media/image1.png', zipfile.ZipFile(path).namelist())
        else:
            self.assertIn(target, zipfile.ZipFile(path).namelist())
        _replace(path, target, payload, compress_type, level)
        return folder, path

    def test_docx_members_over_ratio_are_refused_before_inflation(self):
        for member in ('word/document.xml', 'word/media/image1.png', 'word/media/bomb.bin'):
            with self.subTest(member=member):
                folder, path = self._docx('ratio', member)
                self._assert_blocked(folder, path, member, 'ratio')

    def test_docx_members_over_size_are_refused_before_inflation(self):
        for member in ('word/document.xml', 'word/media/image1.png', 'word/media/bomb.bin'):
            with self.subTest(member=member):
                folder, path = self._docx('oversize', member)
                self._assert_blocked(folder, path, member, 'oversize')

    def _pptx(self, kind, target):
        folder = self._folder()
        path = folder / 'deck.pptx'
        presentation = Presentation()
        slide = presentation.slides.add_slide(presentation.slide_layouts[5])
        slide.shapes.title.text = 'HELLO'
        presentation.save(path)
        payload, compress_type, level = _bomb(kind)
        if target == 'ppt/slides/slide1.xml' and kind == 'ratio':
            xml = zipfile.ZipFile(path).read(target)
            self.assertIn(b'>HELLO<', xml)
            payload = xml.replace(b'>HELLO<', b'>' + payload + b'<', 1)
        elif target == 'ppt/media/bomb.bin':
            self.assertNotIn(target, zipfile.ZipFile(path).namelist())
        else:
            self.assertIn(target, zipfile.ZipFile(path).namelist())
        _replace(path, target, payload, compress_type, level)
        return folder, path

    def test_pptx_members_over_ratio_are_refused_before_inflation(self):
        for member in ('ppt/slides/slide1.xml', 'ppt/media/bomb.bin'):
            with self.subTest(member=member):
                folder, path = self._pptx('ratio', member)
                self._assert_blocked(folder, path, member, 'ratio')

    def test_pptx_members_over_size_are_refused_before_inflation(self):
        for member in ('ppt/slides/slide1.xml', 'ppt/media/bomb.bin'):
            with self.subTest(member=member):
                folder, path = self._pptx('oversize', member)
                self._assert_blocked(folder, path, member, 'oversize')

    def test_normal_xlsx_still_extracts(self):
        folder = self._folder()
        path = folder / 'book.xlsx'
        _write(path, _xlsx_items(_SHEET, _SHARED))
        entries, _warnings, _manifests = corpus(folder, max_chars=100_000, max_images=2)
        text = '\n'.join(entry['text'] for entry in entries)
        self.assertIn('Acme', text)
        self.assertIn('FORMULA =100+20', text)

    def test_normal_docx_still_extracts(self):
        folder = self._folder()
        path = folder / 'note.docx'
        document = Document()
        document.add_paragraph('estrategia')
        document.save(path)
        entries, _warnings, _manifests = corpus(folder, max_chars=100_000, max_images=2)
        text = '\n'.join(entry['text'] for entry in entries)
        self.assertIn('estrategia', text)

    def test_normal_pptx_is_not_refused_for_size(self):
        folder = self._folder()
        path = folder / 'deck.pptx'
        presentation = Presentation()
        slide = presentation.slides.add_slide(presentation.slide_layouts[5])
        slide.shapes.title.text = 'Arquitectura'
        presentation.save(path)
        caught, peak, _temps, _commands = self._exercise(folder)
        self.assertLess(peak, PEAK_CEILING)
        if shutil.which('libreoffice'):
            self.assertIsNone(caught)
        else:
            self.assertIsNotNone(caught)
            self.assertIsInstance(caught.__cause__, FileNotFoundError)
            self.assertIn('libreoffice', str(caught.__cause__))


if __name__ == '__main__':
    unittest.main()
