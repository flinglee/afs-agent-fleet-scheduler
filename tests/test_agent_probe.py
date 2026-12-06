"""P0-1 复核修复：登录态探测必须用适配器的探活命令（qwen 走网关需 --auth-type）。"""

from __future__ import annotations

from afs.runner import agent_probe, cli_adapter


class _Adapter:
    def auth_probe_command(self):
        return ["qwen", "-p", "who are you? reply OK only", "--auth-type", "openai"]


def test_verify_command_prefers_adapter_probe(monkeypatch):
    agent_probe._VERIFY_CACHE.clear()
    monkeypatch.setattr(cli_adapter, "get_adapter", lambda agent_type, cfg=None: _Adapter())
    assert agent_probe._verify_command("qwen_code") == [
        "qwen", "-p", "who are you? reply OK only", "--auth-type", "openai"]


def test_verify_command_falls_back_when_adapter_fails(monkeypatch):
    agent_probe._VERIFY_CACHE.clear()

    def _boom(agent_type, cfg=None):
        raise RuntimeError("no adapter")

    monkeypatch.setattr(cli_adapter, "get_adapter", _boom)
    assert agent_probe._verify_command("qwen_code") == ["qwen", "-p", "who are you?"]
    assert agent_probe._verify_command("nope") is None


def test_verify_command_is_cached(monkeypatch):
    calls = []

    def _count(agent_type, cfg=None):
        calls.append(agent_type)
        return _Adapter()

    monkeypatch.setattr(cli_adapter, "get_adapter", _count)
    agent_probe._VERIFY_CACHE.clear()
    agent_probe._verify_command("qwen_code")
    agent_probe._verify_command("qwen_code")
    assert calls == ["qwen_code"]
