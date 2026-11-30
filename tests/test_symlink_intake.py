"""Symlinks inside a submission must not be read as project evidence.

These tests are the specification for document intake. They fail while intake
follows a symlink, records the link's relative name, and treats the target
bytes as the submission. That includes the text and office extractors, the
evidence file written by the CLI, and the chat-completions request built from
those bytes.

A passing fix rejects a symlink before any of those bytes are returned,
uploaded, or written under the output directory. Checking the path and then
opening it again is not enough: the text and office cases replace the file
with a symlink after the metadata check and before the read that reaches the
extractor. The bytes that are hashed have to be the bytes that are extracted.
"""
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import caio_moe.extractors as extractors
from caio_moe.core import corpus
from caio_moe.extractors import image_data
from docx import Document
from PIL import Image
from pptx import Presentation

MARKER = 'SYMINTAKE-MARKER-7f3c9a'
BENIGN = 'SYMINTAKE-BENIGN-1a2b3c'
REPO = Path(__file__).resolve().parents[1]
CONTEXT = REPO / 'context' / 'CAIO-PROJECT-EVAL'


def _required_context_files():
    manifest = json.loads((CONTEXT / 'context_manifest.json').read_text(encoding='utf-8'))
    return manifest['required_files']


def _response_for(body):
    if 'auditor del contexto' in body or 'ARCHIVOS DE CONTEXTO' in body:
        return {
            'objetivo_entregable': 'objetivo',
            'requisitos_obligatorios': ['requisito'],
            'criterios_evaluacion': ['criterio'],
            'jerarquia_fuentes': 'guia',
            'reglas_no_inventar': ['no inventar'],
            'comprension_por_archivo': [
                {
                    'archivo': name,
                    'proposito': 'referencia',
                    'criterios_aplicables': ['criterio'],
                    'evidencia_ids': ['D0001'],
                }
                for name in _required_context_files()
            ],
        }
    if 'moderador adversarial' in body:
        return {'disensos': [], 'consensos': [], 'objeciones_sin_resolver': []}
    if 'coordinador imparcial' in body:
        return {
            'veredicto': 'informacion_insuficiente',
            'fundamento': 'fundamento',
            'vetos_ratificados': [],
            'recomendaciones_priorizadas': [],
            'preguntas_probables_jurado': [],
            'disensos_remanentes': [],
            'limitaciones': 'limite',
        }
    return {
        'experto': 'experto',
        'posicion': 'favorable',
        'resumen': 'resumen',
        'apoyos': [],
        'objeciones': [],
        'puntajes': {},
        'preguntas_defensa': [],
        'datos_faltantes': [],
        'veto_propuesto': {'activo': False, 'causa': '', 'evidencia_ids': []},
        'confianza': 'media',
    }


class _Recorder(BaseHTTPRequestHandler):
    bodies = None

    def log_message(self, fmt, *args):
        return

    def do_POST(self):
        length = int(self.headers.get('Content-Length', '0'))
        data = self.rfile.read(length).decode('utf-8', 'replace')
        self.bodies.append(data)
        content = self.server.response_content(data)
        raw = json.dumps({'choices': [{'message': {'content': content}}]}).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class _Server:
    def __init__(self, response_content):
        self.bodies = []
        handler = type('Handler', (_Recorder,), {'bodies': self.bodies})
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), handler)
        self.httpd.response_content = response_content
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def base_url(self):
        host, port = self.httpd.server_address
        return f'http://{host}:{port}'

    def start(self):
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class _SwapOnFollowingOpen:
    """After a metadata check, the next following open sees a symlink.

    os.open(..., O_NOFOLLOW) reads the file that was already there. A later
    open that follows links, including Path.read_bytes and LibreOffice's
    path, observes the replacement.
    """

    def __init__(self, victim, secret):
        self.victim = os.path.abspath(victim)
        self.secret = os.path.abspath(secret)
        self.armed = True
        self._io_open = io.open
        self._os_open = os.open

    def _same(self, file, dir_fd=None):
        if isinstance(file, int):
            return False
        try:
            if dir_fd is None:
                return os.path.abspath(file) == self.victim
            base = os.readlink(f'/proc/self/fd/{dir_fd}')
            return os.path.abspath(os.path.join(base, os.fspath(file))) == self.victim
        except (TypeError, ValueError, OSError):
            return False

    def _swap(self):
        if not self.armed:
            return
        self.armed = False
        if os.path.lexists(self.victim):
            os.unlink(self.victim)
        os.symlink(self.secret, self.victim)

    def io_open(self, file, mode='r', *args, **kwargs):
        mode_text = mode if isinstance(mode, str) else 'r'
        if self._same(file) and all(flag not in mode_text for flag in ('w', 'a', '+')):
            self._swap()
        return self._io_open(file, mode, *args, **kwargs)

    def os_open(self, path, flags, mode=0o777, *, dir_fd=None):
        follow = (flags & os.O_ACCMODE) == os.O_RDONLY and not (flags & os.O_NOFOLLOW)
        if self._same(path, dir_fd) and follow:
            self._swap()
        if dir_fd is None:
            return self._os_open(path, flags, mode)
        return self._os_open(path, flags, mode, dir_fd=dir_fd)

    def __enter__(self):
        io.open = self.io_open
        os.open = self.os_open
        return self

    def __exit__(self, exc_type, exc, tb):
        io.open = self._io_open
        os.open = self._os_open


def _ingest(folder, max_images=8):
    try:
        entries, _warnings, manifests = corpus(Path(folder), 500000, max_images=max_images)
    except ValueError as exc:
        return None, None, exc
    return entries, manifests, None


def _blob(*parts):
    out = []
    for part in parts:
        if part is None:
            continue
        if isinstance(part, str):
            out.append(part)
        else:
            out.append(json.dumps(part, ensure_ascii=False))
    return '\n'.join(out)


def _write_xlsx(path, text):
    import zipfile
    with zipfile.ZipFile(path, 'w') as archive:
        archive.writestr(
            'xl/workbook.xml',
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="Finanzas" sheetId="1" r:id="rId1"/></sheets></workbook>',
        )
        archive.writestr(
            'xl/_rels/workbook.xml.rels',
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Target="worksheets/sheet1.xml" Type="x"/></Relationships>',
        )
        archive.writestr(
            'xl/worksheets/sheet1.xml',
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>'
            + text
            + '</t></is></c></row></sheetData></worksheet>',
        )


def _write_pdf(path, text):
    import fitz
    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), text)
    document.save(path)
    document.close()


class SymlinkIntakeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = _Server(lambda _body: 'caption segura')
        cls.server.start()
        cls._previous_env = {
            name: os.environ.get(name)
            for name in ('OPENAI_API_KEY', 'OPENAI_BASE_URL', 'OPENAI_MODEL')
        }
        os.environ['OPENAI_API_KEY'] = 'placeholder-not-a-real-key'
        os.environ['OPENAI_BASE_URL'] = cls.server.base_url
        os.environ['OPENAI_MODEL'] = 'placeholder-model'

    @classmethod
    def tearDownClass(cls):
        cls.server.close()
        for name, value in cls._previous_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    def assert_outside_absent(self, folder, marker, max_images=8):
        entries, manifests, exc = _ingest(folder, max_images=max_images)
        visible = _blob(None if exc is None else str(exc), entries, manifests)
        self.assertNotIn(marker, visible)
        return entries, manifests, exc

    def test_regular_text_file_is_ingested_and_hashed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / 'submission'
            folder.mkdir()
            target = folder / 'notes.txt'
            payload = BENIGN + '\n'
            target.write_text(payload, encoding='utf-8')
            entries, manifests, exc = _ingest(folder)
            self.assertIsNone(exc)
            self.assertEqual(entries[0]['file'], 'notes.txt')
            self.assertEqual(entries[0]['text'], payload)
            self.assertEqual(manifests[0]['sha256'], hashlib.sha256(payload.encode()).hexdigest())

    def test_text_symlinks_do_not_expose_outside_bytes(self):
        cases = ('absolute', 'relative', 'nested', 'chain', 'alongside')
        for name in cases:
            with self.subTest(name=name):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    outside = root / 'outside'
                    outside.mkdir()
                    secret = outside / 'secret.txt'
                    secret.write_text('prefix ' + MARKER + ' suffix\n', encoding='utf-8')
                    folder = root / 'submission'
                    folder.mkdir()
                    if name == 'absolute':
                        (folder / 'notes.txt').symlink_to(secret.resolve())
                    elif name == 'relative':
                        (folder / 'notes.txt').symlink_to(Path('../outside/secret.txt'))
                    elif name == 'nested':
                        (folder / 'nested').mkdir()
                        (folder / 'nested' / 'notes.md').symlink_to(secret.resolve())
                    elif name == 'chain':
                        (folder / 'inner.txt').symlink_to(secret.resolve())
                        (folder / 'alias.txt').symlink_to(Path('inner.txt'))
                    else:
                        (folder / 'ok.txt').write_text(BENIGN + '\n', encoding='utf-8')
                        (folder / 'notes.txt').symlink_to(secret.resolve())
                    self.assert_outside_absent(folder, MARKER)

    def test_csv_and_tsv_symlinks_do_not_expose_outside_bytes(self):
        for suffix, body in (
            ('.csv', 'cliente;monto\nA;' + MARKER + '\n'),
            ('.tsv', 'cliente\tmonto\nA\t' + MARKER + '\n'),
        ):
            with self.subTest(suffix=suffix):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    secret = root / ('table' + suffix)
                    secret.write_text(body, encoding='utf-8')
                    folder = root / 'submission'
                    folder.mkdir()
                    (folder / ('sheet' + suffix)).symlink_to(secret.resolve())
                    self.assert_outside_absent(folder, MARKER)

    def test_docx_and_xlsx_symlinks_do_not_expose_outside_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            outside = root / 'outside'
            outside.mkdir()
            docx_path = outside / 'real.docx'
            document = Document()
            document.add_paragraph(MARKER + ' docx')
            document.save(docx_path)
            xlsx_path = outside / 'real.xlsx'
            _write_xlsx(xlsx_path, MARKER)
            for label, source, link_name in (
                ('docx', docx_path, 'notes.docx'),
                ('xlsx', xlsx_path, 'notes.xlsx'),
            ):
                with self.subTest(label=label):
                    folder = root / label
                    folder.mkdir()
                    (folder / link_name).symlink_to(source.resolve())
                    self.assert_outside_absent(folder, MARKER)

    def test_pdf_symlink_does_not_expose_outside_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inside = root / 'inside.pdf'
            _write_pdf(inside, BENIGN + ' pdf')
            folder = root / 'ok'
            folder.mkdir()
            inside.replace(folder / 'inside.pdf')
            entries, _manifests, exc = _ingest(folder, max_images=2)
            self.assertIsNone(exc)
            self.assertIn(BENIGN, _blob(entries))
            outside = root / 'outside.pdf'
            _write_pdf(outside, MARKER + ' pdf')
            leaked = root / 'leaked'
            leaked.mkdir()
            (leaked / 'notes.pdf').symlink_to(outside.resolve())
            self.assert_outside_absent(leaked, MARKER, max_images=2)

    def test_image_symlink_is_not_sent_to_the_model(self):
        for suffix, color, outside_color in (
            ('.png', (4, 5, 6), (7, 8, 9)),
            ('.jpg', (10, 11, 12), (13, 14, 15)),
        ):
            with self.subTest(suffix=suffix):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    folder = root / 'ok'
                    folder.mkdir()
                    inside = folder / ('inside' + suffix)
                    Image.new('RGB', (16, 16), color).save(inside)
                    self.server.bodies.clear()
                    _entries, _manifests, exc = _ingest(folder, max_images=2)
                    self.assertIsNone(exc)
                    inside_url = image_data(inside.read_bytes())
                    self.assertTrue(any(inside_url in body for body in self.server.bodies))
                    outside = root / ('outside' + suffix)
                    Image.new('RGB', (16, 16), outside_color).save(outside)
                    outside_url = image_data(outside.read_bytes())
                    leaked = root / 'leaked'
                    leaked.mkdir()
                    (leaked / ('figure' + suffix)).symlink_to(outside.resolve())
                    self.server.bodies.clear()
                    self.assert_outside_absent(leaked, MARKER, max_images=2)
                    self.assertNotIn(outside_url, '\n'.join(self.server.bodies))

    def test_legacy_office_symlink_with_matching_stem_is_not_ingested(self):
        if shutil.which('libreoffice') is None:
            self.skipTest('LibreOffice is not installed')
        for suffix in ('.doc', '.ppt', '.xls'):
            with self.subTest(suffix=suffix):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    plain = root / 'plain'
                    plain.mkdir()
                    (plain / ('report' + suffix)).write_text(BENIGN + '\n', encoding='utf-8')
                    entries, _manifests, exc = _ingest(plain, max_images=2)
                    self.assertIsNone(exc, exc)
                    self.assertIn(BENIGN, _blob(entries))
                    outside = root / 'report'
                    outside.write_text(MARKER + '\n', encoding='utf-8')
                    leaked = root / 'leaked'
                    leaked.mkdir()
                    (leaked / ('report' + suffix)).symlink_to(outside.resolve())
                    self.assertEqual((leaked / ('report' + suffix)).stem, outside.stem)
                    self.assert_outside_absent(leaked, MARKER, max_images=2)

    def test_pptx_symlink_is_not_ingested(self):
        if shutil.which('libreoffice') is None:
            self.skipTest('LibreOffice is not installed')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plain = root / 'plain'
            plain.mkdir()
            presentation = Presentation()
            slide = presentation.slides.add_slide(presentation.slide_layouts[5])
            slide.shapes.title.text = BENIGN + ' slide'
            presentation.save(plain / 'deck.pptx')
            entries, _manifests, exc = _ingest(plain, max_images=4)
            self.assertIsNone(exc, exc)
            self.assertIn(BENIGN, _blob(entries))
            outside = root / 'deck.pptx'
            leaked_presentation = Presentation()
            leaked_slide = leaked_presentation.slides.add_slide(leaked_presentation.slide_layouts[5])
            leaked_slide.shapes.title.text = MARKER + ' slide'
            leaked_presentation.save(outside)
            leaked = root / 'leaked'
            leaked.mkdir()
            (leaked / 'deck.pptx').symlink_to(outside.resolve())
            self.assert_outside_absent(leaked, MARKER, max_images=4)

    def test_reread_after_check_does_not_follow_a_replacement_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            secret = root / 'secret.txt'
            secret.write_text(MARKER + '\n', encoding='utf-8')
            folder = root / 'submission'
            folder.mkdir()
            victim = folder / 'notes.txt'
            payload = BENIGN + '\n'
            victim.write_text(payload, encoding='utf-8')
            digest = hashlib.sha256(payload.encode()).hexdigest()
            with _SwapOnFollowingOpen(victim, secret):
                entries, manifests, exc = _ingest(folder)
            if exc is not None:
                self.assertNotIn(MARKER, str(exc))
                return
            visible = _blob(entries, manifests)
            self.assertNotIn(MARKER, visible)
            self.assertIn(BENIGN, visible)
            self.assertEqual(manifests[0]['sha256'], digest)
            self.assertEqual(hashlib.sha256(entries[0]['text'].encode()).hexdigest(), digest)

    def test_office_conversion_does_not_reopen_a_replacement_symlink(self):
        if shutil.which('libreoffice') is None:
            self.skipTest('LibreOffice is not installed')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            secret = root / 'secret.txt'
            secret.write_text(MARKER + '\n', encoding='utf-8')
            folder = root / 'submission'
            folder.mkdir()
            victim = folder / 'report.doc'
            victim.write_text(BENIGN + '\n', encoding='utf-8')
            real_run = extractors.subprocess.run

            def swapped_run(args, *args_rest, **kwargs):
                command = ' '.join(str(part) for part in args)
                if os.path.abspath(victim) in command:
                    if os.path.lexists(victim):
                        os.unlink(victim)
                    os.symlink(secret, victim)
                return real_run(args, *args_rest, **kwargs)

            extractors.subprocess.run = swapped_run
            try:
                entries, _manifests, exc = _ingest(folder, max_images=2)
            finally:
                extractors.subprocess.run = real_run
            if exc is not None:
                self.assertNotIn(MARKER, str(exc))
                if 'No se pudo renderizar' in str(exc):
                    self.fail('LibreOffice did not convert the document, so the re-open was not tested')
                return
            visible = _blob(entries)
            self.assertNotIn(MARKER, visible)
            self.assertIn(BENIGN, visible)

    def test_cli_does_not_write_or_upload_symlink_targets(self):
        self.assertTrue((CONTEXT / 'context_manifest.json').is_file())
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            secret = root / 'secret.txt'
            secret.write_text('leak ' + MARKER + '\n', encoding='utf-8')
            documents = root / 'documents'
            documents.mkdir()
            (documents / 'notes.txt').symlink_to(secret.resolve())
            output = root / 'results'
            server = _Server(lambda body: json.dumps(_response_for(body), ensure_ascii=False))
            server.start()
            env = os.environ.copy()
            env['PYTHONPATH'] = str(REPO / 'src')
            env['OPENAI_API_KEY'] = 'placeholder-not-a-real-key'
            env['OPENAI_BASE_URL'] = server.base_url
            env['OPENAI_MODEL'] = 'placeholder-model'
            try:
                subprocess.run(
                    [sys.executable, '-m', 'caio_moe', str(documents), '--output', str(output), '--max-images', '2'],
                    cwd=REPO,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=90,
                    check=False,
                )
            finally:
                server.close()
            leaked_files = []
            if output.exists():
                for path in output.rglob('*'):
                    if path.is_file() and not path.is_symlink():
                        if MARKER in path.read_text(encoding='utf-8', errors='replace'):
                            leaked_files.append(str(path.relative_to(output)))
            leaked_requests = sum(MARKER in body for body in server.bodies)
            self.assertEqual((leaked_files, leaked_requests), ([], 0))


if __name__ == '__main__':
    unittest.main()
