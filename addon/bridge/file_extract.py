"""Text of a file attached to a chat message, for models that only read text.

Handles PDF, Word (.docx), Excel (.xlsx), PowerPoint (.pptx), OpenDocument
(.odt/.ods/.odp), HTML, and every text format (CSV, JSON, YAML, Markdown,
logs, code...). Anything else is reported as binary: the file is still stored
and agents that run code (Claude's sandbox, agy, codex) can open it.
"""

from __future__ import annotations

import csv
import io
import logging
import re
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional
from xml.etree import ElementTree

logger = logging.getLogger("chassitant.file_extract")

MAX_TEXT_CHARS = 60_000  # per file, sent to the model
MAX_SHEET_ROWS = 2_000  # per spreadsheet sheet
MAX_ZIP_MEMBER_BYTES = 50 * 1024 * 1024  # decompressed XML part (zip bomb guard)

TEXT_EXTENSIONS = {
    "txt", "md", "markdown", "csv", "tsv", "json", "jsonl", "yaml", "yml", "xml", "log", "ini", "conf", "cfg",
    "toml", "env", "properties", "py", "js", "mjs", "ts", "sh", "bash", "sql", "css", "scss", "java", "c", "h",
    "cpp", "hpp", "cs", "go", "rs", "rb", "php", "pl", "lua", "r", "kt", "swift", "vue", "jinja", "j2", "srt",
    "vtt", "ics", "vcf", "gpx", "kml", "rst", "tex", "bat", "ps1", "diff", "patch", "service", "rules",
}
HTML_EXTENSIONS = {"html", "htm", "xhtml"}


def _extension(name: str) -> str:
    return Path(name or "").suffix.lower().lstrip(".")


def _decode_text(data: bytes) -> str:
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    for encoding in ("utf-8", "utf-16") if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8",):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            pass
    return data.decode("cp1252", errors="replace")  # common for French CSV exports


def _looks_like_text(data: bytes) -> bool:
    sample = data[:4096]
    if not sample:
        return True
    if b"\x00" in sample:
        return False
    controls = sum(1 for b in sample if b < 32 and b not in (9, 10, 12, 13))
    return controls / len(sample) < 0.05


def _read_member(zf: zipfile.ZipFile, name: str) -> Optional[bytes]:
    try:
        info = zf.getinfo(name)
    except KeyError:
        return None
    if info.file_size > MAX_ZIP_MEMBER_BYTES:
        raise ValueError("document trop volumineux une fois décompressé")
    return zf.read(info)


def _xml_paragraphs(xml: bytes, paragraph_tag: str, text_tag: str, extra_breaks: tuple = ()) -> List[str]:
    """Paragraph texts of an Office/OpenDocument XML part (namespaces ignored)."""
    root = ElementTree.fromstring(xml)
    paragraphs: List[str] = []
    for para in root.iter():
        if para.tag.rsplit("}", 1)[-1] != paragraph_tag:
            continue
        chunks = []
        for node in para.iter():
            local = node.tag.rsplit("}", 1)[-1]
            if local == text_tag and node.text:
                chunks.append(node.text)
            elif local in extra_breaks:
                chunks.append("\t" if local == "tab" else "\n")
        text = "".join(chunks).strip()
        if text:
            paragraphs.append(text)
    return paragraphs


def _docx_text(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        parts = ["word/document.xml"] + sorted(
            n for n in zf.namelist() if re.match(r"word/(header|footer|footnotes|endnotes)\d*\.xml$", n)
        )
        out: List[str] = []
        for part in parts:
            xml = _read_member(zf, part)
            if xml:
                out += _xml_paragraphs(xml, "p", "t", extra_breaks=("tab", "br"))
        return "\n".join(out)


def _pptx_text(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        slides = sorted(
            (n for n in zf.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)),
            key=lambda n: int(re.search(r"(\d+)\.xml$", n).group(1)),
        )
        out: List[str] = []
        for number, slide in enumerate(slides, 1):
            xml = _read_member(zf, slide)
            lines = _xml_paragraphs(xml, "p", "t", extra_breaks=("br",)) if xml else []
            out.append(f"--- Diapositive {number} ---\n" + "\n".join(lines))
        return "\n\n".join(out)


def _odf_text(data: bytes) -> str:
    """OpenDocument text, spreadsheet or presentation: paragraphs and headings in order."""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        xml = _read_member(zf, "content.xml")
    if not xml:
        return ""
    root = ElementTree.fromstring(xml)
    out: List[str] = []

    def walk(node: Any) -> str:
        parts = [node.text or ""]
        for child in node:
            local = child.tag.rsplit("}", 1)[-1]
            if local == "tab":
                parts.append("\t")
            elif local == "line-break":
                parts.append("\n")
            elif local == "s":
                parts.append(" ")
            else:
                parts.append(walk(child))
            parts.append(child.tail or "")
        return "".join(parts)

    for node in root.iter():
        local = node.tag.rsplit("}", 1)[-1]
        if local in ("p", "h"):
            text = walk(node).strip()
            if text:
                out.append(text)
        elif local == "table-row":
            out.append("")  # visual separation between spreadsheet rows
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def _xlsx_text(data: bytes) -> str:
    try:
        from openpyxl import load_workbook
    except ImportError:
        raise ValueError("lecture des classeurs Excel indisponible (module openpyxl absent)")
    workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    out: List[str] = []
    try:
        for sheet in workbook.worksheets:
            buf = io.StringIO()
            writer = csv.writer(buf, delimiter=";", lineterminator="\n")
            rows = 0
            truncated = False
            for row in sheet.iter_rows(values_only=True):
                if rows >= MAX_SHEET_ROWS:
                    truncated = True
                    break
                values = ["" if v is None else (v.isoformat() if hasattr(v, "isoformat") else str(v)) for v in row]
                while values and values[-1] == "":
                    values.pop()
                if values:
                    writer.writerow(values)
                    rows += 1
            header = f"--- Feuille « {sheet.title} » ({rows} lignes{', tronquée' if truncated else ''}) ---"
            out.append(header + "\n" + buf.getvalue().strip())
    finally:
        workbook.close()
    return "\n\n".join(out)


def _html_text(data: bytes) -> str:
    from bridge.providers.web_tools import _TextExtractor

    parser = _TextExtractor()
    parser.feed(_decode_text(data))
    return parser.text()


def extract_text(path: Path, name: str, mime: str = "") -> Dict[str, Any]:
    """Return {"kind", "text", "truncated", "note"?, "pages"?} for a stored file.

    ``kind`` describes the format for the model (« PDF », « Word »...); ``text``
    is empty when nothing could be extracted, with the reason in ``note``.
    """
    ext = _extension(name)
    mime = (mime or "").lower()
    data = Path(path).read_bytes()
    result: Dict[str, Any] = {"kind": ext.upper() or "fichier", "text": "", "truncated": False}
    try:
        if ext == "pdf" or mime == "application/pdf" or data.startswith(b"%PDF"):
            from bridge.providers.web_tools import pdf_to_text

            pdf = pdf_to_text(data)
            result["kind"] = "PDF"
            if "error" in pdf:
                result["note"] = pdf["error"]
            else:
                result["text"] = pdf["content"]
                result["pages"] = pdf["pages"]
                if pdf.get("note"):
                    result["note"] = pdf["note"]
        elif ext in ("docx", "docm", "dotx"):
            result["kind"], result["text"] = "Word", _docx_text(data)
        elif ext in ("xlsx", "xlsm", "xltx"):
            result["kind"], result["text"] = "Excel", _xlsx_text(data)
        elif ext in ("pptx", "pptm"):
            result["kind"], result["text"] = "PowerPoint", _pptx_text(data)
        elif ext in ("odt", "ods", "odp"):
            result["kind"], result["text"] = "OpenDocument", _odf_text(data)
        elif ext in HTML_EXTENSIONS or mime == "text/html":
            result["kind"], result["text"] = "HTML", _html_text(data)
        elif ext in TEXT_EXTENSIONS or mime.startswith("text/") or mime in ("application/json", "application/xml"):
            result["text"] = _decode_text(data)
        elif ext in ("doc", "xls", "ppt"):
            result["note"] = (
                f"Ancien format Office (.{ext}) non lisible directement : demande à l'utilisateur de l'enregistrer "
                "en .docx/.xlsx/.pptx ou en PDF."
            )
        elif _looks_like_text(data):
            result["text"] = _decode_text(data)
        else:
            result["note"] = "Fichier binaire : son contenu n'est pas lisible sous forme de texte."
    except Exception as err:  # corrupted or unexpected file: keep the attachment, explain why
        logger.warning("Text extraction failed for %s: %s", name, err)
        result["text"] = ""
        result["note"] = f"Lecture impossible ({err})."
    text = (result["text"] or "").strip()
    if not text and "note" not in result:
        result["note"] = "Aucun texte trouvé dans ce fichier."
    if len(text) > MAX_TEXT_CHARS:
        text = text[:MAX_TEXT_CHARS]
        result["truncated"] = True
    result["text"] = text
    return result
