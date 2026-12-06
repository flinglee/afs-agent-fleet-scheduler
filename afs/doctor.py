"""afsctl doctor：AFS 环境自检（借鉴 t3code 的 t3 doctor）。

只读诊断，不修改任何文件/数据。检查：
1. 配置完整性（api_base / nas_prefix / 8 slot agent_type）
2. 控制面连通（HTTP /api/health）
3. 四类 CLI 解析（shutil.which + APPDATA\\npm 兜底）
4. CLI 登录态（auth status，复用 adapter.preflight 的判据）
5. Runner 进程/服务痕迹（本机）
6. 孤儿 worktree / .fleet.lock 残留
7. 网关健康（llm_gateway.enabled 时探 /v1/models）
8. 单一事实仓配置（planner.exec_host）
9. 各 Runner 项目 repo 是否完整 checkout（经 8050 /repo/status，P0-7）

输出 PASS / WARN / FAIL + 具体修复提示，退出码：全 PASS=0，有 WARN=0，有 FAIL=1。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

OK, WARN, FAIL = "PASS", "WARN", "FAIL"
_results: list[tuple[str, str, str]] = []


def _add(level: str, item: str, detail: str) -> None:
    _results.append((level, item, detail))


def _which(exe: str) -> str | None:
    p = shutil.which(exe)
    if p:
        return p
    if os.name != "nt":
        # Linux 非交互 shell（如 systemd / ansible）常不加载 profile.d，
        # CLI 装在 ~/.local/bin、npm 全局 bin 等处，显式兜底。
        for d in (os.path.expanduser("~/.local/bin"), "/usr/local/bin",
                  os.path.expanduser("~/.qoder-cn/bin"), os.path.expanduser("~/.qoder/bin")):
            c = os.path.join(d, exe)
            if os.path.isfile(c) and os.access(c, os.X_OK):
                return c
    if os.name == "nt":
        npm = os.path.join(os.environ.get("APPDATA", ""), "npm")
        if npm and os.path.isdir(npm):
            for ext in (".cmd", ".exe", ".bat", ""):
                c = os.path.join(npm, exe + ext)
                if os.path.isfile(c):
                    return c
    return None


def check_config(cfg) -> None:
    slots = getattr(cfg, "slots", []) or []
    if not slots:
        _add(FAIL, "config.slots", "无 slot 配置；检查 config.yaml 的 slots: 段")
        return
    agents = [getattr(s, "agent_type", None) for s in slots]
    missing = [s.slot_id for s in slots if not getattr(s, "agent_type", None)]
    if missing:
        _add(WARN, "config.slots.agent_type", f"{len(missing)} 个 slot 未绑定 agent_type: {', '.join(missing)}")
    else:
        _add(OK, "config.slots", f"{len(slots)} 个 slot 均绑定 agent_type ({len(set(agents))} 类)")
    nas = getattr(cfg, "nas_prefix", "")
    _add(WARN if not nas else OK, "config.nas_prefix",
         f" nas_prefix={nas!r}" if nas else "nas_prefix 为空，Runner 无法解析 NAS 项目根")


def check_control_plane(cfg) -> None:
    import httpx

    base = (os.environ.get("AFS_API_BASE") or "").rstrip("/")
    if not base:
        _add(WARN, "control-plane", "AFS_API_BASE 未设置（控制面命令无需此项，Runner 必须设置）")
        return
    try:
        r = httpx.get(base + "/api/health", timeout=5)
        if r.status_code == 200:
            _add(OK, "control-plane", f"{base} health 200")
        else:
            _add(FAIL, "control-plane", f"{base} health HTTP {r.status_code}")
    except Exception as exc:
        _add(FAIL, "control-plane", f"{base} 不可达: {type(exc).__name__}: {str(exc)[:80]}")


def check_runner_token() -> None:
    tok = os.environ.get("AFS_BOOTSTRAP_TOKEN", "")
    if not tok:
        _add(WARN, "runner.bootstrap", "AFS_BOOTSTRAP_TOKEN 未设置（Runner 启动需要）")
    else:
        _add(OK, "runner.bootstrap", f"token 已设置 (len={len(tok)})")


_CLI = {
    "qoder": ["qoderclicn", "qodercli", "qoder"],
    "codebuddy": ["codebuddy"],
    "qwen": ["qwen"],
    "doubao": ["doubao"],
}


def check_cli() -> None:
    for label, names in _CLI.items():
        found = next(((_which(n), n) for n in names if _which(n)), None)
        if not found:
            _add(WARN, f"cli.{label}", f"未找到可执行文件 {names}（PATH 与 APPDATA/npm 均未命中）")
            continue
        path, _ = found
        # 登录态：用各 CLI 的 status 子命令，只看返回码/关键词，不读凭据内容
        probe = {
            "qoder": ["auth", "status"],
            "codebuddy": ["auth", "status"],
            "doubao": ["auth", "status"],
            "qwen": ["auth", "status"],
        }[label]
        try:
            r = subprocess.run([path, *probe], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=8)
            text = (r.stdout + r.stderr).lower()
            bad = any(m in text for m in ("not logged in", "please log in", "auth required", "unauthorized", "please sign in", "登录"))
            if r.returncode != 0 and bad:
                _add(FAIL, f"cli.{label}", f"未登录（{path}）：运行 `{Path(path).name} login` 授权")
            else:
                _add(OK, f"cli.{label}", f"已解析 {path}（status rc={r.returncode}）")
        except subprocess.TimeoutExpired:
            _add(WARN, f"cli.{label}",
                 f"auth status 超时（>8s）：{path}；CLI 可能正常但无此子命令，"
                 f"用 `{Path(path).name} -p 'OK'` 验证执行")
        except Exception as exc:
            _add(WARN, f"cli.{label}", f"无法探测登录态：{type(exc).__name__}: {str(exc)[:60]}")


def check_gateway(cfg) -> None:
    gw = getattr(cfg, "llm_gateway", None)
    if not gw or not getattr(gw, "enabled", False):
        _add(WARN, "gateway", "llm_gateway.enabled=false；planner 拆解会降级为单任务")
        return
    import httpx

    try:
        r = httpx.get(gw.base_url.rstrip("/") + "/v1/models", timeout=8)
        if r.status_code == 200:
            _add(OK, "gateway", f"{gw.base_url} models 200 (model={gw.decompose_model})")
        else:
            _add(WARN, "gateway", f"{gw.base_url} models HTTP {r.status_code}")
    except Exception as exc:
        _add(WARN, "gateway", f"不可达: {type(exc).__name__}: {str(exc)[:60]}")


def check_worktrees() -> None:
    """查 nas_prefix 下 afs-task-* 孤儿目录与 .fleet.lock（只报告，不删）。"""
    nas = os.environ.get("AFS_NAS_LOCAL_ROOT") or ""
    if not nas or not Path(nas).exists():
        _add(WARN, "worktree", "AFS_NAS_LOCAL_ROOT 未设置或不存在；跳过孤儿 worktree 检查")
        return
    root = Path(nas)
    stale = [p.name for p in root.glob("afs-task-*") if p.is_dir()]
    locks = [str(p) for p in root.rglob(".fleet.lock")]
    if stale:
        _add(WARN, "worktree", f"{len(stale)} 个 afs-task-* 目录残留（如 {stale[0]}）；Runner 已自愈清理，手动可用 afsctl sweep-worktrees")
    else:
        _add(OK, "worktree", "无 afs-task-* 残留目录")
    if locks:
        _add(WARN, "worktree.lock", f"{len(locks)} 个 .fleet.lock 残留（如 {locks[0]}）")
    else:
        _add(OK, "worktree.lock", "无 .fleet.lock 残留")


def check_runner_repos(cfg) -> None:
    """P0-7：各 Runner 的项目 repo 必须是完整 checkout（识别只有 docs 的空壳 checkout）。

    经各机器 8050 的 GET /repo/status 读取（只读）；root 来自该机器的
    AFS_PROJECT_ROOT_OVERRIDE。判定：不可达/非 git/缺 required_paths/tracked 过少 → FAIL；
    dirty、分支不符、HEAD 与主执行机不一致 → WARN。
    """
    import httpx

    slots = getattr(cfg, "slots", []) or []
    targets: dict[str, str] = {}
    for s in slots:
        url = getattr(s, "agent_url", None)
        if url:
            targets[s.runner_host] = url.rstrip("/")
    if not targets:
        _add(WARN, "runner.repo", "无 slot 配置 agent_url；跳过各 Runner repo 检查")
        return

    doctor_cfg = getattr(cfg, "doctor", None)
    min_tracked = getattr(doctor_cfg, "min_tracked_files", 50)
    exec_host = (getattr(getattr(cfg, "planner", None), "exec_host", "") or "").strip()
    default_branch = getattr(cfg, "default_branch", "main")

    results: dict[str, dict] = {}
    for host, url in targets.items():
        try:
            r = httpx.get(url + "/repo/status", timeout=8)
            results[host] = r.json() if r.status_code == 200 else {"error": f"HTTP {r.status_code}"}
        except Exception as exc:
            results[host] = {"error": f"{type(exc).__name__}: {str(exc)[:80]}"}

    primary_head = (results.get(exec_host) or {}).get("head") if exec_host else None
    for host, data in results.items():
        item = f"runner.repo[{host}]"
        if data.get("error"):
            # 未配置本机 repo 根属配置缺失（WARN）；真正的不可达/非 git 才是 FAIL
            level = WARN if data["error"] == "no_project_root_override" else FAIL
            _add(level, item,
                 f"{targets[host]} /repo/status 不可用：{data['error']}"
                 + ("（未设置 AFS_PROJECT_ROOT_OVERRIDE，无法校验 repo 完整性）"
                    if data["error"] == "no_project_root_override" else ""))
            continue
        missing = data.get("missing_required") or []
        tracked = int(data.get("tracked_files") or 0)
        if not data.get("is_git_repo"):
            _add(FAIL, item, f"root={data.get('root')!r} 不是 git 仓库（{data.get('error')}）")
            continue
        if missing:
            _add(FAIL, item,
                 f"不完整 checkout：缺 {missing}（tracked={tracked}）；"
                 f"该机器不是完整主仓，业务任务不要派到这里")
            continue
        if tracked < min_tracked:
            _add(FAIL, item, f"tracked={tracked} < min_tracked_files={min_tracked}；疑似空壳 checkout")
            continue
        warns = []
        if data.get("dirty"):
            warns.append("工作区有未提交改动")
        if data.get("branch") and data["branch"] != default_branch:
            warns.append(f"分支={data['branch']}（期望 {default_branch}）")
        if primary_head and data.get("head") and data["head"] != primary_head:
            warns.append(f"HEAD={data['head'][:8]} 与主执行机 {exec_host}={primary_head[:8]} 不一致（需同步基线）")
        _add(WARN if warns else OK, item,
             f"tracked={tracked} head={(data.get('head') or '')[:8]}"
             + (f"；{'；'.join(warns)}" if warns else ""))


def check_single_source_repo(cfg) -> None:
    """P0-7：未指定单一事实仓时告警（业务任务可能落到非主仓机器）。"""
    exec_host = (getattr(getattr(cfg, "planner", None), "exec_host", "") or "").strip()
    if not exec_host:
        _add(WARN, "planner.exec_host",
             "未指定单一事实仓所在机器；跨机同步建立前业务任务必须绑定单 runner")
    else:
        _add(OK, "planner.exec_host", f"单一事实仓所在机器={exec_host}")


def check_runner_cli_versions(cfg) -> None:
    """W7：采集各 Runner 的 CLI 版本，与 doctor.expected_cli_versions 比对（版本漂移）。

    未配置期望版本时只展示（PASS），配置了但 CLI 不可用/版本不符则 WARN/FAIL。
    """
    import httpx

    targets: dict[str, str] = {}
    for s in getattr(cfg, "slots", []) or []:
        url = getattr(s, "agent_url", None)
        if url:
            targets[s.runner_host] = url.rstrip("/")
    if not targets:
        _add(WARN, "runner.cli_version", "无 slot 配置 agent_url；跳过 CLI 版本检查")
        return
    expected = getattr(getattr(cfg, "doctor", None), "expected_cli_versions", {}) or {}
    for host, url in targets.items():
        try:
            r = httpx.get(url + "/agents", params={"versions": 1}, timeout=60)
            rows = r.json() if r.status_code == 200 else []
        except Exception as exc:
            _add(WARN, f"runner.cli_version[{host}]",
                 f"{url} /agents 不可用：{type(exc).__name__}: {str(exc)[:60]}")
            continue
        if not isinstance(rows, list):
            _add(WARN, f"runner.cli_version[{host}]", f"返回格式异常：{str(rows)[:80]}")
            continue
        found = {a.get("agent_type"): (a.get("version") or "?") for a in rows
                 if a.get("reason") != "cli_not_installed"}
        mismatched = []
        for agent, want in expected.items():
            got = found.get(agent)
            if got is None:
                mismatched.append(f"{agent} 未安装")
            elif str(want) not in str(got):
                mismatched.append(f"{agent}: 期望含 {want}，实际 {got}")
        detail = ", ".join(f"{k}={v}" for k, v in sorted(found.items())) or "无已安装 CLI"
        if mismatched:
            _add(WARN, f"runner.cli_version[{host}]", "版本漂移：" + "；".join(mismatched)
                 + f"（当前 {detail}）")
        else:
            _add(OK, f"runner.cli_version[{host}]", detail)


def check_npm_shim(cfg) -> None:
    """W7：npm .cmd shim 多行参数截断回归（2026-12-05 踩过：cmd.exe 在首个换行截断）。

    用临时 shim 文件跑纯解析逻辑，不启动任何 CLI / 不联网。
    """
    import tempfile

    try:
        from .runner.process_monitor import cmd_shim_argv
    except Exception as exc:  # noqa: BLE001
        _add(WARN, "runner.npm_shim", f"无法导入 shim 解析器：{type(exc).__name__}")
        return
    try:
        with tempfile.TemporaryDirectory() as d:
            shim = os.path.join(d, "fake-cli.cmd")
            js = os.path.join(d, "cli.js")
            with open(js, "w", encoding="utf-8") as f:
                f.write("")
            with open(shim, "w", encoding="utf-8") as f:
                f.write('"%_prog%" "%dp0%\\cli.js" %*\r\n')
            probe = [shim, "-p", "line1\nline2\nline3"]
            resolved = cmd_shim_argv(list(probe))
            # 解析后形如 [node, cli.js, ...原参数]，只校验参数部分一个字节不差
            ok = resolved[-len(probe[1:]):] == probe[1:]
            _add(OK if ok else FAIL, "runner.npm_shim",
                 "多行参数经 shim 解析未被截断" if ok
                 else f"多行参数被改写：{resolved[1:]!r}（应保留原参数）")
    except Exception as exc:  # noqa: BLE001
        _add(WARN, "runner.npm_shim", f"无法验证 shim 解析：{type(exc).__name__}: {str(exc)[:80]}")


def run(cfg) -> int:
    _results.clear()  # 重复调用不得叠加上次结果
    print("=== AFS doctor ===")
    check_config(cfg)
    check_control_plane(cfg)
    check_runner_token()
    check_cli()
    check_gateway(cfg)
    check_worktrees()
    check_single_source_repo(cfg)
    check_runner_repos(cfg)
    check_runner_cli_versions(cfg)
    check_npm_shim(cfg)
    for level, item, detail in _results:
        print(f"[{level:4s}] {item:26s} {detail}")
    n_fail = sum(1 for l, _, _ in _results if l == FAIL)
    n_warn = sum(1 for l, _, _ in _results if l == WARN)
    n_ok = sum(1 for l, _, _ in _results if l == OK)
    print(f"\n{n_ok} PASS / {n_warn} WARN / {n_fail} FAIL")
    return 1 if n_fail else 0
