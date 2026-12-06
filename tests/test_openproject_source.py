"""OpenProject 适配器与来源同步（详设 §15）测试。"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import patch

from sqlalchemy import text

from afs.common.config import AFSConfig, OpenProjectConfig
from afs.common.models import Task
from afs.integrations.openproject_source import OpenProjectSource
from afs.scheduler.source_sync import SourceSync


def _cfg():
    c = AFSConfig()
    c.openproject = OpenProjectConfig(
        enabled=True, base_url="http://op:8080",
        project_map={"3": "ai-knowledge-base"},
    )
    return c


class FakeResp:
    status_code = 200

    def raise_for_status(self):
        pass

    def json(self):
        return {"_embedded": {"elements": [
            {
                "id": 101, "subject": "实现登录页", "description": {"raw": "按设计稿实现"},
                "_links": {
                    "self": {"href": "/api/v3/work_packages/101"},
                    "project": {"href": "/api/v3/projects/3"},
                },
                "priority": "high", "dueDate": "2026-12-01T00:00:00Z", "status": "open",
            },
        ]}}


def test_fetch_and_map(cfg):
    src = OpenProjectSource(_cfg())
    with patch("httpx.get", return_value=FakeResp()):
        items = src.fetch_work_items(since=datetime(2026, 1, 1, tzinfo=timezone.utc))
    assert len(items) == 1
    it = items[0]
    assert it.source_id == "101" and it.subject == "实现登录页"
    assert it.project_ref == "ai-knowledge-base"
    kw = src.to_task_kwargs(it)
    assert kw["task_id"] == "openproject-101"
    assert "实现登录页" in kw["prompt"] and "按设计稿实现" in kw["prompt"]


def test_sync_is_idempotent(session):
    src = OpenProjectSource(_cfg())
    sync = SourceSync()
    with patch("httpx.get", return_value=FakeResp()):
        r1 = sync.sync(session, src)
        r2 = sync.sync(session, src)
    assert r1["created"] == 1
    assert r2["skipped"] == 1 and r2["created"] == 0
    count = session.execute(text("SELECT count(*) FROM tasks WHERE source_system='openproject'")).scalar()
    assert count == 1


# ---------- 审批闸门（EPIC #89） ----------

class RoutedResp:
    def __init__(self, payload):
        self._payload = payload
        self.status_code = 200

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


def _routed_get(statuses, work_packages, captured: dict | None = None):
    def _get(url, headers=None, params=None, timeout=None):
        if url.endswith("/api/v3/statuses"):
            return RoutedResp({"_embedded": {"elements": statuses}})
        if captured is not None:
            captured["params"] = params
            captured["headers"] = headers
        return RoutedResp({"_embedded": {"elements": work_packages}})
    return _get


def test_gate_only_approved_and_filters_by_status():
    cfg = AFSConfig()
    cfg.openproject = OpenProjectConfig(
        enabled=True, base_url="http://op:8080",
        token_env="TEST_OP_TOKEN",
        project_map={"4": "demo"}, project_ids=["4"],
        approved_status="已批准",
    )
    import os
    os.environ["TEST_OP_TOKEN"] = "test-token"
    statuses = [{"id": 15, "name": "待审"}, {"id": 16, "name": "已批准"}]
    wps = [
        {"id": 82, "subject": "S0 修正批", "description": {"raw": "x"},
         "_links": {"self": {"href": "/api/v3/work_packages/82"},
                    "project": {"href": "/api/v3/projects/4"},
                    "status": {"title": "已批准"}}},
        {"id": 90, "subject": "AI 草稿", "description": {"raw": "y"},
         "_links": {"self": {"href": "/api/v3/work_packages/90"},
                    "project": {"href": "/api/v3/projects/4"},
                    "status": {"title": "待审"}}},
    ]
    captured: dict = {}
    src = OpenProjectSource(cfg)
    with patch("httpx.get", side_effect=_routed_get(statuses, wps, captured)):
        items = src.fetch_work_items()

    assert [i.source_id for i in items] == ["82"]          # 未批准被拦在客户端
    assert src.last_rejected == [{"id": 90, "status": "待审", "subject": "AI 草稿"}]
    filters = captured["params"]["filters"]
    assert '"16"' in filters                                # 服务端按状态 id 过滤
    assert '"4"' in filters                                 # 按项目过滤
    assert captured["headers"]["Authorization"].startswith("Basic ")  # OP API token 走 Basic apikey（实测 200）


# ---------- 回写（EPIC #89） ----------

class _Resp:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = ""

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"http {self.status_code}")


def test_writer_report_review_sends_lock_comment_and_percent():
    from afs.integrations.openproject_writer import OpenProjectWriter

    cfg = AFSConfig()
    cfg.openproject = OpenProjectConfig(enabled=True, base_url="http://op:8080",
                                        token_env="AFS_TEST_OP_TOKEN", writeback=True)
    w = OpenProjectWriter(cfg)

    sent: dict = {}

    def _patch(url, headers=None, json=None, timeout=None):
        sent["url"] = url
        sent["json"] = json
        return _Resp(200, {"id": 82})

    with patch("httpx.get", return_value=_Resp(200, {"id": 82, "lockVersion": 3})), \
         patch("httpx.patch", side_effect=_patch):
        res = w.report_review("82", task_id="demo-task-1", action="已采纳",
                              actor="fling", note="S0 验收通过", percent=50)

    assert res["ok"] is True
    assert sent["url"].endswith("/api/v3/work_packages/82")
    assert sent["json"]["lockVersion"] == 3
    assert sent["json"]["percentageDone"] == 50
    assert "demo-task-1" in sent["json"]["comment"]["raw"]
    assert "fling" in sent["json"]["comment"]["raw"]

