"""HTTP views for the Zenbi integration."""

from __future__ import annotations

import logging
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
from .utils import is_safe_inline_content_type

_LOGGER = logging.getLogger(__name__)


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

        token = request.query.get("token") if hasattr(request, "query") else None
        if not coordinator.verify_file_token(file_id, token):
            return web.Response(status=403, text="Invalid or missing file access token")

        if not coordinator.is_known_file_id(file_id):
            return web.Response(status=404, text="File not found")

        try:
            download_url = await coordinator.client.get_weekly_schedule_file_download_url(file_id)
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

        timeout = aiohttp.ClientTimeout(
            total=HTTP_REQUEST_TIMEOUT_SECONDS,
            sock_read=HTTP_REQUEST_TIMEOUT_SECONDS,
        )
        try:
            session = coordinator.client.session
            async with session.get(download_url, timeout=timeout) as upstream_resp:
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

                content_length_raw = upstream_resp.headers.get("Content-Length")
                if content_length_raw is not None:
                    try:
                        if int(content_length_raw) > FILE_PROXY_MAX_BYTES:
                            return web.Response(
                                status=413,
                                text="File exceeds maximum allowed proxy size",
                            )
                    except (ValueError, TypeError):
                        pass

                content_type = upstream_resp.headers.get("Content-Type", "application/octet-stream")
                is_safe_inline = is_safe_inline_content_type(content_type)
                disposition = "inline" if is_safe_inline else "attachment"
                headers = {
                    "Content-Type": content_type,
                    "Content-Disposition": disposition,
                    "Cache-Control": "private, max-age=3600",
                    "X-Content-Type-Options": "nosniff",
                }
                if not is_safe_inline:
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
