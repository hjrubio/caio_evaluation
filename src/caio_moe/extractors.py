"""Extracción multiformato con trazabilidad; rechaza contenido visual sin inspección.
Las imágenes se interpretan con un modelo multimodal remoto, nunca con OCR silencioso.
"""
from __future__ import annotations
import base64, copy, csv, hashlib, io, json, pathlib, re, subprocess, tempfile, zipfile
import xml.etree.ElementTree as ET
from PIL import Image, ImageOps

SUPPORTED={'.md','.txt','.pdf','.docx','.doc','.pptx','.ppt','.xlsx','.xls','.csv','.tsv','.png','.jpg','.jpeg','.webp','.bmp','.tif','.tiff','.gif'}
A='{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
R='{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
P='{http://schemas.openxmlformats.org/package/2006/relationships}'

ZIP_MEMBER_MAX=32*1024*1024
ZIP_TOTAL_MAX=256*1024*1024
ZIP_RATIO_MAX=100
ZIP_CHUNK=64*1024

def _zip_refuse(name,reason):
    raise ValueError(f'Paquete Office rechazado antes de descomprimir ({name}): {reason}')

def check_zip(z:zipfile.ZipFile):
    """Rechaza miembros que se expandirían más allá de los límites, antes de que nadie los lea.
    Los tamaños de la cabecera los controla el autor del archivo, así que además se descomprime cada
    miembro por bloques acotados y se exige que el tamaño real coincida con el declarado: ZipFile.read
    descomprime todo el miembro de una vez antes de recortar al tamaño declarado.
    """
    infos=z.infolist(); total=0
    for info in infos:
        if info.flag_bits & 0x1: _zip_refuse(info.filename,'miembro cifrado')
        if info.compress_type not in (zipfile.ZIP_STORED,zipfile.ZIP_DEFLATED):
            _zip_refuse(info.filename,f'método de compresión no admitido ({info.compress_type})')
        if info.file_size>ZIP_MEMBER_MAX:
            _zip_refuse(info.filename,f'{info.file_size} bytes descomprimidos superan {ZIP_MEMBER_MAX}')
        if info.file_size and (info.compress_size<=0 or info.file_size>ZIP_RATIO_MAX*info.compress_size):
            _zip_refuse(info.filename,f'razón de compresión superior a {ZIP_RATIO_MAX}')
        total+=info.file_size
        if total>ZIP_TOTAL_MAX: _zip_refuse(info.filename,f'el paquete supera {ZIP_TOTAL_MAX} bytes descomprimidos')
    for info in infos:
        probe=copy.copy(info); probe.file_size=info.file_size+1
        size=0
        try:
            with z.open(probe) as member:
                while size<=info.file_size:
                    chunk=member.read(ZIP_CHUNK)
                    if not chunk: break
                    size+=len(chunk)
        except (zipfile.BadZipFile,EOFError,OSError,NotImplementedError,RuntimeError) as exc:
            _zip_refuse(info.filename,f'miembro corrupto: {exc}')
        if size!=info.file_size:
            _zip_refuse(info.filename,f'tamaño real distinto del declarado ({info.file_size})')

def office_zip(raw:bytes)->zipfile.ZipFile:
    try: z=zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as exc: raise ValueError(f'Paquete Office no es un ZIP válido: {exc}') from exc
    try: check_zip(z)
    except BaseException:
        z.close(); raise
    return z

def image_data(raw:bytes):
    with Image.open(io.BytesIO(raw)) as im:
        im=ImageOps.exif_transpose(im)
        if getattr(im,'n_frames',1)>1: raise ValueError('imagen animada/multipágina: descomponer para garantizar cobertura')
        im.thumbnail((1600,1600))
        if im.mode not in ('RGB','L'): im=im.convert('RGB')
        output=io.BytesIO(); im.save(output,format='JPEG',quality=83)
    return 'data:image/jpeg;base64,'+base64.b64encode(output.getvalue()).decode('ascii')

def vision(raw:bytes, name:str, use_vision, image_budget:list):
    if image_budget[0]<=0: raise ValueError('se superó --max-images; no se permite evaluación parcial')
    image_budget[0]-=1
    return use_vision(image_data(raw),name)

def csv_text(path):
    raw=path.read_bytes()
    try: t=raw.decode('utf-8-sig')
    except UnicodeDecodeError: t=raw.decode('cp1252')
    dialect=csv.Sniffer().sniff(t[:8192],delimiters=',;\t|') if t.strip() else csv.excel
    rows=list(csv.reader(io.StringIO(t),dialect))
    return '\n'.join(f'[FILA {i}] '+' | '.join(f'{j+1}:{c}' for j,c in enumerate(row)) for i,row in enumerate(rows,1))

def xlsx_text(z:zipfile.ZipFile):
    """Lectura OOXML sin evaluación de fórmulas: solo cache Excel y expresión original."""
    out=[]
    if 'xl/workbook.xml' not in z.namelist(): raise ValueError('XLSX sin workbook.xml')
    strings=[]
    if 'xl/sharedStrings.xml' in z.namelist():
        st=ET.fromstring(z.read('xl/sharedStrings.xml'))
        strings=[''.join(n.text or '' for n in si.iter(A+'t')) for si in st.findall(A+'si')]
    wb=ET.fromstring(z.read('xl/workbook.xml'))
    rels=ET.fromstring(z.read('xl/_rels/workbook.xml.rels'))
    targets={r.get('Id'):r.get('Target') for r in rels}
    sheets=wb.find(A+'sheets')
    for sheet in sheets:
        rid=sheet.get(R+'id'); target=targets.get(rid)
        if not target: raise ValueError('Hoja sin relación: '+str(sheet.get('name')))
        name=target.lstrip('/') if target.startswith('/') else 'xl/'+target
        name=str(pathlib.PurePosixPath(name))
        if name not in z.namelist(): raise ValueError('Hoja inaccesible: '+name)
        root=ET.fromstring(z.read(name)); out.append('[HOJA '+str(sheet.get('name'))+']')
        for row in root.findall('.//'+A+'sheetData/'+A+'row'):
            cells=[]
            for cell in row.findall(A+'c'):
                f=cell.find(A+'f'); v=cell.find(A+'v'); inline=cell.find(A+'is')
                value=v.text if v is not None else ''
                if cell.get('t')=='s' and value:
                    value=strings[int(value)]
                elif cell.get('t')=='inlineStr' and inline is not None:
                    value=''.join(n.text or '' for n in inline.iter(A+'t'))
                if f is not None:
                    value=f'{value} [FORMULA ={f.text or ""}; VALOR CACHE, NO RECALCULADO]'
                    if v is None: value+=' [SIN CACHE]'
                cells.append(f'{cell.get("r")}: {value}')
            if cells: out.append(' | '.join(cells))
    charts=[n for n in z.namelist() if re.fullmatch(r'xl/charts/chart\d+\.xml',n)]
    for name in charts:
        root=ET.fromstring(z.read(name))
        formulas=[(el.text or '') for el in root.iter() if el.tag.endswith('}f')]
        out.append('[GRÁFICO '+name+'] SERIES/REFERENCIAS: '+', '.join(formulas))
    if any(n.startswith('xl/pivotTables/') and n.endswith('.xml') for n in z.namelist()):
        out.append('[ADVERTENCIA] Tablas dinámicas: se extraen solo los valores almacenados en hojas; no se recalculan ni validan los pivotes.')
    return '\n'.join(out)

def docx_text(raw:bytes, use_vision, budget):
    from docx import Document
    with office_zip(raw) as z:
        doc=Document(io.BytesIO(raw))
        out=[]
        for p in doc.paragraphs:
            if p.text.strip(): out.append(p.text)
        for i,table in enumerate(doc.tables,1):
            out.append(f'[TABLA {i}]')
            for row in table.rows: out.append(' | '.join(c.text for c in row.cells))
        images=[n for n in z.namelist() if n.startswith('word/media/') and not n.endswith('/')]
        for name in images:
            out.append('[IMAGEN '+name+'] '+vision(z.read(name),name,use_vision,budget))
        if any(n.startswith('word/embeddings/') for n in z.namelist()):
            raise ValueError('DOCX con objetos incrustados no examinados: exportar/adjuntar originales')
    return '\n'.join(out)

def pdf_text(path,use_vision,budget):
    import fitz
    out=[]
    with fitz.open(path) as pdf:
        for i,page in enumerate(pdf,1):
            out.append(f'[PÁGINA {i}]\n'+page.get_text(sort=True))
            pix=page.get_pixmap(matrix=fitz.Matrix(1.6,1.6),alpha=False)
            out.append('[INSPECCIÓN VISUAL PÁGINA '+str(i)+'] '+vision(pix.tobytes('png'),f'{path.name} página {i}',use_vision,budget))
    return '\n'.join(out)

def office_to_pdf(path, raw:bytes):
    """Convierte una copia de los bytes ya validados, no la ruta original, que podría cambiar."""
    with tempfile.TemporaryDirectory(prefix='caio_office_') as temp:
        source=pathlib.Path(temp)/('input'+path.suffix.lower())
        source.write_bytes(raw)
        proc=subprocess.run(['libreoffice','-env:UserInstallation=file://'+temp+'/profile','--headless','--convert-to','pdf','--outdir',temp,str(source)],capture_output=True,text=True,timeout=180)
        pdf=pathlib.Path(temp)/(source.stem+'.pdf')
        if proc.returncode or not pdf.exists(): raise ValueError('No se pudo renderizar '+str(path)+' con LibreOffice: '+proc.stderr[-500:])
        yield pdf

def pptx_text(path,raw:bytes,use_vision,budget):
    from pptx import Presentation
    office_zip(raw).close()
    pres=Presentation(io.BytesIO(raw))
    out=[]
    for i,slide in enumerate(pres.slides,1):
        out.append(f'[DIAPOSITIVA {i}]')
        for shape in slide.shapes:
            if shape.has_text_frame and shape.text.strip(): out.append(shape.text)
            if shape.has_table:
                for row in shape.table.rows: out.append(' | '.join(c.text for c in row.cells))
            if shape.has_chart:
                chart=shape.chart
                out.append('[GRÁFICO] '+str(chart.chart_type))
        if slide.has_notes_slide:
            try: out.append('[NOTAS] '+slide.notes_slide.notes_text_frame.text)
            except AttributeError: pass
    # Inspección del aspecto de cada diapositiva para imágenes, gráficos, SmartArt y diagramas.
    for pdf in office_to_pdf(path,raw):
        out.append(pdf_text(pdf,use_vision,budget))
    return '\n'.join(out)

def extract(path:pathlib.Path,use_vision,budget:list,raw:bytes|None=None):
    """`raw` son los bytes ya leídos de `path`; los formatos ZIP se validan y procesan sobre ellos."""
    ext=path.suffix.lower()
    if ext in ('.md','.txt'): return path.read_text(encoding='utf-8-sig')
    if ext in ('.csv','.tsv'): return csv_text(path)
    if ext=='.pdf': return pdf_text(path,use_vision,budget)
    if ext in ('.docx','.xlsx','.pptx','.doc','.ppt','.xls') and raw is None: raw=path.read_bytes()
    if ext=='.docx': return docx_text(raw,use_vision,budget)
    if ext=='.xlsx':
        with office_zip(raw) as z:
            base=xlsx_text(z)
            for name in z.namelist():
                if name.startswith('xl/media/') and not name.endswith('/'):
                    base+='\n[IMAGEN DE EXCEL '+name+'] '+vision(z.read(name),name,use_vision,budget)
        return base
    if ext=='.pptx': return pptx_text(path,raw,use_vision,budget)
    if ext in ('.doc','.ppt','.xls'):
        # LibreOffice detecta el formato por contenido: un ZIP renombrado se descomprimiría igual.
        if raw[:2]==b'PK' or zipfile.is_zipfile(io.BytesIO(raw)): office_zip(raw).close()
        for pdf in office_to_pdf(path,raw): return pdf_text(pdf,use_vision,budget)
    if ext in ('.png','.jpg','.jpeg','.webp','.bmp','.tif','.tiff','.gif'):
        return '[IMAGEN '+path.name+'] '+vision(path.read_bytes(),path.name,use_vision,budget)
    raise ValueError('Formato no permitido: '+ext)
