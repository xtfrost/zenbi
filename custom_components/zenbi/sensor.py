"""Sensor platform for the Zenbi integration."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import html
import logging
from typing import Any, Dict, List, Optional, Tuple, Union

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .api.models import ZenbiStudent
from .const import DOMAIN
from .coordinator import ZenbiCalendarDataUpdateCoordinator, ZenbiWeeklySchedule
from .entity import ZenbiEntity
from .utils import (
    build_attachment_metadata,
    build_file_proxy_url,
    format_attachment_display_name,
    is_image_file,
    is_image_filename,
)

_LOGGER = logging.getLogger(__name__)

__all__ = [
    "ZenbiLastSyncedSensor",
    "ZenbiNextWeeklyPlanSensor",
    "ZenbiWeeklyPlanBaseSensor",
    "ZenbiWeeklyPlanSensor",
    "async_setup_entry",
    "format_attachment_display_name",
    "is_image_file",
    "is_image_filename",
]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Zenbi sensor entities based on a config entry."""
    coordinator: ZenbiCalendarDataUpdateCoordinator = (
        getattr(entry, "runtime_data", None) or hass.data[DOMAIN][entry.entry_id]
    )

    entities: List[SensorEntity] = []
    students = coordinator.data.students if coordinator.data else []

    if students:
        for student in students:
            entities.append(ZenbiWeeklyPlanSensor(coordinator, entry, student=student))
            entities.append(ZenbiNextWeeklyPlanSensor(coordinator, entry, student=student))
    else:
        entities.append(ZenbiWeeklyPlanSensor(coordinator, entry, student=None))
        entities.append(ZenbiNextWeeklyPlanSensor(coordinator, entry, student=None))

    # Diagnostic sync status timestamp sensor on the primary school/integration device
    entities.append(ZenbiLastSyncedSensor(coordinator, entry))

    async_add_entities(entities)


class ZenbiLastSyncedSensor(ZenbiEntity, SensorEntity):
    """Diagnostic sensor exposing the timestamp of the last successful synchronization with Zenbi."""

    _attr_translation_key = "last_synced"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        coordinator: ZenbiCalendarDataUpdateCoordinator,
        entry: ConfigEntry,
    ) -> None:
        """Initialize the last synced diagnostic sensor."""
        super().__init__(coordinator, entry, student=None)
        self._attr_unique_id = f"{entry.entry_id}_last_synced"

    @property
    def native_value(self) -> Optional[datetime]:
        """Return the timestamp of the last successful synchronization."""
        return self.coordinator.last_sync_success

    @property
    def extra_state_attributes(self) -> Dict[str, Any]:
        """Return diagnostic sync details and rolling window metadata."""
        attrs: Dict[str, Any] = {
            "last_status": self.coordinator.last_sync_status,
            "last_error": self.coordinator.last_error,
            "consecutive_failures": self.coordinator.consecutive_failures,
        }
        if self.coordinator.data:
            if self.coordinator.data.window_start:
                attrs["rolling_window_start"] = self.coordinator.data.window_start.isoformat()
            if self.coordinator.data.window_end:
                attrs["rolling_window_end"] = self.coordinator.data.window_end.isoformat()
        return attrs


class ZenbiWeeklyPlanBaseSensor(ZenbiEntity, SensorEntity):
    """Base class for Zenbi weekly plan sensors."""

    _unrecorded_attributes = frozenset({"content", "files"})

    def __init__(
        self,
        coordinator: ZenbiCalendarDataUpdateCoordinator,
        entry: ConfigEntry,
        student_name: Optional[Union[ZenbiStudent, str]] = None,
        student: Optional[ZenbiStudent] = None,
    ) -> None:
        """Initialize the weekly plan base sensor."""
        target_student = student if student is not None else student_name
        super().__init__(coordinator, entry, student=target_student)

    @staticmethod
    def _get_dates(
        schedule: ZenbiWeeklySchedule,
    ) -> tuple[Optional[date], Optional[date]]:
        """Extract start and end date from a weekly schedule."""
        start_d: Optional[date] = None
        end_d: Optional[date] = None

        if schedule.start_dt:
            start_d = schedule.start_dt.date()
        elif schedule.start:
            p = dt_util.parse_datetime(schedule.start)
            start_d = p.date() if p else dt_util.parse_date(schedule.start)

        if schedule.end_dt:
            # If end time is midnight (00:00:00), the week ended as this day began (exclusive boundary).
            # Subtract 1 second so the effective inclusive end date is Sunday, not Monday.
            if (
                schedule.end_dt.hour == 0
                and schedule.end_dt.minute == 0
                and schedule.end_dt.second == 0
            ):
                end_d = (schedule.end_dt - timedelta(seconds=1)).date()
            else:
                end_d = schedule.end_dt.date()
        elif schedule.end:
            p = dt_util.parse_datetime(schedule.end)
            if p:
                if p.hour == 0 and p.minute == 0 and p.second == 0:
                    end_d = (p - timedelta(seconds=1)).date()
                else:
                    end_d = p.date()
            else:
                end_d = dt_util.parse_date(schedule.end)

        return start_d, end_d

    def _get_active_and_next_groups(
        self,
    ) -> tuple[List[ZenbiWeeklySchedule], List[ZenbiWeeklySchedule]]:
        """Return student-scoped schedules grouped into the active week and next week."""
        schedules = self.coordinator.get_student_weekly_schedules(self._student)
        if not schedules:
            return [], []

        def _sort_key(s: ZenbiWeeklySchedule) -> datetime:
            if s.start_dt:
                return s.start_dt
            try:
                parsed = dt_util.parse_datetime(s.start)
                if parsed:
                    return parsed
            except Exception:
                pass
            return datetime.min.replace(tzinfo=dt_util.now().tzinfo)

        schedules.sort(key=_sort_key)

        now = dt_util.now()
        today = now.date()

        # 1. Identify active week window
        active_window_start: Optional[date] = None

        covering_windows: List[Tuple[date, date]] = []
        for s in schedules:
            start_d, end_d = self._get_dates(s)
            if start_d and end_d and start_d <= today <= end_d:
                covering_windows.append((start_d, end_d))

        if covering_windows:
            covering_windows.sort(key=lambda w: w[0])
            active_window_start, _ = covering_windows[-1]

        # If no schedule strictly covers today, pick the earliest upcoming
        if not active_window_start:
            for s in schedules:
                start_d, _ = self._get_dates(s)
                if start_d and start_d >= today:
                    active_window_start = start_d
                    break

        # Fallback to latest schedule if all are in the past
        if not active_window_start and schedules:
            active_window_start, _ = self._get_dates(schedules[-1])

        active_schedules: List[ZenbiWeeklySchedule] = []
        next_schedules: List[ZenbiWeeklySchedule] = []
        next_window_start: Optional[date] = None

        for s in schedules:
            start_d, _ = self._get_dates(s)
            if active_window_start and start_d == active_window_start:
                active_schedules.append(s)
            elif active_window_start and start_d and start_d > active_window_start:
                if next_window_start is None:
                    next_window_start = start_d
                if start_d == next_window_start:
                    next_schedules.append(s)

        return active_schedules, next_schedules

    @classmethod
    def _partition_attachments(
        cls,
        schedules: List[ZenbiWeeklySchedule],
        entry_id: Optional[str] = None,
        secret: Optional[str] = None,
    ) -> Tuple[List[str], List[str]]:
        """Partition unique schedule attachments into escaped inline image HTML and document links."""
        seen_keys = set()
        images: List[str] = []
        documents: List[str] = []

        for s in schedules:
            if not s.files:
                continue
            for f in s.files:
                if not isinstance(f, dict):
                    continue
                file_id = f.get("id") or f.get("fileId")
                name = f.get("name") or f.get("title") or "Vedhæftet fil"
                key = file_id or name
                if key in seen_keys:
                    continue
                seen_keys.add(key)

                url = (
                    build_file_proxy_url(entry_id, str(file_id), secret=secret)
                    if file_id and entry_id
                    else ""
                )
                is_img = is_image_file(f, name)
                display_name = format_attachment_display_name(f, is_image=is_img)
                safe_name = html.escape(display_name, quote=True)
                safe_url = html.escape(url, quote=True)

                if is_img and url:
                    view_url = f"{url}&view=1" if "?" in url else f"{url}?view=1"
                    safe_view_url = html.escape(view_url, quote=True)
                    img_html = (
                        f'<a href="{safe_view_url}" target="_blank" title="{safe_name}">'
                        f'<img src="{safe_url}" alt="{safe_name}" '
                        f'style="max-width: 100%; border-radius: 8px; margin-top: 8px;" />'
                        f"</a>"
                    )
                    images.append(img_html)
                elif url:
                    documents.append(
                        f'<a href="{safe_url}" target="_blank" download>{safe_name}</a>'
                    )
                else:
                    documents.append(safe_name)

        return images, documents

    @classmethod
    def _format_attachment_links(
        cls,
        schedules: List[ZenbiWeeklySchedule],
        entry_id: Optional[str] = None,
        secret: Optional[str] = None,
    ) -> List[str]:
        """Format links for unique files across schedules (for backwards compatibility)."""
        images, documents = cls._partition_attachments(schedules, entry_id, secret=secret)
        return images + documents

    @classmethod
    def _format_plan_text(
        cls,
        schedules: List[ZenbiWeeklySchedule],
        entry_id: Optional[str] = None,
        secret: Optional[str] = None,
    ) -> str:
        """Format plan text, merging multiple messages, rendering images inline and documents under downloads."""
        with_desc = [s for s in schedules if s.description and s.description.strip()]
        images, documents = cls._partition_attachments(schedules, entry_id, secret=secret)

        main_text = ""
        if len(with_desc) == 1:
            main_text = with_desc[0].description.strip()
        elif len(with_desc) > 1:
            sections: List[str] = []
            for s in with_desc:
                title = s.title or "Ugeplan"
                sections.append(f"# {title}\n\n{s.description.strip()}")
            main_text = "\n\n---\n\n".join(sections)

        parts: List[str] = []
        if main_text:
            parts.append(main_text)

        if images:
            parts.append("\n\n".join(images))

        if documents:
            doc_list = "\n".join(f"- {doc}" for doc in documents)
            if main_text or images:
                parts.append(f"### Vedhæftede filer\n{doc_list}")
            else:
                parts.append(f"*Vedhæftede filer til denne uge:*\n{doc_list}")

        return "\n\n".join(parts)

    @classmethod
    def _extract_files_metadata(
        cls,
        schedules: List[ZenbiWeeklySchedule],
        entry_id: Optional[str] = None,
        secret: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Extract deduplicated structured metadata dicts for all attachments in the schedules."""
        all_files = [f for s in schedules if s.files for f in s.files]
        return build_attachment_metadata(all_files, entry_id=entry_id, secret=secret)


class ZenbiWeeklyPlanSensor(ZenbiWeeklyPlanBaseSensor):
    """Sensor exposing the current active week's plan count and content."""

    _attr_translation_key = "weekly_plan"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "messages"

    def __init__(
        self,
        coordinator: ZenbiCalendarDataUpdateCoordinator,
        entry: ConfigEntry,
        student_name: Optional[Union[ZenbiStudent, str]] = None,
        student: Optional[ZenbiStudent] = None,
    ) -> None:
        """Initialize the current weekly plan sensor."""
        super().__init__(coordinator, entry, student_name=student_name, student=student)
        if self._student is not None:
            self._attr_unique_id = f"{entry.entry_id}_{self._student.id}_weekly_plan"
        else:
            self._attr_unique_id = f"{entry.entry_id}_weekly_plan"

    @property
    def native_value(self) -> int:
        """Return the count of messages/schedules in the active week."""
        active_schedules, _ = self._get_active_and_next_groups()
        return len(active_schedules)

    @property
    def extra_state_attributes(self) -> Dict[str, Any]:
        """Return extra state attributes containing Markdown content and metadata."""
        active_schedules, _ = self._get_active_and_next_groups()
        if not active_schedules:
            return {
                "content": None,
                "title": None,
                "start_date": None,
                "end_date": None,
                "files": [],
            }

        with_desc = [s for s in active_schedules if s.description and s.description.strip()]
        primary = with_desc[0] if with_desc else active_schedules[0]
        secret = self.coordinator.file_proxy_secret

        return {
            "content": self._format_plan_text(active_schedules, self.entry.entry_id, secret=secret),
            "title": primary.title,
            "start_date": primary.start,
            "end_date": primary.end,
            "files": self._extract_files_metadata(
                active_schedules, self.entry.entry_id, secret=secret
            ),
        }


class ZenbiNextWeeklyPlanSensor(ZenbiWeeklyPlanBaseSensor):
    """Sensor exposing next week's plan count and content."""

    _attr_translation_key = "next_weekly_plan"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "messages"

    def __init__(
        self,
        coordinator: ZenbiCalendarDataUpdateCoordinator,
        entry: ConfigEntry,
        student_name: Optional[Union[ZenbiStudent, str]] = None,
        student: Optional[ZenbiStudent] = None,
    ) -> None:
        """Initialize the next weekly plan sensor."""
        super().__init__(coordinator, entry, student_name=student_name, student=student)
        if self._student is not None:
            self._attr_unique_id = f"{entry.entry_id}_{self._student.id}_next_weekly_plan"
        else:
            self._attr_unique_id = f"{entry.entry_id}_next_weekly_plan"

    @property
    def native_value(self) -> int:
        """Return the count of messages/schedules in next week's plan."""
        _, next_schedules = self._get_active_and_next_groups()
        return len(next_schedules)

    @property
    def extra_state_attributes(self) -> Dict[str, Any]:
        """Return extra state attributes containing Markdown content and metadata for next week."""
        _, next_schedules = self._get_active_and_next_groups()
        if not next_schedules:
            return {
                "content": None,
                "title": None,
                "start_date": None,
                "end_date": None,
                "files": [],
            }

        with_desc = [s for s in next_schedules if s.description and s.description.strip()]
        primary = with_desc[0] if with_desc else next_schedules[0]
        secret = self.coordinator.file_proxy_secret

        return {
            "content": self._format_plan_text(next_schedules, self.entry.entry_id, secret=secret),
            "title": primary.title,
            "start_date": primary.start,
            "end_date": primary.end,
            "files": self._extract_files_metadata(
                next_schedules, self.entry.entry_id, secret=secret
            ),
        }
