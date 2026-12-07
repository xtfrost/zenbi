"""Zenbi asynchronous API client."""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timezone
import json
import logging
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse
import uuid
from zoneinfo import ZoneInfo

import aiohttp

from ..const import (
    BASE_URL,
    DEFAULT_USER_AGENT,
    ENDPOINT_AUTHENTICATE,
    ENDPOINT_CALENDAR_ITEMS,
    ENDPOINT_GLOBALDATA,
    ENDPOINT_HOMEWORKS,
    ENDPOINT_PLANNING_LABELS,
    ENDPOINT_WEEKLY_SCHEDULES,
    ENDPOINT_WEEKLY_SCHEDULE_FILE_DOWNLOAD,
    HTTP_REQUEST_TIMEOUT_SECONDS,
    SAS_URL_CACHE_MAX_ENTRIES,
    TWO_FACTOR_NULL_GUID,
)
from .exceptions import ZenbiApiError, ZenbiAuthError, ZenbiConnectionError
from .models import (
    ZenbiAuthResponse,
    ZenbiCalendarItem,
    ZenbiGlobalData,
    ZenbiHomework,
    ZenbiPlanningLabel,
    ZenbiWeeklySchedule,
)

_LOGGER = logging.getLogger(__name__)

_COPENHAGEN_TZ = ZoneInfo("Europe/Copenhagen")


def generate_stable_device_id(username: str) -> str:
    """Generate a deterministic UUID from username so Zenbi recognizes the device across runs."""
    clean_username = username.lower().strip()
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, f"zenbi-device-{clean_username}"))


def _decode_jwt_exp(token: str) -> Optional[float]:
    """Extract expiry epoch from JWT token without verifying signature."""
    try:
        parts = token.split(".")
        if len(parts) >= 2:
            payload_b64 = parts[1]
            padded = payload_b64 + "=" * ((4 - len(payload_b64) % 4) % 4)
            payload_bytes = base64.urlsafe_b64decode(padded)
            payload = json.loads(payload_bytes.decode("utf-8"))
            exp = payload.get("exp")
            if exp is not None:
                return float(exp)
    except Exception as err:
        _LOGGER.debug("Failed to decode JWT expiration: %s", err)
    return None


def get_copenhagen_tz() -> ZoneInfo:
    """Get Europe/Copenhagen timezone."""
    return _COPENHAGEN_TZ


def _parse_sas_expiry(uri: str, now: float) -> float:
    """Extract Azure SAS 'se' expiry epoch minus 60s safety buffer (max 50m, fallback 5m)."""
    try:
        se_list = parse_qs(urlparse(uri).query).get("se")
        if se_list and se_list[0]:
            se_str = se_list[0].replace("Z", "+00:00")
            se_dt = datetime.fromisoformat(se_str)
            if se_dt.tzinfo is None:
                se_dt = se_dt.replace(tzinfo=timezone.utc)
            return min(se_dt.timestamp() - 60.0, now + 3000.0)
    except Exception as err:
        _LOGGER.debug("Failed to parse SAS expiry from URL: %s", err)
    return now + 300.0


def format_zenbi_datetime(dt: datetime) -> str:
    """Format datetime for Zenbi API with Copenhagen timezone and millisecond precision."""
    cph_tz = get_copenhagen_tz()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=cph_tz)
    else:
        dt = dt.astimezone(cph_tz)
    return dt.isoformat(timespec="milliseconds")


class ZenbiApiClient:
    """API client for Zenbi."""

    def __init__(
        self,
        username: str,
        password: str,
        unique_device_id: Optional[str] = None,
        session: Optional[aiohttp.ClientSession] = None,
        base_url: str = BASE_URL,
        user_agent: str = DEFAULT_USER_AGENT,
        token: Optional[str] = None,
        token_expiry: Optional[float] = None,
    ) -> None:
        """Initialize the API client."""
        self.username = username
        self.password = password
        self.unique_device_id = unique_device_id or generate_stable_device_id(username)
        self.base_url = base_url.rstrip("/")
        self.user_agent = user_agent

        self._session = session
        self._owns_session = session is None

        self._token: Optional[str] = token
        self._token_expiry: Optional[float] = token_expiry or (
            _decode_jwt_exp(token) if token else None
        )
        self._timeframe_id: Optional[str] = None
        self._user_id: Optional[str] = None
        self._sas_url_cache: Dict[str, Tuple[str, float]] = {}
        self._auth_lock = asyncio.Lock()

    @property
    def token(self) -> Optional[str]:
        """Return the current auth token."""
        return self._token

    @property
    def token_expiry(self) -> Optional[float]:
        """Return the current token expiry epoch timestamp."""
        return self._token_expiry

    @property
    def timeframe_id(self) -> Optional[str]:
        """Return the cached timeframe ID."""
        return self._timeframe_id

    @property
    def user_id(self) -> Optional[str]:
        """Return the authenticated user ID."""
        return self._user_id

    @property
    def session(self) -> aiohttp.ClientSession:
        """Return the active ClientSession."""
        return self._get_session()

    def _get_session(self) -> aiohttp.ClientSession:
        """Get active ClientSession, creating one if owned and closed."""
        if self._session is None or self._session.closed:
            if not self._owns_session:
                _LOGGER.warning(
                    "Shared aiohttp session was closed unexpectedly. Creating a new owned session."
                )
            self._session = aiohttp.ClientSession()
            self._owns_session = True
        return self._session

    def is_token_expired(self, buffer_seconds: int = 60) -> bool:
        """Check if current token is missing or expired."""
        if not self._token or self._token_expiry is None:
            return True
        return time.time() >= (self._token_expiry - buffer_seconds)

    async def authenticate(self, failed_token: Optional[str] = None) -> ZenbiAuthResponse:
        """Authenticate with Zenbi API and retrieve JWT token."""
        async with self._auth_lock:
            # Invalidate only if the active token matches the one that failed with 401
            if failed_token is not None and self._token == failed_token:
                self._token = None
                self._token_expiry = None

            # Recheck token under lock to avoid racing refreshes
            if not self.is_token_expired():
                return ZenbiAuthResponse(
                    user_id=self._user_id or "",
                    token=self._token or "",
                )

            url = f"{self.base_url}{ENDPOINT_AUTHENTICATE}"
            payload = {
                "username": self.username,
                "password": self.password,
                "twoFactorType": TWO_FACTOR_NULL_GUID,
                "uniqueDeviceId": self.unique_device_id,
            }
            headers = {
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": self.user_agent,
            }

            session = self._get_session()
            timeout = aiohttp.ClientTimeout(total=HTTP_REQUEST_TIMEOUT_SECONDS)
            try:
                async with session.post(
                    url, json=payload, headers=headers, timeout=timeout
                ) as response:
                    if response.status in (401, 403):
                        error_text = await response.text()
                        _LOGGER.warning(
                            "Authentication failed (HTTP %s): %s",
                            response.status,
                            error_text,
                        )
                        raise ZenbiAuthError(
                            f"Invalid credentials or access denied: HTTP {response.status}"
                        )

                    if response.status != 200:
                        error_text = await response.text()
                        _LOGGER.error(
                            "Auth request failed (HTTP %s): %s",
                            response.status,
                            error_text,
                        )
                        raise ZenbiApiError(
                            f"Authentication failed with status {response.status}: {error_text}"
                        )

                    data = await response.json()
            except aiohttp.ClientError as err:
                _LOGGER.error("Connection error during authentication: %s", err)
                raise ZenbiConnectionError(f"Failed to connect to Zenbi API: {err}") from err

            auth_response = ZenbiAuthResponse.from_dict(data)
            if not auth_response.token:
                raise ZenbiAuthError("Response did not contain an authentication token")

            self._token = auth_response.token
            self._user_id = auth_response.user_id
            self._token_expiry = _decode_jwt_exp(self._token)
            _LOGGER.debug(
                "Authenticated successfully for user %s (expiry: %s)",
                self._user_id,
                datetime.fromtimestamp(self._token_expiry, tz=timezone.utc).isoformat()
                if self._token_expiry
                else "unknown",
            )
            return auth_response

    async def _request(
        self,
        method: str,
        endpoint: str,
        params: Optional[Dict[str, Any]] = None,
        json_data: Optional[Any] = None,
        retry_on_401: bool = True,
    ) -> Any:
        """Make an authenticated HTTP request to Zenbi."""
        if self.is_token_expired():
            await self.authenticate()

        used_token = self._token
        url = f"{self.base_url}{endpoint}"
        headers = {
            "Authorization": f"Bearer {used_token}",
            "Accept": "application/json",
            "User-Agent": self.user_agent,
        }
        if json_data is not None:
            headers["Content-Type"] = "application/json"

        session = self._get_session()
        timeout = aiohttp.ClientTimeout(total=HTTP_REQUEST_TIMEOUT_SECONDS)
        try:
            async with session.request(
                method=method,
                url=url,
                params=params,
                json=json_data,
                headers=headers,
                timeout=timeout,
            ) as response:
                if response.status == 401 and retry_on_401:
                    _LOGGER.info("Token expired during request (HTTP 401), re-authenticating...")
                    await self.authenticate(failed_token=used_token)
                    return await self._request(
                        method=method,
                        endpoint=endpoint,
                        params=params,
                        json_data=json_data,
                        retry_on_401=False,
                    )

                if response.status in (401, 403):
                    raise ZenbiAuthError(f"Unauthorized or forbidden: HTTP {response.status}")

                if response.status not in (200, 201, 204):
                    text = await response.text()
                    raise ZenbiApiError(
                        f"API request to {endpoint} returned status {response.status}: {text}"
                    )

                if response.status == 204:
                    return None

                return await response.json()
        except aiohttp.ClientError as err:
            raise ZenbiConnectionError(f"Network error while requesting {endpoint}: {err}") from err

    async def get_global_data(self) -> ZenbiGlobalData:
        """Fetch global bootstrap data and extract session context."""
        data = await self._request("GET", ENDPOINT_GLOBALDATA)
        global_data = ZenbiGlobalData.from_dict(data or {})
        if global_data.timeframe_id:
            self._timeframe_id = global_data.timeframe_id
            _LOGGER.debug("Cached timeframeId: %s", self._timeframe_id)
        return global_data

    async def get_calendar_items(
        self, start_dt: datetime, end_dt: datetime
    ) -> List[ZenbiCalendarItem]:
        """Fetch timed calendar schedule items for a given date range."""
        params = {
            "start": format_zenbi_datetime(start_dt),
            "end": format_zenbi_datetime(end_dt),
        }
        data = await self._request("GET", ENDPOINT_CALENDAR_ITEMS, params=params)

        if not data:
            return []

        # Handle list vs wrapped object responses
        items_raw: List[Dict[str, Any]] = []
        if isinstance(data, list):
            items_raw = data
        elif isinstance(data, dict):
            for key in ("items", "calendarItems", "data", "calendarItemList"):
                if isinstance(data.get(key), list):
                    items_raw = data[key]
                    break

        return [ZenbiCalendarItem.from_dict(item) for item in items_raw]

    async def get_planning_labels(
        self, timeframe_id: Optional[str] = None
    ) -> List[ZenbiPlanningLabel]:
        """Fetch all-day labels from the planning module."""
        tf_id = timeframe_id or self._timeframe_id
        if not tf_id:
            # Try fetching global data to get timeframe_id
            global_data = await self.get_global_data()
            tf_id = global_data.timeframe_id

        params: Dict[str, str] = {}
        if tf_id:
            params["timeframeId"] = tf_id

        data = await self._request("GET", ENDPOINT_PLANNING_LABELS, params=params)

        if not data:
            return []

        labels_raw: List[Dict[str, Any]] = []
        label_types: List[Dict[str, Any]] = []
        if isinstance(data, list):
            labels_raw = data
        elif isinstance(data, dict):
            if isinstance(data.get("labelTypes"), list):
                label_types = data["labelTypes"]
            for key in ("labels", "data", "items", "labelList"):
                if isinstance(data.get(key), list):
                    labels_raw = data[key]
                    break

        type_map = {lt.get("id"): lt for lt in label_types if isinstance(lt, dict) and "id" in lt}

        parsed_labels: List[ZenbiPlanningLabel] = []
        for lbl in labels_raw:
            if not isinstance(lbl, dict):
                continue
            lbl_copy = dict(lbl)
            lt_id = lbl_copy.get("labelTypeId") or lbl_copy.get("label_type_id")
            if lt_id and lt_id in type_map:
                type_info = type_map[lt_id]
                if not lbl_copy.get("color") and type_info.get("color"):
                    lbl_copy["color"] = type_info["color"]
                if (
                    not lbl_copy.get("description")
                    and type_info.get("title")
                    and type_info.get("title") != lbl_copy.get("title")
                ):
                    lbl_copy["description"] = type_info["title"]
            parsed_labels.append(ZenbiPlanningLabel.from_dict(lbl_copy))

        return parsed_labels

    async def get_homework(self, start_dt: datetime, end_dt: datetime) -> List[ZenbiHomework]:
        """Fetch homework items for a given date range."""
        params = {
            "start": format_zenbi_datetime(start_dt),
            "end": format_zenbi_datetime(end_dt),
        }
        data = await self._request("GET", ENDPOINT_HOMEWORKS, params=params)

        if not data:
            return []

        items_raw: List[Dict[str, Any]] = []
        if isinstance(data, list):
            items_raw = data
        elif isinstance(data, dict):
            for key in ("items", "homeworks", "data", "homeworkList"):
                if isinstance(data.get(key), list):
                    items_raw = data[key]
                    break

        return [ZenbiHomework.from_dict(item) for item in items_raw]

    async def get_weekly_schedules(
        self, start_dt: datetime, end_dt: datetime
    ) -> List[ZenbiWeeklySchedule]:
        """Fetch weekly schedules / messages for a given date range."""
        params = {
            "start": format_zenbi_datetime(start_dt),
            "end": format_zenbi_datetime(end_dt),
        }
        data = await self._request("GET", ENDPOINT_WEEKLY_SCHEDULES, params=params)

        if not data:
            return []

        items_raw: List[Dict[str, Any]] = []
        if isinstance(data, list):
            items_raw = data
        elif isinstance(data, dict):
            for key in ("items", "schedules", "weeklySchedules", "data"):
                if isinstance(data.get(key), list):
                    items_raw = data[key]
                    break

        return [ZenbiWeeklySchedule.from_dict(item) for item in items_raw]

    def invalidate_file_download_url(self, file_id: str) -> None:
        """Remove a cached SAS download URL for the given file ID."""
        if file_id:
            self._sas_url_cache.pop(file_id, None)

    async def get_weekly_schedule_file_download_url(
        self, file_id: str, force_refresh: bool = False
    ) -> str:
        """Fetch fresh Azure Blob SAS download URL for an attachment file with in-memory caching."""
        if not file_id:
            raise ZenbiApiError("Missing file ID")

        now = time.time()
        if force_refresh:
            self._sas_url_cache.pop(file_id, None)
        elif file_id in self._sas_url_cache:
            cached_url, expiry = self._sas_url_cache[file_id]
            if now < expiry:
                return cached_url
            self._sas_url_cache.pop(file_id, None)

        data = await self._request(
            "GET",
            ENDPOINT_WEEKLY_SCHEDULE_FILE_DOWNLOAD,
            params={"id": file_id},
        )
        if not isinstance(data, dict) or not data.get("uri"):
            raise ZenbiApiError(f"No download URI returned for file ID {file_id}")

        uri = str(data["uri"])
        cache_expiry = _parse_sas_expiry(uri, now)
        # Prune expired entries and enforce bounded cache size
        expired_keys = [k for k, (_, exp) in self._sas_url_cache.items() if now >= exp]
        for k in expired_keys:
            self._sas_url_cache.pop(k, None)
        if len(self._sas_url_cache) >= SAS_URL_CACHE_MAX_ENTRIES:
            oldest_key = min(self._sas_url_cache, key=lambda k: self._sas_url_cache[k][1])
            self._sas_url_cache.pop(oldest_key, None)

        if cache_expiry > now:
            self._sas_url_cache[file_id] = (uri, cache_expiry)
        return uri

    async def close(self) -> None:
        """Close client session if owned by this client."""
        self._sas_url_cache.clear()
        if self._owns_session and self._session and not self._session.closed:
            await self._session.close()
