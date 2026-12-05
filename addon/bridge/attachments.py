"""Images and files attached to chat messages: validation, storage on disk, provider payloads.

The web UI sends images as data URLs (already resized in the browser). They
are stored under ``<data_dir>/attachments/<conv_id>/<image_id>.<ext>`` and the
message only keeps ``{"id", "mime"}`` references.

Other files (any type) are stored under
``<data_dir>/attachments/<conv_id>/files/<file_id>/<name>`` with ``.meta.json``
and the text extracted once on arrival (``.text.json``); the message keeps
``{"id", "name", "mime", "size"}`` references.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import re
import shutil
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from bridge.file_extract import extract_text

logger = logging.getLogger("chassitant.attachments")

MAX_IMAGES = 4
MAX_IMAGE_BYTES = 5 * 1024 * 1024  # per image, decoded

MIME_EXTENSIONS = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/gif": "gif",
}

# Magic numbers: the declared MIME type must match the bytes.
_SIGNATURES = {
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/gif": (b"GIF87a", b"GIF89a"),
}

_DATA_URL_RE = re.compile(r"^data:(image/[a-z0-9.+-]+);base64,(.*)$", re.S | re.I)
_ID_RE = re.compile(r"^[a-f0-9]{32}$")

DEFAULT_IMAGE_PROMPT = "Voici une photo."
HISTORY_IMAGE_NOTE = "[photo jointe]"

MAX_FILES = 4
MAX_FILE_BYTES = 15 * 1024 * 1024  # per file, decoded
MAX_FILES_TOTAL_BYTES = 25 * 1024 * 1024  # all files of one message
MAX_FILE_NAME = 120
DEFAULT_FILE_PROMPT = "Voici un fichier."
DEFAULT_FILES_PROMPT = "Voici des fichiers."

_FILE_DATA_URL_RE = re.compile(r"^data:([^;,]*)(?:;[^,]*)?;base64,(.*)$", re.S | re.I)
_MIME_RE = re.compile(r"^[a-z0-9][a-z0-9!#$&^_.+-]*/[a-z0-9][a-z0-9!#$&^_.+-]*$")


class AttachmentError(ValueError):
    """Invalid image sent by the client (message shown to the user)."""


def _matches_signature(mime: str, data: bytes) -> bool:
    if mime == "image/webp":
        return data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    return any(data.startswith(sig) for sig in _SIGNATURES.get(mime, ()))


def decode_data_url(data_url: Any) -> Dict[str, Any]:
    """Return {"mime", "data"} for a base64 image data URL, or raise AttachmentError."""
    if not isinstance(data_url, str):
        raise AttachmentError("Image invalide.")
    m = _DATA_URL_RE.match(data_url.strip())
    if not m:
        raise AttachmentError("Image invalide (data URL base64 attendue).")
    mime = m.group(1).lower()
    if mime == "image/jpg":
        mime = "image/jpeg"
    if mime not in MIME_EXTENSIONS:
        raise AttachmentError("Format d'image non pris en charge (JPEG, PNG, WebP ou GIF).")
    b64 = re.sub(r"\s+", "", m.group(2))
    if len(b64) * 3 // 4 > MAX_IMAGE_BYTES + 3:
        raise AttachmentError(f"Image trop lourde (maximum {MAX_IMAGE_BYTES // (1024 * 1024)} Mo).")
    try:
        data = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError):
        raise AttachmentError("Image invalide (base64 incorrect).")
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise AttachmentError(f"Image vide ou trop lourde (maximum {MAX_IMAGE_BYTES // (1024 * 1024)} Mo).")
    if not _matches_signature(mime, data):
        raise AttachmentError("Le contenu du fichier ne correspond pas à une image.")
    return {"mime": mime, "data": data}


def safe_file_name(name: Any) -> str:
    """A displayable, filesystem-safe file name (no path, no control characters)."""
    base = re.split(r"[\\/]", str(name or ""))[-1]
    base = re.sub(r"[\x00-\x1f\x7f<>:\"|?*]", "_", base).strip().strip(".")
    if len(base) > MAX_FILE_NAME:
        stem, dot, ext = base.rpartition(".")
        base = (stem[: MAX_FILE_NAME - len(ext) - 1] + "." + ext) if dot and len(ext) <= 10 else base[:MAX_FILE_NAME]
    return base or "fichier"


def decode_file(item: Any) -> Dict[str, Any]:
    """Validate one attached file {"name", "data": data URL}: return {"name", "mime", "data"}."""
    if not isinstance(item, dict):
        raise AttachmentError("Fichier invalide.")
    name = safe_file_name(item.get("name"))
    raw = item.get("data")
    m = _FILE_DATA_URL_RE.match(raw.strip()) if isinstance(raw, str) else None
    if not m:
        raise AttachmentError(f"Fichier « {name} » invalide (data URL base64 attendue).")
    mime = m.group(1).lower().strip()
    if not _MIME_RE.match(mime):
        mime = "application/octet-stream"
    b64 = re.sub(r"\s+", "", m.group(2))
    limit_mb = MAX_FILE_BYTES // (1024 * 1024)
    if len(b64) * 3 // 4 > MAX_FILE_BYTES + 3:
        raise AttachmentError(f"Fichier « {name} » trop lourd (maximum {limit_mb} Mo).")
    try:
        data = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError):
        raise AttachmentError(f"Fichier « {name} » invalide (base64 incorrect).")
    if not data:
        raise AttachmentError(f"Fichier « {name} » vide.")
    if len(data) > MAX_FILE_BYTES:
        raise AttachmentError(f"Fichier « {name} » trop lourd (maximum {limit_mb} Mo).")
    return {"name": name, "mime": mime, "data": data}


class AttachmentStore:
    """Stores message images and files on disk, one folder per conversation."""

    def __init__(self, data_dir: Path) -> None:
        self.root = Path(data_dir) / "attachments"

    def _conv_dir(self, conv_id: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9_-]", "", conv_id or "")
        if not safe:
            raise AttachmentError("Conversation invalide.")
        return self.root / safe

    def save_images(self, conv_id: str, data_urls: Any) -> List[Dict[str, str]]:
        """Validate and store images; return the message references [{"id", "mime"}]."""
        if not data_urls:
            return []
        if not isinstance(data_urls, list):
            raise AttachmentError("Le champ images doit être une liste.")
        if len(data_urls) > MAX_IMAGES:
            raise AttachmentError(f"{MAX_IMAGES} images maximum par message.")
        decoded = [decode_data_url(u) for u in data_urls]  # validate all before writing
        folder = self._conv_dir(conv_id)
        folder.mkdir(parents=True, exist_ok=True)
        refs = []
        for img in decoded:
            image_id = uuid.uuid4().hex
            (folder / f"{image_id}.{MIME_EXTENSIONS[img['mime']]}").write_bytes(img["data"])
            refs.append({"id": image_id, "mime": img["mime"]})
        return refs

    def path_for(self, conv_id: str, ref: Dict[str, Any]) -> Optional[Path]:
        """Path of a stored image, or None if the reference is invalid or missing."""
        image_id = str(ref.get("id") or "")
        ext = MIME_EXTENSIONS.get(str(ref.get("mime") or ""))
        if not _ID_RE.match(image_id) or not ext:
            return None
        try:
            path = self._conv_dir(conv_id) / f"{image_id}.{ext}"
        except AttachmentError:
            return None
        return path if path.is_file() else None

    def find(self, conv_id: str, image_id: str) -> Optional[Dict[str, Any]]:
        """Locate an image by id: {"path", "mime"} or None."""
        if not _ID_RE.match(image_id or ""):
            return None
        for mime in MIME_EXTENSIONS:
            path = self.path_for(conv_id, {"id": image_id, "mime": mime})
            if path:
                return {"path": path, "mime": mime}
        return None

    def resolve(self, conv_id: str, refs: Optional[List[Dict[str, Any]]]) -> List[Dict[str, str]]:
        """Message references -> provider inputs [{"path", "mime"}] (missing files skipped)."""
        out = []
        for ref in refs or []:
            path = self.path_for(conv_id, ref)
            if path:
                out.append({"path": str(path), "mime": str(ref["mime"])})
        return out

    # ------------------------------------------------------------------ #
    # Files
    def _file_dir(self, conv_id: str, file_id: str) -> Optional[Path]:
        if not _ID_RE.match(file_id or ""):
            return None
        try:
            return self._conv_dir(conv_id) / "files" / file_id
        except AttachmentError:
            return None

    def save_files(self, conv_id: str, items: Any) -> List[Dict[str, Any]]:
        """Validate, store and read files; return the message references [{"id", "name", "mime", "size"}]."""
        if not items:
            return []
        if not isinstance(items, list):
            raise AttachmentError("Le champ files doit être une liste.")
        if len(items) > MAX_FILES:
            raise AttachmentError(f"{MAX_FILES} fichiers maximum par message.")
        decoded = [decode_file(item) for item in items]  # validate all before writing
        if sum(len(f["data"]) for f in decoded) > MAX_FILES_TOTAL_BYTES:
            raise AttachmentError(
                f"Fichiers trop lourds au total (maximum {MAX_FILES_TOTAL_BYTES // (1024 * 1024)} Mo par message)."
            )
        self._conv_dir(conv_id)  # raises on an invalid conversation id
        refs = []
        for f in decoded:
            file_id = uuid.uuid4().hex
            folder = self._file_dir(conv_id, file_id)
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f["name"]
            path.write_bytes(f["data"])
            ref = {"id": file_id, "name": f["name"], "mime": f["mime"], "size": len(f["data"])}
            (folder / ".meta.json").write_text(json.dumps(ref, ensure_ascii=False), encoding="utf-8")
            extracted = extract_text(path, f["name"], f["mime"])
            (folder / ".text.json").write_text(json.dumps(extracted, ensure_ascii=False), encoding="utf-8")
            refs.append(ref)
        return refs

    def find_file(self, conv_id: str, file_id: str) -> Optional[Dict[str, Any]]:
        """A stored file: {"id", "name", "mime", "size", "path"} or None."""
        folder = self._file_dir(conv_id, file_id)
        if not folder or not (folder / ".meta.json").is_file():
            return None
        try:
            meta = json.loads((folder / ".meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        path = folder / safe_file_name(meta.get("name"))
        if not path.is_file():
            return None
        return {**meta, "id": file_id, "path": path}

    def file_text(self, conv_id: str, ref: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """The text extracted from a stored file (see file_extract.extract_text)."""
        folder = self._file_dir(conv_id, str(ref.get("id") or ""))
        if not folder:
            return None
        try:
            return json.loads((folder / ".text.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def resolve_files(self, conv_id: str, refs: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
        """Message references -> provider inputs: {"id", "name", "mime", "size", "path", "text_path", "kind",
        "text", "truncated", "note"?} (missing files skipped)."""
        out = []
        for ref in refs or []:
            found = self.find_file(conv_id, str(ref.get("id") or ""))
            if not found:
                continue
            extracted = self.file_text(conv_id, ref) or {"kind": "fichier", "text": "", "truncated": False}
            found["path"] = str(found["path"])
            found["text_path"] = str(Path(found["path"]).parent / ".text.json")
            out.append({**extracted, **found})
        return out

    def with_file_texts(self, conv_id: str, messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Copies of the messages whose file references carry their extracted text (for the history)."""
        out = []
        for msg in messages:
            if msg.get("files"):
                msg = dict(msg)
                msg["files"] = [{**ref, **(self.file_text(conv_id, ref) or {})} for ref in msg["files"]]
            out.append(msg)
        return out

    def delete_conversation(self, conv_id: str) -> None:
        try:
            shutil.rmtree(self._conv_dir(conv_id), ignore_errors=True)
        except AttachmentError:
            pass


# --------------------------------------------------------------------------- #
# Provider helpers
def read_base64(image: Dict[str, str]) -> str:
    return base64.b64encode(Path(image["path"]).read_bytes()).decode("ascii")


def image_dirs(images: List[Dict[str, Any]]) -> List[str]:
    """Distinct folders holding the images or files (for CLI workspace access)."""
    return sorted({str(Path(img["path"]).parent) for img in images})


def default_prompt(images: Optional[List[Any]], files: Optional[List[Any]]) -> str:
    """Prompt for a message sent with attachments but no text."""
    if files:
        return DEFAULT_FILES_PROMPT if len(files) > 1 else DEFAULT_FILE_PROMPT
    return DEFAULT_IMAGE_PROMPT


def mention_files(prompt: str, files: Optional[List[Dict[str, Any]]], mention_prefix: str = "") -> str:
    """For CLI agents (agy, codex) that read files from disk: list them in the prompt."""
    if not files:
        return prompt
    lines = []
    for f in files:
        line = f"- {f['name']} ({f.get('kind', 'fichier')}, {human_size(f.get('size', 0))}) : {mention_prefix}{f['path']}"
        if f.get("text"):
            line += f"\n  texte déjà extrait (JSON, champ \"text\") : {f['text_path']}"
        lines.append(line)
    plural = len(files) > 1
    return (
        f"{prompt}\n\n"
        f"[{'Fichiers joints' if plural else 'Fichier joint'} par l'utilisateur :\n" + "\n".join(lines) + "\n"
        f"Lis {'ces fichiers' if plural else 'ce fichier'} avec tes outils avant de répondre.]"
    )


def human_size(size: Any) -> str:
    try:
        size = int(size)
    except (TypeError, ValueError):
        return "?"
    if size < 1024:
        return f"{size} o"
    if size < 1024 * 1024:
        return f"{size / 1024:.0f} Ko"
    return f"{size / (1024 * 1024):.1f} Mo".replace(".", ",")


def mention_prompt(prompt: str, images: List[Dict[str, str]], mention_prefix: str = "") -> str:
    """For CLI agents (agy, codex) that read images from disk: list the files in the prompt.

    ``mention_prefix`` is prepended to each path (agy uses "@" file mentions).
    """
    if not images:
        return prompt
    paths = "\n".join(f"- {mention_prefix}{img['path']}" for img in images)
    plural = len(images) > 1
    return (
        f"{prompt}\n\n"
        f"[{'Images jointes' if plural else 'Image jointe'} par l'utilisateur :\n{paths}\n"
        f"Regarde {'ces images' if plural else 'cette image'} avant de répondre : si "
        f"{'elles ne sont' if plural else 'elle n’est'} pas déjà visible{'s' if plural else ''}, "
        "ouvre le fichier avec ton outil de lecture de fichiers.]"
    )
