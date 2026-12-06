"""主锁 .fleet.lock 原子读写（详设 §5.1，FR-3.2 / NFR-3）。

不用"读 JSON→改→整体覆盖"：全程 portalocker 独占 + fsync。
LockRecord 含 task_id（v0.8 供 reclaim 精确清理）与 token（释放/续期鉴权）。
"""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import portalocker

from ..common.config import AFSConfig
from ..common.errors import LockConflict


@dataclass
class LockRecord:
    slot_id: str
    runner_host: str
    pid: int
    status: str
    worktree_path: str
    expire_time: str
    acquired_at: str
    token: str
    task_id: str | None = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


class LockManager:
    def __init__(self, cfg: AFSConfig, lock_path: str | Path | None = None) -> None:
        self.cfg = cfg
        self.lock_path = Path(lock_path) if lock_path else Path(cfg.nas_prefix) / ".fleet.lock"

    def _read(self) -> dict:
        if not self.lock_path.exists():
            return {"locks": []}
        try:
            return json.loads(self.lock_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {"locks": []}

    def _write(self, data: dict) -> None:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        # 同目录临时文件 + os.replace 保证原子替换
        fd, tmp = tempfile.mkstemp(dir=self.lock_path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.lock_path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def acquire(
        self,
        slot_id: str,
        runner_host: str,
        pid: int,
        worktree_path: str | Path,
        *,
        task_id: str | None = None,
        ttl_minutes: int | None = None,
    ) -> LockRecord:
        ttl = ttl_minutes or self.cfg.lock_timeout_minutes
        with self.lock_path.parent.joinpath(".fleet.lock.guard").open("a+") as guard:
            portalocker.lock(guard, portalocker.LOCK_EX)
            try:
                data = self._read()
                locks: list[dict] = data.setdefault("locks", [])
                now = _now()
                # 清理该 slot 的过期锁
                locks[:] = [l for l in locks if not (
                    l.get("slot_id") == slot_id and self._expired(l.get("expire_time"), now)
                )]
                for l in locks:
                    if l.get("slot_id") == slot_id:
                        raise LockConflict(f"slot {slot_id} already locked")
                rec = LockRecord(
                    slot_id=slot_id,
                    runner_host=runner_host,
                    pid=pid,
                    status="running",
                    worktree_path=str(worktree_path),
                    expire_time=(now + timedelta(minutes=ttl)).isoformat(),
                    acquired_at=now.isoformat(),
                    token=uuid.uuid4().hex,
                    task_id=task_id,
                )
                locks.append(asdict(rec))
                self._write(data)
                return rec
            finally:
                portalocker.unlock(guard)

    def renew(self, slot_id: str, token: str, *, ttl_minutes: int | None = None) -> bool:
        ttl = ttl_minutes or self.cfg.lock_timeout_minutes
        with self.lock_path.parent.joinpath(".fleet.lock.guard").open("a+") as guard:
            portalocker.lock(guard, portalocker.LOCK_EX)
            try:
                data = self._read()
                for l in data.get("locks", []):
                    if l.get("slot_id") == slot_id and l.get("token") == token:
                        l["expire_time"] = (_now() + timedelta(minutes=ttl)).isoformat()
                        self._write(data)
                        return True
                return False
            finally:
                portalocker.unlock(guard)

    def release(self, slot_id: str, token: str) -> bool:
        with self.lock_path.parent.joinpath(".fleet.lock.guard").open("a+") as guard:
            portalocker.lock(guard, portalocker.LOCK_EX)
            try:
                data = self._read()
                before = len(data.get("locks", []))
                data["locks"] = [
                    l for l in data.get("locks", [])
                    if not (l.get("slot_id") == slot_id and l.get("token") == token)
                ]
                if len(data["locks"]) != before:
                    self._write(data)
                    return True
                return False
            finally:
                portalocker.unlock(guard)

    def force_release(self, slot_id: str) -> bool:
        with self.lock_path.parent.joinpath(".fleet.lock.guard").open("a+") as guard:
            portalocker.lock(guard, portalocker.LOCK_EX)
            try:
                data = self._read()
                before = len(data.get("locks", []))
                data["locks"] = [l for l in data.get("locks", []) if l.get("slot_id") != slot_id]
                if len(data["locks"]) != before:
                    self._write(data)
                    return True
                return False
            finally:
                portalocker.unlock(guard)

    def list_locks(self) -> list[LockRecord]:
        return [LockRecord(**l) for l in self._read().get("locks", [])]

    @staticmethod
    def _expired(expire_time: str | None, now: datetime) -> bool:
        if not expire_time:
            return True
        try:
            exp = datetime.fromisoformat(expire_time)
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            return now > exp
        except ValueError:
            return True
