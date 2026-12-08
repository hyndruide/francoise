"""House document library: device manuals and datasheets kept across conversations.

A PDF read once (from the web or uploaded in the settings) is stored as text,
page by page, under /data/docs, tied to a device. The assistant searches and
reads it with docs_search / docs_read instead of answering from memory, and
cites the page. Search ranks pages with BM25 over keyword matches (accents
ignored, a word also matches longer ones: 'eco' finds 'economie'): rare words
weigh more than common ones. Manuals are few and short, no index is needed.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import tempfile
import threading
import unicodedata
import uuid
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("chassitant.providers.docs")

MAX_DOCS = 60
MAX_DOC_CHARS = 1_500_000
CHUNK_CHARS = 3000  # "pages" of documents that have none (web pages, text files)
MAX_READ_CHARS = 12000
MAX_RESULTS = 6
EXCERPT_CHARS = 700
MAX_PROMPT_DOCS = 30
# BM25: term-frequency saturation and page-length normalisation.
BM25_K1 = 1.2
BM25_B = 0.75

DOCS_TOOL_NAMES = ("docs_search", "docs_read", "docs_save")
_lock = threading.Lock()

DOCS_TOOL_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "docs_search",
            "description": (
                "Cherche dans la bibliothèque de documents de la maison (notices, fiches techniques enregistrées). "
                "Renvoie les passages les plus pertinents avec le document et la page. À utiliser AVANT de répondre "
                "sur le fonctionnement précis d'un appareil, plutôt que tes connaissances générales. "
                "Les notices sont souvent en anglais ou dans la langue du fabricant : écris les mots-clés dans la "
                "langue du document, et en cas de doute mets les deux langues dans la même requête "
                "(ex. 'veille standby consommation power'). Les mots rares et précis pèsent le plus."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Mots-clés dans la langue du document (ex. 'mode éco eau chaude', 'backup heater électrique appoint')."},
                    "device": {"type": "string", "description": "Optionnel : limiter aux documents de cet appareil."},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "docs_read",
            "description": "Lit le texte complet de pages d'un document de la bibliothèque (doc_id donné par docs_search ou la liste des documents).",
            "parameters": {
                "type": "object",
                "properties": {
                    "doc_id": {"type": "string"},
                    "page": {"type": "integer", "description": "Première page à lire (1 par défaut)."},
                    "count": {"type": "integer", "description": "Nombre de pages (1 à 5, 2 par défaut)."},
                },
                "required": ["doc_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "docs_save",
            "description": (
                "Enregistre dans la bibliothèque un document en ligne (PDF de notice, fiche technique, page de doc) "
                "pour pouvoir le relire plus tard sans le chercher à nouveau. Utilise-le quand tu as trouvé la notice "
                "d'un appareil de la maison. device = nom de l'appareil (ex. 'PAC Alfea Excellia M Duo')."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Lien direct du document (http/https)."},
                    "title": {"type": "string", "description": "Titre lisible (par défaut celui du document)."},
                    "device": {"type": "string", "description": "Appareil concerné."},
                },
                "required": ["url"],
            },
        },
    },
]


# --------------------------------------------------------------------------- #
def docs_dir() -> Path:
    custom = os.getenv("CHASSITANT_DOCS_DIR")
    if custom:
        return Path(custom)
    if Path("/data").is_dir():
        return Path("/data/docs")
    return Path(__file__).resolve().parent.parent.parent / "docs_library"


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in text if not unicodedata.combining(c)).lower()


def _words(text: str) -> List[str]:
    return [w for w in re.findall(r"[a-z0-9]+", _fold(text)) if len(w) > 1]


def _clean(value: Any, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def split_pages(text: str) -> List[str]:
    """Pages of a PDF text ('--- Page n ---' markers), or fixed-size chunks for other text."""
    parts = re.split(r"^--- Page (\d+) ---\n", text, flags=re.M)
    if len(parts) > 1:
        pages: Dict[int, str] = {}
        for number, body in zip(parts[1::2], parts[2::2]):
            pages[int(number)] = body.strip()
        last = max(pages)
        return [pages.get(n, "") for n in range(1, last + 1)]
    text = text.strip()
    chunks, start = [], 0
    while start < len(text):
        end = min(len(text), start + CHUNK_CHARS)
        if end < len(text):  # cut at a paragraph or line break when possible
            cut = max(text.rfind("\n\n", start, end), text.rfind("\n", start, end))
            if cut > start + CHUNK_CHARS // 2:
                end = cut
        chunks.append(text[start:end].strip())
        start = end
    return chunks


def _path(doc_id: str) -> Optional[Path]:
    if not re.fullmatch(r"[a-z0-9]{6,32}", doc_id or ""):
        return None
    return docs_dir() / f"{doc_id}.json"


def _load(doc_id: str) -> Optional[Dict[str, Any]]:
    path = _path(doc_id)
    if path is None:
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _all_docs() -> List[Dict[str, Any]]:
    docs = []
    folder = docs_dir()
    if not folder.is_dir():
        return docs
    for path in sorted(folder.glob("*.json")):
        try:
            docs.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            logger.warning("Unreadable document %s", path)
    return docs


def _summary(doc: Dict[str, Any]) -> Dict[str, Any]:
    return {k: doc.get(k) for k in ("id", "title", "device", "source", "added")} | {"pages": len(doc.get("pages") or [])}


def list_docs() -> List[Dict[str, Any]]:
    return sorted((_summary(d) for d in _all_docs()), key=lambda d: (d.get("device") or "", d.get("title") or ""))


def add_document(text: str, title: str, source: str, device: str = "") -> Dict[str, Any]:
    """Store a document's text; same source again replaces the earlier copy."""
    text = (text or "").strip()
    if not text:
        return {"error": "Aucun texte lisible dans ce document (PDF scanné ?) : il n'a pas été enregistré."}
    if len(text) > MAX_DOC_CHARS:
        return {"error": f"Document trop long ({len(text)} caractères, {MAX_DOC_CHARS} au plus)."}
    title = _clean(title, 160) or _clean(source, 160) or "Document"
    device = _clean(device, 80)
    with _lock:
        existing = [d for d in _all_docs() if source and d.get("source") == source]
        if not existing and len(_all_docs()) >= MAX_DOCS:
            return {"error": f"Bibliothèque pleine ({MAX_DOCS} documents) : supprimez-en dans Paramètres → Mémoire."}
        doc_id = existing[0]["id"] if existing else uuid.uuid4().hex[:12]
        doc = {"id": doc_id, "title": title, "device": device, "source": source,
               "added": date.today().isoformat(), "pages": split_pages(text)}
        folder = docs_dir()
        folder.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=folder, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False)
        os.replace(tmp, folder / f"{doc_id}.json")
    logger.info("Document saved: %s (%d pages)", title, len(doc["pages"]))
    return {"success": True, "replaced": bool(existing), **_summary(doc)}


def delete_document(doc_id: str) -> bool:
    path = _path(doc_id)
    if path is None or not path.is_file():
        return False
    with _lock:
        path.unlink(missing_ok=True)
    return True


# --------------------------------------------------------------------------- #
def _excerpt(text: str, words: List[str]) -> str:
    """Passage around the first word of ``words`` (most significant first) that the text contains."""
    folded = _fold(text)
    center = next((pos for pos in (folded.find(w) for w in words) if pos >= 0), 0)
    start = max(0, center - EXCERPT_CHARS // 3)
    snippet = re.sub(r"\s+", " ", text[start:start + EXCERPT_CHARS]).strip()
    return ("…" if start else "") + snippet + ("…" if start + EXCERPT_CHARS < len(text) else "")


def _idf(pages: List[str], words: List[str]) -> Dict[str, float]:
    """BM25 inverse document frequency of each word over the searched pages (always > 0)."""
    n = len(pages)
    out = {}
    for w in words:
        df = sum(1 for p in pages if w in p)
        out[w] = math.log(1 + (n - df + 0.5) / (df + 0.5))
    return out


def search(query: str, device: str = "") -> Dict[str, Any]:
    words = list(dict.fromkeys(_words(query)))
    if not words:
        return {"error": "query requis"}
    device_f = _fold(device).strip()
    docs = _all_docs()
    if device_f:
        docs = [d for d in docs if device_f in _fold(d.get("device", "")) or device_f in _fold(d.get("title", ""))]
    if not docs:
        return {"results": [], "note": "Aucun document enregistré" + (" pour cet appareil." if device_f else ".")}
    pages = [(doc, number, _fold(page)) for doc in docs for number, page in enumerate(doc.get("pages") or [], 1)]
    idf = _idf([folded for _, _, folded in pages], words)
    by_weight = sorted(words, key=lambda w: idf[w], reverse=True)  # excerpts centre on the rarest word
    avg_len = sum(len(folded) for _, _, folded in pages) / max(1, len(pages)) or 1.0
    scored: List[Tuple[float, int, Dict[str, Any], int]] = []
    for doc, number, folded in pages:
        score, distinct = 0.0, 0
        norm = BM25_K1 * (1 - BM25_B + BM25_B * len(folded) / avg_len)
        for w in words:
            tf = folded.count(w)
            if tf:
                distinct += 1
                score += idf[w] * tf * (BM25_K1 + 1) / (tf + norm)
        if distinct:
            scored.append((score, distinct, doc, number))
    scored.sort(key=lambda s: s[0], reverse=True)
    results = [{"doc_id": doc["id"], "title": doc.get("title"), "device": doc.get("device"), "page": number,
                "matched_words": distinct, "excerpt": _excerpt(doc["pages"][number - 1], by_weight)}
               for _, distinct, doc, number in scored[:MAX_RESULTS]]
    out: Dict[str, Any] = {"query_words": words, "results": results}
    if not results:
        out["note"] = ("Aucun passage trouvé : essaie d'autres mots (synonymes, termes de la notice), "
                       "et dans la langue du document (souvent l'anglais).")
    else:
        out["note"] = "Lis la page entière avec docs_read avant de conclure, et cite le document et la page."
    return out


def read(doc_id: str, page: Any = 1, count: Any = 2) -> Dict[str, Any]:
    doc = _load(str(doc_id or "").strip())
    if not doc:
        return {"error": "Document introuvable (doc_id inexact)."}
    pages = doc.get("pages") or []
    try:
        first = max(1, int(page or 1))
        n = min(5, max(1, int(count or 2)))
    except (TypeError, ValueError):
        return {"error": "page et count doivent être des nombres"}
    if first > len(pages):
        return {"error": f"Ce document a {len(pages)} pages."}
    parts, total = [], 0
    last = first - 1
    for number in range(first, min(len(pages), first + n - 1) + 1):
        text = pages[number - 1]
        if total and total + len(text) > MAX_READ_CHARS:
            break
        parts.append(f"--- Page {number} ---\n{text[:MAX_READ_CHARS]}")
        total += len(text)
        last = number
    out = {"doc_id": doc["id"], "title": doc.get("title"), "source": doc.get("source"),
           "pages": len(pages), "content": "\n\n".join(parts)}
    if last < len(pages):
        out["next_page"] = last + 1
    return out


def save_from_url(url: str, title: str = "", device: str = "") -> Dict[str, Any]:
    from bridge.providers.web_tools import fetch_document

    fetched = fetch_document(url)
    if "error" in fetched:
        return {"error": fetched["error"]}
    return add_document(fetched.get("text", ""), title or fetched.get("title", ""), fetched.get("url") or url, device)


def save_from_file(name: str, data: bytes, mime: str, title: str = "", device: str = "") -> Dict[str, Any]:
    from bridge.file_extract import extract_text

    suffix = Path(name).suffix[:10]
    with tempfile.NamedTemporaryFile(suffix=suffix) as tmp:
        tmp.write(data)
        tmp.flush()
        extracted = extract_text(Path(tmp.name), name, mime)
    if not extracted.get("text"):
        return {"error": extracted.get("note") or "Aucun texte lisible dans ce fichier."}
    return add_document(extracted["text"], title or Path(name).stem, name, device)


# --------------------------------------------------------------------------- #
def get_docs_snippet() -> str:
    """Saved documents for the system prompt ('' when the library is empty)."""
    docs = list_docs()
    if not docs:
        return ""
    lines = [f"- {d['id']} : {d['title']}" + (f" — {d['device']}" if d.get("device") else "") + f" ({d['pages']} p.)"
             for d in docs[:MAX_PROMPT_DOCS]]
    if len(docs) > MAX_PROMPT_DOCS:
        lines.append(f"- … et {len(docs) - MAX_PROMPT_DOCS} autres (docs_search les trouve tous).")
    return "\n".join(lines)


def is_docs_tool(name: str) -> bool:
    return name in DOCS_TOOL_NAMES


def valid_docs_input(name: str, args: Any) -> bool:
    if not isinstance(args, dict):
        return False
    key = {"docs_search": "query", "docs_read": "doc_id", "docs_save": "url"}[name]
    return isinstance(args.get(key), str) and bool(args[key].strip())


def execute_docs_tool(name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    args = arguments or {}
    try:
        if name == "docs_search":
            return search(str(args.get("query") or ""), str(args.get("device") or ""))
        if name == "docs_read":
            return read(args.get("doc_id"), args.get("page"), args.get("count"))
        if name == "docs_save":
            url = str(args.get("url") or "").strip()
            if not url:
                return {"error": "url requis"}
            return save_from_url(url, str(args.get("title") or ""), str(args.get("device") or ""))
        return {"error": f"Outil inconnu : {name}"}
    except Exception as err:  # network, PDF parsing, disk
        logger.error("%s failed: %s", name, err)
        return {"error": str(err)}
