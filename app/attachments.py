"""附件正文解析：docx / pdf / txt / zip / 图片 OCR。"""
from __future__ import annotations

import re
import zipfile
from pathlib import Path

_OCR_ENGINE = None


def _clean(text: str) -> str:
    text = (text or "").replace("\u200b", "").replace("\ufeff", "")
    # PDF 抽取的中文常被插空格："学 生 综 合" → "学生综合"
    text = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def extract_docx(path: Path) -> str:
    from docx import Document

    doc = Document(str(path))
    parts = [p.text for p in doc.paragraphs if p.text and p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            seen: list[str] = []
            for cell in row.cells:
                v = cell.text.strip()
                if v and (not seen or seen[-1] != v):
                    seen.append(v)
            if seen:
                parts.append(" | ".join(seen))
    return _clean("\n".join(parts))


def extract_pdf(path: Path) -> str:
    try:
        import fitz  # PyMuPDF

        doc = fitz.open(str(path))
        parts = [page.get_text() or "" for page in doc]
        doc.close()
        return _clean("\n".join(parts))
    except Exception:
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        return _clean("\n".join((p.extract_text() or "") for p in reader.pages))


def _ocr_engine():
    global _OCR_ENGINE
    if _OCR_ENGINE is None:
        from rapidocr_onnxruntime import RapidOCR

        _OCR_ENGINE = RapidOCR()
    return _OCR_ENGINE


def ocr_available() -> bool:
    try:
        import rapidocr_onnxruntime  # noqa: F401

        return True
    except Exception:
        return False


def extract_image(path: Path) -> str:
    if not ocr_available():
        return ""
    result, _ = _ocr_engine()(str(path))
    if not result:
        return ""
    lines = []
    for item in result:
        try:
            lines.append(str(item[1]))
        except Exception:
            continue
    return _clean("\n".join(lines))


def extract_zip(path: Path, max_files: int = 5) -> str:
    parts: list[str] = []
    with zipfile.ZipFile(str(path)) as zf:
        count = 0
        for info in zf.infolist():
            if info.is_dir() or info.file_size > 20 * 1024 * 1024:
                continue
            ext = Path(info.filename).suffix.lower()
            if ext not in (".docx", ".pdf", ".txt", ".md"):
                continue
            out = path.parent / ("_zx_" + re.sub(r"[^\w.\-]", "_", Path(info.filename).name))
            with open(out, "wb") as f:
                f.write(zf.read(info))
            try:
                t = extract_text_from_file(out)
                if t:
                    parts.append(f"【{info.filename}】\n{t[:3000]}")
            finally:
                try:
                    out.unlink()
                except OSError:
                    pass
            count += 1
            if count >= max_files:
                break
    return _clean("\n\n".join(parts))


SUPPORTED_EXTS = {".docx", ".pdf", ".txt", ".md", ".zip", ".png", ".jpg", ".jpeg", ".webp", ".bmp"}


def extract_text_from_file(path: str | Path) -> str:
    p = Path(path)
    ext = p.suffix.lower()
    try:
        if ext == ".docx":
            return extract_docx(p)
        if ext == ".pdf":
            return extract_pdf(p)
        if ext in (".txt", ".md"):
            return _clean(p.read_text(encoding="utf-8", errors="ignore"))
        if ext == ".zip":
            return extract_zip(p)
        if ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
            return extract_image(p)
    except Exception:
        return ""
    return ""
