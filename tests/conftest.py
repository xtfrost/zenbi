"""Pytest fixtures and Home Assistant shims for testing without full HA installation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timezone
import enum
import sys
import types
from typing import Any, Callable, Dict, Generic, List, Optional, TypeVar
from unittest.mock import MagicMock

_DataT = TypeVar("_DataT")
_CoordinatorT = TypeVar("_CoordinatorT")


# Define shim classes
class MockConfigEntry:
    def __init__(
        self,
        entry_id: str = "test_entry_id",
        data: Optional[Dict[str, Any]] = None,
        options: Optional[Dict[str, Any]] = None,
        title: str = "test@example.com",
        domain: str = "zenbi",
        version: int = 1,
    ):
        self.entry_id = entry_id
        self.data = data or {}
        self.options = options or {}
        self.title = title
        self.domain = domain
        self.version = version
        self.runtime_data = None
        self._update_listeners = []

    def async_on_unload(self, callback: Callable) -> None:
        pass

    def add_update_listener(self, listener: Callable) -> Callable:
        self._update_listeners.append(listener)
        return lambda: self._update_listeners.remove(listener)


class MockConfigFlow:
    VERSION = 1

    def __init_subclass__(cls, domain: str = "", **kwargs):
        super().__init_subclass__(**kwargs)
        cls.DOMAIN = domain

    def __init__(self):
        self.hass = None
        self.unique_id = None

    async def async_set_unique_id(self, unique_id: str) -> Optional[Any]:
        self.unique_id = unique_id
        return getattr(self, "_existing_entry", None)

    def _abort_if_unique_id_configured(self) -> None:
        pass

    def async_abort(
        self, reason: str, description_placeholders: Optional[Dict[str, str]] = None
    ) -> Dict[str, Any]:
        return {
            "type": "abort",
            "reason": reason,
            "description_placeholders": description_placeholders or {},
        }

    def async_show_form(
        self,
        step_id: str,
        data_schema: Any,
        errors: Optional[Dict[str, str]] = None,
        description_placeholders: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        return {
            "type": "form",
            "step_id": step_id,
            "schema": data_schema,
            "errors": errors or {},
            "description_placeholders": description_placeholders or {},
        }

    def async_create_entry(
        self,
        title: str,
        data: Dict[str, Any],
        options: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        return {
            "type": "create_entry",
            "title": title,
            "data": data,
            "options": options or {},
        }


class MockOptionsFlow:
    def __init__(self, config_entry: Any = None):
        self._config_entry = config_entry

    @property
    def config_entry(self) -> Any:
        return self._config_entry

    def async_show_form(
        self, step_id: str, data_schema: Any, errors: Optional[Dict[str, str]] = None
    ) -> Dict[str, Any]:
        return {
            "type": "form",
            "step_id": step_id,
            "schema": data_schema,
            "errors": errors or {},
        }

    def async_create_entry(self, title: str, data: Dict[str, Any]) -> Dict[str, Any]:
        return {"type": "create_entry", "title": title, "data": data}


class MockHttp:
    def __init__(self):
        self.views = []

    def register_view(self, view):
        self.views.append(view)


class HomeAssistantView:
    url: str
    name: str
    requires_auth: bool = True


class MockEntityRegistryEntry:
    def __init__(self, entity_id: str, platform: str, domain: str, unique_id: str) -> None:
        self.entity_id = entity_id
        self.platform = domain
        self.domain = platform
        self.unique_id = unique_id


class MockEntityRegistry:
    def __init__(self) -> None:
        self.entities: Dict[str, MockEntityRegistryEntry] = {}

    def async_get_entity_id(self, domain: str, platform: str, unique_id: str) -> Optional[str]:
        for eid, entry in self.entities.items():
            if (
                entry.domain == domain
                and entry.platform == platform
                and entry.unique_id == unique_id
            ):
                return eid
        return None

    def async_update_entity(
        self, entity_id: str, *, new_unique_id: Optional[str] = None
    ) -> Optional[MockEntityRegistryEntry]:
        entry = self.entities.get(entity_id)
        if entry and new_unique_id is not None:
            entry.unique_id = new_unique_id
        return entry


class MockDeviceEntry:
    def __init__(self, id: str, identifiers: set, name: Optional[str] = None) -> None:
        self.id = id
        self.identifiers = identifiers
        self.name = name


class MockDeviceRegistry:
    def __init__(self) -> None:
        self.devices: Dict[str, MockDeviceEntry] = {}

    def async_get_device(self, identifiers: set) -> Optional[MockDeviceEntry]:
        for dev in self.devices.values():
            if dev.identifiers & identifiers:
                return dev
        return None

    def async_update_device(
        self,
        device_id: str,
        *,
        new_identifiers: Optional[set] = None,
        name: Optional[str] = None,
    ) -> Optional[MockDeviceEntry]:
        dev = self.devices.get(device_id)
        if dev:
            if new_identifiers is not None:
                dev.identifiers = new_identifiers
            if name is not None:
                dev.name = name
        return dev


class MockHomeAssistant:
    def __init__(self):
        from unittest.mock import AsyncMock

        self.data: Dict[str, Any] = {}
        self.http = MockHttp()
        self._entity_registry = MockEntityRegistry()
        self._device_registry = MockDeviceRegistry()
        self.config_entries = MagicMock()
        self.config_entries.async_reload = AsyncMock(return_value=True)
        self.config_entries.async_schedule_reload = MagicMock()

        def _update_entry(entry, *, data=None, options=None):
            if data is not None:
                entry.data = data
            if options is not None:
                entry.options = options

        self.config_entries.async_update_entry = MagicMock(side_effect=_update_entry)
        self.config_entries.async_forward_entry_setups = AsyncMock(return_value=True)
        self.config_entries.async_unload_platforms = AsyncMock(return_value=True)

    async def async_add_executor_job(self, target: Callable, *args: Any, **kwargs: Any) -> Any:
        return target(*args, **kwargs)


@dataclass
class CalendarEvent:
    start: datetime | date
    end: datetime | date
    summary: str
    description: Optional[str] = None
    location: Optional[str] = None
    uid: Optional[str] = None
    recurrence_id: Optional[str] = None
    rrule: Optional[str] = None


class CalendarEntity:
    _attr_has_entity_name = False
    _attr_name: Optional[str] = None
    _attr_unique_id: Optional[str] = None
    _attr_translation_key: Optional[str] = None

    @property
    def unique_id(self) -> Optional[str]:
        return self._attr_unique_id

    @property
    def translation_key(self) -> Optional[str]:
        return self._attr_translation_key

    @property
    def entity_registry_enabled_default(self) -> bool:
        return True

    @property
    def name(self) -> Optional[str]:
        return self._attr_name

    @property
    def event(self) -> Optional[CalendarEvent]:
        return None

    async def async_get_events(
        self, hass: Any, start_date: datetime, end_date: datetime
    ) -> List[CalendarEvent]:
        return []


class TodoItemStatus(str, enum.Enum):
    NEEDS_ACTION = "needs_action"
    COMPLETED = "completed"


class TodoListEntityFeature(enum.IntFlag):
    UPDATE_TODO_ITEM = 1
    CREATE_TODO_ITEM = 2
    DELETE_TODO_ITEM = 4
    MOVE_TODO_ITEM = 8
    SET_DUE_DATE_ON_ITEM = 16
    SET_DUE_DATETIME_ON_ITEM = 32
    SET_DESCRIPTION_ON_ITEM = 64


@dataclass
class TodoItem:
    summary: str
    uid: Optional[str] = None
    status: Optional[TodoItemStatus] = None
    due: Optional[date | datetime] = None
    description: Optional[str] = None


class TodoListEntity:
    _attr_has_entity_name = False
    _attr_name: Optional[str] = None
    _attr_unique_id: Optional[str] = None
    _attr_translation_key: Optional[str] = None
    _attr_supported_features = 0

    @property
    def unique_id(self) -> Optional[str]:
        return self._attr_unique_id

    @property
    def translation_key(self) -> Optional[str]:
        return self._attr_translation_key

    @property
    def supported_features(self) -> int:
        return self._attr_supported_features

    @property
    def todo_items(self) -> Optional[List[TodoItem]]:
        return None

    def async_write_ha_state(self) -> None:
        pass

    async def async_get_todo_items(self) -> List[TodoItem]:
        return self.todo_items or []

    async def async_update_todo_item(self, item: TodoItem) -> None:
        pass


class EntityCategory(str, enum.Enum):
    DIAGNOSTIC = "diagnostic"
    CONFIG = "config"


class SensorDeviceClass(str, enum.Enum):
    TIMESTAMP = "timestamp"


class SensorStateClass(str, enum.Enum):
    MEASUREMENT = "measurement"
    TOTAL = "total"
    TOTAL_INCREASING = "total_increasing"


class SensorEntity:
    _attr_has_entity_name = False
    _attr_name: Optional[str] = None
    _attr_unique_id: Optional[str] = None
    _attr_translation_key: Optional[str] = None
    _attr_native_value: Any = None
    _attr_extra_state_attributes: Dict[str, Any] = {}
    _attr_device_class: Optional[SensorDeviceClass] = None
    _attr_state_class: Optional[SensorStateClass] = None
    _attr_native_unit_of_measurement: Optional[str] = None
    _attr_entity_category: Optional[EntityCategory] = None

    @property
    def unique_id(self) -> Optional[str]:
        return self._attr_unique_id

    @property
    def translation_key(self) -> Optional[str]:
        return self._attr_translation_key

    @property
    def native_value(self) -> Any:
        return self._attr_native_value

    @property
    def extra_state_attributes(self) -> Dict[str, Any]:
        return self._attr_extra_state_attributes

    @property
    def device_class(self) -> Optional[SensorDeviceClass]:
        return self._attr_device_class

    @property
    def entity_category(self) -> Optional[EntityCategory]:
        return self._attr_entity_category

    def async_write_ha_state(self) -> None:
        pass


class NumberSelectorMode(str, enum.Enum):
    BOX = "box"
    SLIDER = "slider"


@dataclass
class NumberSelectorConfig:
    min: Optional[float] = None
    max: Optional[float] = None
    step: Optional[float] = None
    mode: Optional[NumberSelectorMode] = None
    unit_of_measurement: Optional[str] = None


class NumberSelector:
    def __init__(self, config: Optional[NumberSelectorConfig] = None):
        self.config = config

    def __call__(self, value: Any) -> Any:
        return value


class DeviceEntryType(str, enum.Enum):
    SERVICE = "service"


@dataclass
class DeviceInfo:
    identifiers: Any = None
    name: Optional[str] = None
    manufacturer: Optional[str] = None
    model: Optional[str] = None
    entry_type: Optional[DeviceEntryType] = None


class UpdateFailed(Exception):
    """Exception to indicate update failure."""


class ConfigEntryAuthFailed(Exception):
    """Exception to indicate that re-authentication is required."""


class DataUpdateCoordinator(Generic[_DataT]):
    def __init__(self, hass: Any, logger: Any, name: str, update_interval: Any):
        self.hass = hass
        self.logger = logger
        self.name = name
        self.update_interval = update_interval
        self.data: Optional[_DataT] = None

    async def _async_update_data(self) -> _DataT:
        raise NotImplementedError

    async def async_config_entry_first_refresh(self):
        self.data = await self._async_update_data()

    async def async_shutdown(self) -> None:
        pass


class CoordinatorEntity(Generic[_CoordinatorT]):
    def __init__(self, coordinator: _CoordinatorT):
        self.coordinator = coordinator

    async def async_added_to_hass(self) -> None:
        pass

    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        pass


class MockStore:
    """Mock Home Assistant Store helper."""

    _storage_data: Dict[str, Any] = {}

    def __init__(self, hass: Any, version: int, key: str, **kwargs: Any) -> None:
        self.hass = hass
        self.version = version
        self.key = key

    async def async_load(self) -> Optional[Any]:
        return MockStore._storage_data.get(self.key)

    async def async_save(self, data: Any) -> None:
        MockStore._storage_data[self.key] = data

    async def async_remove(self) -> None:
        MockStore._storage_data.pop(self.key, None)


class MockDtUtil:
    @staticmethod
    def now(tz: Any = None) -> datetime:
        return datetime.now(tz or timezone.utc)

    @staticmethod
    def utcnow() -> datetime:
        return datetime.now(timezone.utc)

    @staticmethod
    def parse_datetime(dt_str: str) -> Optional[datetime]:
        try:
            return datetime.fromisoformat(dt_str)
        except Exception:
            return None

    @staticmethod
    def parse_date(d_str: str) -> Optional[date]:
        try:
            return date.fromisoformat(d_str)
        except Exception:
            return None

    @staticmethod
    def as_local(dttm: datetime) -> datetime:
        if dttm.tzinfo is None:
            return dttm.replace(tzinfo=timezone.utc)
        return dttm.astimezone()

    @staticmethod
    def start_of_local_day(d: date) -> datetime:
        return datetime.combine(d, time.min, tzinfo=timezone.utc)


def register_mock_modules():
    """Create real module types and inject into sys.modules."""
    # homeassistant
    ha = types.ModuleType("homeassistant")

    # homeassistant.core
    core = types.ModuleType("homeassistant.core")
    core.HomeAssistant = MockHomeAssistant
    core.callback = lambda f: f
    ha.core = core

    # homeassistant.config_entries
    config_entries = types.ModuleType("homeassistant.config_entries")
    config_entries.ConfigEntry = MockConfigEntry
    config_entries.ConfigFlow = MockConfigFlow
    config_entries.OptionsFlow = MockOptionsFlow
    config_entries.ConfigFlowResult = dict
    ha.config_entries = config_entries

    # homeassistant.data_entry_flow
    data_entry_flow = types.ModuleType("homeassistant.data_entry_flow")
    data_entry_flow.FlowResult = dict
    data_entry_flow.FlowResultType = type(
        "FlowResultType",
        (),
        {"FORM": "form", "CREATE_ENTRY": "create_entry", "ABORT": "abort"},
    )
    ha.data_entry_flow = data_entry_flow

    # homeassistant.components
    components = types.ModuleType("homeassistant.components")
    # homeassistant.components.calendar
    calendar = types.ModuleType("homeassistant.components.calendar")
    calendar.CalendarEntity = CalendarEntity
    calendar.CalendarEvent = CalendarEvent
    components.calendar = calendar

    # homeassistant.components.todo
    todo = types.ModuleType("homeassistant.components.todo")
    todo.TodoListEntity = TodoListEntity
    todo.TodoListEntityFeature = TodoListEntityFeature
    todo.TodoItem = TodoItem
    todo.TodoItemStatus = TodoItemStatus
    components.todo = todo

    # homeassistant.const
    const = types.ModuleType("homeassistant.const")
    const.EntityCategory = EntityCategory
    const.Platform = enum.Enum(
        "Platform", {"CALENDAR": "calendar", "TODO": "todo", "SENSOR": "sensor"}
    )
    ha.const = const

    # homeassistant.components.sensor
    sensor = types.ModuleType("homeassistant.components.sensor")
    sensor.SensorEntity = SensorEntity
    sensor.SensorDeviceClass = SensorDeviceClass
    sensor.SensorStateClass = SensorStateClass
    components.sensor = sensor

    # homeassistant.components.http
    http = types.ModuleType("homeassistant.components.http")
    http.HomeAssistantView = HomeAssistantView
    components.http = http
    ha.components = components

    # homeassistant.helpers
    helpers = types.ModuleType("homeassistant.helpers")
    aiohttp_client = types.ModuleType("homeassistant.helpers.aiohttp_client")
    aiohttp_client.async_get_clientsession = MagicMock(return_value=MagicMock())
    helpers.aiohttp_client = aiohttp_client

    selector = types.ModuleType("homeassistant.helpers.selector")
    selector.NumberSelector = NumberSelector
    selector.NumberSelectorConfig = NumberSelectorConfig
    selector.NumberSelectorMode = NumberSelectorMode
    helpers.selector = selector

    device_registry = types.ModuleType("homeassistant.helpers.device_registry")
    device_registry.DeviceEntryType = DeviceEntryType
    device_registry.DeviceInfo = DeviceInfo
    device_registry.async_get = lambda hass: hass._device_registry
    helpers.device_registry = device_registry

    entity_registry = types.ModuleType("homeassistant.helpers.entity_registry")
    entity_registry.async_get = lambda hass: hass._entity_registry
    helpers.entity_registry = entity_registry

    entity_platform = types.ModuleType("homeassistant.helpers.entity_platform")
    entity_platform.AddEntitiesCallback = Callable
    helpers.entity_platform = entity_platform

    storage = types.ModuleType("homeassistant.helpers.storage")
    storage.Store = MockStore
    helpers.storage = storage

    update_coordinator = types.ModuleType("homeassistant.helpers.update_coordinator")
    update_coordinator.DataUpdateCoordinator = DataUpdateCoordinator
    update_coordinator.CoordinatorEntity = CoordinatorEntity
    update_coordinator.UpdateFailed = UpdateFailed
    helpers.update_coordinator = update_coordinator
    ha.helpers = helpers

    # homeassistant.util
    util = types.ModuleType("homeassistant.util")
    dt = MockDtUtil
    util.dt = dt
    ha.util = util

    # homeassistant.exceptions
    exceptions = types.ModuleType("homeassistant.exceptions")
    exceptions.ConfigEntryAuthFailed = ConfigEntryAuthFailed
    ha.exceptions = exceptions

    # Inject into sys.modules
    sys.modules["homeassistant"] = ha
    sys.modules["homeassistant.const"] = const
    sys.modules["homeassistant.core"] = core
    sys.modules["homeassistant.config_entries"] = config_entries
    sys.modules["homeassistant.data_entry_flow"] = data_entry_flow
    sys.modules["homeassistant.components"] = components
    sys.modules["homeassistant.components.calendar"] = calendar
    sys.modules["homeassistant.components.todo"] = todo
    sys.modules["homeassistant.components.sensor"] = sensor
    sys.modules["homeassistant.components.http"] = http
    sys.modules["homeassistant.exceptions"] = exceptions
    sys.modules["homeassistant.helpers"] = helpers
    sys.modules["homeassistant.helpers.aiohttp_client"] = aiohttp_client
    sys.modules["homeassistant.helpers.selector"] = selector
    sys.modules["homeassistant.helpers.device_registry"] = device_registry
    sys.modules["homeassistant.helpers.entity_registry"] = entity_registry
    sys.modules["homeassistant.helpers.entity_platform"] = entity_platform
    sys.modules["homeassistant.helpers.storage"] = storage
    sys.modules["homeassistant.helpers.update_coordinator"] = update_coordinator
    sys.modules["homeassistant.util"] = util
    sys.modules["homeassistant.util.dt"] = dt


register_mock_modules()
