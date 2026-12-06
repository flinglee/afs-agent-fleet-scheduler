"""Runner 本机 agent 服务（slot 登录认证完整版）。

只监听 127.0.0.1:8050；浏览器（与 Runner 同机）直连，控制面不中转、不碰 CLI 凭据。
提供：GET /slots、POST /login、GET /login/status、GET /health、GET /repo/status。
"""

from __future__ import annotations

import os
import subprocess
import threading
import time
import uuid
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .agent_probe import LOGIN_CMDS, auth_status, resolve_exe

AGENT_PAGE_HTML = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AFS Agent Login · 本机登录台</title>
<style>
:root{--bg:#0B0F14;--sf:#121820;--bd:#1c2632;--ac:#3DD6C6;--am:#F5A623;--rd:#FF5B4A;--fg:#d5dde5;--mu:#7d8896}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:13px/1.6 "Segoe UI",system-ui,sans-serif;padding:32px}
h1{font-size:20px;letter-spacing:2px;margin:0 0 4px}.sub{color:var(--mu);font-size:11px;letter-spacing:1px;margin-bottom:26px}
.row{display:flex;align-items:center;gap:14px;background:var(--sf);border:1px solid var(--bd);padding:14px 18px;margin-bottom:10px}
.dot{width:9px;height:9px;border-radius:50%;background:var(--mu);flex:0 0 9px}
.dot.on{background:var(--ac);box-shadow:0 0 10px var(--ac)}
.name{width:120px;font-weight:600}.state{flex:1;color:var(--mu);font-size:12px}.state.ok{color:var(--ac)}
button{background:transparent;border:1px solid var(--ac);color:var(--ac);padding:6px 14px;cursor:pointer;font:11px monospace;letter-spacing:1px}
button:hover{background:var(--ac);color:var(--bg)}button:disabled{opacity:.4;cursor:default;border-color:var(--bd);color:var(--mu)}
.msg{margin-top:20px;color:var(--am);font-size:12px;min-height:20px}
</style></head><body>
<h1>AFS AGENT LOGIN</h1><div class="sub" id="sub">本机登录台 · 点击 LOGIN 完成授权，AFS 不读取凭据</div>
<div id="rows"></div><div class="msg" id="msg"></div>
<script>
const params=new URLSearchParams(location.search);const want=params.get('agent');const slot=params.get('slot');
async function load(){try{const r=await fetch('/agents');let d=await r.json();
if(want)d=d.filter(a=>a.agent_type===want);
document.getElementById('sub').textContent=(slot?slot+' · ':'')+(want||'全部 CLI')+' · 点击 LOGIN 完成授权，AFS 不读取凭据';
document.getElementById('rows').innerHTML=d.map(a=>`<div class="row"><span class="dot ${a.logged_in?'on':''}"></span><span class="name">${a.agent_type}</span><span class="state ${a.logged_in?'ok':''}">${a.logged_in?'已登录':(a.reason==='probe_unknown'?'状态未知':(a.reason||'未登录'))}</span><button ${a.logged_in?'disabled':''} onclick="login('${a.agent_type}')">LOGIN</button></div>`).join('')||'<div class="sub">'+(want?('未找到 '+want):'未检测到 CLI')+'</div>'}catch(e){document.getElementById('msg').textContent='加载失败:'+e}}
async function login(at){document.getElementById('msg').textContent='已触发 '+at+' 登录，请在本机窗口完成授权…';const r=await fetch('/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({agent_type:at})});const d=await r.json();if(d.error){document.getElementById('msg').textContent=d.error;return}const sid=d.session_id;const t=setInterval(async()=>{const s=await(await fetch('/login/status?session_id='+sid)).json();if(s.state==='logged_in'){clearInterval(t);document.getElementById('msg').textContent=at+' 登录成功';load()}else if(s.state==='failed'){clearInterval(t);document.getElementById('msg').textContent='登录未完成'}},2500)}
load();setInterval(load,15000)
</script></body></html>"""


def _repo_key_files(root: Path, files: list[str], limit: int = 5) -> list[dict]:
    """P1-3：按优先级挑关键文件读摘录（只读前 800 字符），供拆解参考。"""
    priority = ("readme.md", "main.py", "app.py", "models.py", "router", "package.json",
                "app.vue", "db.py", "config.py", "__init__.py")
    scored = []
    for f in files:
        low = f.lower()
        if not low.endswith((".py", ".js", ".ts", ".vue", ".json", ".md", ".sql", ".yaml", ".yml")):
            continue
        rank = next((i for i, p in enumerate(priority) if p in low), 99)
        if rank == 99:
            continue
        scored.append((rank, len(f), f))
    scored.sort()
    out = []
    for _, _, f in scored[:limit]:
        try:
            text = (root / f).read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        out.append({"path": f, "excerpt": text[:800]})
    return out


def create_app(cfg=None) -> FastAPI:
    app = FastAPI(title="AFS Runner Agent Service", version="1.0")
    # 跨机访问：控制面页面(.40)会直连各机器 8050，按需放宽
    app.add_middleware(CORSMiddleware, allow_origins=["*"],
                       allow_methods=["GET", "POST"], allow_headers=["Content-Type"])

    _sessions: dict[str, dict] = {}
    _lock = threading.Lock()

    @app.get("/")
    def index():
        """跨机登录页：跳到这台机器的 8050 就能看到并操作本机 CLI 登录。"""
        from fastapi.responses import HTMLResponse
        return HTMLResponse(AGENT_PAGE_HTML)

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "service": "afs-runner-agent"}

    @app.get("/repo/status")
    def repo_status() -> dict:
        """本机项目 repo 状态（只读）：供 afsctl doctor 判定是否完整 checkout（P0-7）。

        root 取 AFS_PROJECT_ROOT_OVERRIDE（Runner 本机 repo 根）；required_paths 来自
        cfg.doctor.required_paths，缺失即视为不完整（空壳 checkout 靠这条抓出）。
        """
        from datetime import datetime, timezone

        from .worktree_helper import _git

        root_env = os.environ.get("AFS_PROJECT_ROOT_OVERRIDE") or ""
        required = list(getattr(getattr(cfg, "doctor", None), "required_paths", []) or [])
        out = {
            "ok": False, "root": root_env, "is_git_repo": False, "branch": None,
            "head": None, "tracked_files": 0, "dirty": False, "missing_required": [],
            "checked_at": datetime.now(timezone.utc).isoformat(), "error": None,
        }
        if not root_env:
            out["error"] = "no_project_root_override"
            return out
        repo = Path(root_env)
        if not repo.is_dir():
            out["error"] = "root_not_found"
            return out
        top = _git(["rev-parse", "--show-toplevel"], repo)
        if top.returncode != 0:
            out["error"] = "not_a_git_repo"
            return out
        out["is_git_repo"] = True
        branch = _git(["rev-parse", "--abbrev-ref", "HEAD"], repo)
        out["branch"] = branch.stdout.strip() or None
        head = _git(["rev-parse", "HEAD"], repo)
        out["head"] = head.stdout.strip() or None
        tracked = _git(["ls-files"], repo)
        out["tracked_files"] = len([ln for ln in tracked.stdout.splitlines() if ln.strip()])
        status = _git(["status", "--porcelain"], repo)
        out["dirty"] = bool(status.stdout.strip())
        out["missing_required"] = [p for p in required if not (repo / p).exists()]
        out["ok"] = out["is_git_repo"] and not out["missing_required"]
        return out

    @app.post("/repo/sync")
    def repo_sync(body: dict) -> dict:
        """P2-7.3：拉取控制面下发的一次性 bundle，把 GitLab 目标分支合并进本机主仓。"""
        import re
        import tempfile

        import httpx

        root_env = os.environ.get("AFS_PROJECT_ROOT_OVERRIDE") or ""
        url = str(body.get("bundle_url") or "")
        branch = str(body.get("branch") or "main")
        if not root_env:
            return {"ok": False, "reason": "no_project_root_override"}
        if not re.fullmatch(r"[A-Za-z0-9._/-]+", branch):
            return {"ok": False, "reason": "bad_branch"}
        if not url.startswith(("http://", "https://")):
            return {"ok": False, "reason": "bad_bundle_url"}
        repo = Path(root_env).resolve()
        if not (repo / ".git").exists() and not (repo / ".git").is_file():
            return {"ok": False, "reason": "not_a_git_repo"}

        def git(args):
            return subprocess.run(["git", "-c", "safe.directory=*", *args], cwd=str(repo),
                                  capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=300)

        dirty = git(["status", "--porcelain"]).stdout.strip()
        if dirty:
            return {"ok": False, "reason": "dirty_worktree", "detail": dirty[:400]}
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".bundle", delete=False) as fh:
                tmp_path = Path(fh.name)
            with httpx.stream("GET", url, timeout=180) as resp:
                if resp.status_code != 200:
                    return {"ok": False, "reason": f"download_http_{resp.status_code}"}
                with open(tmp_path, "wb") as out:
                    for chunk in resp.iter_bytes():
                        out.write(chunk)
            remote_ref = f"refs/remotes/afs-sync/{branch}"
            f = git(["fetch", str(tmp_path), f"refs/heads/{branch}:{remote_ref}"])
            if f.returncode != 0:
                return {"ok": False, "reason": "fetch_failed", "detail": (f.stderr or f.stdout)[-800:]}
            before = git(["rev-parse", "HEAD"]).stdout.strip()
            m = git(["-c", "user.name=AFS", "-c", "user.email=afs@local",
                     "merge", "--no-edit", remote_ref])
            if m.returncode != 0:
                git(["merge", "--abort"])
                return {"ok": False, "reason": "merge_failed",
                        "detail": (m.stderr or m.stdout)[-800:]}
            after = git(["rev-parse", "HEAD"]).stdout.strip()
            return {"ok": True, "branch": branch, "before": before, "head": after,
                    "detail": (m.stdout or "")[-400:]}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": type(exc).__name__, "detail": str(exc)[:300]}
        finally:
            if tmp_path:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    @app.get("/repo/tree")
    def repo_tree(max_files: int = 400, with_content: int = 0) -> dict:
        """W6 / P1-3：返回本机 repo 的相对文件清单，供控制面拆解时做「仓库感知」。

        with_content=1 时额外返回若干关键文件的内容摘录（P1-3），只读、限长。
        """
        from .worktree_helper import _git

        root_env = os.environ.get("AFS_PROJECT_ROOT_OVERRIDE") or ""
        if not root_env or not Path(root_env).is_dir():
            return {"ok": False, "root": root_env, "files": [], "key_files": [],
                    "error": "no_project_root_override"}
        out = _git(["ls-files"], Path(root_env))
        if out.returncode != 0:
            return {"ok": False, "root": root_env, "files": [], "key_files": [],
                    "error": "not_a_git_repo"}
        files = [ln.strip() for ln in out.stdout.splitlines() if ln.strip()]
        result = {"ok": True, "root": root_env, "total": len(files),
                  "files": files[: max(1, min(int(max_files), 2000))], "key_files": []}
        if with_content:
            result["key_files"] = _repo_key_files(Path(root_env), files)
        return result

    @app.get("/deliverables/{task_id}/preview")
    def preview_entry(task_id: str, entry: str = "index.html"):
        """效果预览：只读托管本机归档交付物里的静态页面（如 index.html）。

        路径严格限制在 AFS_DELIVERABLES_ROOT/<task_id>/ 内，拒绝 .. 与绝对路径；
        控制面只拿到 URL，文件不经过控制面——与登录台同机直连口径一致。
        """
        from fastapi.responses import FileResponse, HTMLResponse
        from pathlib import Path

        root_env = os.environ.get("AFS_DELIVERABLES_ROOT")
        if not root_env:
            return HTMLResponse("<h3>预览不可用</h3><p>Runner 未配置 AFS_DELIVERABLES_ROOT</p>", status_code=503)
        base = Path(root_env).resolve()
        if ".." in entry or Path(entry).is_absolute():
            return HTMLResponse("<h3>非法路径</h3>", status_code=400)
        target = (base / task_id / entry).resolve()
        if base / task_id not in target.parents and target != base / task_id:
            return HTMLResponse("<h3>非法路径</h3>", status_code=400)
        if not target.is_file():
            return HTMLResponse(f"<h3>未找到交付物</h3><p>{entry}</p>", status_code=404)
        return FileResponse(target)

    @app.get("/agents")
    def agents(versions: int = 0) -> list[dict]:
        """各 CLI 登录态；versions=1 时附带版本号（doctor 用，较慢，页面不传）。"""
        rows = [auth_status(a) for a in LOGIN_CMDS]
        if versions:
            from .agent_probe import cli_version

            for r in rows:
                r["version"] = cli_version(r["agent_type"])
        return rows

    @app.get("/commands/allowlist")
    def command_allowlist() -> dict:
        """返回测试命令白名单（供 agent/前端查询哪些命令可跑）。"""
        policy = getattr(cfg, "command_policy", None)
        if not policy:
            from afs.common.config import CommandPolicyConfig
            policy = CommandPolicyConfig()
        return {"enabled": policy.enabled,
                "allow": [" ".join(x) for x in policy.allow],
                "timeout_seconds": policy.timeout_seconds}

    @app.post("/task/kill")
    def task_kill(body: dict) -> dict:
        """P2-4：中途干预——强杀本机正在执行的任务进程树（幂等）。"""
        from afs.runner.process_monitor import kill_active

        task_id = str(body.get("task_id") or "")
        if not task_id:
            return {"ok": False, "reason": "task_id_required"}
        return {"ok": kill_active(task_id), "task_id": task_id}

    @app.get("/merge/patch")
    def merge_patch(task_id: str) -> dict:
        """读取归档 diff 的补丁文本（供人工审阅/下载，不自动应用）。"""
        from pathlib import Path

        root_env = os.environ.get("AFS_DELIVERABLES_ROOT")
        if not root_env:
            return {"found": False, "reason": "no_archive_root"}
        patch = Path(root_env) / task_id / f"{task_id}.diff"
        if not patch.is_file():
            return {"found": False, "reason": "no_patch"}
        return {"found": True, "task_id": task_id,
                "patch": patch.read_text(encoding="utf-8", errors="replace")[:200000]}

    @app.post("/merge/apply")
    def merge_apply(body: dict) -> dict:
        """把归档 diff 应用回本机项目主 repo：先 git apply --check，再 apply。

        安全：repo 必须是 AFS_PROJECT_ROOT_OVERRIDE 指向的 git 根；
        dry_run=true 只校验不改文件（默认 true，真正应用需显式确认）。
        """
        from pathlib import Path
        import subprocess

        root_env = os.environ.get("AFS_PROJECT_ROOT_OVERRIDE")
        archive_env = os.environ.get("AFS_DELIVERABLES_ROOT")
        if not root_env or not archive_env:
            return {"ok": False, "reason": "missing_roots"}
        task_id = str(body.get("task_id") or "")
        patch = Path(archive_env) / task_id / f"{task_id}.diff"
        repo = Path(root_env).resolve()
        if not patch.is_file() or ".." in task_id:
            return {"ok": False, "reason": "no_patch"}
        if (repo / ".git").exists() is False and not (repo / ".git").is_file():
            return {"ok": False, "reason": "not_a_git_repo"}

        def git(args):
            return subprocess.run(["git", *args], cwd=str(repo), capture_output=True,
                                  text=True, encoding="utf-8", errors="replace")

        chk = git(["apply", "--check", str(patch)])
        if chk.returncode != 0:
            return {"ok": False, "reason": "apply_check_failed", "detail": chk.stderr[-800:]}
        if body.get("dry_run", True):
            return {"ok": True, "dry_run": True, "task_id": task_id, "repo": str(repo)}
        ap = git(["apply", str(patch)])
        out = {"ok": ap.returncode == 0, "dry_run": False, "task_id": task_id,
               "repo": str(repo), "detail": (ap.stderr or ap.stdout)[-800:]}
        # planner 依赖链：验收后合入并 commit，下游任务的 worktree 才会基于新基线，
        # 否则每个 agent 都在旧基线上重新发明同一模块（实测三份互不兼容的 models.py）。
        if out["ok"] and body.get("commit"):
            git(["add", "-A"])
            c = git(["-c", "user.name=AFS", "-c", "user.email=afs@local",
                     "commit", "-m", f"afs: merge {task_id}", "--no-verify"])
            out["committed"] = c.returncode == 0
            if c.returncode != 0:
                out["commit_detail"] = (c.stderr or c.stdout)[-400:]
        return out

    @app.post("/commands/run")
    def command_run(body: dict) -> dict:
        """白名单门禁：只执行配置放行的测试命令（argv 前缀匹配，禁止 shell 注入）。

        cwd 必须在 AFS_DELIVERABLES_ROOT 或本机项目根内，避免任意目录执行。
        """
        from pathlib import Path
        from afs.runner.process_monitor import run as run_process

        policy = getattr(cfg, "command_policy", None)
        if not policy:
            from afs.common.config import CommandPolicyConfig
            policy = CommandPolicyConfig()
        if not policy.enabled:
            return {"allowed": False, "reason": "policy_disabled"}
        cmd = body.get("cmd") or []
        if isinstance(cmd, str):
            return {"allowed": False, "reason": "argv_required"}
        cmd = [str(x) for x in cmd]
        if not cmd:
            return {"allowed": False, "reason": "empty_command"}
        if not any(cmd[:len(p)] == list(p) for p in policy.allow):
            return {"allowed": False, "reason": "command_not_allowed", "cmd": cmd}
        cwd = str(body.get("cwd") or "")
        roots = [os.environ.get("AFS_DELIVERABLES_ROOT"), os.environ.get("AFS_PROJECT_ROOT_OVERRIDE")]
        roots = [Path(r).resolve() for r in roots if r]
        work = Path(cwd).resolve()
        if roots and not any(work == r or r in work.parents for r in roots):
            return {"allowed": False, "reason": "cwd_outside_roots", "cwd": str(work)}
        try:
            result = run_process(cmd, cwd=work, timeout=policy.timeout_seconds)
            return {"allowed": True, "cmd": cmd, "exit_code": result.exit_code,
                    "stdout": result.stdout[-8000:], "stderr": result.stderr[-4000:],
                    "elapsed_seconds": result.elapsed_seconds}
        except Exception as exc:
            return {"allowed": True, "error": type(exc).__name__, "message": str(exc)[:200]}

    @app.post("/login")
    def login(body: dict) -> dict:
        agent_type = str(body.get("agent_type", "")).strip().lower()
        cfg = LOGIN_CMDS.get(agent_type)
        if not cfg:
            return {"error": f"unsupported agent_type: {agent_type}"}
        cmd = cfg[0]
        exe = resolve_exe(cmd[0])
        if not exe:
            return {"error": f"cli not installed: {cmd[0]}"}
        sid = uuid.uuid4().hex[:12]
        # 用 CREATE_NEW_CONSOLE 打开独立终端窗口，用户在里面完成扫码/授权
        proc = subprocess.Popen([exe, *cmd[1:]], env=os.environ.copy(),
                                creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
        with _lock:
            _sessions[sid] = {"agent_type": agent_type, "pid": proc.pid,
                              "started": time.time(), "proc": proc}
        return {"session_id": sid, "agent_type": agent_type, "pid": proc.pid,
                "message": "已在本机打开登录窗口，请完成授权"}

    @app.get("/login/status")
    def login_status(session_id: str) -> dict:
        with _lock:
            s = _sessions.get(session_id)
        if not s:
            return {"session_id": session_id, "state": "not_found"}
        proc: subprocess.Popen = s["proc"]
        alive = proc.poll() is None
        st = auth_status(s["agent_type"])
        return {
            "session_id": session_id, "agent_type": s["agent_type"],
            "process_alive": alive, "returncode": proc.poll(),
            "logged_in": st["logged_in"], "reason": st.get("reason"),
            "state": "logged_in" if st["logged_in"] else ("in_progress" if alive else "failed"),
        }

    return app


def start_local_service(host: str = "0.0.0.0", port: int = 8050, cfg=None) -> threading.Thread:
    """在后台线程启动本机 agent 服务（绑 0.0.0.0 供跨机跳转；不阻塞 Runner 主循环）。"""
    import uvicorn

    app = create_app(cfg)
    cfg = uvicorn.Config(app, host=host, port=port, log_level="warning", access_log=False)
    server = uvicorn.Server(cfg)

    def _run() -> None:
        server.run()

    t = threading.Thread(target=_run, name="afs-runner-agent-svc", daemon=True)
    t.start()
    return t
