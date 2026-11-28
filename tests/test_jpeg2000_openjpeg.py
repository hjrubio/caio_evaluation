"""Submitted JPEG 2000 must not abort the evaluator.

These tests fail while Pillow's bundled libopenjp2 writes past the tile-part
index. They pass once that write no longer happens: the image is refused, or
the installed Pillow wheel does not contain the defect. A Python exception is
survival. A signal or allocator abort is not.

Run:
    PYTHONPATH=src python -m unittest tests.test_jpeg2000_openjpeg -v
"""
from __future__ import annotations

import os
import signal
import struct
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path


def crafted_jpeg2000() -> bytes:
    """Codestream whose TLM allocates one tile-part slot and whose SOT TPsot
    values then walk past that slot. OpenJPEG 2.5.4 keeps the TLM index when
    TNsot is 0 and opj_j2k_read_sod indexes it with TPsot unchecked.
    """

    def u16(value: int) -> bytes:
        return struct.pack('>H', value)

    def u32(value: int) -> bytes:
        return struct.pack('>I', value)

    def marker(code: int, payload: bytes) -> bytes:
        return u16(code) + u16(len(payload) + 2) + payload

    siz = b''.join([
        u16(0),
        u32(1), u32(1),
        u32(0), u32(0),
        u32(1), u32(1),
        u32(0), u32(0),
        u16(1),
        bytes((7, 1, 1)),
    ])
    cod = bytes((0, 0)) + u16(1) + bytes((0, 0, 4, 4, 0, 1))
    qcd = bytes((0, 0x48))
    # Stlm 0: implicit tile index, 16-bit part length. One part, length 14.
    tlm = bytes((0, 0)) + u16(14)
    parts = []
    for tile_part in range(256):
        sot = u16(0) + u32(14) + bytes((tile_part, 0))
        parts.append(u16(0xFF90) + u16(10) + sot + u16(0xFF93))
    return u16(0xFF4F) + marker(0xFF51, siz) + marker(0xFF52, cod) + marker(0xFF5C, qcd) + marker(0xFF55, tlm) + b''.join(parts)


CHILD = textwrap.dedent(r'''
    import io, sys, tempfile, zipfile
    from pathlib import Path
    sys.path.insert(0, sys.argv[1])
    kind, payload_path = sys.argv[2], sys.argv[3]
    raw = Path(payload_path).read_bytes()
    from caio_moe.extractors import SUPPORTED, extract, image_data
    try:
        if kind == "image_data":
            image_data(raw)
        elif kind == "images":
            exts = [e for e in SUPPORTED if e in {".png",".jpg",".jpeg",".webp",".bmp",".tif",".tiff",".gif"}]
            for ext in exts:
                directory = Path(tempfile.mkdtemp())
                path = directory / ("figure" + ext)
                path.write_bytes(raw)
                extract(path, lambda *args: "VISION", [4])
        elif kind == "docx":
            from docx import Document
            directory = Path(tempfile.mkdtemp())
            path = directory / "submission.docx"
            document = Document()
            document.add_paragraph("estrategia")
            document.save(path)
            original = io.BytesIO(path.read_bytes())
            rewritten = io.BytesIO()
            with zipfile.ZipFile(original) as source, zipfile.ZipFile(rewritten, "w") as output:
                for item in source.infolist():
                    output.writestr(item, source.read(item.filename))
                output.writestr("word/media/image1.jpg", raw)
            path.write_bytes(rewritten.getvalue())
            extract(path, lambda *args: "VISION", [4])
        elif kind == "xlsx":
            directory = Path(tempfile.mkdtemp())
            path = directory / "submission.xlsx"
            with zipfile.ZipFile(path, "w") as workbook:
                workbook.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Finanzas" sheetId="1" r:id="rId1"/></sheets></workbook>')
                workbook.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Target="worksheets/sheet1.xml" Type="x"/></Relationships>')
                workbook.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1"><v>1</v></c></row></sheetData></worksheet>')
                workbook.writestr("xl/media/image1.jpg", raw)
            extract(path, lambda *args: "VISION", [4])
        elif kind == "corpus":
            from caio_moe.core import corpus
            directory = Path(tempfile.mkdtemp())
            (directory / "figure.jpg").write_bytes(raw)
            corpus(directory, 100000, max_images=4)
        else:
            raise SystemExit("unknown kind")
    except Exception:
        sys.exit(0)
    sys.exit(0)
''')


def _signal_name(returncode: int) -> str:
    if returncode < 0:
        try:
            return signal.Signals(-returncode).name
        except ValueError:
            return str(returncode)
    return ''


class Jpeg2000OpenJpegTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._payload = Path(tempfile.mkdtemp()) / 'crafted.j2k'
        cls._payload.write_bytes(crafted_jpeg2000())

    def _survive(self, kind: str) -> None:
        source = Path(__file__).resolve().parents[1] / 'src'
        env = os.environ.copy()
        env.pop('OPENAI_API_KEY', None)
        # Make the out-of-bounds tile-part write abort instead of depending on
        # where the allocator placed the one-slot index.
        env['GLIBC_TUNABLES'] = 'glibc.malloc.check=3:glibc.malloc.mmap_threshold=0'
        completed = subprocess.run(
            [sys.executable, '-c', CHILD, str(source), kind, str(self._payload)],
            capture_output=True,
            env=env,
            timeout=60,
            check=False,
        )
        detail = (
            f'{kind} exit={completed.returncode} signal={_signal_name(completed.returncode)}\n'
            f'{completed.stderr.decode(errors="replace")[-800:]}'
        )
        self.assertEqual(completed.returncode, 0, detail)

    def test_image_data_survives_crafted_jpeg2000(self):
        self._survive('image_data')

    def test_accepted_image_extensions_survive_jpeg2000_bytes(self):
        self._survive('images')

    def test_docx_media_survives_jpeg2000_bytes(self):
        self._survive('docx')

    def test_xlsx_media_survives_jpeg2000_bytes(self):
        self._survive('xlsx')

    def test_corpus_survives_submitted_jpeg2000(self):
        self._survive('corpus')


if __name__ == '__main__':
    unittest.main()
