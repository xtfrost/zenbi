"""Constants for the Zenbi integration."""

import re
import unicodedata

DOMAIN = "zenbi"

# Configuration keys
CONF_USERNAME = "username"
CONF_PASSWORD = "password"
CONF_UNIQUE_DEVICE_ID = "unique_device_id"
CONF_CALENDAR_SYNC_INTERVAL_HOURS = "calendar_sync_interval_hours"
CONF_FILE_PROXY_SECRET = "file_proxy_secret"

# Default values
DEFAULT_CALENDAR_SYNC_INTERVAL_HOURS = 6

# HTTP & Caching Limits
HTTP_REQUEST_TIMEOUT_SECONDS = 30
FILE_PROXY_CHUNK_SIZE = 65536
FILE_PROXY_MAX_BYTES = 50 * 1024 * 1024
ON_DEMAND_CACHE_TTL_SECONDS = 7200
ON_DEMAND_CACHE_MAX_ENTRIES = 64
SAS_URL_CACHE_MAX_ENTRIES = 128

# API Defaults
BASE_URL = "https://app.zenbi.dk"
TWO_FACTOR_NULL_GUID = "00000000-0000-0000-0000-000000000000"
PERSON_FIELD_FULL_NAME = "9689cfbf-868d-451d-af83-61502e188731"
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

# Endpoints
ENDPOINT_AUTHENTICATE = "/api/authentication/api/v1/account/authenticate"
ENDPOINT_GLOBALDATA = "/api/authentication/api/v1/globaldata"
ENDPOINT_CALENDAR_ITEMS = "/api/calendar/api/v1/calendaritems/own/relation/users"
ENDPOINT_PLANNING_LABELS = "/api/planning/api/v1/home/label"
ENDPOINT_HOMEWORKS = "/api/calendar/api/v1/homeworks/relations"
ENDPOINT_WEEKLY_SCHEDULES = "/api/homework/api/v1/weeklyschedules/relations"
ENDPOINT_WEEKLY_SCHEDULE_FILE_DOWNLOAD = "/api/homework/api/v1/weeklyschedule/filedownload"

# Platforms
PLATFORMS = ["calendar", "todo", "sensor"]

# Storage constants
# IMPORTANT: Do NOT increment STORAGE_VERSION without also updating async_remove_entry
# in __init__.py and adding a data-migration path in todo.py. The Store key used in
# async_remove_entry must always match the version written by the todo platform,
# otherwise the .storage file will not be deleted on uninstallation.
STORAGE_VERSION = 1
STORAGE_KEY_TODO = f"{DOMAIN}.{{entry_id}}"


def slugify_name(name: str) -> str:
    """Create a clean, ASCII-safe lowercased slug from a name for entity/unique IDs."""
    text = name.lower().replace("æ", "ae").replace("ø", "o").replace("å", "a")
    normalized = unicodedata.normalize("NFKD", text)
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "_", ascii_text).strip("_")
