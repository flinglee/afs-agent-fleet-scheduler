"""后台巡检：Runner 离线孤儿任务回收（W2）。

Runner 被杀/断网后，其 running 任务的 lease 要 15 分钟才过期，期间用户看到「没进度」。
本线程每 30s 扫一次：last_seen 超过阈值的 Runner → 其 running 任务立即 requeue。
"""

from __future__ import annotations

import logging
import threading
import time

log = logging.getLogger(__name__)

OFFLINE_SECONDS = 120  # 约为 4 个状态上报周期（30s），避免误杀刚重启的 Runner


def start_offline_sweeper(interval_seconds: int = 30) -> threading.Thread:
    def loop():
        while True:
            try:
                from ..database import get_session_factory
                from .deps import get_state

                db = get_session_factory()()
                try:
                    ids = get_state().task_queue.sweep_offline_runners(
                        db, offline_seconds=OFFLINE_SECONDS)
                    if ids:
                        log.warning("offline sweeper requeued %s task(s): %s", len(ids), ids[:10])
                finally:
                    db.close()
            except Exception as exc:  # noqa: BLE001
                log.warning("offline sweeper tick failed: %s", str(exc)[:120])
            time.sleep(interval_seconds)

    t = threading.Thread(target=loop, name="afs-offline-sweeper", daemon=True)
    t.start()
    return t
