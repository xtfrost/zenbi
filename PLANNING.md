# PLANNING.md: Zenbi Home Assistant Integration Baseline & Roadmap

This document serves as the retroactive architectural baseline, test coverage audit, debt register, and forward roadmap for the **Zenbi Home Assistant Integration** (`custom_components/zenbi`).

---

## 1. Current State & Architecture

The integration connects Home Assistant to the Danish school communication platform Zenbi (`https://app.zenbi.dk`). It is engineered to Home Assistant Core standards with asynchronous I/O, HACS packaging compatibility, and localization.

### 1.1 Directory Structure

```text
hacs.json                 # HACS integration metadata and minimum HA requirements
info.md                   # HACS UI landing and information overview
README.md                 # Full repository and integration documentation
PLANNING.md               # Architectural roadmap and baseline tracking
AGENTS.md                 # Operational guidelines and Definition of Done

custom_components/zenbi/
├── __init__.py           # Lifecycle hooks: setup, unload, reload listeners, async_remove_entry
├── manifest.json         # Component metadata, version 1.0.0, cloud_polling
├── const.py              # Constants, endpoints, default intervals, User-Agent, storage keys
├── coordinator.py        # DataUpdateCoordinator (14-day rolling window, asyncio.gather)
├── calendar.py           # CalendarEntity platform (Schedule, Planning, WeeklyMessages)
├── todo.py               # TodoListEntity platform (Homework with Store persistence)
├── sensor.py             # Sensor platform (Weekly plan markdown sensor per student)
├── config_flow.py        # UI config flow & reauth modal
├── options_flow.py       # UI options flow (configurable polling intervals)
├── diagnostics.py        # Credential redaction and diagnostics exporter
├── strings.json          # Translation template strings
├── translations/
│   ├── da.json           # Danish localization (Skema, Årsplan, Ugebreve, Lektier)
│   └── en.json           # English localization
└── api/                  # Internal API client (HACS-only target, no PyPI extraction)
    ├── __init__.py       # Package exports
    ├── client.py         # Async HTTP client (JWT auto-refresh, stable device ID)
    ├── exceptions.py     # Custom exception hierarchy
    └── models.py         # Strongly-typed dataclasses & Quill Delta to Markdown parser

scripts/
└── test_live.py          # Standalone CLI diagnostic tool with session token caching

tests/
├── conftest.py           # Lightweight Home Assistant shims & mock fixtures
├── test_api_client.py    # Unit tests for client, models, and parser
└── test_integration.py   # Integration tests for coordinator, entities, and flows
```

> [!NOTE]
> **HACS-Only Architectural Decision**: This integration is maintained exclusively as a HACS custom integration and will not be submitted to Home Assistant Core. Consequently, the `custom_components/zenbi/api/` package remains structured directly within the integration directory. There is no requirement for PyPI extraction, enabling rapid iteration, zero third-party packaging overhead, and direct model cohesion.

### 1.2 Implemented Components

#### Calendar Entities (`calendar.py`)
- **`ZenbiScheduleCalendarEntity` (`calendar.zenbi_schedule` / "Skema")**:
  - Timed lesson entries with subject title, start/end timestamps, and classroom resources.
  - Automatically correlates and appends related **homework** tasks.
  - Exposes metadata (`substitutes`, `note`, `planning_icon`, `planning_color`, `homework` array) in `extra_state_attributes`.
  - Implements `entity_registry_enabled_default`: automatically enabled if classes exist in the current window.
- **`ZenbiPlanningCalendarEntity` (`calendar.zenbi_planning` / "Årsplan")**:
  - All-day calendar events for school-wide milestones, holidays, and semester themes.
  - Implements exclusive date conversion (`start` to `end + 1 day`) compliant with Home Assistant calendar standards.
  - Implements `entity_registry_enabled_default`: defaults to **disabled** when the school does not publish planning labels (`[]`), avoiding dashboard clutter while remaining user-toggleable.
- **`ZenbiWeeklyMessagesCalendarEntity` (`calendar.zenbi_weekly_messages` / "Ugebreve")**:
  - 7-day all-day events representing weekly class newsletters and schedules ("Ugeplaner").
  - Derives summary title from first text line or attachment name.
  - Formats rich text descriptions and lists attachment file names.
  - Implements `entity_registry_enabled_default`: enabled if weekly messages exist.

#### Data Coordinator (`coordinator.py`)
- **Rolling Window**: Computes a rolling 14-day window (Monday 00:00:00 to Monday 00:00:00 14 days later) strictly in `Europe/Copenhagen` time.
- **Concurrent Polling**: Executes `asyncio.gather(..., return_exceptions=True)` across all four endpoints (`calendaritems`, `homeworks`, `weeklyschedules`, `labels`).
- **Resilience & Fault Isolation**: Failures in secondary endpoints (`planning_labels`, `weekly_schedules`, `homeworks`) log warnings and fall back to empty collections without interrupting core timetable updates.
- **On-Demand Queries**: `async_get_calendar_items()` and `async_get_weekly_schedules()` check in-memory cache first; if requested range exceeds the 14-day window, queries the API on-demand.
- **Zero Memory Leaks**: State payload (`ZenbiCalendarData`) is cleanly replaced on each coordinator cycle; no unbounded historical collections.

#### Config & Options Flows (`config_flow.py`, `options_flow.py`)
- **Initial Setup**: Accepts username, password, and optional `unique_device_id`.
- **Anti-Spam Login ID**: If device ID is omitted, computes a deterministic UUID (`uuid.uuid5(uuid.NAMESPACE_DNS, f"zenbi-device-{username.lower()}")`), eliminating "new browser login" security alert emails from Zenbi.
- **Re-Authentication Flow**: Native `async_step_reauth` and `async_step_reauth_confirm` dialogs allow updating passwords directly without re-adding the integration.
- **Options Flow**: Configurable `calendar_sync_interval_hours` (default 6h).

#### API Client Layer (`api/client.py`, `api/models.py`)
- **Authentication**: Authenticates with two-factor null GUID (`00000000-0000-0000-0000-000000000000`) and device ID.
- **Session Pooling**: Injects and respects Home Assistant's shared `aiohttp.ClientSession` (`async_get_clientsession(hass)`).
- **JWT Expiry Management**: Parses unverified token payload `exp` timestamp to proactively detect expiry, and automatically retries requests on HTTP 401.
- **Browser User-Agent**: Transmits standard Chrome desktop `User-Agent` headers.
- **Quill Delta Parser**: Translates Zenbi's internal JSON AST into clean GitHub/HA Markdown, supporting bold, italics, headers, links, bullet lists (`- `), ordered lists (`1. `), HTML entities, and Danish characters (`æ`, `ø`, `å`, `Æ`, `Ø`, `Å`).

---

## 2. Verified Coverage vs. Untested Paths

### 2.1 Verified Coverage (36 Passing Automated Tests)
Automated tests in `tests/` execute via `pytest` without requiring a full Home Assistant installation, using lightweight shims in `tests/conftest.py`.

| Area | Verified Behaviors |
| :--- | :--- |
| **JWT & Auth** | Token `exp` decoding, successful auth payload parsing, invalid credentials (401), server errors (500), missing token in auth response, network failures, request auto-retry on 401, session ownership (`close()` for owned vs. injected sessions). |
| **API Endpoints** | Fetching calendar items (list & wrapped dict payloads), empty response handling, planning labels, homework, weekly schedules, on-demand query fallback outside 14-day window, notification stub (`[]`). |
| **Parser & Models** | Quill Delta formatting (bold, italic, headers, bullets, ordered lists, links), HTML unescape, Danish Unicode preservation (`æ`, `ø`, `å`, `Æ`, `Ø`, `Å`). |
| **Device ID** | Stable deterministic UUID generation (`uuid.uuid5`), case-insensitive username normalization. |
| **Coordinator** | Successful data aggregation, rolling 14-day window date math (both tz-aware and tz-naive inputs), on-demand caching vs. API queries, concurrent partial error isolation (`asyncio.gather`). |
| **Calendar Entities** | Timed event conversion, all-day event boundary conversion (+1 day), 7-day weekly schedule conversion, extra state attributes, `entity_registry_enabled_default` logic when empty vs. populated, graceful handling of malformed datetime/content payloads. |
| **Flows & Lifecycle** | Config flow setup, invalid credentials handling, options flow update, entry setup (`async_setup_entry`), entry unload (`async_unload_entry`), reauth flow password update, reload, and connection error resilience. |
| **Diagnostics** | Diagnostic dictionary structure, credential redaction (`password`, `unique_device_id`, tokens), runtime data integration. |

### 2.2 Untested Code Paths & Future Targets
1. **API Client**:
   - `get_notifications()`: Pending discovery of real notification endpoints in Phase 5.
2. **Options Flow**:
   - Boundary validation for user-submitted sync intervals (schema enforces `min=1`).
3. **Multi-Student Accounts**:
   - Real-world multi-child relation payloads from `/calendaritems/own/relation/users`.

---

## 3. API & Data Flow Audit

### 3.1 Endpoint Mapping

```mermaid
flowchart TD
    subgraph Zenbi API
        AUTH["/api/authentication/api/v1/account/authenticate"]
        GLOBAL["/api/authentication/api/v1/globaldata"]
        CAL["/api/calendar/api/v1/calendaritems/own/relation/users"]
        HW["/api/calendar/api/v1/homeworks/relations"]
        WS["/api/homework/api/v1/weeklyschedules/relations"]
        PLAN["/api/planning/api/v1/home/label"]
    end

    subgraph ZenbiApiClient
        CLIENT_AUTH["authenticate()"]
        CLIENT_GLOBAL["get_global_data()"]
        CLIENT_CAL["get_calendar_items(start, end)"]
        CLIENT_HW["get_homework(start, end)"]
        CLIENT_WS["get_weekly_schedules(start, end)"]
        CLIENT_PLAN["get_planning_labels(timeframe_id)"]
    end

    subgraph Coordinator
        COORD["ZenbiCalendarDataUpdateCoordinator\n_async_update_data()"]
        CORRELATE["Correlate homework to calendar items by calendarItemId"]
        DATA["ZenbiCalendarData"]
    end

    subgraph Entities
        E_SCHED["calendar.zenbi_schedule"]
        E_WS["calendar.zenbi_weekly_messages"]
        E_PLAN["calendar.zenbi_planning"]
    end

    AUTH --> CLIENT_AUTH
    GLOBAL --> CLIENT_GLOBAL
    CAL --> CLIENT_CAL
    HW --> CLIENT_HW
    WS --> CLIENT_WS
    PLAN --> CLIENT_PLAN

    CLIENT_CAL --> COORD
    CLIENT_HW --> COORD
    CLIENT_WS --> COORD
    CLIENT_PLAN --> COORD

    COORD --> CORRELATE
    CORRELATE --> DATA

    DATA --> E_SCHED
    DATA --> E_WS
    DATA --> E_PLAN
```

### 3.2 Key Data Transformations
- **Date Formatting**: `format_zenbi_datetime(dt)` transforms local or UTC timestamps to Copenhagen time with 3-digit millisecond precision (`2026-09-14T00:00:00.000+02:00`), required by Zenbi's ASP.NET backend.
- **Quill Delta Parsing**: Rich text payloads in format `{"ops": [{"insert": "..."}, ...]}` pass through `parse_quill_delta()` to convert linebreaks, block attributes (`list: bullet`, `list: ordered`), headers, and inline styles into standard Markdown.
- **Homework Correlation**: Homework items from `/homeworks/relations` carry `calendarItemId`. The coordinator maps them into a dictionary by `calendarItemId` and attaches matching assignments to `ZenbiCalendarItem.homework`.
- **All-Day Event Boundary**: All-day planning and weekly schedule events convert inclusive API dates to exclusive Home Assistant end dates (`end_date = start_date + 1 day` or `+ 7 days`).

---

## 4. Known Debt & Fragile Areas

### 4.1 Architectural & Deprecation Considerations
- **`entry.runtime_data` vs. `hass.data[DOMAIN]`**:
  - In Home Assistant 2024.x+, storing coordinator references on `entry.runtime_data` is preferred. Currently, both `hass.data[DOMAIN][entry.entry_id]` and `entry.runtime_data` are assigned in `__init__.py`, but `diagnostics.py` and `calendar.py` still read from `hass.data[DOMAIN]`.
- **Timezone Fallback**:
  - If Python's `zoneinfo` cannot load `Europe/Copenhagen` (e.g. stripped minimal Linux containers without `tzdata`), `get_copenhagen_tz()` falls back to system local timezone or UTC. While `tzdata` is listed in project requirements, environments lacking tzdata could experience UTC offset filtering discrepancies.

### 4.2 API Quirks & Edge Cases
- **Multi-Student / Multi-Child Ambiguity**:
  - Current API queries use `/calendaritems/own/relation/users`. For parents with multiple children enrolled in Zenbi, all children's classes may return in a single unified stream. The API includes `participantModels` and participant IDs, but the integration currently merges all items into one schedule calendar without per-child filtering or entity splitting.
- **Attachment URLs**:
  - Attachments in homework and weekly schedules only display file names (`name` / `title`). Resolving download links requires authenticating against Zenbi's file download endpoints and generating temporary download tokens.
- **Timeframe ID Resolution**:
  - The planning labels endpoint requires a `timeframeId`. If `get_global_data()` fails or returns no active timeframe ID, planning labels cannot be queried.

---

## 5. Backlog & Next Phases

### Phase 2: Test Suite Expansion & Hardening (Completed)
- [x] **Branch Coverage**: Added tests for untested branches (`async_get_weekly_schedules` on-demand out of window, corrupted payload exception handling in entities, missing token error, connection error in reauth).
- [x] **Runtime Data Modernization**: Migrated `calendar.py` and `diagnostics.py` to use `entry.runtime_data` with backward-compatible fallback.
- [x] **Naive Datetime Verification**: Added automated test verifying Copenhagen timezone attachment when naive datetimes are passed.
- [x] **Session Ownership & Stub Verification**: Added tests for `close()` behavior on owned vs. external sessions and `get_notifications()` placeholder.

### Phase 3: Student Discovery & Native Homework Todo Platform (Completed)
- [x] **Student Discovery**:
  - Extracted student identity from `participantModels` via `ZenbiCalendarItem.student_names` and `extract_student_names()`.
  - Contextualized device info with student name (`Zenbi ({student_name})`) with fallback to account title.
- [x] **Native Home Assistant `todo` Platform**:
  - Implemented [`custom_components/zenbi/todo.py`](file:///c:/Users/Thomas/Documents/Projects/ZenbiIntegration/custom_components/zenbi/todo.py) with `ZenbiHomeworkTodoListEntity`.
  - Registered `"todo"` in `const.PLATFORMS`.
  - Populated `TodoItem` items from `ZenbiHomework` with summary (`Subject: Preview`), full description + attachment filenames, and due date.
  - Interactive status toggling (`NEEDS_ACTION` <-> `COMPLETED`) via `async_update_todo_item` preserving completion state.
- [x] **Localization**:
  - Synchronized `entity.todo.homework.name` ("Homework" / "Lektier") across `strings.json`, `en.json`, and `da.json`.
- [x] **Automated Testing**:
  - Registered `homeassistant.components.todo` shims in `tests/conftest.py`.
  - Added unit test in `tests/test_api_client.py` and 5 integration tests in `tests/test_integration.py`.
  - Verified 100% pass rate (42/42 tests passing).

---

### Phase 4: Safe Operation, Lifecycle Management & Cleanup (Completed)
- [x] **Lifecycle & Unloading**:
  - Implemented `async_unload_entry` in `custom_components/zenbi/__init__.py` invoking `await coordinator.async_shutdown()` to cancel background timers and free resources.
  - **Shared Session Preserved**: Does not close shared `aiohttp` session (`async_get_clientsession(hass)`), preventing crashes in other integrations.
  - Implemented `async_remove_entry` for clean uninstallation.
- [x] **Storage Integrity & Cleanup**:
  - Integrated `homeassistant.helpers.storage.Store` to asynchronously persist completed homework IDs (`_completed_ids`) across reboots (`.storage/zenbi.<entry_id>`).
  - Added `store.async_remove()` in `async_remove_entry` to permanently delete `.storage` files when uninstalled.
  - Relies on Home Assistant Core's native cleanup for Entity Registry and Device Registry.
  - Verified zero injection into `local_calendar` or `local_todo`.
- [x] **Event Loop Safety & Throttling**:
  - 100% asynchronous networking via `aiohttp`.
  - Throttled state writes (`async_write_ha_state()`) limited to user action and scheduled coordinator polls.
  - Exposed only next events in state machine to prevent `recorder` database bloat, serving date ranges on-demand via `async_get_events()`.
- [x] **Automated Testing**:
  - Added mock `Store` to `tests/conftest.py`.
  - Added 4 new integration tests in `tests/test_integration.py` covering unload shutdown, shared session preservation, storage removal, and store persistence.
  - Verified 100% pass rate (46/46 tests passing).

---

### Phase 5: Multi-Student Architecture & Weekly Plan Dashboard Sensor (Completed)
- [x] **Multi-Student Device & Entity Partitioning**:
  - Automatically segment discovered students (`coordinator.data.students`) into dedicated Home Assistant devices:
    - **Student Device** (`Zenbi ({student_name})`): Contains that student's Schedule Calendar (`schedule`), Homework Todo List (`homework`), and Weekly Plan Sensor (`weekly_plan`).
    - **School Device** (`Zenbi (School)`): Contains school-wide Planning Calendar (`planning`), school-wide Weekly Messages Calendar (`weekly_messages`), and any unassigned schedule events.
    - **Consistent Model**: Architecture remains uniform whether 1 or multiple students are enrolled.
- [x] **Strict Student Filtering**:
  - Filter `ZenbiCalendarItem` and correlated `ZenbiHomework` strictly by `student in item.student_names`.
  - Unassigned / general events route to the shared School device.
- [x] **Dedicated Weekly Plan Sensor Platform (`sensor.py`)**:
  - Implement `ZenbiWeeklyPlanSensor(CoordinatorEntity, SensorEntity)`.
  - State: Week number or message title (e.g. `Uge 39 - Dansk tema`), capped at 255 characters.
  - Smart active-week grouping across concurrent schedules; body merging with headers `# Title` and dividers `---`.
  - Extra state attributes: `current_week_plan` (clean parsed Markdown of active week), `next_week_plan` (clean parsed Markdown of upcoming week), `files` (aggregated attachment list), `start_date`, `end_date`.
  - Perfect for native Lovelace Markdown cards: `{{ state_attr('sensor.zenbi_albert_weekly_plan', 'current_week_plan') }}`.
- [x] **Multi-Student Todo Storage**:
  - Updated `todo.py` storage schema to persist `_completed_ids` per student list in `.storage/zenbi.<entry_id>`.
- [x] **Platform & Localization Updates**:
  - Added `"sensor"` to `const.PLATFORMS`.
  - Synchronized translation keys in `strings.json`, `da.json`, and `en.json` for `weekly_plan`.
  - Updated `info.md` and `README.md` with multi-student architecture and Markdown card examples.
- [x] **Automated Testing**:
  - Added `homeassistant.components.sensor` shims to `tests/conftest.py`.
  - Added unit and integration tests verifying multi-student entity separation, strict filtering, and sensor attributes (55/55 passing).

---

### Phase 6: On-Demand File Download Proxy View (Completed)
- [x] **API Endpoint Client Integration**:
  - Implemented `get_weekly_schedule_file_download_url(file_id: str)` in `ZenbiApiClient` querying `/api/homework/api/v1/weeklyschedule/filedownload?id={file_id}`.
  - Returns fresh ephemeral Azure Blob SAS URL.
- [x] **Home Assistant HTTP View (`http.py`)**:
  - Created `ZenbiFileDownloadView(HomeAssistantView)` registered at `/api/zenbi/file/{entry_id}/{file_id}`.
  - On request, looks up coordinator for `entry_id`, fetches fresh SAS URL via API client, and redirects (`HTTP 302 Found`).
  - Protected via unguessable entry/file UUIDs (`requires_auth = False`) to support companion apps, wall tablets, and web views without bearer token issues.
- [x] **Entity Presentation Updates**:
  - In `sensor.py`, embeds clickable Markdown links `[File Name](/api/zenbi/file/{entry_id}/{file_id})` in `current_week_plan`.
  - In `extra_state_attributes["files"]`, outputs structured dicts `{"name": str, "id": str, "url": str}`.
  - In `calendar.py` and `todo.py`, attaches proxy download links where file IDs are present.
- [x] **CLI & Automated Verification**:
  - Updated `scripts/test_live.py` with file download preview and live verification test.
  - Added `homeassistant.components.http` mock shims to `tests/conftest.py`.
  - Added unit and integration tests for API client and HTTP view (58/58 passing).

---

### Phase 7: Diagnostic Sync Status Sensor, Options Flow & Lovelace Documentation (Completed)
- [x] **Data Coordinator Health Tracking (`coordinator.py`)**:
  - Track `last_sync_success: Optional[datetime]`, `last_sync_status: str`, `last_error: Optional[str]`, and `consecutive_failures: int`.
  - Update timestamps and counters on sync success and failure cycles.
- [x] **Diagnostic Timestamp Sensor (`sensor.py`)**:
  - Implemented `ZenbiLastSyncedSensor(CoordinatorEntity, SensorEntity)`.
  - Device Class: `SensorDeviceClass.TIMESTAMP`, Entity Category: `EntityCategory.DIAGNOSTIC`.
  - Assigned to the primary School / Integration service device (`sensor.zenbi_last_synced`).
  - Extra state attributes: `last_status`, `last_error`, `consecutive_failures`, `rolling_window_start`, `rolling_window_end`.
- [x] **Options Flow Number Box Input (`options_flow.py`)**:
  - Switched sync interval fields from auto-slider to `NumberSelector` with `NumberSelectorMode.BOX` for precise numeric input.
- [x] **Localization**:
  - Synchronized translation key `last_synced` across `strings.json`, `da.json` ("Sidst synkroniseret"), and `en.json` ("Last Synced").
- [x] **Dashboard Documentation (`README.md` & `info.md`)**:
  - Documented complete Lovelace dashboard configurations:
    - Sync status Tile / Glance card.
    - Weekly Plan Markdown card with clickable attachment downloads.
    - Schedule Calendar card.
    - Homework To-do list card.
    - Full vertical-stack student dashboard.
- [x] **Automated Testing**:
  - Added unit and integration tests verifying sensor state, attributes, resilience across errors, device attachment, and number selector configuration (60/60 passing).

---

### Phase 8: Homework Calendar Badges & On-Demand Historical Range Caching (Completed)
- [x] **Calendar Event Presentation (`calendar.py`)**:
  - Add visual homework badge indicator `{subject} 📚` to event summaries when homework is assigned.
  - Format event description with `### Lektier`, due date (`Afleveringsfrist`), added/updated date (`Oprettet / opdateret`), homework description, and on-demand proxy download links (`[File Name](/api/zenbi/file/{entry_id}/{file_id})`).
- [x] **On-Demand Historical Range Caching (`coordinator.py`)**:
  - Implement an in-memory TTL cache (2-hour TTL) for on-demand date range queries outside the rolling window (`async_get_calendar_items`).
  - Cache results across repeated calendar browsing navigation to prevent duplicate API requests.
- [x] **Automated Testing**:
  - Added integration tests verifying homework badge in event summary, description metadata formatting, and on-demand cache hits (61/61 passing).

---

### Phase 9: Sync Interval Tuning & Notification Code Cleanup (Completed)
- [x] **Calendar Polling Interval**: Set default calendar sync interval to 6 hours (`DEFAULT_CALENDAR_SYNC_INTERVAL_HOURS = 6`).
- [x] **Notification Cleanup**:
  - Remove `CONF_NOTIFICATION_SYNC_INTERVAL_MINS` and `DEFAULT_NOTIFICATION_SYNC_INTERVAL_MINS` from `const.py`.
  - Remove notification sync option from `options_flow.py` and `config_flow.py`.
  - Remove `get_notifications` stub method from `api/client.py`.
  - Remove notification translations from `strings.json`, `translations/da.json`, and `translations/en.json`.
  - Remove notification options documentation from `README.md`.

---

### Phase 10: Markdown Title Stripping & Lovelace Download Link Fix (Completed)
- [x] **Markdown Stripping Helper (`api/models.py`)**:
  - Implement `strip_markdown(text: str) -> str` to strip bold (`**`, `__`), italics (`*`, `_`), headers (`#`), links (`[text](url)`), and list markers from line beginnings and endings.
  - Update `ZenbiWeeklySchedule.from_dict` to use `strip_markdown` on candidate title lines, preventing trailing asterisks like `"Kære forældre i Pluto**"`.
  - Update `calendar.py` weekly message event summary to apply `strip_markdown`.
- [x] **Lovelace Markdown File Links (`sensor.py`, `calendar.py`, `scripts/test_live.py`)**:
  - Replace standard relative markdown links `[name](/api/zenbi/file/...)` with `<a href="/api/zenbi/file/..." target="_blank" download>name</a>`.
  - This prevents Home Assistant's frontend SPA router from intercepting clicks and redirecting to the default dashboard view, allowing native browser download.
- [x] **Documentation & Dashboard Recommendations (`README.md`, `info.md`)**:
  - Document link behavior and Lovelace card examples.
- [x] **Automated Testing**:
  - Added tests for `strip_markdown` with bold, italic, headers, and trailing asterisks.

---

### Phase 11: Inline Image Rendering in Weekly Plan & SAS Caching (Completed)
- [x] **Image Detection & Inline Rendering (`sensor.py`)**:
  - Add image file detection helper (`is_image_filename`).
  - Partition weekly plan attachments into images vs. documents.
  - Render image attachments inline at full width (`max-width: 100%; border-radius: 8px`) wrapped in `<a href="..." target="_blank">` to open full-resolution in a new tab.
  - Render non-image documents (PDFs, docs) under `### Vedhæftede filer` as download links.
  - Handle image-only plans gracefully where no description text exists.
- [x] **SAS URL Caching (`api/client.py`)**:
  - Implement an in-memory TTL cache (50 minutes) in `get_weekly_schedule_file_download_url` to avoid redundant API queries when images are rendered on dashboards.
- [x] **Documentation (`README.md`, `info.md`)**:
  - Document inline image rendering and Lovelace card appearance.
- [x] **Automated Testing**:
  - Added unit and integration tests verifying image detection, inline HTML rendering, document separation, and SAS URL caching (63/63 passing).

---

### Phase 12: Non-Image File Extension Normalization & Attachment Metadata Enrichment (Completed)
- [x] **File Display Name Formatting (`sensor.py`, `calendar.py`)**:
  - Add helper `format_attachment_display_name(file_info: Dict[str, Any], is_image: bool = False) -> str`.
  - When an attachment is not an image and has an `extension` field (e.g., `"pdf"`, `"docx"`), append `.{extension}` to its display name if not already present.
  - Keep image attachment display names clean without forcing redundant file extensions into visual titles.
- [x] **Weekly Plan Sensor Attributes Enrichment (`sensor.py`)**:
  - In `attrs["files"]`, include structured metadata: `name` (formatted display name), `extension`, `size` (bytes), `is_image` (bool), `id`, and proxy `url`.
- [x] **Calendar Entity Formatting (`calendar.py`)**:
  - Update homework attachment downloads in `ZenbiScheduleCalendarEntity` and weekly message attachment downloads / attributes in `ZenbiWeeklyMessagesCalendarEntity` to use `format_attachment_display_name`.
- [x] **Documentation (`README.md`)**:
  - Document the structured `files` attribute schema and file extension display.
- [x] **Automated Testing**:
  - Added tests in `tests/test_integration.py` verifying display name extension appending for non-image files, preservation of image names, and `files` attribute schema (64/64 passing).

---

### Phase 13: Clean Plain-Text Calendar Descriptions & Inline Browser File Previews (Completed)
- [x] **Clean Plain-Text Calendar Descriptions (`calendar.py`)**:
  - Remove raw HTML tags (`<a href...>`) and markdown formatting (`###`, `**bold**`, `---`) from CalendarEvent descriptions.
  - Render clean, human-readable plain text:
    - `Lektier:` instead of `### Lektier`
    - `Afleveringsfrist: {date}` instead of `**Afleveringsfrist:**`
    - `Oprettet / opdateret: {date}` instead of `**Oprettet / opdateret:**`
    - Bullet list of file attachment names (`- {display_name}`) without raw HTML link tags.
- [x] **Inline Browser File Previews (`http.py`)**:
  - Proxy upstream files directly with `Content-Disposition: inline`, `Cache-Control`, and appropriate `Content-Type`.
  - Override Azure Blob SAS URL's forced `rscd=attachment` without breaking SAS token signature.
  - Browsers now preview images full size in the browser tab when opening attachments, rather than triggering an unwanted file download dialog.
- [x] **Automated Testing**:
  - Updated calendar event tests in `tests/test_integration.py` to verify clean plain-text descriptions without HTML or markdown asterisks.
  - Updated and added HTTP view tests verifying `Content-Disposition: inline` and body forwarding (64/64 passing).

---

### Phase 14: Agenda Today & Agenda Tomorrow Attributes for Automation & Visibility (Completed)
- [x] **Schedule Calendar Entity Attributes (`calendar.py`)**:
  - In `ZenbiScheduleCalendarEntity.extra_state_attributes`, compute and expose:
    - `agenda_today`: Chronologically sorted list of all classes/lessons scheduled for today (`today = dt_util.now().date()`).
    - `agenda_tomorrow`: Chronologically sorted list of all classes/lessons scheduled for tomorrow (`tomorrow = today + timedelta(days=1)`).
    - `classes_today`: Integer count of classes scheduled today.
    - `classes_tomorrow`: Integer count of classes scheduled tomorrow.
  - Structure each item cleanly for automation/template access:
    - `title`: Subject name (e.g. `"Dansk"`).
    - `start`: ISO datetime string.
    - `end`: ISO datetime string.
    - `start_time`: Formatted local time string (e.g. `"08:00"`).
    - `end_time`: Formatted local time string (e.g. `"08:45"`).
    - `time`: Formatted range (e.g. `"08:00 - 08:45"`).
    - `location`: Room/location string or `None`.
    - `substitutes`: List of substitute teacher names or empty list.
    - `has_homework`: Boolean flag.
    - `homework`: List of homework summaries (due date, description, files) if present.
    - `note`: Teacher note if present.
- [x] **Documentation (`README.md`)**:
  - Document `agenda_today` and `agenda_tomorrow` attributes.
  - Provide ready-to-use template examples for Automations and Lovelace Card Visibility.
- [x] **Automated Testing**:
  - Added tests in `tests/test_integration.py` verifying `agenda_today` and `agenda_tomorrow` filtering, time parsing, homework correlation, and safe default fallback (65/65 passing).

---

### Phase 15: Automatic Monday Week Transition & Midnight Boundary Bugfix (Completed)
- [x] **Midnight Boundary Handling (`sensor.py`)**:
  - In `ZenbiWeeklyPlanSensor._get_dates`:
    - Check if `end_dt` (or parsed ISO string) has time `00:00:00`.
    - If `00:00:00`, treat the date as an exclusive boundary representing midnight at the start of the day. The effective inclusive last date is `(end_dt - 1 second).date()` (i.e. Sunday, not Monday).
- [x] **Transition Day Resolution (`sensor.py`)**:
  - In `ZenbiWeeklyPlanSensor._get_active_and_next_groups`:
    - When multiple weekly schedules overlap or cover `today`, collect all matching windows and pick the one with the latest `start_d <= today` (the newly starting week rather than the expiring previous week).
- [x] **Automated Testing**:
  - Added integration tests in `tests/test_integration.py` simulating Sunday and Monday transitions across midnight (66/66 passing).

---

### Phase 16: Hourly Polling Verification & Automation/Dashboard Examples (Completed)
- [x] **Technical Safety Verification**:
  - Confirmed rate limit safety of 1-hour polling: 4 GET queries/hour = 96 queries/day, persistent JWT reuse (24h+ validity), Chrome browser User-Agent header, connection reuse via aiohttp. Zero risk of account ban or IP rate limiting.
  - Documented the UI procedure in `README.md` to configure the 1-hour interval under Settings > Devices & Services > Zenbi > Configure.
- [x] **Examples Directory (`examples/`)**:
  - `examples/automations/notify_new_homework.yaml`: Alert parents when new homework is added or updated.
  - `examples/automations/notify_new_weekly_plan.yaml`: Alert parents when a new weekly schedule/plan is posted.
  - `examples/automations/morning_schedule_briefing.yaml`: Daily morning briefing with classes, homework status, and teacher notes using `agenda_today`.
  - `examples/dashboards/school_dashboard_card.yaml`: Lovelace card configurations for schedule, weekly plan with attachments, and homework todos.
- [x] **Documentation Updates (`README.md`)**:
  - Linked to `examples/` directory and included guidance on 1-hour polling.

---

### Phase 17: Split Weekly Plan into Current and Next Week Sensors with Numeric States (Completed)
- [x] **Sensor Architecture (`sensor.py`)**:
  - Refactored `ZenbiWeeklyPlanBaseSensor` with shared date parsing, attachment partitioning, and link formatting.
  - Updated `ZenbiWeeklyPlanSensor`:
    - `native_value`: returns integer count of active week plans/messages (`0`, `1`, `2`, ...).
    - `extra_state_attributes`: `content` (Markdown text), `title`, `start_date`, `end_date`, `files`.
  - Added `ZenbiNextWeeklyPlanSensor`:
    - `_attr_translation_key = "next_weekly_plan"`
    - `_attr_unique_id = f"{entry.entry_id}_{slug}_next_weekly_plan"`
    - `native_value`: returns integer count of next week plans/messages (`0` if none, `1`, `2`, ...).
    - `extra_state_attributes`: `content` (Markdown text), `title`, `start_date`, `end_date`, `files`.
  - Registered both sensors per student in `async_setup_entry`.
- [x] **Translations (`strings.json`, `translations/da.json`, `translations/en.json`)**:
  - Added `next_weekly_plan` translation keys across all locales.
- [x] **Examples & Documentation (`README.md`, `examples/`)**:
  - Updated `examples/automations/notify_new_weekly_plan.yaml` with `numeric_state` trigger above 0.
  - Updated `examples/dashboards/school_dashboard_card.yaml` with conditional card based on `numeric_state > 0`.
  - Updated `README.md` entities table and dashboard card snippets.
- [x] **Automated Testing (`tests/test_integration.py`)**:
  - Added test for `ZenbiNextWeeklyPlanSensor` empty vs populated behavior.
  - Updated all integration tests to verify numeric message count state and `content` attribute (67/67 passing).---

### Phase 18: Planning Calendar & Labels Timeframe Resolution (Completed)
- [x] **Root Cause Identified**:
  - The Zenbi backend returns multiple school year timeframes in `/globaldata` (`timeframes` array).
  - Index 0 was an obsolete/draft timeframe named `"Slettes"` with zero planning labels.
  - The fallback `data["timeframes"][0]` selected this empty timeframe instead of the active school year (`"2026/2027"` with start `2026-08-01` to end `2027-08-01`).
  - Active timeframe `"2026/2027"` contains 57 planning labels including all holiday periods (Efterårsferie, Juleferie, Vinterferie, Påskeferie, etc.).
- [x] **Timeframe Resolution Strategy (`models.py`)**:
  - In `ZenbiGlobalData.from_dict`:
    - Rather than blindly taking `timeframes[0]`, select the timeframe encompassing current date (`start <= now <= end`).
    - Filter out timeframes with names matching "slet" / "slettes" or invalid spans.
- [x] **Label & Type Parsing (`models.py`, `client.py`)**:
  - Parse `labelTypes` to extract label category titles and CSS colors.
  - Parse `date` field in `ZenbiPlanningLabel.from_dict` correctly into ISO date strings.
- [x] **Calendar Entity Improvements (`calendar.py`)**:
  - Merge consecutive identical daily labels (e.g. Efterårsferie Mon-Wed and Thu-Fri) into single multi-day CalendarEvent ranges, creating clean multi-day calendar bars in Home Assistant.
- [x] **Automated Testing**:
  - Unit tests in `test_api_client.py` and `test_integration.py` verifying active timeframe resolution and multi-day label events (70/70 passing).

---

### Phase 19: Code Quality, Robustness & CI Hardening (Completed)

**Scope trigger:** Modifies 9+ source files, coordinator/API logic, entity patterns, GitHub workflows, and tests.
**Status:** Completed — 77/77 tests passing.

#### 1. Objective
Addressed 24 issues identified across the codebase:
- Critical bug fixes: Missing imports (`timezone` in `calendar.py`, `Tuple` in `client.py`), insecure HTTP file proxy view, private method calls, and unguarded on-demand coordinator API calls.
- Robustness & HA patterns: Concurrency lock for auth refresh, singleton timezone object, `async_shutdown` cleanup, modern config flow types, atomic store persistence, deduplicated date parsing, stable label IDs, and sensor measurement state classes.
- CI/CD & Hygiene: Ruff lint workflow, release workflow, pip caching & coverage in tests, action pinning, PII redaction in diagnostics, and expanded test coverage.

#### 2. Work Breakdown & Tickets Completed
- [x] **Ticket 19-A: Critical Bug Fixes**
  - 19-A-1: `calendar.py` — Added missing `timezone` import (`timezone.utc`).
  - 19-A-2: `api/client.py` — Added missing `Tuple` import from `typing`.
  - 19-A-3: `http.py` — Required auth (`requires_auth = True`) on file download proxy view.
  - 19-A-4: `http.py` / `api/client.py` — Exposed public `session` property on `ZenbiApiClient`.
  - 19-A-5: `coordinator.py` — Wrapped on-demand `async_get_calendar_items` and `async_get_weekly_schedules` in error handlers to prevent UI crashes.
- [x] **Ticket 19-B: Robustness & HA Best Practices**
  - 19-B-1: `api/client.py` — Added `asyncio.Lock` around token refresh in `authenticate()` to prevent race conditions.
  - 19-B-2: `api/client.py` — Hoisted `_COPENHAGEN_TZ` to module constant and simplified `get_copenhagen_tz()`.
  - 19-B-3: `coordinator.py` — Simplified `async_shutdown` cleanup.
  - 19-B-4: `config_flow.py` — Replaced deprecated `FlowResult` with `ConfigFlowResult`.
  - 19-B-5: `config_flow.py` — Cleaned up `async_step_reauth` context handling and added docstrings.
  - 19-B-6: `todo.py` — Protected store read-modify-write with `_store_lock`.
  - 19-B-7: `api/models.py` — Deduplicated `_parse_iso` helper function into module-level helper.
  - 19-B-8: `api/models.py` — Replaced non-deterministic `hash()` fallback ID with stable `uuid.uuid5` for planning labels.
  - 19-B-9: `sensor.py` — Added `SensorStateClass.MEASUREMENT` and unit to weekly plan sensors.
- [x] **Ticket 19-C: CI/CD & Low-Priority Polish**
  - 19-C-1: Created `.github/workflows/lint.yaml` with Ruff lint and format checks.
  - 19-C-2: Manual releases maintained (no automated release workflow needed).
  - 19-C-3: Updated `.github/workflows/tests.yaml` with pip caching and coverage report.
  - 19-C-4: Pinned action versions in `hacs.yaml`.
  - 19-C-5: `diagnostics.py` — Redacted `CONF_USERNAME` as PII.
  - 19-C-6: Added tests covering all new behaviors in `tests/test_api_client.py` and `tests/test_integration.py` (77 passing).

---

### Phase 20: Security Hardening, True Multi-Student Architecture & Backwards-Compatible Migration (Completed)

**Scope trigger:** Modifies multiple source files across `api/`, coordinator, platforms, HTTP view, diagnostics, manifest, tests, and documentation.  
**Status:** Completed — 85/85 tests passing, Ruff lint & format clean.  
**Branch:** `feature/security-and-multi-student-hardening`

#### 1. Objective
Address all security, multi-student correctness, backwards-compatibility, and Home Assistant best-practice findings identified during the Phase 19 code review and live API inspection:
- Secure and stream the HTTP file proxy without breaking Lovelace Markdown image rendering or Companion App access.
- Resolve students and group memberships authoritatively from `globaldata` (including vacation resilience, per-student weekly plan filtering, and stable child IDs) while preserving existing entity IDs and dashboards through idempotent Entity/Device Registry and todo-storage migration.
- Fix concurrency, caching, timezone, boundary, and recorder hygiene issues across the codebase, and align documentation and `scripts/test_live.py`.

#### 2. Work Breakdown & Tickets

- [x] **Ticket 20-A: Secured & Streamed File Proxy**
  - **Affected files:** `custom_components/zenbi/http.py`, `custom_components/zenbi/const.py`, `custom_components/zenbi/coordinator.py`, `custom_components/zenbi/utils.py` (new), `custom_components/zenbi/sensor.py`, `custom_components/zenbi/calendar.py`, `custom_components/zenbi/todo.py`, `custom_components/zenbi/diagnostics.py`, `custom_components/zenbi/manifest.json`.
  - **Data flow & security controls:**
    - Keep `requires_auth = False` on `ZenbiFileDownloadView` (`/api/zenbi/file/{entry_id}/{file_id}`) so `<img>` and `<a href>` tags inside Lovelace Markdown cards and the Home Assistant Companion App continue working without Bearer headers.
    - Authenticate every proxy URL with a per-entry HMAC-SHA256 `?token=` query parameter computed over the entry ID and file ID using a persistent per-entry secret (`CONF_FILE_PROXY_SECRET`), generated at setup/config flow and backfilled on existing entries so links survive restarts. Validate using constant-time comparison (`403 Forbidden` if missing or invalid).
    - Enforce a coordinator file allowlist so only `file_id` values present in current coordinator data (`weekly_schedules` and `homeworks`) can be resolved (`404 Not Found` otherwise).
    - Validate that upstream download URLs use the `https` scheme before fetching.
    - Add defensive HTTP response headers: `X-Content-Type-Options: nosniff`, `Content-Security-Policy: sandbox`, and `Cache-Control: private, max-age=3600`.
    - Force `Content-Disposition: attachment` for active or unsafe MIME types (such as SVG, HTML, XHTML, and JavaScript), allowing `inline` only for safe raster images (`png`, `jpeg`, `gif`, `webp`, `bmp`) and PDF. Treat `.svg` attachments as downloadable documents rather than inline images in `utils.py`.
    - Stream upstream responses in chunks using `web.StreamResponse` with an explicit `aiohttp.ClientTimeout` and safety size guard (preventing full-body RAM buffering of 23+ MB school attachments observed in live payloads).
    - Escape attachment display names with HTML escaping before embedding in Markdown HTML tags (`sensor.py`).
    - Declare `"dependencies": ["http"]` in `manifest.json` and redact `CONF_FILE_PROXY_SECRET` in `diagnostics.py`.

- [x] **Ticket 20-B: True Multi-Student Architecture & Backwards-Compatible Migration**
  - **Affected files:** `custom_components/zenbi/api/models.py`, `custom_components/zenbi/api/client.py`, `custom_components/zenbi/coordinator.py`, `custom_components/zenbi/__init__.py`, `custom_components/zenbi/entity.py` (new), `custom_components/zenbi/calendar.py`, `custom_components/zenbi/todo.py`, `custom_components/zenbi/sensor.py`.
  - **Live API findings verified:**
    - Real Zenbi `calendaritems[].participantModels` contain `{participantId, participantType}` (`1` = group, `4` = user) rather than student names.
    - `globaldata` provides the authoritative, vacation-proof student and group graph: `meInfo.userRelations[].childUserId`, `meInfo.groupUsers[]`, `groupModelTimeFrames[].users[]`, and `groupModelTimeFrames[].groupModels[]`. Matching `child_groups | {childUserId}` matched 38/38 calendar items and 4/4 weekly schedules on live Zenbi data.
    - User display names reside in school-defined `userMetadata[]` (`{personFieldId, value}`).
  - **Design & Home Assistant data flow:**
    - Introduce `ZenbiStudent` (`id`, `name`, `group_ids`) in `api/models.py`, resolved from `globaldata` (`meInfo.userRelations` + `groupUsers` + `groupModelTimeFrames` + `userMetadata`), with legacy fallback for synthetic payloads that populate names directly on `participantModels`.
    - Resolve `ZenbiStudent.name` from explicit name fields or `userMetadata` (`PERSON_FIELD_FULL_NAME = 9689cfbf-868d-451d-af83-61502e188731`) when available, falling back cleanly to `Student {idx}`, and harden `slugify_name` for ASCII-safe Danish/special-character slugs (display names preserved untouched; manifest bumped to `1.1.0`).
    - Refresh `globaldata` alongside the 4 data endpoints in the coordinator so `ZenbiCalendarData` exposes structured student records.
    - Filter strictly per student across all student-scoped platforms:
      - **Schedule (`calendar.py`):** match `participantModels[].participantId` against `student.group_ids | {student.id}` (with legacy `student_names` fallback). Fix `async_get_events` when scoped to the unassigned school schedule (`student is None`) and route unassigned items alongside discovered students to `key="school_schedule"` so its translation and icon are utilized.
      - **Homework (`todo.py`):** correlate homework via the student's filtered calendar items.
      - **Weekly Plans (`sensor.py`):** filter `weekly_schedules` by intersecting `participant_ids` with `student.group_ids | {student.id}` (falling back to all schedules only when `participant_ids` is empty or no students exist).
    - Key student device identifiers and entity `unique_id` values on stable `student.id` rather than mutable name slugs.
    - **Idempotent migration (`__init__.py` & `todo.py`):**
      - During `async_setup_entry` (after first refresh, before platform setup), when exactly 1 student is discovered and legacy unnamed entities exist (`{entry_id}_schedule`, `{entry_id}_homework`, `{entry_id}_weekly_plan`, `{entry_id}_next_weekly_plan`), update their `unique_id` in-place via Home Assistant's Entity Registry so existing `entity_id` values, Recorder history, Lovelace dashboards, and automations remain intact without manual edits.
      - Migrate or clean up legacy device registry entries so no orphaned empty device remains, and migrate legacy `"__default__"` / flat-list completed homework IDs in `.storage/zenbi.{entry_id}` into the single discovered student's key.
    - **Dynamic 2nd-child discovery:** Track `known_student_ids` on the coordinator; if a later refresh detects a new `student.id`, trigger `hass.config_entries.async_schedule_reload(entry.entry_id)` so Child 2 is provisioned cleanly alongside Child 1 without disturbing Child 1's entities.

- [x] **Ticket 20-C: Code Review Bug Fixes & Home Assistant Hardening**
  - **Affected files:** `custom_components/zenbi/todo.py`, `custom_components/zenbi/calendar.py`, `custom_components/zenbi/coordinator.py`, `custom_components/zenbi/api/client.py`, `custom_components/zenbi/api/models.py`, `custom_components/zenbi/config_flow.py`, `custom_components/zenbi/diagnostics.py`, `custom_components/zenbi/options_flow.py`, `custom_components/zenbi/entity.py` (new), `custom_components/zenbi/utils.py` (new), `custom_components/zenbi/__init__.py`.
  - **Fixes & hardening:**
    - Move todo `Store` and its `asyncio.Lock` onto the coordinator so concurrent updates across multiple students serialize against the same `.storage/zenbi.{entry_id}` file.
    - Fix all-day exclusive end-date comparisons (`>` instead of `>=`) in `ZenbiPlanningCalendarEntity` and `ZenbiWeeklyMessagesCalendarEntity` so events ending yesterday do not appear active today.
    - Normalize naive ISO datetimes centrally to `Europe/Copenhagen` in `_parse_iso` to eliminate `TypeError` on naive-vs-aware comparisons and remove UTC/Copenhagen inconsistencies in `calendar.py`.
    - Fix coordinator on-demand cache empty-range bypass by tracking an explicit cache-hit flag, and bound `_on_demand_cache` and `_sas_url_cache` with TTL eviction and max-entry limits.
    - Fix 401 retry race in `ZenbiApiClient`: pass the failed token into `authenticate()` and only clear/refresh inside `_auth_lock` if the active token still matches; add explicit `aiohttp.ClientTimeout` to HTTP calls.
    - Close `coordinator.client` in `async_unload_entry` so fallback owned sessions do not leak.
    - Guard `unique_device_id` whitespace/None handling and handle missing `_reauth_entry` cleanly in `config_flow.py`.
    - Redact `entry.title` (username) and `CONF_FILE_PROXY_SECRET` in `diagnostics.py`.
    - Add `_unrecorded_attributes` on schedule calendar and weekly plan sensors for large attributes (`agenda_today`, `agenda_tomorrow`, `homework`, `content`, `files`) to respect HA Recorder's 16 KB attribute limit.
    - Deduplicate `_build_device_info` into `entity.py` (`ZenbiEntity`) and shared attachment helpers into `utils.py` (removing the `calendar.py` → `sensor.py` cross-platform import).
    - Modernize `options_flow.py` to avoid deprecated `OptionsFlow` `config_entry` override patterns while retaining compatibility with HA 2024.6+.
    - Standardize mixed English/Danish labels inside `calendar.py` event descriptions.

- [x] **Ticket 20-D: Documentation & Live Diagnostic Script Updates**
  - **Affected files:** `README.md`, `info.md`, `scripts/test_live.py`, `AGENTS.md` (directory overview sync).
  - **Updates:**
    - Correct `README.md` and `info.md` (5-day Monday–Friday weekly messages, planning calendar enabled-by-default behavior, updated architecture tree including `sensor.py`, `http.py`, `entity.py`, `utils.py`, `icons.json`).
    - Update `scripts/test_live.py` to match numeric `weekly_plan` / `next_weekly_plan` sensors (`content` attribute and message count state) and persist/restore login cookies alongside tokens in `.zenbi_session.json` so cached sessions work across CLI invocations.

#### 3. Edge Cases & Test Strategy
- **Edge cases covered:** 0 students (school holiday/empty account), 1 student legacy migration (`entity_id` preservation + todo storage migration), 1 → 2 student dynamic reload, 2 students with shared vs class-specific weekly plans, unassigned `school_schedule` scoping, 23+ MB chunked file streaming, missing/invalid HMAC tokens (`403`), non-allowlisted `file_id` (`404`), SVG/HTML forced attachment disposition, naive vs aware datetimes, empty on-demand cached date ranges, concurrent 401 token refresh, concurrent multi-student todo saves.
- **Test & verification strategy:**
  - Extend `tests/conftest.py` with lightweight `entity_registry` and `device_registry` shims.
  - Add unit tests in `tests/test_api_client.py` and integration tests in `tests/test_integration.py` covering every ticket above.
  - Verify `python -m pytest tests/ -v`, `python -m ruff check .`, and `python -m ruff format --check .` pass with zero failures or warnings.

---

### Phase 21: SAS Token Expiry Parsing, Upstream 403 Retry & Mobile Image Viewer (Completed)

**Scope trigger:** Modifies API client (`api/client.py`), HTTP proxy (`http.py`), coordinator (`coordinator.py`), utilities (`utils.py`), sensor (`sensor.py`), manifest (`manifest.json`), and tests.  
**Status:** Completed — 91/91 tests passing, Ruff lint & format clean.  
**Branch:** `fix/sas-expiry-and-image-viewer` (version `1.1.2`)

#### 1. Root Causes Addressed
- Live Azure Blob SAS URLs issued by Zenbi expire after **30 minutes** (via the `se` query parameter), whereas `_sas_url_cache` hardcoded a 50-minute TTL (`now + 3000`), creating a 20-minute window where expired SAS URLs returned upstream HTTP `403`.
- `ZenbiFileDownloadView` did not invalidate the cached SAS URL or retry once on upstream `403`/`401`, and did not forward `Content-Length` or sanitized `filename="..."` attributes on `Content-Disposition`.
- Opening raw `/api/zenbi/file/...` image links inside Home Assistant's Android Companion App keeps the user inside a non-zoomable WebView, rendering 4–5 MB photos at 1:1 full pixel resolution without fit-to-screen or zoom controls.

#### 2. Work Breakdown & Tickets

- [x] **Ticket 21-A: Exact SAS Expiry Parsing & Cache Invalidation (`api/client.py`)**
  - Parse Azure's `se` (Signed Expiry) ISO-8601 query parameter from the SAS download URL and cache until `se - 60s` (clamped to a max of 50 minutes, with a conservative 5-minute fallback if `se` is missing or unparseable).
  - Add `force_refresh: bool = False` to `get_weekly_schedule_file_download_url()` and an `invalidate_file_download_url(file_id)` helper.

- [x] **Ticket 21-B: Automatic Upstream 403/401 Retry, `Content-Length` & Filename Headers (`http.py`, `coordinator.py`, `utils.py`)**
  - Expose `coordinator.get_known_file_metadata(file_id)` returning the matching attachment dict (or `None`) for both allowlist verification and safe filename/extension fallback.
  - In `ZenbiFileDownloadView.get()`: on upstream `401` or `403`, invalidate the cached SAS URL, fetch a fresh SAS URL once (`force_refresh=True`), and retry streaming automatically.
  - Forward `Content-Length` on `web.StreamResponse` when available and attach a sanitized `filename="..."` on `Content-Disposition` (using `attachment` when `?download=1` is passed or for unsafe/non-inline MIME types, and `inline` for safe raster images & PDF).
  - Fall back to the attachment's known extension (`png`, `jpg`, `jpeg`, `gif`, `webp`, `bmp`, `pdf`) if upstream responds with `application/octet-stream`.

- [x] **Ticket 21-C: Lightweight Built-in Mobile Image Viewer (`http.py`, `sensor.py`, `manifest.json`)**
  - When `?view=1` is requested on a valid HMAC-signed, allowlisted image URL, serve a minimal pure-HTML/CSS viewer page (zero JavaScript, strict CSP `default-src 'none'; img-src 'self'; style-src 'unsafe-inline'`, mobile viewport with `user-scalable=yes, maximum-scale=5.0`).
  - Fit the image cleanly to screen width by default (`100%`) with a compact top toolbar (`Tilpas (100%)`, `175%`, `250%`, `Download` via `?download=1`) so zoom and panning work reliably inside Android Companion App's WebView without cluttering the Downloads folder.
  - Update `sensor.py` `_partition_attachments()` so `<img src="...">` continues loading the raw image stream while `<a href="...&view=1" target="_blank">` opens the image viewer. PDFs, `.mov` videos, and other documents do not use `&view=1` and stream/download directly with proper `filename="..."`.
  - Bump `manifest.json` version to `1.1.2`.

#### 3. Edge Cases & Test Strategy
- **Edge cases covered:** SAS `se` already expired or inside 60s buffer, missing/malformed `se`, upstream `403` recovering on single automatic retry, upstream `403` failing twice (returns `403` without infinite loop), `?view=1` with missing/invalid HMAC token (`403`) or unknown `file_id` (`404`), `?view=1&zoom=invalid` falling back safely to `100%`, `?download=1` forcing `Content-Disposition: attachment; filename="..."`, XSS-safe escaping of filenames in viewer `<title>`/`alt` and sanitized `Content-Disposition` headers, PDF and `.mov` links bypassing `&view=1`.
- **Verification:** Add unit tests in `tests/test_api_client.py` and integration tests in `tests/test_integration.py`, and verify `python -m pytest tests/ -v`, `python -m ruff check .`, and `python -m ruff format --check .` pass cleanly.




