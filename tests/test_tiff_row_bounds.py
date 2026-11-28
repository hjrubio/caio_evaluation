"""Spec for the Pillow TIFF row over-read reached by submitted documents.

Pillow 12.x keeps the last duplicated BitsPerSample / PhotometricInterpretation
tag, while the libtiff it ships keeps the first. image_data() then loads the
pixels. Two decoders trust Pillow's bit depth and read past the row libtiff
actually produced:

- a strip whose first photometric tag is YCbCr (RGBA unpacker, 4 bytes/pixel)
  and whose last tags describe 16-bit RGB (6 bytes/pixel)
- a tile whose first BitsPerSample is 8,8,8 and whose last is 16,16,16

The widths below make that read fault. A fixed Pillow (13.0.0 or later) must
finish this process: either return a vision result, or reject the file with an
exception. Dying from the read is a failure.

Not covered here: PDF pages, PPTX, and legacy .doc/.ppt/.xls. Those are
rasterized to PNG before image_data(), so they never enter Pillow's TIFF
decoder.
"""
from __future__ import annotations

import io
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path

SHORT, LONG = 3, 4
# Widths at which Pillow 12.3's in-memory row unpacker faults, including
# through image_data()'s BytesIO path. Narrower images sometimes stay inside
# a mapped heap page and do not fault.
RGBA_STRIP_WIDTH = 524288
TILE_WIDTH = 1048576
TILE_HEIGHT = 16


def _u16(value: int) -> bytes:
    return struct.pack('<H', value)


def _u16s(*values: int) -> bytes:
    return struct.pack('<' + 'H' * len(values), *values)


def _u32(value: int) -> bytes:
    return struct.pack('<I', value)


def _tiff(entries: list[tuple[int, int, int, bytes]]) -> bytes:
    count = len(entries)
    ext_off = 8 + 2 + count * 12 + 4
    ext = bytearray()
    built = []
    for tag, typ, n, data in entries:
        if len(data) <= 4:
            built.append((tag, typ, n, data.ljust(4, b'\0')))
        else:
            if len(ext) % 2:
                ext.append(0)
            built.append((tag, typ, n, struct.pack('<I', ext_off + len(ext))))
            ext.extend(data)
            if len(data) % 2:
                ext.append(0)
    out = bytearray(b'II*\x00' + struct.pack('<I', 8))
    out += struct.pack('<H', count)
    for tag, typ, n, val in built:
        out += struct.pack('<HHI', tag, typ, n) + val
    out += struct.pack('<I', 0)
    out += ext
    return bytes(out)


def _with_payload(entries, offset_tag: int, payload: bytes) -> bytes:
    off = 0
    blob = b''
    for _ in range(6):
        placed = [
            (tag, typ, n, _u32(off) if tag == offset_tag else data)
            for tag, typ, n, data in entries
        ]
        blob = _tiff(placed)
        new = len(blob) + (len(blob) % 2)
        if new == off:
            if len(blob) % 2:
                blob += b'\x00'
            return blob + payload
        off = new
    raise RuntimeError('TIFF payload offset did not converge')


def _packbits(data: bytes) -> bytes:
    out = bytearray()
    i = 0
    n = len(data)
    while i < n:
        run = 1
        while i + run < n and data[i + run] == data[i] and run < 128:
            run += 1
        if run >= 2:
            out.append((-(run - 1)) & 0xFF)
            out.append(data[i])
            i += run
            continue
        lit = i + 1
        while lit < n and (lit - i) < 128:
            if lit + 1 < n and data[lit] == data[lit + 1]:
                break
            lit += 1
        out.append(lit - i - 1)
        out.extend(data[i:lit])
        i = lit
    return bytes(out)


def rgba_strip_tiff(width: int = RGBA_STRIP_WIDTH) -> bytes:
    """Deflate strip. First tags: 8-bit YCbCr. Last tags: 16-bit RGB."""
    comp = zlib.compress(b'\x00' * (width * 3))
    width_tag = (256, LONG, 1, _u32(width)) if width > 65535 else (256, SHORT, 1, _u16(width))
    entries = [
        width_tag,
        (257, SHORT, 1, _u16(1)),
        (258, SHORT, 3, _u16s(8, 8, 8)),
        (258, SHORT, 3, _u16s(16, 16, 16)),
        (259, SHORT, 1, _u16(8)),
        (262, SHORT, 1, _u16(6)),
        (262, SHORT, 1, _u16(2)),
        (273, LONG, 1, _u32(0)),
        (277, SHORT, 1, _u16(3)),
        (278, SHORT, 1, _u16(1)),
        (279, LONG, 1, _u32(len(comp))),
        (530, SHORT, 2, _u16s(1, 1)),
    ]
    entries.sort(key=lambda item: item[0])
    return _with_payload(entries, 273, comp)


def rgb_tile_tiff(width: int = TILE_WIDTH, height: int = TILE_HEIGHT) -> bytes:
    """PackBits tile. First BitsPerSample is 8-bit RGB; the last is 16-bit RGB."""
    comp = _packbits(b'\x00' * (width * height * 3))
    width_tag = (256, LONG, 1, _u32(width)) if width > 65535 else (256, SHORT, 1, _u16(width))
    tile_width = (322, LONG, 1, _u32(width)) if width > 65535 else (322, SHORT, 1, _u16(width))
    entries = [
        width_tag,
        (257, SHORT, 1, _u16(height)),
        (258, SHORT, 3, _u16s(8, 8, 8)),
        (258, SHORT, 3, _u16s(16, 16, 16)),
        (259, SHORT, 1, _u16(32773)),
        (262, SHORT, 1, _u16(2)),
        (277, SHORT, 1, _u16(3)),
        (284, SHORT, 1, _u16(1)),
        tile_width,
        (323, SHORT, 1, _u16(height)),
        (324, LONG, 1, _u32(0)),
        (325, LONG, 1, _u32(len(comp))),
    ]
    entries.sort(key=lambda item: item[0])
    return _with_payload(entries, 324, comp)


def _docx_with_media(payload: bytes, name: str = 'word/media/figure.tif') -> bytes:
    from docx import Document

    document = Document()
    document.add_paragraph('entregable')
    buf = io.BytesIO()
    document.save(buf)
    buf.seek(0)
    out = io.BytesIO()
    with zipfile.ZipFile(buf) as src, zipfile.ZipFile(out, 'w') as dst:
        for item in src.infolist():
            dst.writestr(item, src.read(item.filename))
        dst.writestr(name, payload)
    return out.getvalue()


def _xlsx_with_media(payload: bytes, name: str = 'xl/media/figure.tif') -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w') as zf:
        zf.writestr(
            'xl/workbook.xml',
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
            ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="Finanzas" sheetId="1" r:id="rId1"/></sheets></workbook>',
        )
        zf.writestr(
            'xl/_rels/workbook.xml.rels',
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Target="worksheets/sheet1.xml" Type="x"/></Relationships>',
        )
        zf.writestr(
            'xl/worksheets/sheet1.xml',
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheetData><row r="1"><c r="A1"><v>1</v></c></row></sheetData></worksheet>',
        )
        zf.writestr(name, payload)
    return out.getvalue()


def _extract_child(path: str) -> None:
    from caio_moe.extractors import extract

    try:
        text = extract(Path(path), lambda image, source: 'VISION', [4])
    except Exception as exc:
        print('rejected', type(exc).__name__, flush=True)
        raise SystemExit(0)
    if 'VISION' not in text:
        print('missing vision output', flush=True)
        raise SystemExit(2)
    print('decoded', flush=True)


def _run_extract(path: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    src = str(Path(__file__).resolve().parents[1] / 'src')
    env['PYTHONPATH'] = src + os.pathsep + env.get('PYTHONPATH', '')
    return subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), '--extract', str(path)],
        cwd=path.parent,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


class TiffRowBoundsTests(unittest.TestCase):
    def _assert_survives(self, filename: str, payload: bytes) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / filename
            path.write_bytes(payload)
            proc = _run_extract(path)
        self.assertGreaterEqual(
            proc.returncode,
            0,
            'extract died on a submitted TIFF (rc=%s)\nstdout:%s\nstderr:%s'
            % (proc.returncode, proc.stdout, proc.stderr[-2000:]),
        )
        self.assertIn(proc.stdout.strip().splitlines()[-1].split()[0], ('decoded', 'rejected'))

    def test_standalone_rgba_strip_tiff(self):
        self._assert_survives('submission.tif', rgba_strip_tiff())

    def test_standalone_rgb_tile_tiff(self):
        self._assert_survives('submission.tiff', rgb_tile_tiff())

    def test_docx_embedded_rgba_strip(self):
        self._assert_survives('submission.docx', _docx_with_media(rgba_strip_tiff()))

    def test_xlsx_embedded_rgb_tile(self):
        self._assert_survives('submission.xlsx', _xlsx_with_media(rgb_tile_tiff()))


if __name__ == '__main__' and len(sys.argv) > 1 and sys.argv[1] == '--extract':
    _extract_child(sys.argv[2])
