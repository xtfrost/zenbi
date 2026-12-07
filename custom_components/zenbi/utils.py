"""Shared utility helpers for attachments and signed file proxy URLs."""

from __future__ import annotations

import hashlib
import hmac
from typing import Any, Dict, List, Optional

IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp", "bmp"}
UNSAFE_INLINE_MIME_TYPES = {
    "image/svg+xml",
    "text/html",
    "application/xhtml+xml",
    "application/javascript",
    "text/javascript",
}
SAFE_INLINE_MIME_TYPES = {
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
    "image/bmp",
    "application/pdf",
}


def _normalize_mime_type(content_type: str) -> str:
    """Return the lowercase base MIME type without parameters."""
    return content_type.split(";")[0].strip().lower()


def is_safe_inline_content_type(content_type: str) -> bool:
    """Return True if the MIME type is safe to serve with Content-Disposition: inline."""
    if not content_type or not isinstance(content_type, str):
        return False
    base = _normalize_mime_type(content_type)
    return base in SAFE_INLINE_MIME_TYPES and base not in UNSAFE_INLINE_MIME_TYPES


def is_image_file(file_info: Any = None, filename: Optional[str] = None) -> bool:
    """Check if a file is a safe raster image using extension field, contentType, or filename."""
    if isinstance(file_info, dict):
        # 1. Check explicit extension field from Zenbi API (e.g. "extension": "png")
        ext = file_info.get("extension")
        if isinstance(ext, str) and ext.strip().lstrip(".").lower() in IMAGE_EXTENSIONS:
            return True

        # 2. Check contentType / mimeType (e.g. "image/png"), excluding SVG
        mime = file_info.get("contentType") or file_info.get("mimeType") or ""
        if isinstance(mime, str):
            base_mime = _normalize_mime_type(mime)
            if base_mime.startswith("image/") and base_mime != "image/svg+xml":
                return True

        # 3. Check name or title inside file_info dict
        candidate = file_info.get("name") or file_info.get("title")
        if candidate and isinstance(candidate, str):
            clean_name = candidate.lower().split("?")[0].strip()
            if any(clean_name.endswith(f".{e}") for e in IMAGE_EXTENSIONS):
                return True

    # 4. Check explicit filename or string argument
    target_name = (
        filename if filename is not None else (file_info if isinstance(file_info, str) else None)
    )
    if target_name and isinstance(target_name, str):
        clean_name = target_name.lower().split("?")[0].strip()
        if any(clean_name.endswith(f".{e}") for e in IMAGE_EXTENSIONS):
            return True

    return False


is_image_filename = is_image_file


def format_attachment_display_name(file_info: Any, is_image: Optional[bool] = None) -> str:
    """Format file display name, appending the file extension for non-image files if missing."""
    if not isinstance(file_info, dict):
        return str(file_info or "Vedhæftet fil")

    name = file_info.get("name") or file_info.get("title") or "Vedhæftet fil"
    if not isinstance(name, str):
        name = str(name)

    if is_image is None:
        is_image = is_image_file(file_info, name)

    if not is_image:
        ext = file_info.get("extension")
        if isinstance(ext, str):
            clean_ext = ext.strip().lstrip(".")
            if clean_ext and not name.lower().endswith(f".{clean_ext.lower()}"):
                name = f"{name}.{clean_ext}"

    return name


def sign_file_token(secret: str, entry_id: str, file_id: str) -> str:
    """Compute an HMAC-SHA256 signature for a file proxy URL."""
    payload = f"{entry_id}:{file_id}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()


def verify_file_token(secret: str, entry_id: str, file_id: str, token: Optional[str]) -> bool:
    """Verify an HMAC-SHA256 file proxy token using constant-time comparison."""
    if not secret or not token or not isinstance(token, str):
        return False
    expected = sign_file_token(secret, entry_id, file_id)
    return hmac.compare_digest(expected, token)


def build_file_proxy_url(entry_id: str, file_id: str, secret: Optional[str] = None) -> str:
    """Build a relative Home Assistant proxy URL for a Zenbi file attachment."""
    base = f"/api/zenbi/file/{entry_id}/{file_id}"
    if secret:
        return f"{base}?token={sign_file_token(secret, entry_id, file_id)}"
    return base


def build_attachment_metadata(
    files: Optional[List[Any]],
    entry_id: Optional[str] = None,
    secret: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Build deduplicated attachment metadata dicts for entity attributes."""
    if not files:
        return []

    result: List[Dict[str, Any]] = []
    seen_keys: set[str] = set()
    for f in files:
        if not isinstance(f, dict):
            continue
        file_id = f.get("id") or f.get("fileId")
        raw_name = f.get("name") or f.get("title")
        key = file_id or raw_name
        if not key or key in seen_keys:
            continue
        seen_keys.add(key)

        is_img = is_image_file(f, raw_name)
        display_name = format_attachment_display_name(f, is_image=is_img)
        item: Dict[str, Any] = {
            "name": display_name,
            "is_image": is_img,
        }
        ext = f.get("extension")
        if isinstance(ext, str) and ext.strip():
            item["extension"] = ext.strip().lstrip(".")
        if f.get("size") is not None:
            item["size"] = f["size"]
        if file_id and entry_id:
            item["id"] = file_id
            item["url"] = build_file_proxy_url(entry_id, str(file_id), secret=secret)
        result.append(item)
    return result
