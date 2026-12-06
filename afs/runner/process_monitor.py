"""子进程执行与日志落盘（详设 §5.6、M-4 stderr 脱敏）。

超时 → terminate 后 kill；stdout/stderr 落 task-logs/<task_id>/ 并回传字符串；
stderr 落盘前经 sanitize_stderr 脱敏（token/key/password/Bearer/授权码 → ***）。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path

_SENSITIVE = re.compile(
    r"(?i)(token|api[_-]?key|secret|password|bearer|授权码|access[_-]?key)\s*[:=]\s*\S+"
)
_BEARER = re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]+")

# P2-4 中途干预：按任务登记在跑的进程，供本机服务 /task/kill 强杀。
_ACTIVE: dict[str, subprocess.Popen] = {}
_ACTIVE_LOCK = threading.Lock()


def register_active(key: str, proc) -> None:
    """登记在跑进程（供 /task/kill 强杀）。"""
    if not key:
        return
    with _ACTIVE_LOCK:
        _ACTIVE[key] = proc


def unregister_active(key: str) -> None:
    if not key:
        return
    with _ACTIVE_LOCK:
        _ACTIVE.pop(key, None)


def kill_active(key: str) -> bool:
    """强杀指定 key（任务 id）的进程树；未在跑返回 False。"""
    with _ACTIVE_LOCK:
        proc = _ACTIVE.pop(key, None)
    if proc is None:
        return False
    _kill_tree(proc)
    return True


def sanitize_stderr(text: str) -> str:
    text = _SENSITIVE.sub(lambda m: m.group(0).split(":", 1)[0].split("=", 1)[0] + "=***", text)
    return _BEARER.sub("Bearer ***", text)


@dataclass
class ProcessResult:
    exit_code: int
    stdout: str
    stderr: str
    elapsed_seconds: float


def _kill_tree(proc) -> None:
    """强杀进程树：POSIX 杀整个进程组（含 supervisor/孙进程），Windows 用 taskkill /T。"""
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, timeout=15)
        except Exception:
            pass
    else:
        try:
            import signal

            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except Exception:
            pass
    try:
        proc.kill()
    except Exception:
        pass
    try:
        proc.wait(timeout=10)
    except Exception:
        pass


def cmd_shim_argv(argv: list[str]) -> list[str]:
    """npm .CMD/.BAT shim 解析：绕过 cmd.exe，直接 node + 目标脚本。

    npm .CMD shim 用 %* 转发参数：参数含字面换行（AFS 注入的多行交付要求）时，
    cmd.exe 在首个换行处截断命令，尾部 --permission-mode/--output-format 旗标全部
    丢失 → CLI 回落默认权限 → 沙箱外执行被自动拒绝（2026-12-05 实测：单行 prompt
    正常、多行必丢；与运行会话/服务环境无关）。
    非 .cmd/.bat 或文件不可读时原样返回。
    """
    if not argv or not argv[0].lower().endswith((".cmd", ".bat")):
        return argv
    try:
        shim_text = Path(argv[0]).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return argv
    m = re.search(r'"%_prog%"\s+"%dp0%\\([^"]+)"\s+%*', shim_text)
    if not m:
        return argv
    dp0 = str(Path(argv[0]).parent)
    script = os.path.join(dp0, m.group(1))
    if not os.path.exists(script):
        return argv
    node_exe = os.path.join(dp0, "node.exe")
    if not os.path.exists(node_exe):
        node_exe = shutil.which("node") or "node"
    return [node_exe, script, *argv[1:]]


def run(
    cmd: list[str], *, cwd: str | Path, timeout: int, env: dict | None = None,
    log_dir: str | Path | None = None, memory_limit_mb: int | None = None,
    key: str | None = None,
) -> ProcessResult:
    import time

    full_env = os.environ.copy()
    if env:
        full_env.update(env)
    # AFS 自身的 PYTHONPATH 会污染 Python 系 CLI（如 hermes 的 venv 被注入 3.14 的
    # pydantic → cannot import name 'ArgsKwargs'）。CLI 子进程不需要 AFS 的模块路径。
    full_env.pop("PYTHONPATH", None)
    # npm 全局 CLI（doubao.CMD 等）常装在 %APPDATA%\npm；IDE/服务启动的 PATH 可能缺它，补上。
    if os.name == "nt":
        appdata_npm = os.path.join(os.environ.get("APPDATA", ""), "npm")
        if appdata_npm and appdata_npm not in full_env.get("PATH", ""):
            full_env["PATH"] = full_env.get("PATH", "") + os.pathsep + appdata_npm
    # Windows 下 npm 全局 CLI 是 .CMD 脚本：Popen(list) 直接传命令名会 WinError 2，
    # 先解析成绝对路径（qoder/qwen 二进制、doubao.CMD 都适用）。
    argv = list(cmd)
    if os.name == "nt":
        from .runner import _ensure_cli_path
        _ensure_cli_path()
    if argv and not os.path.isabs(argv[0]):
        resolved = shutil.which(argv[0], path=full_env.get("PATH"))
        if resolved:
            argv[0] = resolved
    # .ps1 不能由 CreateProcess 直接执行（不是可执行文件），必须用 powershell -File 包装。
    # npm 新版全局 CLI 生成 .ps1 而非 .cmd（如 doubao），不做这层会 exit=127。
    if argv and argv[0].lower().endswith(".ps1"):
        argv = ["powershell", "-NoProfile", "-File", *argv]
    # npm .CMD shim 含字面换行参数时会被 cmd.exe 截断 → 统一走 cmd_shim_argv 绕过（见函数注释）。
    argv = cmd_shim_argv(argv)
    start = time.monotonic()
    # 用二进制管道 + os.read 有界读取：text=True 的 TextIOWrapper.read1 在 Windows
    # 管道下不可靠（实测正常输出也丢）；os.read(fd, N) 最多读 N 字节立即返回，
    # 边读边 append，孙进程持有 fd 时也能保住主进程已写出的全部数据。
    proc = subprocess.Popen(
        argv, cwd=str(cwd), env=full_env,
        stdin=subprocess.DEVNULL,  # CLI -p 需要 stdin EOF；服务继承句柄会致审批等待/挂起（2026-12-05 实测）
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,  # 二进制模式
        # POSIX：独立进程组，超时可整组强杀（hermes 的 process_supervisor 会派生孙进程，
        # 只杀主进程会让任务卡 running 超过 task_timeout，2026-12-06 实测 45 分钟不退）。
        start_new_session=(os.name != "nt"),
    )
    if key:
        with _ACTIVE_LOCK:
            _ACTIVE[key] = proc
    # 关键：CLI(如 qoder/qwen) 主进程退出后可能留下继承 stdout/stderr 的孙进程，
    # communicate() 会一直等管道 EOF 直到 timeout(30min)，表现为任务卡 running 且结果不回传。
    # 用线程 drain 管道：主线程只等"主进程退出"，拿到 exit_code 即返回，不等孙进程关管道。
    import threading
    out_box: list[str] = []
    err_box: list[str] = []
    def _drain(stream, box):
        # ⚠️ 不能用 stream.read()（无参）：它阻塞到 EOF。CLI 主进程退出后若孙进程
        # （Node MCP server / 守护进程）继承 fd，EOF 永远不来 → join 超时 → box 空
        # → raw_len=0 fallback。os.read(fd, N) 有界读取，边读边 append。
        try:
            fd = stream.fileno()
            while True:
                chunk = os.read(fd, 4096)
                if not chunk:
                    break
                box.append(chunk.decode("utf-8", errors="replace"))
        except Exception:
            pass
    to = threading.Thread(target=_drain, args=(proc.stdout, out_box), daemon=True)
    te = threading.Thread(target=_drain, args=(proc.stderr, err_box), daemon=True)
    to.start(); te.start()
    try:
        exit_code = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        exit_code = -9
        err_box.append(f"\n[process_monitor] TIMEOUT after {timeout}s, killed process tree\n")
    # 主进程已退出，给读线程 4s 收尾（保住缓冲数据；孙进程仍持有 fd 时 read1 已在
    # 循环中逐块 append，超时也只丢最后不足一块，不会像 read() 那样全丢）
    to.join(timeout=4); te.join(timeout=4)
    out = "".join(out_box); err = "".join(err_box)
    if key:
        with _ACTIVE_LOCK:
            _ACTIVE.pop(key, None)

    elapsed = time.monotonic() - start
    safe_err = sanitize_stderr(err)
    if log_dir:
        p = Path(log_dir)
        p.mkdir(parents=True, exist_ok=True)
        (p / "stdout.log").write_text(out, encoding="utf-8")
        (p / "stderr.log").write_text(safe_err, encoding="utf-8")
        (p / "meta.json").write_text(
            f'{{"cmd": {cmd!r}, "exit_code": {exit_code}, "elapsed": {elapsed:.2f}}}',
            encoding="utf-8",
        )
    return ProcessResult(exit_code=exit_code, stdout=out, stderr=safe_err, elapsed_seconds=elapsed)
