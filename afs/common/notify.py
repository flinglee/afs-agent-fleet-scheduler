"""异常上浮（P2-1）：可插拔通知通道。

设计原则：无 webhook 配置或推送失败一律静默（no-op），绝不阻塞任务流转。
发送走后台线程，避免网关/网络抖动拖慢调度链路。

通道（notify.channel）：
  feishu    飞书自定义机器人  {"msg_type":"text","content":{"text":...}}
  dingtalk  钉钉群机器人      {"msgtype":"text","text":{"content":...}}
  wecom     企业微信群机器人  {"msgtype":"text","text":{"content":...}}
  generic   任意 JSON 接收端  {"text":...,"source":"afs"}
"""

from __future__ import annotations

import logging
import threading

log = logging.getLogger(__name__)

CHANNELS = ("feishu", "dingtalk", "wecom", "generic")


def build_payload(channel: str, text: str) -> dict:
    """按通道生成 webhook body；未知通道按 generic 处理。"""
    ch = (channel or "feishu").lower()
    if ch == "feishu":
        return {"msg_type": "text", "content": {"text": text}}
    if ch in ("dingtalk", "wecom"):
        return {"msgtype": "text", "text": {"content": text}}
    return {"text": text, "source": "afs"}


def _cfg(cfg):
    return getattr(cfg, "notify", None)


def _post(text: str, webhook: str, timeout: int, channel: str) -> None:
    try:
        import httpx

        httpx.post(webhook, json=build_payload(channel, text), timeout=timeout)
    except Exception as exc:  # noqa: BLE001 — 通知失败不影响主流程
        log.warning("notify failed channel=%s: %s", channel, str(exc)[:120])


def send(cfg, text: str) -> bool:
    """异步推送一条文本；返回是否实际发出（无配置为 False）。"""
    nc = _cfg(cfg)
    if not nc or not getattr(nc, "enabled", True):
        return False
    webhook = getattr(nc, "webhook", "")
    if not webhook:
        return False
    threading.Thread(
        target=_post,
        args=(text, webhook, int(getattr(nc, "timeout_seconds", 5)),
              getattr(nc, "channel", "feishu")),
        name="afs-notify", daemon=True,
    ).start()
    return True


def notify_task_failed(cfg, task) -> bool:
    nc = _cfg(cfg)
    if not nc or not getattr(nc, "notify_failed", True):
        return False
    attr = getattr(task, "failure_attribution", None) or {}
    cls = attr.get("exit_class") or "unknown"
    return send(cfg, f"[AFS] 任务失败 {task.id}\n项目 {task.project} / {task.agent_type}\n"
                     f"原因 {cls}: {(getattr(task, 'note', '') or '')[:200]}\n"
                     f"处理：评审页查看归因并重跑或改派")


def notify_high_risk(cfg, task) -> bool:
    nc = _cfg(cfg)
    if not nc or not getattr(nc, "notify_high_risk", True):
        return False
    review = getattr(task, "ai_review", None) or {}
    reasons = "；".join(review.get("reasons") or [])[:200]
    return send(cfg, f"[AFS] 高风险待人工 {task.id}\n项目 {task.project} / {task.agent_type}\n"
                     f"理由 {reasons or review.get('comments', '')}\n"
                     f"处理：评审页终审（高风险不自动采纳）")


def format_morning_report(report: dict) -> str:
    """把 /api/dashboard/morning-report 的结果压成一条通知文本。"""
    accept = report.get("验收") or {}
    risk = report.get("风险") or {}
    todo = report.get("待决策") or {}
    return (
        f"[AFS 晨报] 近 {report.get('window_hours', 24)}h\n"
        f"验收：采纳 {accept.get('accepted', 0)} / 失败 {accept.get('failed', 0)}\n"
        f"风险：失败 {len(risk.get('failed') or [])} · 高风险 {len(risk.get('high_risk') or [])}"
        f" · 未落地 {len(risk.get('not_landed') or [])} · 告警 {len(risk.get('warnings') or [])}\n"
        f"待决策：{todo.get('pending_review', 0)} 条待人工评审"
    )


def notify_morning_report(cfg, report: dict) -> bool:
    return send(cfg, format_morning_report(report))
