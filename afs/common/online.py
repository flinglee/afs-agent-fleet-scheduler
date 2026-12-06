"""Runner 在线判定（改进方案 v2.1 P0-1）。

统一在线窗口，避免 routes_runner 与 slot_manager 两处口径漂移。
Runner 每 status_interval_seconds(30s) 上报一次 last_seen，窗口取 45s：
杀 Runner 后 45s 内工位即显离线（v2.1 验收：60s 内显离线）。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

ONLINE_WINDOW = timedelta(seconds=45)


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def is_online(last_seen: datetime | None, now: datetime | None = None) -> bool:
    seen = _aware(last_seen)
    if seen is None:
        return False
    return (now or datetime.now(timezone.utc)) - seen <= ONLINE_WINDOW
