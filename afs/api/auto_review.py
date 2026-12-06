"""后台自动 AI 初审：每 N 秒扫描 review_ai 状态任务并触发初审。
人仍守终审（review_human），AI 初审无需人盯着。
"""
from __future__ import annotations

import logging
import threading
import time

log = logging.getLogger(__name__)


def start_auto_review(interval_seconds: int = 30) -> threading.Thread:
    def loop():
        while True:
            try:
                from ..database import get_session_factory
                from .deps import get_state
                from ..common.enums import TaskState
                db = get_session_factory()()
                try:
                    ids = [r[0] for r in db.execute(
                        __import__("sqlalchemy").text(
                            "SELECT id FROM tasks WHERE state='review_ai' "
                            "ORDER BY created_at LIMIT 20")).fetchall()]
                    planner = get_state().planner
                    for tid in ids:
                        try:
                            planner.run_ai_review(db, tid, actor="auto-reviewer")
                            log.info("auto ai-review %s", tid)
                        except Exception as exc:
                            log.warning("auto ai-review %s failed: %s", tid, str(exc)[:100])
                finally:
                    db.close()
            except Exception as exc:
                log.warning("auto-review tick failed: %s", str(exc)[:120])
            time.sleep(interval_seconds)

    t = threading.Thread(target=loop, name="afs-auto-ai-review", daemon=True)
    t.start()
    return t
