"""Dataclasses for Zenbi API responses."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
import html
import json
import re
from typing import Any, Dict, Iterable, List, Optional
import uuid
from zoneinfo import ZoneInfo

from ..const import (
    PERSON_FIELD_FULL_NAME,
    PERSON_FIELD_PROFILE_PHOTO,
    TWO_FACTOR_NULL_GUID,
)

_COPENHAGEN_TZ = ZoneInfo("Europe/Copenhagen")


def _parse_iso(s: Optional[str]) -> Optional[datetime]:
    """Parse an ISO 8601 datetime string and attach Copenhagen timezone if naive."""
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(str(s))
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=_COPENHAGEN_TZ)
    return dt


def parse_quill_delta(raw_text: str) -> str:
    """Parse Quill Delta JSON format into clean Markdown text with full Unicode/Danish support."""
    if not raw_text or not isinstance(raw_text, str):
        return ""
    stripped = raw_text.strip()
    if stripped.startswith("{") and "ops" in stripped:
        try:
            data = json.loads(stripped)
            if isinstance(data, dict) and isinstance(data.get("ops"), list):
                rendered_lines: List[str] = []
                current_line_parts: List[str] = []

                for op in data["ops"]:
                    insert_val = op.get("insert")
                    if not isinstance(insert_val, str):
                        continue

                    attrs = op.get("attributes") or {}

                    # Check if this op is a block-level formatting newline
                    if insert_val == "\n" and attrs:
                        line_content = "".join(current_line_parts)
                        if attrs.get("list") == "bullet":
                            rendered_lines.append(f"- {line_content}")
                        elif attrs.get("list") == "ordered":
                            rendered_lines.append(f"1. {line_content}")
                        elif attrs.get("header"):
                            try:
                                level = min(int(attrs.get("header", 1)), 6)
                            except (ValueError, TypeError):
                                level = 1
                            rendered_lines.append(f"{'#' * level} {line_content}")
                        else:
                            rendered_lines.append(line_content)
                        current_line_parts = []
                        continue

                    # Process text chunks which may contain embedded newlines
                    pieces = insert_val.split("\n")
                    for idx, piece in enumerate(pieces):
                        if idx > 0:
                            rendered_lines.append("".join(current_line_parts))
                            current_line_parts = []

                        if piece:
                            piece_text = piece
                            if piece_text.strip():
                                l_ws = len(piece_text) - len(piece_text.lstrip())
                                r_ws = len(piece_text) - len(piece_text.rstrip())
                                core = piece_text.strip()

                                if attrs.get("bold") and attrs.get("italic"):
                                    core = f"***{core}***"
                                elif attrs.get("bold"):
                                    core = f"**{core}**"
                                elif attrs.get("italic"):
                                    core = f"*{core}*"

                                if attrs.get("link"):
                                    core = f"[{core}]({attrs['link']})"

                                piece_text = (" " * l_ws) + core + (" " * r_ws)

                            current_line_parts.append(piece_text)

                if current_line_parts:
                    rendered_lines.append("".join(current_line_parts))

                combined = "\n".join(rendered_lines)
                combined = html.unescape(combined)
                # Normalize 3+ consecutive newlines into 2
                combined = re.sub(r"\n{3,}", "\n\n", combined).strip()
                return combined
        except Exception:
            pass

    return html.unescape(stripped)


def strip_markdown(text: str) -> str:
    """Strip markdown formatting syntax for clean plain-text titles and summaries."""
    if not text or not isinstance(text, str):
        return ""
    # Strip markdown links [label](url) -> label
    clean = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    # Strip bold and italic formatting: ***text***, **text**, *text*, ___text___, __text__, _text_
    clean = re.sub(r"[*_]{1,3}([^*_]+)[*_]{1,3}", r"\1", clean)
    # Strip HTML tags if any: <tag>text</tag> -> text
    clean = re.sub(r"<[^>]+>", "", clean)
    # Strip leading markdown symbols (#, -, *, >, numbers with dot)
    clean = re.sub(r"^[\s#*\->]+", "", clean)
    clean = re.sub(r"^\d+\.\s*", "", clean)
    # Strip any remaining trailing/leading markdown or whitespace characters
    clean = clean.strip("#*-_` \t\r\n")
    return clean


@dataclass
class ZenbiAuthResponse:
    """Response payload from authentication endpoint."""

    user_id: str
    token: str
    refresh_token: Optional[str] = None
    change_password: bool = False

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ZenbiAuthResponse":
        return cls(
            user_id=data.get("userId", ""),
            token=data.get("token", ""),
            refresh_token=data.get("refreshToken"),
            change_password=data.get("changePassword", False),
        )


@dataclass
class ZenbiPlanningMeta:
    """Planning metadata attached to calendar items."""

    element_id: Optional[str] = None
    color: Optional[str] = None
    icon: Optional[str] = None
    worktime: bool = False

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> Optional["ZenbiPlanningMeta"]:
        if not data:
            return None
        return cls(
            element_id=data.get("elementId"),
            color=data.get("color"),
            icon=data.get("icon"),
            worktime=data.get("worktime", False),
        )


@dataclass
class ZenbiHomework:
    """Homework related to a calendar item."""

    id: str
    calendar_item_id: str
    description: str
    raw_description: str
    date: str
    files: List[Dict[str, Any]] = field(default_factory=list)
    updated_time: Optional[str] = None
    updated_by_user_id: Optional[str] = None
    made_by_user_id: Optional[str] = None
    raw_data: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ZenbiHomework":
        raw_desc = data.get("description") or ""
        clean_desc = parse_quill_delta(raw_desc)
        return cls(
            id=str(data.get("id", "")),
            calendar_item_id=str(data.get("calendarItemId", "")),
            description=clean_desc,
            raw_description=raw_desc,
            date=str(data.get("date", "")),
            files=data.get("files") or [],
            updated_time=data.get("updatedTime"),
            updated_by_user_id=data.get("updatedByUserId"),
            made_by_user_id=data.get("madeByUserId"),
            raw_data=data,
        )


@dataclass
class ZenbiWeeklySchedule:
    """Weekly schedule message / ugeplan from Zenbi."""

    id: str
    start: str
    end: str
    description: str
    raw_description: str
    title: str
    participant_ids: List[str] = field(default_factory=list)
    files: List[Dict[str, Any]] = field(default_factory=list)
    updated_time: Optional[str] = None
    updated_by_user_id: Optional[str] = None
    made_by_user_id: Optional[str] = None
    raw_data: Dict[str, Any] = field(default_factory=dict)
    # Parsed datetimes cached at construction time (compare=False to keep equality semantics)
    start_dt: Optional[datetime] = field(default=None, compare=False, repr=False)
    end_dt: Optional[datetime] = field(default=None, compare=False, repr=False)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ZenbiWeeklySchedule":
        raw_desc = data.get("description") or ""
        clean_desc = parse_quill_delta(raw_desc)
        files = data.get("files") or []

        # Derive a human-readable title from first line of text or file name
        title = ""
        if clean_desc:
            for line in clean_desc.splitlines():
                clean_line = strip_markdown(line)
                if clean_line:
                    title = clean_line[:80]
                    break

        if not title and files:
            first_file = files[0]
            if isinstance(first_file, dict):
                title = first_file.get("name") or first_file.get("title") or ""

        if not title:
            title = "Weekly Message"

        start_str = str(data.get("start", ""))
        end_str = str(data.get("end", ""))

        instance = cls(
            id=str(data.get("id", "")),
            start=start_str,
            end=end_str,
            description=clean_desc,
            raw_description=raw_desc,
            title=title,
            participant_ids=data.get("participantIds") or [],
            files=files,
            updated_time=data.get("updatedTime"),
            updated_by_user_id=data.get("updatedByUserId"),
            made_by_user_id=data.get("madeByUserId"),
            raw_data=data,
        )
        instance.start_dt = _parse_iso(start_str)
        instance.end_dt = _parse_iso(end_str)
        return instance


@dataclass
class ZenbiCalendarItem:
    """Timed schema calendar entry."""

    id: str
    title: str
    start: str  # ISO 8601 timestamp string
    end: str  # ISO 8601 timestamp string
    description: str = ""
    note: str = ""
    only_date: bool = False
    private: bool = False
    planning: Optional[ZenbiPlanningMeta] = None
    resources: List[Dict[str, Any]] = field(default_factory=list)
    substitutes: List[Dict[str, Any]] = field(default_factory=list)
    participant_models: List[Dict[str, Any]] = field(default_factory=list)
    homework: List[ZenbiHomework] = field(default_factory=list)
    raw_data: Dict[str, Any] = field(default_factory=dict)
    # Parsed datetimes cached at construction time (compare=False to keep equality semantics)
    start_dt: Optional[datetime] = field(default=None, compare=False, repr=False)
    end_dt: Optional[datetime] = field(default=None, compare=False, repr=False)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ZenbiCalendarItem":
        homework_raw = data.get("homework") or data.get("homeworks") or []
        homework_items = [
            ZenbiHomework.from_dict(hw) for hw in homework_raw if isinstance(hw, dict)
        ]

        raw_desc = data.get("description") or ""
        clean_desc = parse_quill_delta(raw_desc)

        start_str = data.get("start", "")
        end_str = data.get("end", "")

        instance = cls(
            id=data.get("id", ""),
            title=data.get("title", ""),
            start=start_str,
            end=end_str,
            description=clean_desc,
            note=data.get("note") or "",
            only_date=data.get("onlyDate", False),
            private=data.get("private", False),
            planning=ZenbiPlanningMeta.from_dict(data.get("planning")),
            resources=data.get("resources") or [],
            substitutes=data.get("substitutes") or [],
            participant_models=data.get("participantModels") or [],
            homework=homework_items,
            raw_data=data,
        )
        instance.start_dt = _parse_iso(start_str)
        instance.end_dt = _parse_iso(end_str)
        return instance

    @property
    def participant_ids(self) -> List[str]:
        """Return participant IDs (group or user IDs) for this calendar item."""
        ids: List[str] = []
        for pm in self.participant_models:
            if isinstance(pm, dict):
                pid = pm.get("participantId") or pm.get("id")
                if pid:
                    pid_str = str(pid).strip()
                    if pid_str:
                        ids.append(pid_str)
        return ids

    @property
    def student_names(self) -> List[str]:
        """Return participant student names for this calendar item (legacy payloads)."""
        names: List[str] = []
        for pm in self.participant_models:
            if isinstance(pm, dict):
                name = pm.get("name") or pm.get("fullName") or pm.get("title")
                if name and isinstance(name, str) and name.strip():
                    names.append(name.strip())
        return names


@dataclass(frozen=True)
class ZenbiStudent:
    """Student resolved from Zenbi globaldata or legacy participant names."""

    id: str
    name: str
    group_ids: frozenset[str] = field(default_factory=frozenset)
    profile_photo_url: Optional[str] = None

    def matches_participant_ids(self, participant_ids: Iterable[str]) -> bool:
        """Return True if any participant ID matches the student or their groups."""
        if not participant_ids:
            return False
        tokens = self.group_ids | {self.id}
        return any(str(pid) in tokens for pid in participant_ids if pid)


def extract_student_names(items: List[ZenbiCalendarItem]) -> List[str]:
    """Extract unique student names from calendar items."""
    names: List[str] = []
    seen: set[str] = set()
    for item in items:
        for name in item.student_names:
            if name not in seen:
                seen.add(name)
                names.append(name)
    return names


@dataclass
class ZenbiPlanningLabel:
    """All-day label or event from the planning module."""

    id: str
    title: str
    start_date: str  # ISO string or YYYY-MM-DD
    end_date: Optional[str] = None
    description: str = ""
    color: Optional[str] = None
    icon: Optional[str] = None
    label_type_id: Optional[str] = None
    raw_data: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ZenbiPlanningLabel":
        # Handle flexible key names in planning labels (e.g., name vs title, date vs start)
        title = data.get("title") or data.get("name") or data.get("label") or "All-day Event"
        start_date = (
            data.get("date")
            or data.get("start")
            or data.get("startDate")
            or data.get("timeframeStart")
            or ""
        )
        end_date = data.get("end") or data.get("endDate") or start_date

        raw_desc = data.get("description") or data.get("note") or ""
        clean_desc = parse_quill_delta(raw_desc)

        label_id = (
            str(data["id"])
            if data.get("id")
            else (
                str(data["guid"])
                if data.get("guid")
                else str(uuid.uuid5(uuid.NAMESPACE_URL, f"zenbi-label-{title}_{start_date}"))
            )
        )

        return cls(
            id=label_id,
            title=title,
            start_date=start_date,
            end_date=end_date,
            description=clean_desc,
            color=data.get("color"),
            icon=data.get("icon"),
            label_type_id=data.get("labelTypeId") or data.get("label_type_id"),
            raw_data=data,
        )


@dataclass
class ZenbiGlobalData:
    """Session context, timeframe, and resolved students info."""

    timeframe_id: Optional[str]
    students: List[ZenbiStudent] = field(default_factory=list)
    raw_data: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def _extract_students(
        cls,
        data: Dict[str, Any],
        timeframe_id: Optional[str],
    ) -> List[ZenbiStudent]:
        """Extract children and their group memberships from globaldata."""
        me_info = data.get("meInfo")
        if not isinstance(me_info, dict):
            return []

        user_relations = me_info.get("userRelations")
        if not isinstance(user_relations, list) or not user_relations:
            return []

        child_ids: List[str] = []
        seen_children: set[str] = set()
        for rel in user_relations:
            if not isinstance(rel, dict):
                continue
            cid = rel.get("childUserId")
            if cid:
                cid_str = str(cid).strip()
                if cid_str and cid_str not in seen_children:
                    seen_children.add(cid_str)
                    child_ids.append(cid_str)

        if not child_ids:
            return []

        def _pick_timeframe_entry(entries: Any) -> Dict[str, Any]:
            if not isinstance(entries, list) or not entries:
                return {}
            if timeframe_id:
                for entry in entries:
                    if isinstance(entry, dict) and entry.get("timeframeId") == timeframe_id:
                        return entry
            return entries[0] if isinstance(entries[0], dict) else {}

        active_gm_tf = _pick_timeframe_entry(data.get("groupModelTimeFrames"))
        active_um_tf = _pick_timeframe_entry(data.get("userModelTimeFrames"))

        all_group_users: List[Dict[str, Any]] = []
        for source in (me_info.get("groupUsers"), active_gm_tf.get("users")):
            if isinstance(source, list):
                all_group_users.extend(g for g in source if isinstance(g, dict))

        user_by_id: Dict[str, Dict[str, Any]] = {}
        um_list = active_um_tf.get("userModels")
        if isinstance(um_list, list):
            for um in um_list:
                if isinstance(um, dict) and um.get("id"):
                    user_by_id[str(um["id"])] = um

        def _extract_metadata_value(user_obj: Dict[str, Any], field_id: str) -> Optional[str]:
            meta_list = user_obj.get("userMetadata")
            if not isinstance(meta_list, list):
                return None
            target_fid = field_id.lower()
            fallback_val: Optional[str] = None
            for entry in meta_list:
                if not isinstance(entry, dict):
                    continue
                if str(entry.get("personFieldId") or "").lower() != target_fid:
                    continue
                val = entry.get("value")
                if not isinstance(val, str) or not val.strip():
                    continue
                clean_val = val.strip()
                if entry.get("couplingId") == TWO_FACTOR_NULL_GUID:
                    return clean_val
                if fallback_val is None:
                    fallback_val = clean_val
            return fallback_val

        students: List[ZenbiStudent] = []
        for idx, child_id in enumerate(child_ids, start=1):
            direct_groups = frozenset(
                str(g["groupId"])
                for g in all_group_users
                if g.get("groupId") and child_id in (g.get("userIds") or [])
            )

            user_obj = user_by_id.get(child_id, {})
            resolved_name = ""
            for key in ("fullName", "name", "title"):
                val = user_obj.get(key)
                if isinstance(val, str) and val.strip():
                    resolved_name = val.strip()
                    break
            if not resolved_name:
                first = str(user_obj.get("firstName") or "").strip()
                last = str(user_obj.get("lastName") or "").strip()
                combined = f"{first} {last}".strip()
                if combined:
                    resolved_name = combined
            if not resolved_name:
                resolved_name = _extract_metadata_value(user_obj, PERSON_FIELD_FULL_NAME) or ""
            if not resolved_name:
                resolved_name = f"Student {idx}"

            raw_photo = _extract_metadata_value(user_obj, PERSON_FIELD_PROFILE_PHOTO)
            profile_photo_url = (
                raw_photo if raw_photo and raw_photo.lower().startswith("https://") else None
            )

            students.append(
                ZenbiStudent(
                    id=child_id,
                    name=resolved_name,
                    group_ids=direct_groups,
                    profile_photo_url=profile_photo_url,
                )
            )

        return students

    @classmethod
    def from_dict(
        cls,
        data: Dict[str, Any],
        target_date: Optional[datetime] = None,
    ) -> "ZenbiGlobalData":
        # Search direct fields for timeframe ID in globaldata bootstrap
        timeframe_id = (
            data.get("timeframeId")
            or data.get("currentTimeframeId")
            or (data.get("timeframe") or {}).get("id")
            or (data.get("activeTimeframe") or {}).get("id")
        )

        # Fallback: search 'timeframes' list by matching current date and filtering out trash like 'slettes'
        if (
            not timeframe_id
            and isinstance(data.get("timeframes"), list)
            and len(data["timeframes"]) > 0
        ):
            ref_dt = target_date or datetime.now(timezone.utc)
            if ref_dt.tzinfo is None:
                ref_dt = ref_dt.replace(tzinfo=timezone.utc)

            candidate_id: Optional[str] = None
            valid_timeframes = []

            for tf in data["timeframes"]:
                if not isinstance(tf, dict):
                    continue
                tf_name = (tf.get("name") or "").strip().lower()
                # Skip drafts/deprecated names like 'slet', 'slettes', 'test'
                if any(x in tf_name for x in ("slet", "test", "deprecated")):
                    continue
                valid_timeframes.append(tf)

                # Check date range: start <= ref_dt <= end
                start_raw = tf.get("start")
                end_raw = tf.get("end")
                if start_raw and end_raw:
                    try:
                        s_dt = datetime.fromisoformat(str(start_raw))
                        e_dt = datetime.fromisoformat(str(end_raw))
                        if s_dt.tzinfo is None:
                            s_dt = s_dt.replace(tzinfo=timezone.utc)
                        if e_dt.tzinfo is None:
                            e_dt = e_dt.replace(tzinfo=timezone.utc)

                        if s_dt <= ref_dt <= e_dt:
                            candidate_id = tf.get("id")
                            break
                    except (ValueError, TypeError):
                        pass

            if candidate_id:
                timeframe_id = candidate_id
            elif valid_timeframes:
                timeframe_id = valid_timeframes[0].get("id")
            else:
                timeframe_id = data["timeframes"][0].get("id")

        students = cls._extract_students(data, timeframe_id)

        return cls(
            timeframe_id=timeframe_id,
            students=students,
            raw_data=data,
        )
