"""Calendar platform for the Zenbi integration."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import logging
from typing import Any, Dict, List, Optional, Union

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .api.client import get_copenhagen_tz
from .api.models import ZenbiStudent, strip_markdown
from .const import DOMAIN
from .coordinator import ZenbiCalendarDataUpdateCoordinator, ZenbiCalendarItem
from .entity import ZenbiEntity
from .utils import build_attachment_metadata, format_attachment_display_name

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Zenbi calendar entities based on a config entry."""
    coordinator: ZenbiCalendarDataUpdateCoordinator = (
        getattr(entry, "runtime_data", None) or hass.data[DOMAIN][entry.entry_id]
    )

    entities: List[CalendarEntity] = []

    students = coordinator.data.students if coordinator.data else []

    if students:
        for student in students:
            entities.append(ZenbiScheduleCalendarEntity(coordinator, entry, student=student))
        # If unassigned schedule items exist, expose a general school schedule
        unassigned = coordinator.get_student_calendar_items(None)
        if unassigned:
            entities.append(
                ZenbiScheduleCalendarEntity(coordinator, entry, student=None, key="school_schedule")
            )
    else:
        # Fallback if no students discovered
        entities.append(ZenbiScheduleCalendarEntity(coordinator, entry, student=None))

    # School-wide planning calendar and weekly messages archive
    entities.append(ZenbiPlanningCalendarEntity(coordinator, entry))
    entities.append(ZenbiWeeklyMessagesCalendarEntity(coordinator, entry))

    async_add_entities(entities)


def _format_date_clean(val: Optional[str]) -> Optional[str]:
    """Format an ISO date or datetime string into a readable format."""
    if not val:
        return None
    try:
        parsed = dt_util.parse_datetime(str(val))
        if parsed:
            return (
                parsed.strftime("%Y-%m-%d %H:%M")
                if (parsed.hour or parsed.minute)
                else parsed.strftime("%Y-%m-%d")
            )
        d = dt_util.parse_date(str(val))
        if d:
            return d.strftime("%Y-%m-%d")
    except Exception:
        pass
    clean = str(val).split(".")[0]
    return clean.replace("T00:00:00", "").replace("T", " ")


class ZenbiBaseCalendarEntity(ZenbiEntity, CalendarEntity):
    """Base calendar entity for Zenbi."""

    _attr_entity_registry_enabled_default = True

    def __init__(
        self,
        coordinator: ZenbiCalendarDataUpdateCoordinator,
        entry: ConfigEntry,
        key: str,
        student_name: Optional[Union[ZenbiStudent, str]] = None,
        student: Optional[ZenbiStudent] = None,
    ) -> None:
        """Initialize the base calendar entity."""
        target_student = student if student is not None else student_name
        super().__init__(coordinator, entry, student=target_student)
        self._key = key
        self._attr_translation_key = key

        if self._student is not None:
            self._attr_unique_id = f"{entry.entry_id}_{self._student.id}_{key}"
        else:
            self._attr_unique_id = f"{entry.entry_id}_{key}"


class ZenbiScheduleCalendarEntity(ZenbiBaseCalendarEntity):
    """Calendar entity for Zenbi timed schedule items (school schema)."""

    _unrecorded_attributes = frozenset({"agenda_today", "agenda_tomorrow", "homework"})

    def __init__(
        self,
        coordinator: ZenbiCalendarDataUpdateCoordinator,
        entry: ConfigEntry,
        student_name: Optional[Union[ZenbiStudent, str]] = None,
        student: Optional[ZenbiStudent] = None,
        key: str = "schedule",
    ) -> None:
        """Initialize Zenbi schedule calendar."""
        super().__init__(coordinator, entry, key=key, student_name=student_name, student=student)

    def _get_items(self) -> List[ZenbiCalendarItem]:
        """Get calendar items scoped to this entity's student or general school."""
        if not self.coordinator.data or not self.coordinator.data.calendar_items:
            return []
        if self._student is not None:
            return self.coordinator.get_student_calendar_items(self._student)
        # If no students are known, return all items
        if not self.coordinator.data.students:
            return self.coordinator.data.calendar_items
        return self.coordinator.get_student_calendar_items(None)

    @property
    def event(self) -> Optional[CalendarEvent]:
        """Return the next or current upcoming event."""
        items = self._get_items()
        if not items:
            return None

        now = dt_util.now()
        cph_tz = get_copenhagen_tz()
        upcoming_events: List[CalendarEvent] = []

        for item in items:
            event = self._item_to_calendar_event(item)
            if event:
                event_end = (
                    event.end
                    if isinstance(event.end, datetime)
                    else dt_util.start_of_local_day(event.end)
                )
                if event_end.tzinfo is None:
                    event_end = event_end.replace(tzinfo=cph_tz)
                if event_end > now:
                    upcoming_events.append(event)

        if not upcoming_events:
            return None

        # Sort by start time
        upcoming_events.sort(
            key=lambda e: (
                (e.start if e.start.tzinfo else e.start.replace(tzinfo=cph_tz))
                if isinstance(e.start, datetime)
                else dt_util.start_of_local_day(e.start)
            )
        )
        return upcoming_events[0]

    def _item_to_calendar_event(self, item: Any) -> Optional[CalendarEvent]:
        """Convert a ZenbiCalendarItem into a Home Assistant CalendarEvent."""
        try:
            cph_tz = get_copenhagen_tz()
            start_dt = dt_util.parse_datetime(item.start)
            end_dt = dt_util.parse_datetime(item.end)
            if not start_dt or not end_dt:
                return None
            if start_dt.tzinfo is None:
                start_dt = start_dt.replace(tzinfo=cph_tz)
            if end_dt.tzinfo is None:
                end_dt = end_dt.replace(tzinfo=cph_tz)

            # Build rich description in consistent Danish
            desc_parts: List[str] = []
            if item.description:
                desc_parts.append(item.description)
            if item.note:
                desc_parts.append(f"Note: {item.note}")

            location: Optional[str] = None
            if item.resources:
                resource_names = [
                    r.get("name") or r.get("title")
                    for r in item.resources
                    if isinstance(r, dict) and (r.get("name") or r.get("title"))
                ]
                if resource_names:
                    location = ", ".join(resource_names)
                    desc_parts.append(f"Lokale: {location}")

            if item.substitutes:
                sub_names = [
                    s.get("name") or s.get("title")
                    for s in item.substitutes
                    if isinstance(s, dict) and (s.get("name") or s.get("title"))
                ]
                if sub_names:
                    desc_parts.append(f"Vikar: {', '.join(sub_names)}")

            summary = item.title
            if item.homework:
                summary = f"{item.title} 📚"

            if item.homework:
                hw_sections: List[str] = []
                for hw in item.homework:
                    section: List[str] = []
                    meta_lines: List[str] = []
                    if getattr(hw, "date", None):
                        clean_d = _format_date_clean(hw.date)
                        if clean_d:
                            meta_lines.append(f"Afleveringsfrist: {clean_d}")
                    if getattr(hw, "updated_time", None):
                        clean_u = _format_date_clean(hw.updated_time)
                        if clean_u:
                            meta_lines.append(f"Oprettet / opdateret: {clean_u}")
                    if meta_lines:
                        section.append("\n".join(meta_lines))

                    if hw.description:
                        section.append(strip_markdown(hw.description))

                    if hw.files:
                        file_names: List[str] = []
                        for f in hw.files:
                            if isinstance(f, dict):
                                file_names.append(format_attachment_display_name(f))
                        if file_names:
                            section.append(
                                "Vedhæftede filer:\n" + "\n".join(f"- {fn}" for fn in file_names)
                            )

                    if section:
                        hw_sections.append("\n\n".join(section))

                if hw_sections:
                    desc_parts.append("Lektier:\n\n" + "\n\n----------------\n\n".join(hw_sections))

            return CalendarEvent(
                start=start_dt,
                end=end_dt,
                summary=summary,
                description="\n\n".join(desc_parts) if desc_parts else None,
                location=location,
                uid=str(item.id),
            )
        except Exception as err:
            _LOGGER.warning(
                "Error parsing calendar item %s: %s",
                getattr(item, "id", "unknown"),
                err,
            )
            return None

    @property
    def extra_state_attributes(self) -> Dict[str, Any]:
        """Return extra state attributes of the schedule entity.

        Only scalar values and flattened name lists are written to the recorder
        to prevent unbounded raw API dicts accumulating in the database.
        """
        attrs: Dict[str, Any] = {
            "agenda_today": [],
            "agenda_tomorrow": [],
            "classes_today": 0,
            "classes_tomorrow": 0,
        }
        items = self._get_items()
        if not items:
            return attrs

        cph_tz = get_copenhagen_tz()
        today = dt_util.now().date()
        tomorrow = today + timedelta(days=1)
        agenda_today: List[Dict[str, Any]] = []
        agenda_tomorrow: List[Dict[str, Any]] = []

        for item in items:
            start_dt = dt_util.parse_datetime(item.start)
            end_dt = dt_util.parse_datetime(item.end)
            if not start_dt or not end_dt:
                continue

            if start_dt.tzinfo is None:
                start_dt = start_dt.replace(tzinfo=cph_tz)
            if end_dt.tzinfo is None:
                end_dt = end_dt.replace(tzinfo=cph_tz)

            start_local = dt_util.as_local(start_dt) if hasattr(dt_util, "as_local") else start_dt
            end_local = dt_util.as_local(end_dt) if hasattr(dt_util, "as_local") else end_dt
            item_date = start_local.date()

            if item_date == today or item_date == tomorrow:
                start_time_str = start_local.strftime("%H:%M")
                end_time_str = end_local.strftime("%H:%M")
                class_entry: Dict[str, Any] = {
                    "title": item.title,
                    "time": f"{start_time_str} - {end_time_str}",
                    "start_time": start_time_str,
                    "end_time": end_time_str,
                    "start": start_local.isoformat(),
                    "end": end_local.isoformat(),
                }
                if item.resources:
                    res_names = [
                        r.get("name") or r.get("title")
                        for r in item.resources
                        if isinstance(r, dict) and (r.get("name") or r.get("title"))
                    ]
                    if res_names:
                        class_entry["location"] = ", ".join(res_names)

                if item.substitutes:
                    sub_names = [
                        s.get("name") or s.get("title")
                        for s in item.substitutes
                        if isinstance(s, dict) and (s.get("name") or s.get("title"))
                    ]
                    if sub_names:
                        class_entry["substitutes"] = sub_names

                if item.note:
                    class_entry["note"] = item.note

                if item.description:
                    class_entry["description"] = strip_markdown(item.description)

                has_hw = bool(item.homework)
                class_entry["has_homework"] = has_hw
                if has_hw:
                    class_entry["homework"] = [
                        {
                            "id": hw.id,
                            "description": strip_markdown(hw.description)
                            if hw.description
                            else None,
                            "date": _format_date_clean(hw.date)
                            if getattr(hw, "date", None)
                            else None,
                            "files": [
                                format_attachment_display_name(f)
                                for f in hw.files
                                if isinstance(f, dict)
                            ]
                            if hw.files
                            else [],
                        }
                        for hw in item.homework
                    ]

                if item_date == today:
                    agenda_today.append(class_entry)
                else:
                    agenda_tomorrow.append(class_entry)

        agenda_today.sort(key=lambda x: x["start"])
        agenda_tomorrow.sort(key=lambda x: x["start"])

        attrs["agenda_today"] = agenda_today
        attrs["agenda_tomorrow"] = agenda_tomorrow
        attrs["classes_today"] = len(agenda_today)
        attrs["classes_tomorrow"] = len(agenda_tomorrow)

        current_event = self.event
        if current_event and current_event.uid:
            for item in items:
                if str(item.id) == current_event.uid:
                    if item.homework:
                        attrs["homework"] = [
                            {
                                "id": hw.id,
                                "description": hw.description,
                                "date": hw.date,
                                "files": [
                                    f.get("name") or f.get("title", "")
                                    for f in hw.files
                                    if isinstance(f, dict)
                                ],
                            }
                            for hw in item.homework
                        ]
                    if item.note:
                        attrs["note"] = item.note
                    if item.substitutes:
                        attrs["substitutes"] = [
                            s.get("name") or s.get("title", "")
                            for s in item.substitutes
                            if isinstance(s, dict)
                        ]
                    if item.planning:
                        attrs["planning_icon"] = item.planning.icon
                        attrs["planning_color"] = item.planning.color
                    break
        return attrs

    async def async_get_events(
        self,
        hass: HomeAssistant,
        start_date: datetime,
        end_date: datetime,
    ) -> List[CalendarEvent]:
        """Return calendar events within a datetime range."""
        unassigned_only = self._student is None and bool(
            self.coordinator.data and self.coordinator.data.students
        )
        items = await self.coordinator.async_get_calendar_items(
            start_date,
            end_date,
            student_name=self._student,
            unassigned_only=unassigned_only,
        )
        cph_tz = get_copenhagen_tz()
        start_cmp = start_date if start_date.tzinfo else start_date.replace(tzinfo=cph_tz)
        end_cmp = end_date if end_date.tzinfo else end_date.replace(tzinfo=cph_tz)
        events: List[CalendarEvent] = []

        for item in items:
            event = self._item_to_calendar_event(item)
            if event:
                event_start = (
                    event.start
                    if isinstance(event.start, datetime)
                    else dt_util.start_of_local_day(event.start)
                )
                event_end = (
                    event.end
                    if isinstance(event.end, datetime)
                    else dt_util.start_of_local_day(event.end)
                )
                if event_end >= start_cmp and event_start <= end_cmp:
                    events.append(event)

        return events


class ZenbiPlanningCalendarEntity(ZenbiBaseCalendarEntity):
    """Calendar entity for Zenbi all-day planning labels (assigned to School device)."""

    def __init__(
        self,
        coordinator: ZenbiCalendarDataUpdateCoordinator,
        entry: ConfigEntry,
    ) -> None:
        """Initialize Zenbi planning calendar."""
        super().__init__(coordinator, entry, key="planning", student=None)

    def _label_to_calendar_event(self, label: Any) -> Optional[CalendarEvent]:
        """Convert a ZenbiPlanningLabel into an all-day CalendarEvent."""
        try:
            start_date: Optional[date] = None
            if hasattr(label, "start_date") and label.start_date:
                parsed_dt = dt_util.parse_datetime(label.start_date)
                if parsed_dt:
                    start_date = parsed_dt.date()
                else:
                    start_date = dt_util.parse_date(label.start_date)

            if not start_date:
                return None

            end_date: Optional[date] = None
            if hasattr(label, "end_date") and label.end_date:
                parsed_end_dt = dt_util.parse_datetime(label.end_date)
                if parsed_end_dt:
                    end_date = parsed_end_dt.date()
                else:
                    end_date = dt_util.parse_date(label.end_date)

            # In Home Assistant, all-day calendar event end date is exclusive
            if not end_date or end_date <= start_date:
                end_date = start_date + timedelta(days=1)
            else:
                end_date = end_date + timedelta(days=1)

            desc = label.description if hasattr(label, "description") else None

            return CalendarEvent(
                start=start_date,
                end=end_date,
                summary=label.title,
                description=desc,
                uid=str(label.id),
            )
        except Exception as err:
            _LOGGER.warning(
                "Error parsing planning label %s: %s",
                getattr(label, "id", "unknown"),
                err,
            )
            return None

    def _get_calendar_events(self) -> List[CalendarEvent]:
        """Convert and merge consecutive identical planning labels into CalendarEvents."""
        if not self.coordinator.data or not self.coordinator.data.planning_labels:
            return []

        parsed: List[CalendarEvent] = []
        for label in self.coordinator.data.planning_labels:
            ev = self._label_to_calendar_event(label)
            if ev:
                parsed.append(ev)

        if not parsed:
            return []

        parsed.sort(key=lambda x: (x.start, x.end))

        merged: List[CalendarEvent] = []
        for ev in parsed:
            if (
                merged
                and merged[-1].summary == ev.summary
                and merged[-1].description == ev.description
                and merged[-1].end == ev.start
            ):
                prev = merged[-1]
                merged[-1] = CalendarEvent(
                    start=prev.start,
                    end=ev.end,
                    summary=prev.summary,
                    description=prev.description,
                    uid=prev.uid,
                )
            else:
                merged.append(ev)

        return merged

    @property
    def event(self) -> Optional[CalendarEvent]:
        """Return the next or current upcoming all-day event."""
        events = self._get_calendar_events()
        if not events:
            return None

        today = dt_util.now().date()
        upcoming: List[CalendarEvent] = []

        for ev in events:
            end_date = ev.end if isinstance(ev.end, date) else ev.end.date()
            # Exclusive end date: event ending on `today` ended at 00:00 today
            if end_date > today:
                upcoming.append(ev)

        if not upcoming:
            return None

        upcoming.sort(key=lambda e: e.start if isinstance(e.start, date) else e.start.date())
        return upcoming[0]

    async def async_get_events(
        self,
        hass: HomeAssistant,
        start_date: datetime,
        end_date: datetime,
    ) -> List[CalendarEvent]:
        """Return all planning events intersecting the given range."""
        events = self._get_calendar_events()
        if not events:
            return []

        start_d = start_date.date()
        end_d = end_date.date()
        matching: List[CalendarEvent] = []

        for ev in events:
            ev_start = ev.start if isinstance(ev.start, date) else ev.start.date()
            ev_end = ev.end if isinstance(ev.end, date) else ev.end.date()
            if ev_end > start_d and ev_start <= end_d:
                matching.append(ev)

        return matching


class ZenbiWeeklyMessagesCalendarEntity(ZenbiBaseCalendarEntity):
    """Calendar entity for Zenbi weekly schedule messages (assigned to School device)."""

    def __init__(
        self,
        coordinator: ZenbiCalendarDataUpdateCoordinator,
        entry: ConfigEntry,
    ) -> None:
        """Initialize Zenbi weekly messages calendar."""
        super().__init__(coordinator, entry, key="weekly_messages", student=None)

    @property
    def event(self) -> Optional[CalendarEvent]:
        """Return the next or current upcoming weekly message."""
        if not self.coordinator.data or not self.coordinator.data.weekly_schedules:
            return None

        today = dt_util.now().date()
        upcoming: List[CalendarEvent] = []

        for schedule in self.coordinator.data.weekly_schedules:
            event = self._schedule_to_calendar_event(schedule)
            if event:
                end_date = event.end if isinstance(event.end, date) else event.end.date()
                if end_date > today:
                    upcoming.append(event)

        if not upcoming:
            # On weekends if next week is not yet published, fallback to most recent message
            if self.coordinator.data.weekly_schedules:
                return self._schedule_to_calendar_event(self.coordinator.data.weekly_schedules[-1])
            return None

        upcoming.sort(key=lambda e: e.start if isinstance(e.start, date) else e.start.date())
        return upcoming[0]

    def _schedule_to_calendar_event(self, schedule: Any) -> Optional[CalendarEvent]:
        """Convert a ZenbiWeeklySchedule into a Monday-to-Friday all-day CalendarEvent."""
        try:
            start_date: Optional[date] = None
            if hasattr(schedule, "start") and schedule.start:
                parsed_dt = dt_util.parse_datetime(schedule.start)
                if parsed_dt:
                    start_date = parsed_dt.date()
                else:
                    start_date = dt_util.parse_date(schedule.start)

            if not start_date:
                return None

            # Weekly messages span Monday to Friday; exclusive HA end date is Saturday
            if start_date.weekday() <= 4:
                end_date = start_date + timedelta(days=(5 - start_date.weekday()))
            else:
                end_date = start_date + timedelta(days=1)

            desc_parts: List[str] = []
            if getattr(schedule, "description", None):
                desc_parts.append(strip_markdown(schedule.description))

            if getattr(schedule, "files", None):
                file_names: List[str] = []
                for f in schedule.files:
                    if isinstance(f, dict):
                        file_names.append(format_attachment_display_name(f))
                if file_names:
                    desc_parts.append(
                        "Vedhæftede filer:\n" + "\n".join(f"- {fn}" for fn in file_names)
                    )

            return CalendarEvent(
                start=start_date,
                end=end_date,
                summary=strip_markdown(getattr(schedule, "title", "Weekly Message")),
                description="\n\n".join(desc_parts) if desc_parts else None,
                uid=str(schedule.id),
            )
        except Exception as err:
            _LOGGER.warning(
                "Error parsing weekly schedule %s: %s",
                getattr(schedule, "id", "unknown"),
                err,
            )
            return None

    @property
    def extra_state_attributes(self) -> Dict[str, Any]:
        """Return extra state attributes containing attachment files."""
        attrs: Dict[str, Any] = {}
        if not self.coordinator.data or not self.coordinator.data.weekly_schedules:
            return attrs

        current_event = self.event
        if not current_event or not current_event.uid:
            return attrs

        for s in self.coordinator.data.weekly_schedules:
            if str(s.id) == current_event.uid:
                if s.files:
                    files = build_attachment_metadata(
                        s.files,
                        entry_id=self.entry.entry_id,
                        secret=self.coordinator.file_proxy_secret,
                    )
                    if files:
                        attrs["files"] = files
                break
        return attrs

    async def async_get_events(
        self,
        hass: HomeAssistant,
        start_date: datetime,
        end_date: datetime,
    ) -> List[CalendarEvent]:
        """Return all weekly schedule events intersecting the given range."""
        schedules = await self.coordinator.async_get_weekly_schedules(start_date, end_date)
        start_d = start_date.date()
        end_d = end_date.date()
        events: List[CalendarEvent] = []

        for schedule in schedules:
            event = self._schedule_to_calendar_event(schedule)
            if event:
                ev_start = event.start if isinstance(event.start, date) else event.start.date()
                ev_end = event.end if isinstance(event.end, date) else event.end.date()
                if ev_end > start_d and ev_start <= end_d:
                    events.append(event)

        return events
