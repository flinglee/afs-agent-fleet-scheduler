"""P2-1 续：通知通道抽象（飞书/钉钉/企微/通用 webhook）与晨报推送。"""

from __future__ import annotations

from afs.common import notify
from afs.common.models import Task


def test_build_payload_per_channel():
    assert notify.build_payload("feishu", "hi") == {"msg_type": "text", "content": {"text": "hi"}}
    assert notify.build_payload("dingtalk", "hi") == {"msgtype": "text", "text": {"content": "hi"}}
    assert notify.build_payload("wecom", "hi") == {"msgtype": "text", "text": {"content": "hi"}}
    assert notify.build_payload("generic", "hi") == {"text": "hi", "source": "afs"}
    assert notify.build_payload("unknown", "hi") == {"text": "hi", "source": "afs"}


def test_send_noop_without_webhook(cfg, monkeypatch):
    monkeypatch.delenv("AFS_FEISHU_WEBHOOK", raising=False)
    monkeypatch.delenv("AFS_NOTIFY_WEBHOOK", raising=False)
    assert notify.send(cfg, "hi") is False


def test_send_uses_channel_env_and_payload(cfg, monkeypatch):
    posted = []
    monkeypatch.setenv("AFS_NOTIFY_WEBHOOK", "http://cb.local/hook")
    monkeypatch.setattr(notify, "_post",
                        lambda text, webhook, timeout, channel:
                        posted.append((text, webhook, channel)))
    cfg.notify.channel = "dingtalk"
    assert notify.send(cfg, "hi") is True
    # 异步线程；等待片刻
    import time

    for _ in range(50):
        if posted:
            break
        time.sleep(0.02)
    assert posted and posted[0][1] == "http://cb.local/hook" and posted[0][2] == "dingtalk"


def test_feishu_env_backward_compatible(cfg, monkeypatch):
    monkeypatch.setenv("AFS_FEISHU_WEBHOOK", "http://feishu.local/hook")
    cfg.notify.channel = "feishu"
    assert cfg.notify.webhook == "http://feishu.local/hook"


def test_format_morning_report():
    text = notify.format_morning_report({
        "window_hours": 24,
        "验收": {"accepted": 3, "failed": 1},
        "风险": {"failed": [1], "high_risk": [], "not_landed": [1, 2], "warnings": []},
        "待决策": {"pending_review": 2},
    })
    assert "采纳 3 / 失败 1" in text
    assert "未落地 2" in text
    assert "待决策：2" in text


def test_push_morning_report_endpoint(client, cfg, session, monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "send", lambda cfg_, text: sent.append(text) or True)
    token = client.post("/api/auth/login",
                        json={"user": "admin", "password": "pwd"}).json()["token"]
    h = {"Authorization": f"Bearer {token}"}
    session.add(Task(id="t-1", project="p", agent_type="qoder", prompt="x",
                     state="review_human"))
    session.commit()

    r = client.post("/api/dashboard/morning-report/push", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["sent"] is True and "待决策：1" in body["text"]
    assert sent and sent[0] == body["text"]

    worker = client.post("/api/auth/login",
                         json={"user": "worker1", "password": "pwd"}).json()["token"]
    r2 = client.post("/api/dashboard/morning-report/push",
                     headers={"Authorization": f"Bearer {worker}"})
    assert r2.status_code == 403
