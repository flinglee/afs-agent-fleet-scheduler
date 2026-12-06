"""process_monitor 输出捕获回归测试：孙进程持有 stdout fd 时不能丢输出。"""
import subprocess, sys, threading, time
from pathlib import Path
from afs.runner.process_monitor import run, kill_active
from afs.runner import process_monitor as pm


def test_capture_with_child_holding_stdout(tmp_path):
    """模拟 Node CLI：主进程 print 后 spawn 一个持有 stdout 的孙进程并退出。
    旧实现 box.append(stream.read()) 会阻塞到孙进程退出 → join 超时 → 输出全丢。
    """
    # 主进程输出标记，然后起一个 sleep 30 的子进程继承 stdout，自己立刻退出
    code = (
        "import subprocess,sys;"
        "sys.stdout.write('AGENT_OUTPUT_MARKER\\n');sys.stdout.flush();"
        "subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)']);"
        "sys.exit(0)"
    )
    t0 = time.monotonic()
    r = run([sys.executable, "-c", code], cwd=tmp_path, timeout=10)
    elapsed = time.monotonic() - t0
    assert r.exit_code == 0
    assert "AGENT_OUTPUT_MARKER" in r.stdout, f"stdout lost: {r.stdout!r}"
    assert elapsed < 10, f"should not wait for grandchild 30s, took {elapsed:.1f}s"


def test_capture_normal(tmp_path):
    r = run([sys.executable, "-c", "print('HELLO')"], cwd=tmp_path, timeout=10)
    assert r.exit_code == 0 and "HELLO" in r.stdout


def test_kill_active_terminates_running_task(tmp_path):
    """P2-4：按任务 key 强杀在跑的进程树，run() 应尽快返回非 0。"""
    box = {}

    def _worker():
        box["r"] = run([sys.executable, "-c", "import time;time.sleep(60)"],
                       cwd=tmp_path, timeout=90, key="steer-me")

    th = threading.Thread(target=_worker)
    th.start()
    for _ in range(200):
        with pm._ACTIVE_LOCK:
            if "steer-me" in pm._ACTIVE:
                break
        time.sleep(0.02)
    assert kill_active("steer-me") is True
    th.join(timeout=20)
    assert not th.is_alive()
    assert box["r"].exit_code != 0
    assert kill_active("steer-me") is False  # 已结束，幂等
