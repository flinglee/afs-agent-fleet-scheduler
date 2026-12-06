"""SSE 事件扇出（详设 §5.7、M-7 seq）。

单进程 dict[user, asyncio.Queue]（阶段 1 足够）。事件带递增 seq；
连接时推 snapshot，15s keepalive。
"""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from dataclasses import asdict, dataclass, field

from ..common.enums import EventType


@dataclass
class FleetEvent:
    type: EventType | str
    ts: str
    seq: int = 0
    slot_id: str | None = None
    task_id: str | None = None
    payload: dict = field(default_factory=dict)


class EventBroker:
    def __init__(self) -> None:
        self._seq = 0
        self._subs: dict[str, asyncio.Queue] = defaultdict(asyncio.Queue)
        self._history: list[FleetEvent] = []

    def publish(self, event: FleetEvent) -> FleetEvent:
        self._seq += 1
        event.seq = self._seq
        self._history.append(event)
        if len(self._history) > 1000:
            self._history = self._history[-1000:]
        for q in self._subs.values():
            q.put_nowait(event)
        return event

    def subscribe(self, user: str) -> asyncio.Queue:
        return self._subs[user]

    def unsubscribe(self, user: str) -> None:
        self._subs.pop(user, None)

    def replay_since(self, last_seq: int) -> list[FleetEvent]:
        return [e for e in self._history if e.seq > last_seq]

    @staticmethod
    def sse_frame(event: FleetEvent) -> str:
        data = json.dumps(asdict(event), ensure_ascii=False, default=str)
        return f"event: {event.type}\ndata: {data}\n\n"


broker = EventBroker()
