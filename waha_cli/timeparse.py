"""Generic time arguments -> Unix seconds.

Accepted forms:
  1757830000              Unix seconds
  2026-09-01              local midnight
  2026-09-01T08:30[:00]   local time (a space instead of T works too)
  2026-09-01T08:30+10:00  explicit offset, or a trailing Z for UTC
  90m / 36h / 7d / 2w     that long before now
"""

import re
import time
from datetime import datetime

_RELATIVE = re.compile(r"^(\d{1,7})([smhdw])$")
_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


class TimeParseError(ValueError):
    pass


def parse_time(value, now=None):
    text = value.strip()
    if re.fullmatch(r"\d{9,11}", text):
        return int(text)
    match = _RELATIVE.match(text)
    if match:
        now = time.time() if now is None else now
        return int(now - int(match.group(1)) * _UNITS[match.group(2)])
    iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        raise TimeParseError(
            f"unrecognised time {value!r}: use Unix seconds, ISO date/datetime, or 90m/36h/7d/2w"
        ) from None
    if dt.tzinfo is None:
        dt = dt.astimezone()  # naive -> system local time zone
    return int(dt.timestamp())
