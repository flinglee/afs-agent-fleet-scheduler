"""主锁 + 协作锁协同（详设 §5.1.1 / §13，修复 B-1/M-2）。

铁律：
1. 执行权只看主锁；主锁只在 Runner hold() 内获取一次；协作锁失败降级不阻断。
2. 获取 主→协，释放 协→主（栈式）。
3. 协作锁 TTL <= 主锁 TTL（config.validate 断言）。
4. reclaim 按 (slot_id, task_id) 精确清理协作锁，再清主锁。
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy.orm import Session

from ..common.config import AFSConfig
from .audit import audit
from .lock_manager import LockManager, LockRecord

try:
    from .memorix_stub import MemorixClientStub as _Memorix
except ImportError:  # pragma: no cover
    _Memorix = None  # type: ignore[assignment]


class LockCoordinator:
    def __init__(self, cfg: AFSConfig, fleet: LockManager, memorix=None, db_factory=None) -> None:
        self.cfg = cfg
        self.fleet = fleet
        self.memorix = memorix
        self.db_factory = db_factory

    def _audit(self, layer: str, action: str, slot_id: str, task_id: str | None = None,
               detail: str | None = None) -> None:
        if self.db_factory is None:
            return
        try:
            db: Session = self.db_factory()
            audit(db, action, target=slot_id, lock_layer=layer, task_id=task_id, detail=detail)
            db.close()
        except Exception:
            pass  # 审计失败不影响锁主流程

    @contextmanager
    def hold(
        self, slot_id: str, task_id: str, runner_host: str, pid: int, worktree_path: Path,
        *, need_coop: bool = True,
    ) -> Iterator[LockRecord]:
        """获取主锁（唯一一次）→ 可选协作锁；退出时 协→主。"""
        fleet_rec = self.fleet.acquire(
            slot_id, runner_host, pid, worktree_path, task_id=task_id,
        )
        self._audit("fleet", "lock.acquired", slot_id, task_id)
        coop_token = None
        try:
            if need_coop and self.memorix is not None and self.memorix.healthy():
                coop_token = self.memorix.team_lock(
                    slot_id, task_id, ttl_minutes=self.cfg.memorix.lock_ttl_minutes
                )
                self._audit("team", "lock.acquired" if coop_token else "lock.failed", slot_id, task_id)
            yield fleet_rec
        finally:
            if coop_token:
                try:
                    self.memorix.team_unlock(slot_id, coop_token)
                    self._audit("team", "lock.released", slot_id, task_id)
                except Exception as exc:
                    self._audit("team", "lock.unlock_failed", slot_id, task_id, detail=str(exc)[:200])
            self.fleet.release(slot_id, fleet_rec.token)
            self._audit("fleet", "lock.released", slot_id, task_id)

    def reclaim(self, slot_id: str, task_id: str | None, reason: str) -> None:
        """主锁回收/超时/手动解锁：先精确清协作锁，再清主锁。"""
        if self.memorix is not None and task_id:
            try:
                self.memorix.team_unlock(slot_id, task_id)
                self._audit("team", "lock.cascade_cleaned", slot_id, task_id, detail=reason)
            except Exception as exc:
                self._audit("team", "lock.cascade_failed", slot_id, task_id, detail=str(exc)[:200])
        self.fleet.force_release(slot_id)
        self._audit("fleet", "lock.reclaimed", slot_id, task_id, detail=reason)
