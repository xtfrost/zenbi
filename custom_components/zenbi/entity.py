"""Shared base entity for the Zenbi integration."""

from __future__ import annotations

from typing import Optional, Union

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api.models import ZenbiStudent
from .const import DOMAIN, slugify_name
from .coordinator import ZenbiCalendarDataUpdateCoordinator


class ZenbiEntity(CoordinatorEntity[ZenbiCalendarDataUpdateCoordinator]):
    """Shared CoordinatorEntity base providing consistent DeviceInfo and lifecycle handling."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: ZenbiCalendarDataUpdateCoordinator,
        entry: ConfigEntry,
        student: Optional[Union[ZenbiStudent, str]] = None,
        single_student_fallback: bool = False,
    ) -> None:
        """Initialize the shared Zenbi entity."""
        super().__init__(coordinator)
        self.entry = entry
        self._single_student_fallback = single_student_fallback

        if isinstance(student, ZenbiStudent):
            self._student: Optional[ZenbiStudent] = student
            self._student_name: Optional[str] = student.name
        elif isinstance(student, str) and student.strip():
            clean = student.strip()
            self._student = ZenbiStudent(id=slugify_name(clean), name=clean)
            self._student_name = clean
        else:
            self._student = None
            self._student_name = None

        self._cached_device_info: DeviceInfo = self._build_device_info()

    def _resolve_target_student(self) -> Optional[ZenbiStudent]:
        """Resolve the target student for this entity, including single-student fallback."""
        target_student = self._student
        if (
            target_student is None
            and self._single_student_fallback
            and self.coordinator.data
            and self.coordinator.data.students
            and len(self.coordinator.data.students) == 1
        ):
            target_student = self.coordinator.data.students[0]
        return target_student

    def _build_device_info(self) -> DeviceInfo:
        """Build a DeviceInfo object assigned to either a student or school device."""
        target_student = self._resolve_target_student()

        if target_student is not None:
            return DeviceInfo(
                identifiers={(DOMAIN, f"{self.entry.entry_id}_{target_student.id}")},
                name=f"Zenbi ({target_student.name})",
                manufacturer="Zenbi",
                model="Zenbi Education Portal",
                entry_type=DeviceEntryType.SERVICE,
            )

        has_students = bool(self.coordinator.data and self.coordinator.data.students)
        device_name = "Zenbi (School)" if has_students else "Zenbi"
        ident = f"{self.entry.entry_id}_school" if has_students else self.entry.entry_id
        return DeviceInfo(
            identifiers={(DOMAIN, ident)},
            name=device_name,
            manufacturer="Zenbi",
            model="Zenbi Education Portal",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def entity_picture(self) -> Optional[str]:
        """Return the student's profile photo URL if available."""
        target_student = self._resolve_target_student()
        if target_student is not None and target_student.profile_photo_url:
            return target_student.profile_photo_url
        return None

    def _handle_coordinator_update(self) -> None:
        """Refresh device info cache on coordinator data update, then write state."""
        self._cached_device_info = self._build_device_info()
        super()._handle_coordinator_update()

    async def async_added_to_hass(self) -> None:
        """Refresh device info cache once entity is registered."""
        await super().async_added_to_hass()
        self._cached_device_info = self._build_device_info()

    @property
    def device_info(self) -> DeviceInfo:
        """Return cached device information."""
        return self._cached_device_info
