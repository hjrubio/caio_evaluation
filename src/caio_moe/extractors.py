"""Extracción multiformato con trazabilidad; rechaza contenido visual sin inspección.
Las imágenes se interpretan con un modelo multimodal remoto, nunca con OCR silencioso.
"""
from __future__ import annotations
import base64, csv, errno, hashlib, io, json, os, pathlib, re, stat, subprocess, tempfile, zipfile
import xml.etree.ElementTree as ET
from PIL import Image, ImageOps

SUPPORTED={'.md','.txt','.pdf','.docx','.doc','.pptx','.ppt','.xlsx','.xls','.csv','.tsv','.png','.jpg','.jpeg','.webp','.bmp','.tif','.tiff','.gif'}
A='{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
R='{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
P='{http://schemas.openxmlformats.org/package/2006/relationships}'
NOFOLLOW_FILE=os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_NOCTTY|os.O_CLOEXEC

def read_fd(fd:int, name:str)->bytes:
    """Lee un descriptor ya abierto; solo se aceptan archivos regulares."""
    with os.fdopen(fd,'rb') as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode): raise ValueError(f'{name}: no es un archivo regular')
        return fh.read()

def open_nofollow(name, *, dir_fd=None, display=None)->int:
    try: return os.open(name,NOFOLLOW_FILE,dir_fd=dir_fd)
    except OSError as exc:
        if exc.errno==errno.ELOOP: raise ValueError(f'Enlace simbólico no permitido: {display or name}') from None
        raise

def read_nofollow(path:pathlib.Path)->bytes:
    return read_fd(open_nofollow(path),str(path))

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

def csv_text(raw:bytes):
    try: t=raw.decode('utf-8-sig')
    except UnicodeDecodeError: t=raw.decode('cp1252')
    dialect=csv.Sniffer().sniff(t[:8192],delimiters=',;\t|') if t.strip() else csv.excel
    rows=list(csv.reader(io.StringIO(t),dialect))
    return '\n'.join(f'[FILA {i}] '+' | '.join(f'{j+1}:{c}' for j,c in enumerate(row)) for i,row in enumerate(rows,1))

def xlsx_text(raw:bytes):
    """Lectura OOXML sin evaluación de fórmulas: solo cache Excel y expresión original."""
    out=[]
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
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
    doc=Document(io.BytesIO(raw))
    out=[]
    for p in doc.paragraphs:
        if p.text.strip(): out.append(p.text)
    for i,table in enumerate(doc.tables,1):
        out.append(f'[TABLA {i}]')
        for row in table.rows: out.append(' | '.join(c.text for c in row.cells))
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        images=[n for n in z.namelist() if n.startswith('word/media/') and not n.endswith('/')]
        for name in images:
            out.append('[IMAGEN '+name+'] '+vision(z.read(name),name,use_vision,budget))
        if any(n.startswith('word/embeddings/') for n in z.namelist()):
            raise ValueError('DOCX con objetos incrustados no examinados: exportar/adjuntar originales')
    return '\n'.join(out)

def pdf_text(raw:bytes,label:str,use_vision,budget):
    import fitz
    out=[]
    with fitz.open(stream=raw,filetype='pdf') as pdf:
        for i,page in enumerate(pdf,1):
            out.append(f'[PÁGINA {i}]\n'+page.get_text(sort=True))
            pix=page.get_pixmap(matrix=fitz.Matrix(1.6,1.6),alpha=False)
            out.append('[INSPECCIÓN VISUAL PÁGINA '+str(i)+'] '+vision(pix.tobytes('png'),f'{label} página {i}',use_vision,budget))
    return '\n'.join(out)

def office_to_pdf(raw:bytes, name:str):
    """LibreOffice recibe una copia privada de los bytes ya leídos, nunca la ruta de la entrega."""
    suffix=pathlib.PurePath(name).suffix.lower()
    with tempfile.TemporaryDirectory(prefix='caio_office_') as temp:
        source=pathlib.Path(temp)/'entrada'; target=pathlib.Path(temp)/'salida'
        source.mkdir(mode=0o700); target.mkdir(mode=0o700)
        copy=source/('documento'+suffix)
        with os.fdopen(os.open(copy,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600),'wb') as fh: fh.write(raw)
        proc=subprocess.run(['libreoffice','-env:UserInstallation=file://'+temp+'/profile','--headless','--convert-to','pdf','--outdir',str(target),str(copy)],capture_output=True,text=True,timeout=180)
        pdf=target/'documento.pdf'
        if proc.returncode or not pdf.is_file(): raise ValueError('No se pudo renderizar '+name+' con LibreOffice: '+proc.stderr[-500:])
        yield read_nofollow(pdf)

def pptx_text(raw:bytes,name:str,use_vision,budget):
    from pptx import Presentation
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
    for pdf in office_to_pdf(raw,name):
        out.append(pdf_text(pdf,pathlib.PurePath(name).stem+'.pdf',use_vision,budget))
    return '\n'.join(out)

def extract(path:pathlib.Path,use_vision,budget:list,data:bytes|None=None):
    """Extrae `data` (bytes ya leídos) usando el nombre de `path`; sin `data` abre `path` sin seguir enlaces."""
    if data is None: data=read_nofollow(path)
    path=pathlib.PurePath(path); ext=path.suffix.lower()
    if ext in ('.md','.txt'): return io.TextIOWrapper(io.BytesIO(data),encoding='utf-8-sig').read()
    if ext in ('.csv','.tsv'): return csv_text(data)
    if ext=='.pdf': return pdf_text(data,path.name,use_vision,budget)
    if ext=='.docx': return docx_text(data,use_vision,budget)
    if ext=='.xlsx':
        base=xlsx_text(data)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for name in z.namelist():
                if name.startswith('xl/media/') and not name.endswith('/'):
                    base+='\n[IMAGEN DE EXCEL '+name+'] '+vision(z.read(name),name,use_vision,budget)
        return base
    if ext=='.pptx': return pptx_text(data,path.name,use_vision,budget)
    if ext in ('.doc','.ppt','.xls'):
        for pdf in office_to_pdf(data,path.name): return pdf_text(pdf,path.stem+'.pdf',use_vision,budget)
    if ext in ('.png','.jpg','.jpeg','.webp','.bmp','.tif','.tiff','.gif'):
        return '[IMAGEN '+path.name+'] '+vision(data,path.name,use_vision,budget)
    raise ValueError('Formato no permitido: '+ext)
