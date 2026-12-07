"""Tests for Zenbi API client and models."""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timezone
import json
import time
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest

from custom_components.zenbi.api.client import (
    ZenbiApiClient,
    _decode_jwt_exp,
    generate_stable_device_id,
)
from custom_components.zenbi.api.exceptions import (
    ZenbiApiError,
    ZenbiAuthError,
    ZenbiConnectionError,
)
from custom_components.zenbi.api.models import (
    ZenbiCalendarItem,
    ZenbiGlobalData,
    ZenbiPlanningLabel,
    ZenbiStudent,
    ZenbiWeeklySchedule,
    _parse_iso,
    extract_student_names,
    parse_quill_delta,
    strip_markdown,
)
from custom_components.zenbi.coordinator import calculate_rolling_window


def _create_mock_jwt(exp_timestamp: int, payload_extra: dict = None) -> str:
    """Helper to create an unverified JWT token with specified expiry."""
    header = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').decode().rstrip("=")
    payload_data = {"exp": exp_timestamp, "sub": "test_user"}
    if payload_extra:
        payload_data.update(payload_extra)
    payload_json = json.dumps(payload_data).encode()
    payload = base64.urlsafe_b64encode(payload_json).decode().rstrip("=")
    sig = "fake_signature"
    return f"{header}.{payload}.{sig}"


def test_decode_jwt_exp():
    """Test extracting exp from JWT string."""
    future_exp = int(time.time()) + 3600
    token = _create_mock_jwt(future_exp)
    decoded_exp = _decode_jwt_exp(token)
    assert decoded_exp == future_exp

    # Invalid token handling
    assert _decode_jwt_exp("invalid.token") is None
    assert _decode_jwt_exp("") is None


@pytest.mark.asyncio
async def test_authenticate_success():
    """Test successful authentication."""
    future_exp = int(time.time()) + 3600
    mock_token = _create_mock_jwt(future_exp)

    mock_resp = AsyncMock()
    mock_resp.status = 200
    mock_resp.json = AsyncMock(
        return_value={
            "userId": "user-guid-123",
            "token": mock_token,
            "refreshToken": "refresh-token-456",
            "changePassword": False,
        }
    )

    mock_session = MagicMock(spec=aiohttp.ClientSession)
    mock_session.closed = False
    mock_session.post.return_value.__aenter__.return_value = mock_resp

    client = ZenbiApiClient(
        username="test@example.com",
        password="secretpassword",
        unique_device_id="custom-device-id",
        session=mock_session,
    )

    auth_res = await client.authenticate()
    assert auth_res.user_id == "user-guid-123"
    assert auth_res.token == mock_token
    assert client.token == mock_token
    assert client.user_id == "user-guid-123"
    assert not client.is_token_expired()


@pytest.mark.asyncio
async def test_authenticate_invalid_credentials():
    """Test authentication rejection (401)."""
    mock_resp = AsyncMock()
    mock_resp.status = 401
    mock_resp.text = AsyncMock(return_value="Invalid credentials")

    mock_session = MagicMock(spec=aiohttp.ClientSession)
    mock_session.closed = False
    mock_session.post.return_value.__aenter__.return_value = mock_resp

    client = ZenbiApiClient("user", "wrong_password", session=mock_session)
    with pytest.raises(ZenbiAuthError):
        await client.authenticate()


@pytest.mark.asyncio
async def test_authenticate_server_error():
    """Test 500 error during authentication."""
    mock_resp = AsyncMock()
    mock_resp.status = 500
    mock_resp.text = AsyncMock(return_value="Internal Server Error")

    mock_session = MagicMock(spec=aiohttp.ClientSession)
    mock_session.closed = False
    mock_session.post.return_value.__aenter__.return_value = mock_resp

    client = ZenbiApiClient("user", "pass", session=mock_session)
    with pytest.raises(ZenbiApiError):
        await client.authenticate()


@pytest.mark.asyncio
async def test_authenticate_network_failure():
    """Test network connection error."""
    mock_session = MagicMock(spec=aiohttp.ClientSession)
    mock_session.closed = False
    mock_session.post.side_effect = aiohttp.ClientConnectionError("Network is unreachable")

    client = ZenbiApiClient("user", "pass", session=mock_session)
    with pytest.raises(ZenbiConnectionError):
        await client.authenticate()


@pytest.mark.asyncio
async def test_get_calendar_items_and_empty_handling():
    """Test calendar items retrieval and graceful handling of empty responses."""
    future_exp = int(time.time()) + 3600
    token = _create_mock_jwt(future_exp)

    mock_items_data = [
        {
            "id": "event-1",
            "title": "Mathematics",
            "start": "2026-09-21T08:00:00+02:00",
            "end": "2026-09-21T09:30:00+02:00",
            "description": "Algebra chapter 4",
            "note": "Bring calculator",
            "resources": [{"id": "r1", "name": "Room 101"}],
            "substitutes": [{"id": "s1", "name": "Mr. Hansen"}],
            "planning": {
                "elementId": "plan-1",
                "color": "#ff0000",
                "icon": "book",
                "worktime": True,
            },
        }
    ]

    mock_session = MagicMock(spec=aiohttp.ClientSession)
    mock_session.closed = False

    # Setup request mock
    mock_resp = AsyncMock()
    mock_resp.status = 200
    mock_resp.json = AsyncMock(return_value=mock_items_data)
    mock_session.request.return_value.__aenter__.return_value = mock_resp

    client = ZenbiApiClient("user", "pass", session=mock_session)
    client._token = token
    client._token_expiry = float(future_exp)

    start = datetime(2026, 9, 21, 0, 0, tzinfo=timezone.utc)
    end = datetime(2026, 9, 27, 23, 59, tzinfo=timezone.utc)
    items = await client.get_calendar_items(start, end)

    assert len(items) == 1
    assert items[0].id == "event-1"
    assert items[0].title == "Mathematics"
    assert items[0].note == "Bring calculator"
    assert items[0].resources[0]["name"] == "Room 101"
    assert items[0].planning is not None
    assert items[0].planning.color == "#ff0000"

    # Test empty response handling ([])
    mock_resp.json = AsyncMock(return_value=[])
    empty_items = await client.get_calendar_items(start, end)
    assert empty_items == []


@pytest.mark.asyncio
async def test_get_planning_labels():
    """Test planning labels parsing."""
    future_exp = int(time.time()) + 3600
    token = _create_mock_jwt(future_exp)

    mock_labels_data = [
        {
            "id": "label-1",
            "title": "Study Day",
            "startDate": "2026-09-22",
            "endDate": "2026-09-22",
            "description": "Independent study at home",
            "color": "#00ff00",
        }
    ]

    mock_session = MagicMock(spec=aiohttp.ClientSession)
    mock_session.closed = False
    mock_resp = AsyncMock()
    mock_resp.status = 200
    mock_resp.json = AsyncMock(return_value=mock_labels_data)
    mock_session.request.return_value.__aenter__.return_value = mock_resp

    client = ZenbiApiClient("user", "pass", session=mock_session)
    client._token = token
    client._token_expiry = float(future_exp)

    labels = await client.get_planning_labels(timeframe_id="tf-123")
    assert len(labels) == 1
    assert labels[0].id == "label-1"
    assert labels[0].title == "Study Day"
    assert labels[0].start_date == "2026-09-22"
    assert labels[0].color == "#00ff00"


@pytest.mark.asyncio
async def test_request_auto_reauth_on_401():
    """Test that client automatically re-authenticates if request returns 401."""
    future_exp = int(time.time()) + 3600
    new_token = _create_mock_jwt(future_exp, {"new": True})

    mock_session = MagicMock(spec=aiohttp.ClientSession)
    mock_session.closed = False

    # 1. First request returns 401
    resp_401 = AsyncMock()
    resp_401.status = 401

    # 2. Auth call returns 200
    resp_auth = AsyncMock()
    resp_auth.status = 200
    resp_auth.json = AsyncMock(return_value={"userId": "uid", "token": new_token})
    mock_session.post.return_value.__aenter__.return_value = resp_auth

    # 3. Second request returns 200
    resp_success = AsyncMock()
    resp_success.status = 200
    resp_success.json = AsyncMock(return_value=[{"id": "retry-success", "title": "Success"}])

    mock_session.request.return_value.__aenter__.side_effect = [
        resp_401,
        resp_success,
    ]

    client = ZenbiApiClient("user", "pass", session=mock_session)
    client._token = "old_expired_token"
    client._token_expiry = float(time.time() + 1000)

    res = await client._request("GET", "/test-endpoint")
    assert res == [{"id": "retry-success", "title": "Success"}]
    assert client.token == new_token


def test_calculate_rolling_window():
    """Test the calculation of the rolling 2-week window."""
    # Wednesday, Sept 23, 2026 at 14:30
    wednesday = datetime(2026, 9, 23, 14, 30, 0, tzinfo=timezone.utc)
    start_dt, end_dt = calculate_rolling_window(wednesday)

    # Monday of that week is Sept 21
    assert start_dt.year == 2026
    assert start_dt.month == 9
    assert start_dt.day == 21
    assert start_dt.hour == 0
    assert start_dt.minute == 0
    assert start_dt.second == 0

    # End of rolling window is Monday of the 3rd week (Oct 5 at 00:00:00)
    assert end_dt.year == 2026
    assert end_dt.month == 10
    assert end_dt.day == 5
    assert end_dt.hour == 0
    assert end_dt.minute == 0
    assert end_dt.second == 0


def test_models_parsing():
    """Test models edge cases and fallback values."""
    # Calendar item with missing fields
    cal_item = ZenbiCalendarItem.from_dict({"id": "1", "title": "Test"})
    assert cal_item.id == "1"
    assert cal_item.title == "Test"
    assert cal_item.description == ""
    assert cal_item.note == ""
    assert cal_item.planning is None

    # Planning label with alternative field names
    plan_label = ZenbiPlanningLabel.from_dict(
        {"name": "Holiday", "date": "2026-10-01", "note": "School closed"}
    )
    assert plan_label.title == "Holiday"
    assert plan_label.start_date == "2026-10-01"
    assert plan_label.end_date == "2026-10-01"
    assert plan_label.description == "School closed"

    # Global data fallback
    gd = ZenbiGlobalData.from_dict({"timeframes": [{"id": "tf-fallback-1"}]})
    assert gd.timeframe_id == "tf-fallback-1"


def test_parse_quill_delta():
    """Test Quill delta parsing with Markdown formatting."""
    raw_delta = '{"ops":[{"insert":"Kære forældre\\n\\n"},{"attributes":{"bold":true},"insert":"Vigtigt nyt"},{"insert":"\\nTekst her."}]}'
    parsed = parse_quill_delta(raw_delta)
    assert "**Vigtigt nyt**" in parsed
    assert "Kære forældre" in parsed
    assert "Tekst her." in parsed

    # Plain text unchanged
    assert parse_quill_delta("Standard text") == "Standard text"
    assert parse_quill_delta("") == ""
    assert parse_quill_delta(None) == ""


@pytest.mark.asyncio
async def test_get_homework():
    """Test fetching and parsing homework relations."""
    future_exp = int(time.time()) + 3600
    token = _create_mock_jwt(future_exp)

    mock_hw_data = [
        {
            "id": "22619014-b89e-4e71-9371-3e31c60eeadc",
            "calendarItemId": "365f25e4-b4e4-46d2-baa2-a9b091a0de23",
            "description": '{"ops":[{"insert":"Kom og læs læsebogen s. 20-23\\nArbejdsbogen s. 14 og 15\\n"}]}',
            "date": "2026-09-14T00:00:00+02:00",
            "files": [{"id": "f1", "name": "workpage.pdf"}],
            "updatedTime": "2026-09-11T11:14:28.816424+00:00",
            "updatedByUserId": "f5b8328b-17f2-421a-b85c-49eeb39bb665",
            "madeByUserId": "f5b8328b-17f2-421a-b85c-49eeb39bb665",
        }
    ]

    mock_session = MagicMock(spec=aiohttp.ClientSession)
    mock_session.closed = False
    mock_resp = AsyncMock()
    mock_resp.status = 200
    mock_resp.json = AsyncMock(return_value=mock_hw_data)
    mock_session.request.return_value.__aenter__.return_value = mock_resp

    client = ZenbiApiClient("user", "pass", session=mock_session)
    client._token = token
    client._token_expiry = float(future_exp)

    start = datetime(2026, 9, 14, 0, 0, tzinfo=timezone.utc)
    end = datetime(2026, 9, 28, 0, 0, tzinfo=timezone.utc)
    homeworks = await client.get_homework(start, end)

    assert len(homeworks) == 1
    hw = homeworks[0]
    assert hw.id == "22619014-b89e-4e71-9371-3e31c60eeadc"
    assert hw.calendar_item_id == "365f25e4-b4e4-46d2-baa2-a9b091a0de23"
    assert "Kom og læs læsebogen" in hw.description
    assert hw.date == "2026-09-14T00:00:00+02:00"
    assert len(hw.files) == 1
    assert hw.files[0]["name"] == "workpage.pdf"


@pytest.mark.asyncio
async def test_get_weekly_schedules():
    """Test fetching and parsing weekly schedules / messages."""
    future_exp = int(time.time()) + 3600
    token = _create_mock_jwt(future_exp)

    mock_schedules_data = [
        {
            "id": "ws-123",
            "participantIds": ["part-1"],
            "description": '{"ops":[{"insert":"Kære forældre i Pluto\\n\\nNyt emne om dinosaurer.\\n\\n"},{"attributes":{"bold":true},"insert":"Læsning og lektier"},{"insert":"\\nLæs hver dag."}]}',
            "start": "2026-09-14T00:00:00+02:00",
            "end": "2026-09-21T00:00:00+02:00",
            "files": [{"id": "f1", "name": "Hold (1).png"}],
            "updatedTime": "2026-09-11T15:12:49+00:00",
        },
        {
            "id": "ws-456",
            "participantIds": ["part-2"],
            "start": "2026-09-07T00:00:00+02:00",
            "end": "2026-09-14T00:00:00+02:00",
            "files": [{"id": "f2", "name": "Fritter-kalender-uge-37.png"}],
        },
    ]

    mock_session = MagicMock(spec=aiohttp.ClientSession)
    mock_session.closed = False
    mock_resp = AsyncMock()
    mock_resp.status = 200
    mock_resp.json = AsyncMock(return_value=mock_schedules_data)
    mock_session.request.return_value.__aenter__.return_value = mock_resp

    client = ZenbiApiClient("user", "pass", session=mock_session)
    client._token = token
    client._token_expiry = float(future_exp)

    start = datetime(2026, 9, 14, 0, 0, tzinfo=timezone.utc)
    end = datetime(2026, 9, 28, 0, 0, tzinfo=timezone.utc)
    schedules = await client.get_weekly_schedules(start, end)

    assert len(schedules) == 2
    # Item 1 with text
    assert schedules[0].id == "ws-123"
    assert schedules[0].title == "Kære forældre i Pluto"
    assert "**Læsning og lektier**" in schedules[0].description
    assert schedules[0].start == "2026-09-14T00:00:00+02:00"
    assert schedules[0].end == "2026-09-21T00:00:00+02:00"

    # Item 2 with file fallback title
    assert schedules[1].id == "ws-456"
    assert schedules[1].title == "Fritter-kalender-uge-37.png"


def test_generate_stable_device_id():
    """Test that device ID is deterministic and case-insensitive."""
    id1 = generate_stable_device_id("Student@School.dk")
    id2 = generate_stable_device_id("student@school.dk ")
    assert id1 == id2
    assert len(id1) == 36
    assert id1.count("-") == 4

    # Different username generates different ID
    id3 = generate_stable_device_id("teacher@school.dk")
    assert id1 != id3

    # Client uses stable device ID by default
    client = ZenbiApiClient("Student@School.dk", "password")
    assert client.unique_device_id == id1


def test_danish_and_list_quill_delta_parsing():
    """Test Quill Delta parsing with Danish characters, bullet lists, and HTML entities."""
    # 1. Danish characters preserved losslessly
    danish_delta = json.dumps(
        {
            "ops": [
                {"insert": "Kære forældre i Århus med æbler, pærer og øl.\n"},
                {"insert": "Husk tøj til sne og blæst!\n"},
            ]
        }
    )
    parsed = parse_quill_delta(danish_delta)
    assert "Kære forældre i Århus med æbler, pærer og øl." in parsed
    assert "Husk tøj til sne og blæst!" in parsed

    # 2. Bullet list with bold and HTML entity
    bullet_delta = json.dumps(
        {
            "ops": [
                {"insert": "Pakkeliste &amp; info:"},
                {"insert": "\n", "attributes": {"header": 2}},
                {"insert": "Madpakke"},
                {"insert": "\n", "attributes": {"list": "bullet"}},
                {"insert": "Drikkedunk "},
                {"attributes": {"bold": True}, "insert": "med vand"},
                {"insert": "\n", "attributes": {"list": "bullet"}},
                {"insert": "Gummistøvler"},
                {"insert": "\n", "attributes": {"list": "bullet"}},
            ]
        }
    )
    parsed_bullets = parse_quill_delta(bullet_delta)
    assert "## Pakkeliste & info:" in parsed_bullets
    assert "- Madpakke" in parsed_bullets
    assert "- Drikkedunk **med vand**" in parsed_bullets
    assert "- Gummistøvler" in parsed_bullets


@pytest.mark.asyncio
async def test_client_close_and_session_ownership():
    """Test client.close() behavior for owned vs external session."""
    # 1. External session -> should not be closed by client.close()
    mock_session = MagicMock(spec=aiohttp.ClientSession)
    mock_session.closed = False
    mock_session.close = AsyncMock()
    client_ext = ZenbiApiClient("user", "pass", session=mock_session)
    assert client_ext._owns_session is False
    await client_ext.close()
    mock_session.close.assert_not_called()

    # 2. Owned session -> closed by client.close()
    client_owned = ZenbiApiClient("user", "pass", session=None)
    assert client_owned._owns_session is True
    # Force session creation
    session = client_owned._get_session()
    assert session is not None
    await client_owned.close()
    assert session.closed is True


@pytest.mark.asyncio
async def test_client_authenticate_missing_token():
    """Test authenticate raises ZenbiAuthError when response lacks a token."""
    mock_session = MagicMock(spec=aiohttp.ClientSession)
    mock_session.closed = False
    mock_resp = AsyncMock()
    mock_resp.status = 200
    mock_resp.json = AsyncMock(return_value={"userId": "123", "token": ""})
    mock_session.post.return_value.__aenter__.return_value = mock_resp

    client = ZenbiApiClient("user", "pass", session=mock_session)
    with pytest.raises(ZenbiAuthError, match="did not contain an authentication token"):
        await client.authenticate()


def test_calculate_rolling_window_naive_datetime():
    """Test calculate_rolling_window with a timezone-naive datetime."""
    naive_dt = datetime(2026, 9, 23, 14, 30)  # Wednesday
    start, end = calculate_rolling_window(naive_dt)
    assert start.tzinfo is not None
    assert start.weekday() == 0  # Monday
    assert start.hour == 0
    assert (end - start).days == 14


def test_extract_student_names():
    """Test extracting unique student names from participant models."""
    item1 = ZenbiCalendarItem(
        id="item-1",
        title="Dansk",
        start="2026-09-21T08:00:00+02:00",
        end="2026-09-21T09:00:00+02:00",
        participant_models=[
            {"name": "Albert Hansen", "id": "p1"},
            {"fullName": "Ida Hansen", "id": "p2"},
        ],
    )
    item2 = ZenbiCalendarItem(
        id="item-2",
        title="Matematik",
        start="2026-09-21T09:00:00+02:00",
        end="2026-09-21T10:00:00+02:00",
        participant_models=[
            {"name": "Albert Hansen", "id": "p1"},  # duplicate
            {"title": "Carl Hansen", "id": "p3"},
        ],
    )

    assert item1.student_names == ["Albert Hansen", "Ida Hansen"]
    unique_names = extract_student_names([item1, item2])
    assert unique_names == ["Albert Hansen", "Ida Hansen", "Carl Hansen"]


@pytest.mark.asyncio
async def test_get_weekly_schedule_file_download_url():
    """Test fetching Azure Blob SAS download URL for attachment files."""
    mock_session = MagicMock(spec=aiohttp.ClientSession)
    mock_session.closed = False
    client = ZenbiApiClient("user", "pass", session=mock_session)
    client._token = "valid_token"
    client._token_expiry = time.time() + 3600

    mock_resp = AsyncMock()
    mock_resp.status = 200
    mock_resp.json = AsyncMock(
        return_value={
            "uri": "https://zenbistore.blob.core.windows.net/test/file.png?sas=token",
            "name": "file.png",
        }
    )
    mock_session.request.return_value.__aenter__.return_value = mock_resp

    url = await client.get_weekly_schedule_file_download_url("file-123")
    assert url == "https://zenbistore.blob.core.windows.net/test/file.png?sas=token"
    assert mock_session.request.call_count == 1

    # Second call should return cached SAS URL without requesting upstream again
    cached_url = await client.get_weekly_schedule_file_download_url("file-123")
    assert cached_url == url
    assert mock_session.request.call_count == 1

    # Simulate cache expiry
    client._sas_url_cache["file-123"] = (url, time.time() - 10)
    await client.get_weekly_schedule_file_download_url("file-123")
    assert mock_session.request.call_count == 2

    # Verify close() clears cache
    assert len(client._sas_url_cache) > 0
    await client.close()
    assert len(client._sas_url_cache) == 0

    # Missing file_id
    with pytest.raises(ZenbiApiError, match="Missing file ID"):
        await client.get_weekly_schedule_file_download_url("")

    # No URI returned
    mock_resp.json = AsyncMock(return_value={"name": "file.png"})
    with pytest.raises(ZenbiApiError, match="No download URI returned"):
        await client.get_weekly_schedule_file_download_url("file-456")


def test_strip_markdown():
    """Test stripping markdown formatting syntax from titles and summaries."""
    # Bold and bold-italic
    assert strip_markdown("**Kære forældre i Pluto**") == "Kære forældre i Pluto"
    assert strip_markdown("***Vigtig besked***") == "Vigtig besked"
    assert strip_markdown("__Understreget tekst__") == "Understreget tekst"
    assert strip_markdown("*Kursiv tekst*") == "Kursiv tekst"

    # Unbalanced / trailing asterisks
    assert strip_markdown("Kære forældre i Pluto**") == "Kære forældre i Pluto"
    assert strip_markdown("**Kære forældre i Pluto") == "Kære forældre i Pluto"

    # Headers with formatting
    assert strip_markdown("### **Uge 39 - Tema**") == "Uge 39 - Tema"
    assert strip_markdown("# Overskrift") == "Overskrift"

    # Links
    assert strip_markdown("[Ugebrev](https://app.zenbi.dk)") == "Ugebrev"

    # Lists
    assert strip_markdown("- Punkt 1") == "Punkt 1"
    assert strip_markdown("1. Første emne") == "Første emne"

    # Empty / None
    assert strip_markdown("") == ""
    assert strip_markdown(None) == ""


def test_weekly_schedule_bold_title_extraction():
    """Test that a weekly schedule starting with bold text extracts a clean title without asterisks."""
    data = {
        "id": "ws-bold-1",
        "start": "2026-09-21T00:00:00+02:00",
        "end": "2026-09-28T00:00:00+02:00",
        "description": '{"ops":[{"attributes":{"bold":true},"insert":"Kære forældre i Pluto\\n"},{"insert":"Her er ugens plan."}]}',
    }
    schedule = ZenbiWeeklySchedule.from_dict(data)
    assert schedule.title == "Kære forældre i Pluto"


def test_global_data_active_timeframe_resolution():
    """Test that ZenbiGlobalData resolves active timeframe by date, skipping obsolete drafts."""
    raw_globaldata = {
        "timeframes": [
            {
                "id": "tf-trash",
                "name": "Slettes",
                "start": "2025-10-01T00:00:00+02:00",
                "end": "2026-08-01T00:00:00+02:00",
            },
            {
                "id": "tf-past",
                "name": "2024/2025",
                "start": "2024-08-01T00:00:00+00:00",
                "end": "2025-08-01T00:00:00+00:00",
            },
            {
                "id": "tf-active",
                "name": "2026/2027",
                "start": "2026-08-01T00:00:00+00:00",
                "end": "2027-08-01T00:00:00+00:00",
            },
        ]
    }

    # Reference date within 2026/2027 school year
    ref_dt = datetime(2026, 10, 15, 12, 0, tzinfo=timezone.utc)
    gd = ZenbiGlobalData.from_dict(raw_globaldata, target_date=ref_dt)
    assert gd.timeframe_id == "tf-active"

    # Direct timeframeId precedence
    direct_gd = ZenbiGlobalData.from_dict(
        {"timeframeId": "tf-direct", "timeframes": [{"id": "tf-other"}]}
    )
    assert direct_gd.timeframe_id == "tf-direct"


@pytest.mark.asyncio
async def test_planning_labels_with_label_types_enrichment():
    """Test that get_planning_labels enriches labels using labelTypes metadata."""
    mock_payload = {
        "labels": [
            {
                "id": "lbl-1",
                "title": "Efterårsferie",
                "date": "2026-10-15T10:00:00",
                "labelTypeId": "type-ferie",
            }
        ],
        "labelTypes": [
            {
                "id": "type-ferie",
                "title": "Ferie",
                "color": "system-element-colors dark azure bg",
            }
        ],
    }

    mock_session = MagicMock(spec=aiohttp.ClientSession)
    mock_session.closed = False
    mock_resp = AsyncMock()
    mock_resp.status = 200
    mock_resp.json = AsyncMock(return_value=mock_payload)
    mock_session.request.return_value.__aenter__.return_value = mock_resp

    client = ZenbiApiClient("user", "pass", session=mock_session)
    client._token = "valid-token"
    client._token_expiry = time.time() + 3600

    labels = await client.get_planning_labels(timeframe_id="tf-active")
    assert len(labels) == 1
    assert labels[0].id == "lbl-1"
    assert labels[0].title == "Efterårsferie"
    assert labels[0].start_date == "2026-10-15T10:00:00"
    assert labels[0].color == "system-element-colors dark azure bg"
    assert labels[0].description == "Ferie"


def test_client_init_and_session_property():
    """Test ZenbiApiClient instantiates cleanly and exposes session property."""
    mock_session = MagicMock(spec=aiohttp.ClientSession)
    mock_session.closed = False
    client = ZenbiApiClient(username="testuser", password="secretpassword", session=mock_session)
    assert client.username == "testuser"
    assert client.session is mock_session


@pytest.mark.asyncio
async def test_client_authenticate_concurrency_lock():
    """Test concurrent authenticate calls are serialized and make a single upstream call."""
    mock_session = MagicMock(spec=aiohttp.ClientSession)
    mock_session.closed = False

    future_exp = int(time.time()) + 3600
    mock_token = _create_mock_jwt(future_exp)

    mock_resp = AsyncMock()
    mock_resp.status = 200
    mock_resp.json = AsyncMock(return_value={"userId": "u1", "token": mock_token})

    async def delayed_post(*args, **kwargs):
        await asyncio.sleep(0.01)
        return mock_resp

    mock_session.post.return_value.__aenter__.side_effect = delayed_post

    client = ZenbiApiClient(username="user", password="pwd", session=mock_session)

    res1, res2 = await asyncio.gather(
        client.authenticate(),
        client.authenticate(),
    )
    assert res1.token == mock_token
    assert res2.token == mock_token
    # Upstream HTTP post should only have been called once thanks to lock and is_token_expired check
    assert mock_session.post.call_count == 1


def test_planning_label_stable_uuid5_id():
    """Test ZenbiPlanningLabel generates deterministic UUID5 without id or guid."""
    payload1 = {
        "title": "Idrætsdag",
        "date": "2026-09-18",
    }
    payload2 = {
        "title": "Idrætsdag",
        "date": "2026-09-18",
    }
    lbl1 = ZenbiPlanningLabel.from_dict(payload1)
    lbl2 = ZenbiPlanningLabel.from_dict(payload2)
    assert lbl1.id == lbl2.id
    assert lbl1.id.count("-") == 4  # Valid UUID format string


def test_parse_iso_normalizes_naive_to_copenhagen():
    """Test _parse_iso attaches Europe/Copenhagen timezone to naive ISO strings."""
    dt_naive = _parse_iso("2026-09-21T08:00:00")
    assert dt_naive is not None
    assert dt_naive.tzinfo is not None
    assert str(dt_naive.tzinfo) == "Europe/Copenhagen"

    dt_aware = _parse_iso("2026-09-21T08:00:00+00:00")
    assert dt_aware is not None
    assert dt_aware.utcoffset().total_seconds() == 0


def test_global_data_extracts_students_and_groups():
    """Test ZenbiGlobalData extracts ZenbiStudent objects and group memberships."""
    raw = {
        "timeframeId": "tf-2026",
        "meInfo": {
            "userRelations": [
                {"parentUserId": "parent-1", "childUserId": "child-1", "custody": True},
                {"parentUserId": "parent-1", "childUserId": "child-2", "custody": True},
            ],
            "groupUsers": [
                {"groupId": "grp-class-1", "userIds": ["child-1"]},
                {"groupId": "grp-shared", "userIds": ["child-1", "child-2"]},
            ],
        },
        "groupModelTimeFrames": [
            {
                "timeframeId": "tf-2026",
                "users": [
                    {"groupId": "grp-class-2", "userIds": ["child-2"]},
                ],
            }
        ],
        "userModelTimeFrames": [
            {
                "timeframeId": "tf-2026",
                "userModels": [
                    {"id": "child-1", "fullName": "Albert Hansen"},
                    {"id": "child-2"},
                ],
            }
        ],
    }

    gd = ZenbiGlobalData.from_dict(raw)
    assert gd.timeframe_id == "tf-2026"
    assert len(gd.students) == 2

    s1, s2 = gd.students
    assert s1 == ZenbiStudent(
        id="child-1",
        name="Albert Hansen",
        group_ids=frozenset({"grp-class-1", "grp-shared"}),
    )
    assert s2 == ZenbiStudent(
        id="child-2",
        name="Student 2",
        group_ids=frozenset({"grp-class-2", "grp-shared"}),
    )
    assert s1.matches_participant_ids(["grp-class-1"]) is True
    assert s1.matches_participant_ids(["grp-class-2"]) is False
    assert s2.matches_participant_ids(["child-2"]) is True


@pytest.mark.asyncio
async def test_concurrent_401_retries_reauthenticate_once():
    """Test two concurrent requests hitting 401 on the same stale token only call authenticate once."""
    future_exp = int(time.time()) + 3600
    fresh_token = _create_mock_jwt(future_exp, {"fresh": True})

    mock_session = MagicMock(spec=aiohttp.ClientSession)
    mock_session.closed = False

    def _make_request_cm(method, url, headers=None, **kwargs):
        auth_header = (headers or {}).get("Authorization", "")
        resp = AsyncMock()
        if auth_header == "Bearer stale_token":
            resp.status = 401
        else:
            resp.status = 200
            resp.json = AsyncMock(return_value={"ok": True, "url": url})
        cm = MagicMock()

        async def _aenter():
            await asyncio.sleep(0)
            return resp

        cm.__aenter__ = AsyncMock(side_effect=_aenter)
        cm.__aexit__ = AsyncMock(return_value=False)
        return cm

    mock_session.request.side_effect = _make_request_cm

    resp_auth = AsyncMock()
    resp_auth.status = 200
    resp_auth.json = AsyncMock(return_value={"userId": "u1", "token": fresh_token})

    async def slow_post(*args, **kwargs):
        await asyncio.sleep(0.01)
        return resp_auth

    mock_session.post.return_value.__aenter__.side_effect = slow_post

    client = ZenbiApiClient("user", "pass", session=mock_session)
    client._token = "stale_token"
    client._token_expiry = float(future_exp)

    r1, r2 = await asyncio.gather(
        client._request("GET", "/ep1"),
        client._request("GET", "/ep2"),
    )
    assert r1["ok"] is True
    assert r2["ok"] is True
    assert client.token == fresh_token
    assert mock_session.post.call_count == 1


@pytest.mark.asyncio
async def test_sas_url_cache_eviction():
    """Test _sas_url_cache enforces SAS_URL_CACHE_MAX_ENTRIES."""
    from custom_components.zenbi.const import SAS_URL_CACHE_MAX_ENTRIES

    mock_session = MagicMock(spec=aiohttp.ClientSession)
    mock_session.closed = False
    client = ZenbiApiClient("user", "pass", session=mock_session)
    client._token = "valid"
    client._token_expiry = time.time() + 3600

    # Pre-populate cache to capacity
    now = time.time()
    for idx in range(SAS_URL_CACHE_MAX_ENTRIES):
        client._sas_url_cache[f"old-{idx}"] = (f"https://example.com/{idx}", now + 100 + idx)

    mock_resp = AsyncMock()
    mock_resp.status = 200
    mock_resp.json = AsyncMock(return_value={"uri": "https://example.com/new"})
    mock_session.request.return_value.__aenter__.return_value = mock_resp

    url = await client.get_weekly_schedule_file_download_url("new-file")
    assert url == "https://example.com/new"
    assert len(client._sas_url_cache) == SAS_URL_CACHE_MAX_ENTRIES
    assert "old-0" not in client._sas_url_cache
    assert "new-file" in client._sas_url_cache


def test_global_data_extracts_student_name_from_user_metadata():
    """Test ZenbiGlobalData resolves full name from userMetadata preferring global coupling."""
    from custom_components.zenbi.const import (
        PERSON_FIELD_FULL_NAME,
        TWO_FACTOR_NULL_GUID,
    )

    raw = {
        "timeframeId": "tf-2026",
        "meInfo": {
            "userRelations": [
                {"parentUserId": "parent-1", "childUserId": "child-1"},
                {"parentUserId": "parent-1", "childUserId": "child-2"},
            ],
            "groupUsers": [{"groupId": "grp-1", "userIds": ["child-1", "child-2"]}],
        },
        "userModelTimeFrames": [
            {
                "timeframeId": "tf-2026",
                "userModels": [
                    {
                        "id": "child-1",
                        "userMetadata": [
                            {
                                "personFieldId": PERSON_FIELD_FULL_NAME,
                                "value": "Scoped Name",
                                "couplingId": "tf-2026",
                            },
                            {
                                "personFieldId": PERSON_FIELD_FULL_NAME,
                                "value": "Albert Christensen",
                                "couplingId": TWO_FACTOR_NULL_GUID,
                            },
                        ],
                    },
                    {
                        "id": "child-2",
                        "userMetadata": [
                            {
                                "personFieldId": PERSON_FIELD_FULL_NAME,
                                "value": "Ida Christensen",
                                "couplingId": "non-global",
                            },
                        ],
                    },
                ],
            }
        ],
    }

    gd = ZenbiGlobalData.from_dict(raw)
    assert len(gd.students) == 2
    assert gd.students[0].name == "Albert Christensen"
    assert gd.students[1].name == "Ida Christensen"


def test_slugify_name_special_characters():
    """Test slugify_name produces clean ASCII slugs for Danish and accented characters."""
    from custom_components.zenbi.const import slugify_name

    assert slugify_name("Albert Hansen") == "albert_hansen"
    assert slugify_name("Søren-Åge  Ærø") == "soren_age_aero"
    assert slugify_name("Émile O'Connor") == "emile_o_connor"


@pytest.mark.asyncio
async def test_sas_url_parses_real_se_expiry_and_force_refresh():
    """Test SAS URL caching honors Azure 'se' expiry, force_refresh, and invalidation."""
    from datetime import timedelta

    mock_session = MagicMock(spec=aiohttp.ClientSession)
    mock_session.closed = False
    client = ZenbiApiClient("user", "pass", session=mock_session)
    client._token = "valid"
    client._token_expiry = time.time() + 3600

    # 1. SAS URL expiring in 30 minutes -> cached until ~29 min (NOT 50 min)
    se_30m = (
        (datetime.now(timezone.utc) + timedelta(minutes=30))
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )
    sas_30m = f"https://zenbistore.blob.core.windows.net/files/a.jpg?se={se_30m}&sig=abc"
    sas_refreshed = f"https://zenbistore.blob.core.windows.net/files/a.jpg?se={se_30m}&sig=xyz"

    mock_resp = AsyncMock()
    mock_resp.status = 200
    mock_resp.json = AsyncMock(side_effect=[{"uri": sas_30m}, {"uri": sas_refreshed}])
    mock_session.request.return_value.__aenter__.return_value = mock_resp

    before = time.time()
    url1 = await client.get_weekly_schedule_file_download_url("fid-1")
    assert url1 == sas_30m
    _, cached_exp = client._sas_url_cache["fid-1"]
    # Must be ~1740s (30m - 60s), definitely < 1900s (not 3000s!)
    assert 1680 <= (cached_exp - before) <= 1800

    # force_refresh bypasses cache and fetches new URL
    url2 = await client.get_weekly_schedule_file_download_url("fid-1", force_refresh=True)
    assert url2 == sas_refreshed
    assert mock_session.request.call_count == 2

    # invalidate removes entry
    client.invalidate_file_download_url("fid-1")
    assert "fid-1" not in client._sas_url_cache

    # 2. Already-expired SAS URL (inside 60s buffer) -> NOT cached
    se_past = (
        (datetime.now(timezone.utc) + timedelta(seconds=20))
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )
    sas_expired = f"https://zenbistore.blob.core.windows.net/files/b.jpg?se={se_past}&sig=old"
    mock_resp.json = AsyncMock(return_value={"uri": sas_expired})
    url3 = await client.get_weekly_schedule_file_download_url("fid-exp")
    assert url3 == sas_expired
    assert "fid-exp" not in client._sas_url_cache
