"""The Zenbi integration."""

from __future__ import annotations

import logging
import secrets

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store

from .api.client import ZenbiApiClient
from .const import (
    CONF_FILE_PROXY_SECRET,
    CONF_PASSWORD,
    CONF_UNIQUE_DEVICE_ID,
    CONF_USERNAME,
    DOMAIN,
    PLATFORMS,
    STORAGE_KEY_TODO,
    STORAGE_VERSION,
)
from .coordinator import ZenbiCalendarDataUpdateCoordinator
from .http import ZenbiFileDownloadView

_LOGGER = logging.getLogger(__name__)


async def async_migrate_legacy_entities(
    hass: HomeAssistant,
    entry: ConfigEntry,
    coordinator: ZenbiCalendarDataUpdateCoordinator,
) -> None:
    """Migrate legacy single-account entities/devices to stable student-ID keys without altering entity_id."""
    if not coordinator.data or len(coordinator.data.students) != 1:
        return

    student = coordinator.data.students[0]
    if not student.id:
        return

    if hasattr(er, "async_get"):
        ent_reg = er.async_get(hass)
        legacy_mappings = (
            ("calendar", f"{entry.entry_id}_schedule", f"{entry.entry_id}_{student.id}_schedule"),
            ("todo", f"{entry.entry_id}_homework", f"{entry.entry_id}_{student.id}_homework"),
            (
                "sensor",
                f"{entry.entry_id}_weekly_plan",
                f"{entry.entry_id}_{student.id}_weekly_plan",
            ),
            (
                "sensor",
                f"{entry.entry_id}_next_weekly_plan",
                f"{entry.entry_id}_{student.id}_next_weekly_plan",
            ),
        )
        for platform, old_uid, new_uid in legacy_mappings:
            if old_uid == new_uid:
                continue
            existing_entity_id = ent_reg.async_get_entity_id(platform, DOMAIN, old_uid)
            target_entity_id = ent_reg.async_get_entity_id(platform, DOMAIN, new_uid)
            if existing_entity_id and not target_entity_id:
                _LOGGER.info(
                    "Migrating Zenbi entity %s unique_id from %s to %s",
                    existing_entity_id,
                    old_uid,
                    new_uid,
                )
                ent_reg.async_update_entity(existing_entity_id, new_unique_id=new_uid)

    if hasattr(dr, "async_get"):
        dev_reg = dr.async_get(hass)
        legacy_dev = dev_reg.async_get_device(identifiers={(DOMAIN, entry.entry_id)})
        new_ident = (DOMAIN, f"{entry.entry_id}_{student.id}")
        target_dev = dev_reg.async_get_device(identifiers={new_ident})
        if legacy_dev and not target_dev:
            _LOGGER.info(
                "Migrating legacy Zenbi device %s to %s",
                legacy_dev.id,
                new_ident,
            )
            dev_reg.async_update_device(
                legacy_dev.id,
                new_identifiers={new_ident},
                name=f"Zenbi ({student.name})",
            )

    await coordinator.async_migrate_todo_storage(student.id)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Zenbi from a config entry."""
    hass.data.setdefault(DOMAIN, {})

    # Backfill persistent per-entry HMAC secret for file proxy URLs
    if not entry.data.get(CONF_FILE_PROXY_SECRET):
        updated_data = {**entry.data, CONF_FILE_PROXY_SECRET: secrets.token_urlsafe(32)}
        if hasattr(hass, "config_entries") and hasattr(hass.config_entries, "async_update_entry"):
            hass.config_entries.async_update_entry(entry, data=updated_data)

    username = entry.data[CONF_USERNAME]
    password = entry.data[CONF_PASSWORD]
    unique_device_id = entry.data.get(CONF_UNIQUE_DEVICE_ID)

    session = async_get_clientsession(hass)
    client = ZenbiApiClient(
        username=username,
        password=password,
        unique_device_id=unique_device_id,
        session=session,
    )

    coordinator = ZenbiCalendarDataUpdateCoordinator(hass, client, entry)

    # Perform initial data fetch
    await coordinator.async_config_entry_first_refresh()

    # Migrate legacy unnamed entities/storage for single-child setups before forwarding platforms
    await async_migrate_legacy_entities(hass, entry, coordinator)
    if coordinator.data:
        coordinator.set_known_student_ids({s.id for s in coordinator.data.students})

    hass.data[DOMAIN][entry.entry_id] = coordinator
    if hasattr(entry, "runtime_data"):
        entry.runtime_data = coordinator

    # Forward setup to platforms (calendar, todo, sensor)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Register file download view once across all Zenbi entries
    if not hass.data[DOMAIN].get("_view_registered"):
        if hasattr(hass, "http") and hasattr(hass.http, "register_view"):
            hass.http.register_view(ZenbiFileDownloadView())
        hass.data[DOMAIN]["_view_registered"] = True

    # Register options update listener
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a Zenbi config entry."""
    # 1. Stop the background refresh loop BEFORE platform entities start tearing down,
    #    to prevent an in-flight coordinator refresh from racing entity removal.
    coordinator = getattr(entry, "runtime_data", None) or hass.data.get(DOMAIN, {}).get(
        entry.entry_id
    )
    if coordinator and hasattr(coordinator, "async_shutdown"):
        await coordinator.async_shutdown()

    # Close only if the client owns its fallback session (never close HA's shared session)
    if (
        coordinator
        and getattr(getattr(coordinator, "client", None), "_owns_session", False) is True
        and hasattr(coordinator.client, "close")
    ):
        await coordinator.client.close()

    # 2. Now safely unload all platform entities.
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
        if hasattr(entry, "runtime_data"):
            entry.runtime_data = None

    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Handle cleanup when a Zenbi config entry is deleted by the user.

    Home Assistant Core automatically purges associated EntityRegistry and
    DeviceRegistry entries. This hook deletes custom persistent .storage files.
    """
    _LOGGER.debug("Removing persistent Zenbi storage for entry %s", entry.entry_id)
    store = Store(hass, STORAGE_VERSION, STORAGE_KEY_TODO.format(entry_id=entry.entry_id))
    try:
        await store.async_remove()
        _LOGGER.debug("Successfully removed Zenbi storage for entry %s", entry.entry_id)
    except Exception as err:
        _LOGGER.warning(
            "Error removing persistent Zenbi storage for entry %s: %s",
            entry.entry_id,
            err,
        )


async def async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the config entry when options change."""
    await hass.config_entries.async_reload(entry.entry_id)
