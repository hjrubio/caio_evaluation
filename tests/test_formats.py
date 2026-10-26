import csv, tempfile, unittest, zipfile
from pathlib import Path
from caio_moe.extractors import extract, SUPPORTED

class FormatTests(unittest.TestCase):
    def test_txt_csv(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'a.csv';p.write_text('cliente;monto\nA;120\n',encoding='utf-8')
            content=extract(p,lambda *a: 'VISION', [10])
            self.assertIn('120',content)
            p=Path(t)/'a.txt';p.write_text('hola',encoding='utf-8')
            self.assertEqual(extract(p,None,[0]),'hola')
    def test_images(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'figure.png';Image.new('RGB',(32,32),'white').save(p)
            calls=[]
            def mock(img,source):
                self.assertTrue(img.startswith('data:image/jpeg;base64,')); calls.append(source)
                return 'Imagen descrita en español'
            self.assertIn('Imagen descrita',extract(p,mock,[1]));self.assertEqual(len(calls),1)
            with self.assertRaises(ValueError):extract(p,mock,[0])
    def test_docx_pptx_pdf(self):
        from docx import Document
        from pptx import Presentation
        import fitz
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'one.docx'; d=Document();d.add_paragraph('estrategia');d.save(p)
            self.assertIn('estrategia',extract(p,lambda *a:'VISION',[10]))
            p=Path(t)/'one.pptx';pres=Presentation();sl=pres.slides.add_slide(pres.slide_layouts[5]);sl.shapes.title.text='Arquitectura IA';pres.save(p)
            result=extract(p,lambda *a:'DIAGRAMA REVISADO',[10])
            self.assertIn('Arquitectura IA',result);self.assertIn('DIAGRAMA REVISADO',result)
            p=Path(t)/'one.pdf';pdf=fitz.open();page=pdf.new_page();page.insert_text((72,72),'Evaluacion');pdf.save(p);pdf.close()
            self.assertIn('DIAGRAMA REVISADO',extract(p,lambda *a:'DIAGRAMA REVISADO',[10]))
    def test_xlsx(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'one.xlsx'
            with zipfile.ZipFile(p,'w') as z:
                z.writestr('xl/workbook.xml','<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Finanzas" sheetId="1" r:id="rId1"/></sheets></workbook>')
                z.writestr('xl/_rels/workbook.xml.rels','<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Target="worksheets/sheet1.xml" Type="x"/></Relationships>')
                z.writestr('xl/worksheets/sheet1.xml','<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1"><f>100+20</f><v>120</v></c></row></sheetData></worksheet>')
            content=extract(p,lambda *a:'VISION',[10]);self.assertIn('Finanzas',content);self.assertIn('FORMULA =100+20',content)
if __name__=='__main__':unittest.main()
