"""Runner 主循环（执行面，开发机）。

启动 → register 拿短期 token → 轮询 claim（纯 PG）→ hold() 内：
fleet.acquire（唯一一次主锁）→ CLI 执行（独立心跳线程续租）→ 结果回传（fencing+幂等）
→ finally 释放（协→主）。

关键口径：Runner 身份是 runner_id（非 hostname）；CLI 登录态归开发者本机，AFS 不碰。
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from pathlib import Path

import httpx

from ..common.config import AFSConfig
from ..common.enums import AgentType
from ..common.errors import CliNotAuthenticated, LockConflict
from ..common.failure import build_attribution
from .agent_probe import AgentStatusProbe
from .cli_adapter import get_adapter
from .report_writer import read_or_fallback
from .worktree_helper import (base_commit, create_worktree, export_diff, git_root,
                              remove_worktree, archive_deliverables)

STDOUT_TAIL_CHARS = 8000
STDERR_TAIL_CHARS = 4000


def _as_list(value) -> list:
    """JSON 列兼容：PG 返回 list，SQLite/旧数据可能是 JSON 字符串。"""
    if not value:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            data = json.loads(value)
            return data if isinstance(data, list) else []
        except Exception:
            return []
    return []


def _ensure_cli_path() -> None:
    """把 agent CLI 目录补进 PATH（Windows 服务以 SYSTEM 运行时 PATH 不含用户目录）。

    所有 adapter 用裸命令名（codebuddy/doubao/hermes/qoderclicn/qwen），靠 PATH 解析。
    服务进程的 PATH 常被 nssm 收窄；这里从 USERPROFILE/LOCALAPPDATA 推导并追加，
    不碰注册表、不依赖用户手工配 PATH，也不改 5 个 adapter。
    """
    if os.name != "nt":
        return
    profile = os.environ.get("USERPROFILE") or ""
    local = os.environ.get("LOCALAPPDATA") or ""
    if not profile or not local:
        return
    candidates = [
        str(Path(local) / "codebuddy" / "Data" / "versions"),  # 仅目录存在，实际 shim 在 npm
        str(Path(profile) / "AppData" / "Local" / "hermes" / "hermes-agent" / "venv" / "Scripts"),
        str(Path(profile) / "AppData" / "Roaming" / "npm"),
        str(Path(profile) / ".qoder-cn" / "bin" / "qoderclicn"),
        str(Path(profile) / ".qwen" / "bin" / "qwen"),
    ]
    # 系统关键目录（nssm 收窄 PATH 时常缺，导致裸 git/python 找不到）
    system = [str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / s)
              for s in ("system32", "System32\\Wbem", "System32\\WindowsPowerShell\\v1.0")]
    system += [r"C:\Program Files\Git\cmd", r"C:\Python314", r"C:\Python314\Scripts",
               r"C:\Program Files\nodejs"]  # npm 包装脚本（doubao.ps1 等）内部调 node
    candidates = system + candidates
    current = os.environ.get("PATH", "")
    missing = [d for d in candidates if Path(d).is_dir() and d not in current.split(os.pathsep)]
    if missing:
        os.environ["PATH"] = current + os.pathsep + os.pathsep.join(missing)


# 报告契约：agent 必须把工作结果写进 worktree 根目录的 progress.md，
# Runner 的 report_writer 只认这个文件的五个 ## 章节，否则生成 fallback 报告。
# 注入到 prompt 末尾，让 agent 知道要产出它（否则 CLI 干活了也不写 → raw_len=0）。
_PROGRESS_CONTRACT = """

---
【AFS 交付要求 - 必须遵守】
完成上面的任务后，在工作目录（当前 worktree）根目录创建 `progress.md` 文件，
严格使用以下 Markdown 结构（每个章节都要有实质内容，不要留空）：

## implemented
本轮实际实现了什么（具体文件、函数、接口）

## pending
未完成/需要人工跟进的部分

## tests
你做了哪些验证（命令 + 结果）

## risks
已知风险或注意事项

## review_focus
主管评审时应重点看什么

不写这个文件，AFS 会把任务判为「agent 未生成」。"""


class Runner:
    def __init__(self, cfg: AFSConfig, *, runner_id: str | None = None,
                 hostname: str | None = None, api_base: str | None = None) -> None:
        import socket

        self.cfg = cfg
        self.runner_id = runner_id or str(uuid.uuid4())
        self.hostname = hostname or socket.gethostname()
        self.api_base = (api_base or f"http://127.0.0.1:{cfg.web.port}").rstrip("/")
        self._token: str | None = None
        self._bootstrap: str | None = None
        self._token_at: float = 0.0  # 最近一次 register 的单调时间
        # P0-1：本机 CLI 登录态后台探测（60s 缓存），供 register/status 上报
        host_agents = [s.agent_type for s in cfg.slots
                       if s.runner_host == self.hostname and s.agent_type]
        self.probe = AgentStatusProbe(
            agent_types=sorted(set(host_agents)) or None,
            interval_seconds=getattr(cfg.runner, "agent_probe_interval_seconds", 60),
        )

    def _headers(self) -> dict:
        if not self._token:
            raise RuntimeError("runner not registered")
        self._ensure_token()  # 长期在线时自动续期（token TTL 的 1/3 到期前刷新）
        return {"Authorization": f"Bearer {self._token}"}

    def _ensure_token(self) -> None:
        """短期 token 到期前用 bootstrap 重新注册（长驻 Runner 不因 401 掉线）。"""
        ttl = max(1, self.cfg.runner.token_ttl_minutes) * 60
        if self._bootstrap and (time.monotonic() - self._token_at) >= ttl / 3:
            self.register(self._bootstrap)

    def register(self, bootstrap_token: str) -> str:
        self._bootstrap = bootstrap_token
        r = httpx.post(
            f"{self.api_base}/api/runner/register",
            json={
                "runner_id": self.runner_id, "hostname": self.hostname,
                "slots": [s.slot_id for s in self.cfg.slots if s.runner_host == self.hostname],
                "agent_types": [a.value for a in AgentType],
                # P0-1：上报后台探测缓存的本机 CLI 登录态（未探测过则为空，status_loop 会补）
                "agent_status": self.probe.snapshot(),
                "os": os.name, "ip": None,
                "pubkey": None, "bootstrap_token": bootstrap_token,
            },
            timeout=10,
        )
        r.raise_for_status()
        self._token = r.json()["token"]
        self._token_at = time.monotonic()
        return self._token

    def status_loop(self, stop: threading.Event) -> None:
        """P0-1：周期上报 last_seen + agent_status（不写审计）；控制面据此判在线。"""
        interval = max(10, getattr(self.cfg.runner, "status_interval_seconds", 30))
        while not stop.wait(interval):
            try:
                httpx.post(
                    f"{self.api_base}/api/runner/status", headers=self._headers(),
                    json={"agent_status": self.probe.snapshot()},
                    timeout=10,
                )
            except Exception:
                pass  # 上报失败靠窗口过期显离线，不影响任务执行

    def claim(self) -> dict | None:
        r = httpx.get(f"{self.api_base}/api/task/claim", headers=self._headers(), timeout=10)
        if r.status_code == 204:
            return None
        r.raise_for_status()
        return r.json()

    def heartbeat_loop(self, task_id: str, attempt: int, lease_token: str, stop: threading.Event) -> None:
        interval = max(5, self.cfg.runner.lease_ttl_minutes * 60 // self.cfg.runner.renew_ratio)
        while not stop.wait(interval):
            try:
                httpx.post(
                    f"{self.api_base}/api/task/heartbeat", headers=self._headers(),
                    json={"task_id": task_id, "attempt": attempt, "lease_token": lease_token},
                    timeout=10,
                )
            except Exception:
                pass  # 心跳失败靠 lease TTL 超时自动 requeue

    def execute_once(self, task: dict, *, nas_local_root: str | Path) -> dict:
        """在 worktree 内执行一次任务，返回结果回传响应。"""
        task_id = task["id"]
        attempt = task["attempt"]
        lease_token = task["lease_token"]
        project = task["project"]
        agent_type = task["agent_type"]
        prompt = task["prompt"]

        # 项目 repo 根（执行面本地路径）
        proj = self._project_root(project)
        repo_root = git_root(proj)
        base = task.get("base_commit") or base_commit(repo_root, self.cfg.default_branch)
        slot_id = task.get("slot_id") or self.cfg.slots[0].slot_id
        wt_path = Path(nas_local_root) / project / f"{task_id}-a{attempt}"

        # 主锁：Runner 侧唯一一次获取（B-1 修复）。这里用轻量文件锁占位；
        # 协同锁由 LockCoordinator 统一管理，阶段 1 memorix.enabled=false 自动降级。
        from ..scheduler.lock_manager import LockManager

        fleet = LockManager(self.cfg, lock_path=Path(nas_local_root) / ".fleet.lock")
        wt = None
        stop = threading.Event()
        try:
            fleet_rec = fleet.acquire(slot_id, self.runner_id, 0, wt_path, task_id=task_id,
                                      ttl_minutes=self.cfg.lock_timeout_minutes)
        except LockConflict:
            # 抢锁失败（同机双 Runner 共 nas-root）：主动 release 租约让任务立即回 queued，
            # 不再卡 running 等 15 分钟 lease TTL。release 失败也不阻断 Runner 继续轮询。
            try:
                httpx.post(
                    f"{self.api_base}/api/task/release", headers=self._headers(),
                    json={"task_id": task_id, "attempt": attempt, "lease_token": lease_token,
                          "reason": "lock_conflict"},
                    timeout=10,
                )
            except Exception:
                pass
            return {"task_id": task_id, "skipped": "lock_conflict", "lease_released": True}

        hb = threading.Thread(target=self.heartbeat_loop,
                              args=(task_id, attempt, lease_token, stop), daemon=True)
        hb.start()
        try:
            wt = create_worktree(repo_root, wt_path, base, worker=True)
            # 报告契约：AFS 从 worktree 根目录的 progress.md 读报告（五章节），
            # 但任务 prompt 本身不含此要求 → agent 干完活不写 → 全部 fallback。
            # 统一注入契约到 prompt，让 agent 知道必须产出该文件。
            full_prompt = prompt + _PROGRESS_CONTRACT
            adapter = get_adapter(agent_type, self.cfg)
            result = adapter.run(
                __import__("afs.runner.cli_adapter", fromlist=["AdapterInput"]).AdapterInput(
                    agent_type=AgentType(agent_type), repo_root=repo_root,
                    worktree_path=wt, prompt=full_prompt,
                    # 注意：DB 里 timeout 为 NULL 时 dict 值是 None，dict.get 的默认值
                    # 只在键缺失时生效 → 必须用 or 兜底，否则 proc.wait(timeout=None) 无限等待
                    # （2026-12-06 实测 hermes 任务卡 running 45 分钟不退）。
                    timeout=task.get("timeout") or self.cfg.task_timeout_seconds,
                    branch=self.cfg.default_branch, host=self.hostname,
                    task_id=task_id,
                )
            )
            report, report_path = read_or_fallback(task_id, agent_type, wt, prompt=prompt)
            # 交付物持久化：worktree 随后会被删，先把 diff + 变更文件 + 报告归档到持久目录
            archive_root = os.environ.get("AFS_DELIVERABLES_ROOT") or str(Path(nas_local_root) / "_deliverables")
            try:
                manifest = archive_deliverables(wt, base, archive_root, task_id)
                diff_path = str(Path(archive_root) / task_id / f"{task_id}.diff")
            except Exception as arch_exc:
                # 归档失败不阻断任务回传，退回到 worktree 内 diff（旧行为）
                manifest = {"error": str(arch_exc)}
                diff_path = str(export_diff(wt, base, wt / ".afs-logs" / f"{task_id}.diff"))
            _rc = ((report.raw or "") or
                   f"实现:{report.implemented}\n待办:{getattr(report,'pending','')}\n"
                   f"测试:{report.tests}\n风险:{report.risks}\n评审要点:{report.review_focus}")[:50000]
            print(json.dumps({"task_id": task_id, "report_debug":
                  {"raw_len": len(report.raw or ""), "fallback": report.is_fallback,
                   "content_len": len(_rc), "head": _rc[:120]}}, ensure_ascii=False), flush=True)
            # P0-2 / P0-3：失败归因 + 跨机可读日志摘要（大文件仍留本机 .afs-logs）
            attribution = build_attribution(
                exit_code=result.exit_code, stderr=result.stderr or "",
                self_report=f"{report.risks}\n{report.review_focus}".strip(),
            )
            # W5：验收断言（agent 成功后自动执行；受 command_policy 白名单约束）
            acceptance_results: list[dict] = []
            cmds = _as_list(task.get("acceptance_commands"))
            if cmds and result.exit_code == 0:
                from .acceptance import run_acceptance

                acceptance_results = run_acceptance(
                    cmds, cwd=wt, policy=self.cfg.command_policy)
            # W7：记录执行该任务的 CLI 版本（环境漂移追溯）
            from .agent_probe import cli_version as _cli_version

            version = _cli_version(agent_type)
            resp = httpx.post(
                f"{self.api_base}/api/task/result", headers=self._headers(),
                json={
                    "task_id": task_id, "attempt": attempt, "lease_token": lease_token,
                    "runner_id": self.runner_id, "exit_code": result.exit_code,
                    "diff_path": str(diff_path), "report_path": str(report_path),
                    # 把报告内容随结果上传：AI 初审跑在控制面，读不到 Runner 本机的文件路径
                    "report_content": _rc,
                    "deliverables": json.dumps(manifest, ensure_ascii=False),
                    "log_path": result.log_path,
                    "memory_refs": [],
                    "stdout_tail": (result.stdout or "")[-STDOUT_TAIL_CHARS:],
                    "stderr_tail": (result.stderr or "")[-STDERR_TAIL_CHARS:],
                    "elapsed_seconds": result.elapsed_seconds,
                    "failure_attribution": attribution or None,
                    "acceptance_result": acceptance_results or None,
                    "cli_version": version,
                },
                timeout=20,
            )
            return {"task_id": task_id, "status": resp.status_code,
                    "exit_code": result.exit_code, "is_fallback": report.is_fallback}
        except CliNotAuthenticated as exc:
            # 失败也回传，让任务进 failed + Web 提示重新登录；P0-2 归因 exit_class=auth
            httpx.post(
                f"{self.api_base}/api/task/result", headers=self._headers(),
                json={
                    "task_id": task_id, "attempt": attempt, "lease_token": lease_token,
                    "runner_id": self.runner_id, "exit_code": 127,
                    "diff_path": None, "report_path": None, "log_path": None,
                    "memory_refs": [],
                    "stdout_tail": "", "stderr_tail": str(exc.message)[:STDERR_TAIL_CHARS],
                    "failure_attribution": build_attribution(
                        exit_code=127, stderr=str(exc.message), exit_class="auth"),
                },
                timeout=20,
            )
            return {"task_id": task_id, "error": exc.message, "code": exc.code}
        finally:
            stop.set()
            if wt and wt.exists():
                try:
                    remove_worktree(repo_root, wt)
                except Exception:
                    pass
            fleet.release(slot_id, fleet_rec.token)

    def _project_root(self, project: str) -> Path:
        # 跨平台路径映射：Runner 所在机器与项目登记路径不同平台时，
        # 用 AFS_PROJECT_ROOT_OVERRIDE 指定本机 repo 根（Linux Runner 关键）。
        override = os.environ.get("AFS_PROJECT_ROOT_OVERRIDE")
        if override:
            root = Path(override)
            if root.exists():
                return root
        # Runner 服务链路专用端点（/api/project/list 是 Web 用户接口，服务 token 会 401）
        r = httpx.get(f"{self.api_base}/api/runner/project-root",
                      params={"name": project}, headers=self._headers(), timeout=10)
        r.raise_for_status()
        return Path(r.json()["root_path"])

    def run_forever(self, bootstrap_token: str, *, nas_local_root: str | Path,
                    max_tasks: int | None = None, local_service_port: int = 8050) -> None:
        _ensure_cli_path()
        self.probe.start()  # P0-1：后台探测本机 CLI 登录态
        self.register(bootstrap_token)
        status_stop = threading.Event()
        threading.Thread(target=self.status_loop, args=(status_stop,),
                         name="afs-runner-status", daemon=True).start()
        # 本机 agent 服务：浏览器直连 127.0.0.1，提供 CLI 登录触发/状态查询（slot 登录完整版）
        try:
            from .local_service import start_local_service
            start_local_service(port=local_service_port, cfg=self.cfg)
            print(json.dumps({"local_agent_service": f"http://127.0.0.1:{local_service_port}"},
                             ensure_ascii=False), flush=True)
        except Exception as exc:
            print(json.dumps({"local_agent_service_error": type(exc).__name__,
                              "message": str(exc)[:150]}, ensure_ascii=False), flush=True)
        done = 0
        while max_tasks is None or done < max_tasks:
            try:
                task = self.claim()
            except Exception as exc:
                # 控制面网络抖动不得让常驻 Runner（及本地 agent 服务）掉线
                print(json.dumps({"claim_error": type(exc).__name__,
                                  "message": str(exc)[:150]}, ensure_ascii=False), flush=True)
                time.sleep(max(2, self.cfg.runner.poll_interval_seconds))
                continue
            if not task:
                time.sleep(self.cfg.runner.poll_interval_seconds)
                continue
            try:
                outcome = self.execute_once(task, nas_local_root=nas_local_root)
                print(json.dumps(outcome, ensure_ascii=False), flush=True)
                done += 1
            except Exception as exc:
                # 单条任务失败不得让常驻 Runner 掉线；但也绝不能只记日志就走——
                # 那样任务会卡 running 等 15min lease TTL，用户看到「没进度」。
                # 主动 release（ fencing 校验后立即 requeue），让其他 Runner 立刻可领。
                import traceback
                print(json.dumps({"task_id": task.get("id"), "error": type(exc).__name__,
                                  "message": str(exc)[:200],
                                  "trace": traceback.format_exc()[-1500:]}, ensure_ascii=False), flush=True)
                try:
                    httpx.post(
                        f"{self.api_base}/api/task/release", headers=self._headers(),
                        json={"task_id": task["id"], "attempt": task["attempt"],
                              "lease_token": task["lease_token"],
                              "reason": f"runner_exception:{type(exc).__name__}"},
                        timeout=10,
                    )
                except Exception:
                    pass
                done += 1
        status_stop.set()
        self.probe.stop()
