"""P0-7：doctor 检查各 Runner repo 是否完整 checkout（识别空壳），且结果不跨次累积。"""

from __future__ import annotations

import afs.doctor as doctor


class _Resp:
    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def json(self) -> dict:
        return self._payload


def _cfg_with_url(cfg):
    cfg.slots[0].agent_url = "http://pc-a:8050"
    return cfg


def test_empty_shell_repo_reported_fail(cfg, monkeypatch):
    cfg = _cfg_with_url(cfg)
    payload = {"ok": False, "root": "D:/project/my-app", "is_git_repo": True,
               "tracked_files": 148, "missing_required": ["backend", "frontend"],
               "head": "a65cd1b", "branch": "main", "dirty": False}
    monkeypatch.setattr("httpx.get", lambda *a, **k: _Resp(payload))
    doctor._results.clear()
    doctor.check_runner_repos(cfg)
    levels = {item: level for level, item, _ in doctor._results}
    assert levels["runner.repo[PC-A]"] == doctor.FAIL
    detail = next(d for _, i, d in doctor._results if i == "runner.repo[PC-A]")
    assert "backend" in detail


def test_complete_repo_passes(cfg, monkeypatch):
    cfg = _cfg_with_url(cfg)
    payload = {"ok": True, "root": "/srv/agent-projects/my-app", "is_git_repo": True,
               "tracked_files": 224, "missing_required": [], "head": "5b6edd0",
               "branch": "main", "dirty": False}
    monkeypatch.setattr("httpx.get", lambda *a, **k: _Resp(payload))
    doctor._results.clear()
    doctor.check_runner_repos(cfg)
    assert doctor._results[0][0] == doctor.OK


def test_unreachable_runner_is_fail(cfg, monkeypatch):
    cfg = _cfg_with_url(cfg)

    def boom(*a, **k):
        raise RuntimeError("connect timeout")

    monkeypatch.setattr("httpx.get", boom)
    doctor._results.clear()
    doctor.check_runner_repos(cfg)
    assert doctor._results[0][0] == doctor.FAIL


def test_missing_override_is_warn_not_fail(cfg, monkeypatch):
    cfg = _cfg_with_url(cfg)
    payload = {"ok": False, "root": "", "is_git_repo": False, "files": [],
               "error": "no_project_root_override"}
    monkeypatch.setattr("httpx.get", lambda *a, **k: _Resp(payload))
    doctor._results.clear()
    doctor.check_runner_repos(cfg)
    # 未配置 repo 根是配置缺失，不应误报为空壳 FAIL
    assert doctor._results[0][0] == doctor.WARN


def test_head_divergence_is_warn(cfg, monkeypatch):
    cfg = _cfg_with_url(cfg)
    cfg.planner.exec_host = "PC-LINUX"
    cfg.slots[1].runner_host = "PC-LINUX"
    cfg.slots[1].agent_url = "http://pc-linux:8050"
    payloads = {
        "http://pc-a:8050/repo/status": {"ok": True, "root": "D:/x", "is_git_repo": True,
                                          "tracked_files": 224, "missing_required": [],
                                          "head": "aaa111", "branch": "main", "dirty": False},
        "http://pc-linux:8050/repo/status": {"ok": True, "root": "/srv/x", "is_git_repo": True,
                                              "tracked_files": 224, "missing_required": [],
                                              "head": "bbb222", "branch": "main", "dirty": False},
    }
    monkeypatch.setattr("httpx.get", lambda url, **k: _Resp(payloads[url]))
    doctor._results.clear()
    doctor.check_runner_repos(cfg)
    levels = {item: level for level, item, _ in doctor._results}
    assert levels["runner.repo[PC-A]"] == doctor.WARN
    assert levels["runner.repo[PC-LINUX]"] == doctor.OK


def test_results_do_not_accumulate_across_runs(cfg, monkeypatch):
    names = ("check_config", "check_control_plane", "check_runner_token", "check_cli",
             "check_gateway", "check_worktrees", "check_single_source_repo",
             "check_runner_repos", "check_runner_cli_versions", "check_npm_shim")
    for name in names:
        monkeypatch.setattr(doctor, name,
                            lambda *a, _n=name, **k: doctor._add(doctor.OK, _n, "stub"))
    doctor.run(cfg)
    first = len(doctor._results)
    doctor.run(cfg)
    assert len(doctor._results) == first == len(names)


def test_missing_exec_host_warns(cfg):
    cfg.planner.exec_host = ""
    doctor._results.clear()
    doctor.check_single_source_repo(cfg)
    assert doctor._results[0][0] == doctor.WARN
