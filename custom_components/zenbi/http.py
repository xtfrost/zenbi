"""HTTP views for the Zenbi integration."""

from __future__ import annotations

import html
import logging
from typing import Any, Dict, Optional
from urllib.parse import urlparse

import aiohttp
from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant

from .const import (
    DOMAIN,
    FILE_PROXY_CHUNK_SIZE,
    FILE_PROXY_MAX_BYTES,
    HTTP_REQUEST_TIMEOUT_SECONDS,
)
from .utils import (
    build_content_disposition,
    format_attachment_display_name,
    format_download_filename,
    infer_safe_content_type,
    is_safe_inline_content_type,
)

_LOGGER = logging.getLogger(__name__)

ALLOWED_VIEWER_ZOOMS = ("100", "175", "250")


def _render_image_viewer_html(raw_url: str, display_name: str, zoom: str) -> str:
    """Render a minimal, zero-JS mobile-friendly HTML image viewer with zoom presets."""
    safe_name = html.escape(display_name or "Billede", quote=True)
    sep = "&" if "?" in raw_url else "?"
    download_url = html.escape(f"{raw_url}{sep}download=1", quote=True)
    safe_raw_url = html.escape(raw_url, quote=True)

    def _btn(label: str, target_zoom: str) -> str:
        href = html.escape(f"{raw_url}{sep}view=1&zoom={target_zoom}", quote=True)
        cls = "btn active" if zoom == target_zoom else "btn"
        return f'<a class="{cls}" href="{href}">{label}</a>'

    img_style = (
        "display:block;width:100%;max-width:100%;height:auto;margin:0 auto;"
        if zoom == "100"
        else f"display:block;width:{zoom}%;max-width:none;height:auto;margin:0 auto;"
    )

    return (
        "<!doctype html>"
        '<html lang="da"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1.0,'
        'maximum-scale=5.0,user-scalable=yes">'
        f"<title>{safe_name}</title>"
        "<style>"
        "*{box-sizing:border-box}"
        "html,body{margin:0;padding:0;background:#111;color:#f5f5f5;"
        "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;}"
        ".bar{position:sticky;top:0;z-index:10;display:flex;flex-wrap:wrap;gap:8px;"
        "align-items:center;padding:10px 12px;background:rgba(24,24,24,0.95);"
        "border-bottom:1px solid #2e2e2e;}"
        ".title{flex:1 1 120px;font-size:13px;color:#ccc;overflow:hidden;"
        "text-overflow:ellipsis;white-space:nowrap;}"
        ".actions{display:flex;gap:6px;flex-wrap:wrap;}"
        ".btn{display:inline-block;padding:7px 11px;border-radius:6px;"
        "background:#2a2a2a;color:#f5f5f5;text-decoration:none;font-size:13px;"
        "font-weight:500;border:1px solid #3c3c3c;}"
        ".btn.active{background:#03a9f4;color:#fff;border-color:#03a9f4;}"
        ".stage{width:100%;overflow:auto;-webkit-overflow-scrolling:touch;padding:8px;}"
        "</style></head><body>"
        '<div class="bar">'
        f'<div class="title">{safe_name}</div>'
        '<div class="actions">'
        f"{_btn('Tilpas', '100')}"
        f"{_btn('175%', '175')}"
        f"{_btn('250%', '250')}"
        f'<a class="btn" href="{download_url}" download>Download</a>'
        "</div></div>"
        '<div class="stage">'
        f'<img src="{safe_raw_url}" alt="{safe_name}" style="{img_style}" />'
        "</div></body></html>"
    )


class ZenbiFileDownloadView(HomeAssistantView):
    """View to proxy and stream authorized files from Zenbi safely."""

    url = "/api/zenbi/file/{entry_id}/{file_id}"
    name = "api:zenbi:file"
    requires_auth = False

    async def get(self, request: web.Request, entry_id: str, file_id: str) -> web.StreamResponse:
        """Handle download request and stream content safely in chunks."""
        hass: HomeAssistant = request.app["hass"]
        coordinator = hass.data.get(DOMAIN, {}).get(entry_id)
        if not coordinator:
            return web.Response(status=404, text="Zenbi integration entry not found")

        query = request.query if hasattr(request, "query") else {}
        token = query.get("token")
        if not coordinator.verify_file_token(file_id, token):
            return web.Response(status=403, text="Invalid or missing file access token")

        file_meta: Optional[Dict[str, Any]] = None
        if hasattr(coordinator, "get_known_file_metadata"):
            file_meta = coordinator.get_known_file_metadata(file_id)
            if file_meta is None:
                return web.Response(status=404, text="File not found")
        elif not coordinator.is_known_file_id(file_id):
            return web.Response(status=404, text="File not found")

        if query.get("view") == "1":
            zoom = query.get("zoom", "100")
            if zoom not in ALLOWED_VIEWER_ZOOMS:
                zoom = "100"
            raw_url = coordinator.build_file_url(file_id)
            display_name = format_attachment_display_name(file_meta) if file_meta else "Billede"
            viewer_html = _render_image_viewer_html(raw_url, display_name, zoom)
            return web.Response(
                status=200,
                text=viewer_html,
                headers={
                    "Content-Type": "text/html; charset=utf-8",
                    "Cache-Control": "private, no-cache",
                    "X-Content-Type-Options": "nosniff",
                    "Content-Security-Policy": (
                        "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'"
                    ),
                },
            )

        force_download = query.get("download") == "1"
        timeout = aiohttp.ClientTimeout(
            total=HTTP_REQUEST_TIMEOUT_SECONDS,
            sock_read=HTTP_REQUEST_TIMEOUT_SECONDS,
        )
        session = coordinator.client.session

        for attempt in range(2):
            try:
                if attempt == 0:
                    download_url = await coordinator.client.get_weekly_schedule_file_download_url(
                        file_id
                    )
                else:
                    download_url = await coordinator.client.get_weekly_schedule_file_download_url(
                        file_id, force_refresh=True
                    )
            except Exception as err:
                _LOGGER.error(
                    "Failed to retrieve file download URL for file %s (entry %s): %s",
                    file_id,
                    entry_id,
                    err,
                )
                return web.Response(status=502, text="Failed to retrieve file from Zenbi")

            parsed_url = urlparse(str(download_url))
            if parsed_url.scheme.lower() != "https" or not parsed_url.netloc:
                _LOGGER.warning(
                    "Rejected non-HTTPS upstream download URL scheme for file %s (entry %s)",
                    file_id,
                    entry_id,
                )
                return web.Response(status=502, text="Invalid upstream download URL")

            try:
                async with session.get(download_url, timeout=timeout) as upstream_resp:
                    if upstream_resp.status in (401, 403) and attempt == 0:
                        _LOGGER.info(
                            "Upstream SAS URL rejected with %s for file %s; refreshing and retrying",
                            upstream_resp.status,
                            file_id,
                        )
                        if hasattr(coordinator.client, "invalidate_file_download_url"):
                            coordinator.client.invalidate_file_download_url(file_id)
                        continue

                    if upstream_resp.status != 200:
                        _LOGGER.warning(
                            "Upstream storage returned status %s for file %s",
                            upstream_resp.status,
                            file_id,
                        )
                        return web.Response(
                            status=upstream_resp.status,
                            text="Failed to fetch file from storage",
                        )

                    content_length_int: Optional[int] = None
                    content_length_raw = upstream_resp.headers.get("Content-Length")
                    if content_length_raw is not None:
                        try:
                            content_length_int = int(content_length_raw)
                        except (ValueError, TypeError):
                            content_length_int = None

                    if content_length_int is not None and content_length_int > FILE_PROXY_MAX_BYTES:
                        return web.Response(
                            status=413,
                            text="File exceeds maximum allowed proxy size",
                        )

                    upstream_ct = upstream_resp.headers.get(
                        "Content-Type", "application/octet-stream"
                    )
                    content_type = infer_safe_content_type(upstream_ct, file_meta)
                    safe_mime = is_safe_inline_content_type(content_type)
                    disposition_type = (
                        "inline" if (safe_mime and not force_download) else "attachment"
                    )
                    filename = format_download_filename(file_meta)

                    headers = {
                        "Content-Type": content_type,
                        "Content-Disposition": build_content_disposition(
                            disposition_type, filename
                        ),
                        "Cache-Control": "private, max-age=3600",
                        "X-Content-Type-Options": "nosniff",
                    }
                    if content_length_int is not None and content_length_int >= 0:
                        headers["Content-Length"] = str(content_length_int)
                    if not safe_mime:
                        headers["Content-Security-Policy"] = "sandbox"

                    stream_resp = web.StreamResponse(status=200, headers=headers)
                    await stream_resp.prepare(request)

                    total_bytes = 0
                    async for chunk in upstream_resp.content.iter_chunked(FILE_PROXY_CHUNK_SIZE):
                        total_bytes += len(chunk)
                        if total_bytes > FILE_PROXY_MAX_BYTES:
                            _LOGGER.warning(
                                "Aborted streaming file %s (entry %s): exceeded %d bytes",
                                file_id,
                                entry_id,
                                FILE_PROXY_MAX_BYTES,
                            )
                            break
                        await stream_resp.write(chunk)

                    await stream_resp.write_eof()
                    return stream_resp
            except Exception as err:
                _LOGGER.error(
                    "Failed to stream file %s (entry %s): %s",
                    file_id,
                    entry_id,
                    err,
                )
                return web.Response(status=502, text="Failed to stream file from storage")

        return web.Response(status=502, text="Failed to fetch file from storage")
