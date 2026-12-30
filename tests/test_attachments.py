import tempfile
import unittest
import zipfile
from pathlib import Path

from app import attachments as att


class AttachmentTests(unittest.TestCase):
    def test_docx_extract(self):
        from docx import Document

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "notice.docx"
            doc = Document()
            doc.add_paragraph("关于开展线上诗词打卡活动的通知")
            t = doc.add_table(rows=1, cols=2)
            t.rows[0].cells[0].text = "截止时间"
            t.rows[0].cells[1].text = "12月31日"
            doc.save(str(p))
            text = att.extract_text_from_file(p)
            self.assertIn("线上诗词打卡", text)
            self.assertIn("截止时间", text)
            self.assertIn("12月31日", text)

    def test_pdf_extract(self):
        import fitz

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "notice.pdf"
            doc = fitz.open()
            page = doc.new_page()
            page.insert_text((72, 72), "Online poetry check-in deadline 12-31", fontsize=12)
            doc.save(str(p))
            doc.close()
            text = att.extract_text_from_file(p)
            self.assertIn("poetry", text.lower())

    def test_zip_extract(self):
        from docx import Document

        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "inner.docx"
            doc = Document()
            doc.add_paragraph("综测加分材料说明")
            doc.save(str(d))
            z = Path(td) / "pack.zip"
            with zipfile.ZipFile(str(z), "w") as zf:
                zf.write(str(d), arcname="inner.docx")
            text = att.extract_text_from_file(z)
            self.assertIn("综测加分材料说明", text)

    def test_unsupported_returns_empty(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "video.mp4"
            p.write_bytes(b"not a doc")
            self.assertEqual(att.extract_text_from_file(p), "")


if __name__ == "__main__":
    unittest.main()
