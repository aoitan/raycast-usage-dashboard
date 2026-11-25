"""Timestamp normalization helpers for reset time strings."""

import re
from datetime import datetime, timedelta, tzinfo
from typing import Optional
from zoneinfo import ZoneInfo

_TZ_SUFFIX_RE = re.compile(r"\(([A-Za-z0-9_+:-]+/[A-Za-z0-9_+:-]+|UTC|GMT)\)\s*$")
_ISO_DATE_TIME_RE = re.compile(
    r"^\s*(\d{4})-(\d{2})-(\d{2})\s+(\d{1,2}):(\d{2})(?::(\d{2}))?(?:\s+([A-Za-z0-9_+:-]+(?:/[A-Za-z0-9_+:-]+)?))?\s*$"
)
_TZ_ABBR_MAP = {
    "JST": "Asia/Tokyo",
    "UTC": "UTC",
    "GMT": "GMT",
    "PST": "America/Los_Angeles",
    "PDT": "America/Los_Angeles",
    "EST": "America/New_York",
    "EDT": "America/New_York",
}
_REL_PREFIX_RE = re.compile(r"^\s*(?:refreshes?\s+in|resets?\s+in|in)\s+(.+?)\s*$", re.IGNORECASE)
_REL_PART_RE = re.compile(
    r"(\d+)\s*(days?|d|hours?|hrs?|hr|h|minutes?|mins?|min|m|seconds?|secs?|sec|s)\b",
    re.IGNORECASE,
)

_TIME_ONLY_RE = re.compile(r"^\s*(\d{1,2})(?::(\d{2}))?(?::(\d{2}))?\s*(am|pm)?\s*$", re.IGNORECASE)
_DAY_MONTH_TIME_RE = re.compile(
    r"^\s*(?:(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\s+on\s+)?(\d{1,2})\s+([A-Za-z]+)(?:\s+(\d{4}))?(?:\s+(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?)?\s*$",
    re.IGNORECASE,
)
_MONTH_DAY_TIME_RE = re.compile(
    r"^\s*([A-Za-z]+)\s+(\d{1,2})(?:st|nd|rd|th)?(?:,\s*|\s+)(?:(\d{4})(?:,\s*|\s+))?(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\s*$",
    re.IGNORECASE,
)

_MONTHS = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}


def _ensure_aware(reference_dt: Optional[datetime]) -> datetime:
    if reference_dt is None:
        return datetime.now().astimezone()
    if reference_dt.tzinfo is None:
        local_tz = datetime.now().astimezone().tzinfo
        return reference_dt.replace(tzinfo=local_tz)
    return reference_dt


def _to_24h(hour: int, ampm: Optional[str]) -> Optional[int]:
    if ampm:
        marker = ampm.lower()
        if hour < 1 or hour > 12:
            return None
        if marker == "am":
            return 0 if hour == 12 else hour
        if marker == "pm":
            return 12 if hour == 12 else hour + 12
    if 0 <= hour <= 23:
        return hour
    return None


def _resolve_tz(name: str, fallback_tz: Optional[tzinfo]) -> Optional[tzinfo]:
    mapped = _TZ_ABBR_MAP.get(name.upper(), name)
    try:
        return ZoneInfo(mapped)
    except Exception:
        return fallback_tz


def normalize_reset_at(raw_text: Optional[str], reference_dt: Optional[datetime] = None) -> Optional[str]:
    """Normalize CLI reset text into a timezone-aware ISO 8601 string, or None if unknown."""
    if not raw_text or not isinstance(raw_text, str):
        return None

    text = raw_text.strip()
    if not text or text.lower() in ("quota available", "none", "-", "n/a", "unknown"):
        return None

    ref = _ensure_aware(reference_dt)

    # 1. Already an ISO 8601 timestamp with timezone
    try:
        iso_candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
        parsed_iso = datetime.fromisoformat(iso_candidate)
        if parsed_iso.tzinfo is not None:
            return parsed_iso.isoformat(timespec="seconds")
    except ValueError:
        pass

    # 1b. Space-separated ISO date/time with optional TZ abbreviation: "2026-12-01 05:04 JST"
    ymd_match = _ISO_DATE_TIME_RE.match(text)
    if ymd_match:
        try:
            tz_name = ymd_match.group(7)
            tz_val = _resolve_tz(tz_name, ref.tzinfo) if tz_name else ref.tzinfo
            dt = datetime(
                int(ymd_match.group(1)),
                int(ymd_match.group(2)),
                int(ymd_match.group(3)),
                int(ymd_match.group(4)),
                int(ymd_match.group(5)),
                int(ymd_match.group(6) or 0),
                tzinfo=tz_val,
            )
            return dt.isoformat(timespec="seconds")
        except ValueError:
            return None

    # 2. Extract optional trailing timezone like "(Asia/Tokyo)"
    target_tz: Optional[tzinfo] = ref.tzinfo
    tz_match = _TZ_SUFFIX_RE.search(text)
    if tz_match:
        target_tz = _resolve_tz(tz_match.group(1), ref.tzinfo)
        text = text[: tz_match.start()].strip()

    ref_in_tz = ref.astimezone(target_tz) if target_tz else ref

    # 3. Relative durations: "Refreshes in 4h 58m", "in 2 hours 54 minutes", "in 3h"
    rel_match = _REL_PREFIX_RE.match(text)
    if rel_match:
        body = rel_match.group(1)
        parts = list(_REL_PART_RE.finditer(body))
        if not parts:
            return None
        # Reject unknown trailing words outside recognized duration parts
        leftover = _REL_PART_RE.sub("", body)
        leftover = re.sub(r"[\s,and]+", "", leftover, flags=re.IGNORECASE)
        if leftover:
            return None

        delta = timedelta()
        for pm in parts:
            val = int(pm.group(1))
            unit = pm.group(2).lower()
            if unit.startswith("d"):
                delta += timedelta(days=val)
            elif unit.startswith("h"):
                delta += timedelta(hours=val)
            elif unit.startswith("m"):
                delta += timedelta(minutes=val)
            elif unit.startswith("s"):
                delta += timedelta(seconds=val)

        return (ref + delta).astimezone(target_tz).replace(microsecond=0).isoformat(timespec="seconds")

    # 4. Month Day Time: "Nov 28, 3pm", "Nov 28 at 10:59am"
    md_match = _MONTH_DAY_TIME_RE.match(text)
    if md_match:
        month_num = _MONTHS.get(md_match.group(1).lower())
        if month_num:
            day_num = int(md_match.group(2))
            year_num = int(md_match.group(3)) if md_match.group(3) else ref_in_tz.year
            hour_24 = _to_24h(int(md_match.group(4)), md_match.group(6))
            minute_num = int(md_match.group(5) or 0)
            if hour_24 is not None and 0 <= minute_num <= 59:
                try:
                    dt = datetime(year_num, month_num, day_num, hour_24, minute_num, 0, tzinfo=target_tz)
                    if not md_match.group(3) and dt < ref_in_tz - timedelta(days=180):
                        dt = dt.replace(year=year_num + 1)
                    return dt.isoformat(timespec="seconds")
                except ValueError:
                    return None

    # 5. Time on Day Month: "17:55 on 26 Nov"
    dm_match = _DAY_MONTH_TIME_RE.match(text)
    if dm_match:
        month_num = _MONTHS.get(dm_match.group(5).lower())
        if month_num:
            day_num = int(dm_match.group(4))
            year_num = int(dm_match.group(6)) if dm_match.group(6) else ref_in_tz.year
            raw_h = dm_match.group(1) or dm_match.group(7)
            raw_m = dm_match.group(2) or dm_match.group(8)
            raw_ampm = dm_match.group(3) or dm_match.group(9)
            if raw_h is not None:
                hour_24 = _to_24h(int(raw_h), raw_ampm)
                minute_num = int(raw_m or 0)
                if hour_24 is not None and 0 <= minute_num <= 59:
                    try:
                        dt = datetime(year_num, month_num, day_num, hour_24, minute_num, 0, tzinfo=target_tz)
                        if not dm_match.group(6) and dt < ref_in_tz - timedelta(days=180):
                            dt = dt.replace(year=year_num + 1)
                        return dt.isoformat(timespec="seconds")
                    except ValueError:
                        return None

    # 6. Time only: "02:00", "4:00pm", "8:49am"
    t_match = _TIME_ONLY_RE.match(text)
    if t_match and (t_match.group(2) is not None or t_match.group(4) is not None):
        hour_24 = _to_24h(int(t_match.group(1)), t_match.group(4))
        minute_num = int(t_match.group(2) or 0)
        sec_num = int(t_match.group(3) or 0)
        if hour_24 is not None and 0 <= minute_num <= 59 and 0 <= sec_num <= 59:
            candidate = datetime(
                ref_in_tz.year,
                ref_in_tz.month,
                ref_in_tz.day,
                hour_24,
                minute_num,
                sec_num,
                tzinfo=target_tz,
            )
            if candidate <= ref_in_tz:
                candidate += timedelta(days=1)
            return candidate.isoformat(timespec="seconds")

    return None
