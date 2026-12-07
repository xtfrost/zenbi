"""DataUpdateCoordinator for the Zenbi integration."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import logging
import secrets
import time
from typing import Any, Dict, List, Optional, Set, Tuple, Union

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api.client import ZenbiApiClient, get_copenhagen_tz
from .api.exceptions import ZenbiApiError, ZenbiAuthError, ZenbiConnectionError
from .api.models import (
    ZenbiCalendarItem,
    ZenbiGlobalData,
    ZenbiHomework,
    ZenbiPlanningLabel,
    ZenbiStudent,
    ZenbiWeeklySchedule,
    extract_student_names,
)
from .const import (
    CONF_CALENDAR_SYNC_INTERVAL_HOURS,
    CONF_FILE_PROXY_SECRET,
    DEFAULT_CALENDAR_SYNC_INTERVAL_HOURS,
    DOMAIN,
    ON_DEMAND_CACHE_MAX_ENTRIES,
    ON_DEMAND_CACHE_TTL_SECONDS,
    STORAGE_KEY_TODO,
    STORAGE_VERSION,
    slugify_name,
)
from .utils import build_file_proxy_url, verify_file_token

_LOGGER = logging.getLogger(__name__)


def _ensure_aware_copenhagen(dt: datetime) -> datetime:
    """Attach Copenhagen timezone to naive datetimes without shifting clock time."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=get_copenhagen_tz())
    return dt


def calculate_rolling_window(
    now: Optional[datetime] = None,
) -> Tuple[datetime, datetime]:
    """Calculate rolling window covering 2 full weeks (Monday 00:00:00 to Monday 00:00:00 14 days later)."""
    if now is None:
        now = dt_util.now()

    cph_tz = get_copenhagen_tz()
    if now.tzinfo is None:
        now = now.replace(tzinfo=cph_tz)
    else:
        now = now.astimezone(cph_tz)

    start_of_week = (now - timedelta(days=now.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    # End of rolling window is 14 days later (Monday 00:00:00 of the 3rd week)
    end_of_window = (start_of_week + timedelta(days=14)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return start_of_week, end_of_window


@dataclass
class ZenbiCalendarData:
    """Class to hold Zenbi calendar and planning cached data."""

    calendar_items: List[ZenbiCalendarItem] = field(default_factory=list)
    planning_labels: List[ZenbiPlanningLabel] = field(default_factory=list)
    homeworks: List[ZenbiHomework] = field(default_factory=list)
    weekly_schedules: List[ZenbiWeeklySchedule] = field(default_factory=list)
    students: List[Any] = field(default_factory=list)
    last_synced: Optional[datetime] = None
    window_start: Optional[datetime] = None
    window_end: Optional[datetime] = None

    def __post_init__(self) -> None:
        """Normalize legacy string student entries into ZenbiStudent objects."""
        normalized: List[ZenbiStudent] = []
        for s in self.students:
            if isinstance(s, ZenbiStudent):
                normalized.append(s)
            elif isinstance(s, str) and s.strip():
                clean = s.strip()
                normalized.append(ZenbiStudent(id=slugify_name(clean), name=clean))
        self.students = normalized

    @property
    def student_names(self) -> List[str]:
        """Return display names of all discovered students."""
        return [s.name for s in self.students]


class ZenbiCalendarDataUpdateCoordinator(DataUpdateCoordinator[ZenbiCalendarData]):
    """Coordinator to manage rolling window fetching of Zenbi calendar and planning data."""

    def __init__(
        self,
        hass: HomeAssistant,
        client: ZenbiApiClient,
        entry: ConfigEntry,
    ) -> None:
        """Initialize the coordinator."""
        interval_hours = entry.options.get(
            CONF_CALENDAR_SYNC_INTERVAL_HOURS,
            entry.data.get(CONF_CALENDAR_SYNC_INTERVAL_HOURS, DEFAULT_CALENDAR_SYNC_INTERVAL_HOURS),
        )
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{entry.entry_id}",
            update_interval=timedelta(hours=interval_hours),
        )
        self.client = client
        self.entry = entry
        self.last_sync_success: Optional[datetime] = None
        self.last_sync_status: str = "unknown"
        self.last_error: Optional[str] = None
        self.consecutive_failures: int = 0
        self._on_demand_cache: Dict[str, Tuple[float, List[ZenbiCalendarItem]]] = {}
        self._file_proxy_secret: str = entry.data.get(
            CONF_FILE_PROXY_SECRET
        ) or secrets.token_urlsafe(32)
        self.todo_store: Optional[Store] = (
            Store(hass, STORAGE_VERSION, STORAGE_KEY_TODO.format(entry_id=entry.entry_id))
            if hass
            else None
        )
        self.todo_store_lock = asyncio.Lock()
        self._known_student_ids: Optional[Set[str]] = None
        self._cached_global_data: Optional[ZenbiGlobalData] = None

    @property
    def file_proxy_secret(self) -> str:
        """Return the per-entry HMAC secret for signing file proxy URLs."""
        return self._file_proxy_secret

    def build_file_url(self, file_id: str) -> str:
        """Return a signed relative proxy URL for the given file ID."""
        return build_file_proxy_url(self.entry.entry_id, file_id, secret=self._file_proxy_secret)

    def verify_file_token(self, file_id: str, token: Optional[str]) -> bool:
        """Verify an HMAC access token for a file download request."""
        return verify_file_token(self._file_proxy_secret, self.entry.entry_id, file_id, token)

    def get_known_file_metadata(self, file_id: str) -> Optional[Dict[str, Any]]:
        """Return attachment metadata dict if file_id belongs to current coordinator data."""
        if not file_id or not self.data:
            return None
        fid_str = str(file_id)

        def _find_file(files: Any) -> Optional[Dict[str, Any]]:
            if not files:
                return None
            for f in files:
                if isinstance(f, dict):
                    candidate = f.get("id") or f.get("fileId")
                    if candidate is not None and str(candidate) == fid_str:
                        return f
            return None

        for ws in self.data.weekly_schedules:
            match = _find_file(getattr(ws, "files", None))
            if match is not None:
                return match
        for hw in self.data.homeworks:
            match = _find_file(getattr(hw, "files", None))
            if match is not None:
                return match
        for item in self.data.calendar_items:
            for hw in getattr(item, "homework", None) or []:
                match = _find_file(getattr(hw, "files", None))
                if match is not None:
                    return match
        return None

    def is_known_file_id(self, file_id: str) -> bool:
        """Check whether file_id belongs to an attachment in current coordinator data."""
        return self.get_known_file_metadata(file_id) is not None

    def set_known_student_ids(self, student_ids: Set[str]) -> None:
        """Record the set of student IDs provisioned during setup."""
        self._known_student_ids = set(student_ids)

    async def async_migrate_todo_storage(self, student_id: str) -> None:
        """Migrate legacy flat/default todo storage entries into a student-scoped dict key."""
        if not self.todo_store or not student_id:
            return
        try:
            async with self.todo_store_lock:
                data = await self.todo_store.async_load()
                if not isinstance(data, dict):
                    return
                raw_completed = data.get("completed_ids")
                if isinstance(raw_completed, list):
                    await self.todo_store.async_save(
                        {"completed_ids": {student_id: list(raw_completed)}}
                    )
                elif isinstance(raw_completed, dict) and "__default__" in raw_completed:
                    if student_id not in raw_completed:
                        updated = dict(raw_completed)
                        updated[student_id] = list(updated.pop("__default__", []))
                        await self.todo_store.async_save({"completed_ids": updated})
        except Exception as err:
            _LOGGER.warning("Error migrating Zenbi todo storage for %s: %s", student_id, err)

    async def async_shutdown(self) -> None:
        """Cancel background update tasks and shut down coordinator."""
        _LOGGER.debug("Shutting down Zenbi coordinator for %s", self.name)
        self._on_demand_cache.clear()
        if hasattr(DataUpdateCoordinator, "async_shutdown"):
            await super().async_shutdown()

    async def _async_update_data(self) -> ZenbiCalendarData:
        """Fetch data from Zenbi API for rolling two-week window concurrently."""
        try:
            now = dt_util.now()
            start_dt, end_dt = calculate_rolling_window(now)
            _LOGGER.debug(
                "Fetching Zenbi calendar window from %s to %s concurrently",
                start_dt.isoformat(),
                end_dt.isoformat(),
            )

            # Refresh global data first so timeframe_id and student relations are resolved
            global_data: Optional[ZenbiGlobalData] = self._cached_global_data
            try:
                global_data = await self.client.get_global_data()
                self._cached_global_data = global_data
            except ZenbiAuthError as err:
                raise ConfigEntryAuthFailed(f"Zenbi credentials are invalid: {err}") from err
            except Exception as err:
                _LOGGER.warning("Failed to refresh Zenbi globaldata: %s", err)

            # Run all 4 endpoint queries concurrently
            results = await asyncio.gather(
                self.client.get_calendar_items(start_dt, end_dt),
                self.client.get_homework(start_dt, end_dt),
                self.client.get_weekly_schedules(start_dt, end_dt),
                self.client.get_planning_labels(),
                return_exceptions=True,
            )

            calendar_res, homework_res, weekly_res, planning_res = results

            # Critical endpoint: calendar items
            if isinstance(calendar_res, Exception):
                if isinstance(calendar_res, ZenbiAuthError):
                    raise ConfigEntryAuthFailed(
                        f"Zenbi credentials are invalid: {calendar_res}"
                    ) from calendar_res
                if isinstance(calendar_res, ZenbiConnectionError):
                    raise UpdateFailed(
                        f"Connection error to Zenbi API: {calendar_res}"
                    ) from calendar_res
                if isinstance(calendar_res, ZenbiApiError):
                    raise UpdateFailed(f"Zenbi API error: {calendar_res}") from calendar_res
                _LOGGER.error(
                    "Unexpected error fetching Zenbi calendar data: %s",
                    calendar_res,
                    exc_info=calendar_res,
                )
                raise UpdateFailed(f"Unexpected error: {calendar_res}") from calendar_res

            calendar_items: List[ZenbiCalendarItem] = calendar_res or []

            # Non-critical endpoints with fallback to empty list
            if isinstance(homework_res, Exception):
                if isinstance(homework_res, ZenbiAuthError):
                    raise ConfigEntryAuthFailed(
                        f"Zenbi credentials are invalid: {homework_res}"
                    ) from homework_res
                _LOGGER.warning("Failed to fetch Zenbi homework: %s", homework_res)
                homeworks: List[ZenbiHomework] = []
            else:
                homeworks = homework_res or []

            if isinstance(weekly_res, Exception):
                if isinstance(weekly_res, ZenbiAuthError):
                    raise ConfigEntryAuthFailed(
                        f"Zenbi credentials are invalid: {weekly_res}"
                    ) from weekly_res
                _LOGGER.warning("Failed to fetch Zenbi weekly schedules: %s", weekly_res)
                weekly_schedules: List[ZenbiWeeklySchedule] = []
            else:
                weekly_schedules = weekly_res or []

            if isinstance(planning_res, Exception):
                if isinstance(planning_res, ZenbiAuthError):
                    raise ConfigEntryAuthFailed(
                        f"Zenbi credentials are invalid: {planning_res}"
                    ) from planning_res
                _LOGGER.warning("Failed to fetch Zenbi planning labels: %s", planning_res)
                planning_labels: List[ZenbiPlanningLabel] = []
            else:
                planning_labels = planning_res or []

            # Associate homework items with their calendar entries
            if homeworks and calendar_items:
                hw_by_calendar_id: Dict[str, List[ZenbiHomework]] = {}
                for hw in homeworks:
                    if hw.calendar_item_id:
                        hw_by_calendar_id.setdefault(hw.calendar_item_id, []).append(hw)

                for item in calendar_items:
                    if item.id in hw_by_calendar_id:
                        item.homework = hw_by_calendar_id[item.id]

            # Prefer authoritative student graph from globaldata; fall back to legacy name extraction
            students: List[ZenbiStudent] = []
            if global_data and global_data.students:
                students = list(global_data.students)
            else:
                legacy_names = extract_student_names(calendar_items)
                students = [ZenbiStudent(id=slugify_name(n), name=n) for n in legacy_names]

            data = ZenbiCalendarData(
                calendar_items=calendar_items,
                planning_labels=planning_labels,
                homeworks=homeworks,
                weekly_schedules=weekly_schedules,
                students=students,
                last_synced=now,
                window_start=start_dt,
                window_end=end_dt,
            )

            self.last_sync_success = dt_util.utcnow()
            self.last_sync_status = "success"
            self.last_error = None
            self.consecutive_failures = 0

            # Automatically schedule reload if new students are discovered after initial setup
            if self._known_student_ids is not None:
                current_ids = {s.id for s in data.students}
                new_ids = current_ids - self._known_student_ids
                if new_ids:
                    _LOGGER.info(
                        "Discovered new Zenbi student(s) %s; scheduling config entry reload",
                        sorted(new_ids),
                    )
                    self._known_student_ids |= current_ids
                    if hasattr(self.hass, "config_entries"):
                        if hasattr(self.hass.config_entries, "async_schedule_reload"):
                            self.hass.config_entries.async_schedule_reload(self.entry.entry_id)
                        elif hasattr(self.hass, "async_create_task"):
                            self.hass.async_create_task(
                                self.hass.config_entries.async_reload(self.entry.entry_id)
                            )

            return data

        except Exception as err:
            self.last_sync_status = "failure"
            self.last_error = str(err)
            self.consecutive_failures += 1
            raise

    def _resolve_student(
        self, student: Optional[Union[ZenbiStudent, str]]
    ) -> Optional[ZenbiStudent]:
        """Resolve a ZenbiStudent or student identifier/name against cached students."""
        if student is None:
            return None
        if isinstance(student, ZenbiStudent):
            return student
        if self.data and self.data.students:
            for s in self.data.students:
                if s.id == student or s.name == student:
                    return s
        return ZenbiStudent(id=slugify_name(student), name=student)

    def _item_matches_student(self, item: ZenbiCalendarItem, student: ZenbiStudent) -> bool:
        """Return True if a calendar item belongs to the given student."""
        if student.group_ids and item.participant_ids:
            if student.matches_participant_ids(item.participant_ids):
                return True
        if student.id and item.participant_ids and student.id in item.participant_ids:
            return True
        return student.name in item.student_names

    def _item_has_any_student(self, item: ZenbiCalendarItem) -> bool:
        """Return True if a calendar item is associated with at least one known student."""
        if item.student_names:
            return True
        if self.data and self.data.students and item.participant_ids:
            return any(self._item_matches_student(item, s) for s in self.data.students)
        return False

    def get_student_calendar_items(
        self, student_name: Optional[Union[ZenbiStudent, str]] = None
    ) -> List[ZenbiCalendarItem]:
        """Return calendar items filtered by student (or unassigned items if None)."""
        if not self.data or not self.data.calendar_items:
            return []

        resolved = self._resolve_student(student_name)
        if resolved is not None:
            return [
                item
                for item in self.data.calendar_items
                if self._item_matches_student(item, resolved)
            ]

        return [item for item in self.data.calendar_items if not self._item_has_any_student(item)]

    def get_student_homeworks(
        self, student_name: Optional[Union[ZenbiStudent, str]] = None
    ) -> List[ZenbiHomework]:
        """Return homework items filtered by student via associated calendar item."""
        if not self.data or not self.data.homeworks:
            return []

        cal_by_id = {item.id: item for item in (self.data.calendar_items or [])}
        resolved = self._resolve_student(student_name)

        if resolved is not None:
            filtered: List[ZenbiHomework] = []
            for hw in self.data.homeworks:
                cal_item = cal_by_id.get(hw.calendar_item_id)
                if cal_item and self._item_matches_student(cal_item, resolved):
                    filtered.append(hw)
            return filtered

        filtered_unassigned: List[ZenbiHomework] = []
        for hw in self.data.homeworks:
            cal_item = cal_by_id.get(hw.calendar_item_id)
            if not cal_item or not self._item_has_any_student(cal_item):
                filtered_unassigned.append(hw)
        return filtered_unassigned

    def get_student_weekly_schedules(
        self, student: Optional[Union[ZenbiStudent, str]] = None
    ) -> List[ZenbiWeeklySchedule]:
        """Return weekly schedules filtered by student group/user membership."""
        if not self.data or not self.data.weekly_schedules:
            return []

        resolved = self._resolve_student(student)
        if resolved is None or not self.data.students:
            return list(self.data.weekly_schedules)

        # If students have no group_ids (legacy name-only data), avoid filtering out schedules
        if not any(s.group_ids for s in self.data.students):
            return list(self.data.weekly_schedules)

        return [
            ws
            for ws in self.data.weekly_schedules
            if not ws.participant_ids or resolved.matches_participant_ids(ws.participant_ids)
        ]

    async def async_get_calendar_items(
        self,
        start_date: datetime,
        end_date: datetime,
        student_name: Optional[Union[ZenbiStudent, str]] = None,
        unassigned_only: bool = False,
    ) -> List[ZenbiCalendarItem]:
        """Serve calendar events, querying API on-demand if range exceeds cached window."""
        start_cmp = _ensure_aware_copenhagen(start_date)
        end_cmp = _ensure_aware_copenhagen(end_date)
        items: List[ZenbiCalendarItem] = []

        # If cache is valid and requested range is within the window, filter locally
        if (
            self.data
            and self.data.window_start
            and self.data.window_end
            and start_cmp >= _ensure_aware_copenhagen(self.data.window_start)
            and end_cmp <= _ensure_aware_copenhagen(self.data.window_end)
        ):
            for item in self.data.calendar_items:
                item_start = item.start_dt
                item_end = item.end_dt
                if item_start and item_end:
                    if (
                        _ensure_aware_copenhagen(item_end) >= start_cmp
                        and _ensure_aware_copenhagen(item_start) <= end_cmp
                    ):
                        items.append(item)
                else:
                    # Keep items whose dates could not be parsed
                    items.append(item)
        else:
            # Out of rolling range -> check on-demand TTL cache
            cache_key = f"{start_cmp.isoformat()}_{end_cmp.isoformat()}"
            now_ts = time.time()
            cache_hit = False
            if cache_key in self._on_demand_cache:
                cached_time, cached_items = self._on_demand_cache[cache_key]
                if now_ts < cached_time + ON_DEMAND_CACHE_TTL_SECONDS:
                    _LOGGER.debug(
                        "Serving on-demand calendar range (%s to %s) from 2h TTL cache",
                        start_cmp.isoformat(),
                        end_cmp.isoformat(),
                    )
                    items = cached_items
                    cache_hit = True
                else:
                    self._on_demand_cache.pop(cache_key, None)

            if not cache_hit:
                _LOGGER.debug(
                    "Requested range (%s to %s) outside cached window. Fetching on demand.",
                    start_cmp.isoformat(),
                    end_cmp.isoformat(),
                )
                try:
                    items = await self.client.get_calendar_items(start_date, end_date)
                    try:
                        homeworks = await self.client.get_homework(start_date, end_date)
                        hw_by_calendar_id: Dict[str, List[ZenbiHomework]] = {}
                        for hw in homeworks:
                            if hw.calendar_item_id:
                                hw_by_calendar_id.setdefault(hw.calendar_item_id, []).append(hw)
                        for item in items:
                            if item.id in hw_by_calendar_id:
                                item.homework = hw_by_calendar_id[item.id]
                    except Exception as err:
                        _LOGGER.debug("Failed to fetch on-demand homework: %s", err)

                    # Prune expired entries and enforce max cache size
                    expired_keys = [
                        k
                        for k, (ts, _) in self._on_demand_cache.items()
                        if now_ts >= ts + ON_DEMAND_CACHE_TTL_SECONDS
                    ]
                    for k in expired_keys:
                        self._on_demand_cache.pop(k, None)
                    if len(self._on_demand_cache) >= ON_DEMAND_CACHE_MAX_ENTRIES:
                        oldest_key = min(
                            self._on_demand_cache, key=lambda k: self._on_demand_cache[k][0]
                        )
                        self._on_demand_cache.pop(oldest_key, None)

                    self._on_demand_cache[cache_key] = (now_ts, items)
                except (ZenbiApiError, ZenbiConnectionError, ZenbiAuthError) as err:
                    _LOGGER.warning(
                        "On-demand calendar fetch failed (%s to %s): %s",
                        start_cmp.isoformat(),
                        end_cmp.isoformat(),
                        err,
                    )
                    items = []
                except Exception as err:
                    _LOGGER.error(
                        "Unexpected error during on-demand calendar fetch (%s to %s): %s",
                        start_cmp.isoformat(),
                        end_cmp.isoformat(),
                        err,
                    )
                    items = []

        resolved = self._resolve_student(student_name)
        if resolved is not None:
            return [it for it in items if self._item_matches_student(it, resolved)]
        if unassigned_only:
            return [it for it in items if not self._item_has_any_student(it)]

        return items

    async def async_get_weekly_schedules(
        self, start_date: datetime, end_date: datetime
    ) -> List[ZenbiWeeklySchedule]:
        """Serve weekly schedules, querying API on-demand if range exceeds cached window."""
        start_cmp = _ensure_aware_copenhagen(start_date)
        end_cmp = _ensure_aware_copenhagen(end_date)

        if (
            self.data
            and self.data.window_start
            and self.data.window_end
            and start_cmp >= _ensure_aware_copenhagen(self.data.window_start)
            and end_cmp <= _ensure_aware_copenhagen(self.data.window_end)
        ):
            filtered: List[ZenbiWeeklySchedule] = []
            for item in self.data.weekly_schedules:
                item_start = item.start_dt
                item_end = item.end_dt
                if item_start and item_end:
                    if (
                        _ensure_aware_copenhagen(item_end) >= start_cmp
                        and _ensure_aware_copenhagen(item_start) <= end_cmp
                    ):
                        filtered.append(item)
                else:
                    # Keep items whose dates could not be parsed
                    filtered.append(item)
            return filtered

        _LOGGER.debug(
            "Weekly schedule range (%s to %s) outside cached window. Fetching on demand.",
            start_cmp.isoformat(),
            end_cmp.isoformat(),
        )
        try:
            return await self.client.get_weekly_schedules(start_date, end_date)
        except (ZenbiApiError, ZenbiConnectionError, ZenbiAuthError) as err:
            _LOGGER.warning(
                "On-demand weekly schedule fetch failed (%s to %s): %s",
                start_cmp.isoformat(),
                end_cmp.isoformat(),
                err,
            )
            return []
        except Exception as err:
            _LOGGER.error(
                "Unexpected error during on-demand weekly schedule fetch (%s to %s): %s",
                start_cmp.isoformat(),
                end_cmp.isoformat(),
                err,
            )
            return []
