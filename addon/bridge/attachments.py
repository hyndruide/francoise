"""Images attached to chat messages: validation, storage on disk, provider payloads.

The web UI sends images as data URLs (already resized in the browser). They
are stored under ``<data_dir>/attachments/<conv_id>/<image_id>.<ext>`` and the
message only keeps ``{"id", "mime"}`` references.
"""

from __future__ import annotations

import base64
import binascii
import re
import shutil
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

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


class AttachmentStore:
    """Stores message images on disk, one folder per conversation."""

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

    def delete_conversation(self, conv_id: str) -> None:
        try:
            shutil.rmtree(self._conv_dir(conv_id), ignore_errors=True)
        except AttachmentError:
            pass


# --------------------------------------------------------------------------- #
# Provider helpers
def read_base64(image: Dict[str, str]) -> str:
    return base64.b64encode(Path(image["path"]).read_bytes()).decode("ascii")


def image_dirs(images: List[Dict[str, str]]) -> List[str]:
    """Distinct folders holding the images (for CLI workspace access)."""
    return sorted({str(Path(img["path"]).parent) for img in images})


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
