"""Engine-neutral events and a deterministic, side-effect-free replay adapter."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from threading import Event as StopEvent
from typing import Any, Callable, Iterable, Protocol, runtime_checkable


@dataclass(frozen=True)
class Event:
    kind: str
    data: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class EngineAdapter(Protocol):
    """The core injects ask; adapters never create dialogs or own session state.

    prepare/step/answer must honor stop promptly. Each step is one round.
    stop must be thread-safe and unblock an active call; it performs rollback
    before returning. Evidence contains data, never executable instructions.
    Optional evidence.rounds counts completed step results; reports preserve it
    as engineCompletedRounds and use the core's started-step count for rounds.
    """

    ask: Callable[[dict[str, Any]], str]

    def prepare(self, goal: dict, tools: dict, allow: dict) -> None: ...
    def step(self) -> Event: ...
    def answer(self, answer: str) -> None: ...
    def stop(self, reason: str) -> None: ...
    def evidence(self) -> dict: ...


class FakeEngine:
    """Replay thought -> tool -> question -> done without performing the tool.

    Script entries may be Event objects or {kind, data} dictionaries. Delays
    are cancellable test controls, not task instructions or network requests.
    """

    def __init__(self, script: Iterable[Event | dict] | None = None, *, step_delay: float = 0) -> None:
        default = [
            Event("thought", {"text": "检查任务目标和成功标准"}),
            Event("tool", {"name": "fake.inspect", "status": "simulated", "result": "假引擎已回放；未操作系统"}),
            Event("question", {"id": "confirm", "text": "是否继续假引擎验证？", "placeholder": "输入纯文本回答"}),
            Event("done", {"summary": "E1 假引擎回放完成；没有执行真实任务"}),
        ]
        self.script = [deepcopy(item) if isinstance(item, Event)
                       else Event(item["kind"], deepcopy(item.get("data", {})))
                       for item in (default if script is None else script)]
        self.step_delay = max(0.0, step_delay)
        self._stop = StopEvent()
        self._index = 0
        self._answers: list[str] = []
        self._prepared = False
        self.stop_reason: str | None = None
        self.ask: Callable[[dict], str] = self._unbound_ask

    @staticmethod
    def _unbound_ask(question: dict) -> str:
        raise RuntimeError("The session core must inject ask before prepare")

    def prepare(self, goal: dict, tools: dict, allow: dict) -> None:
        self._prepared = True

    def step(self) -> Event:
        if not self._prepared:
            raise RuntimeError("FakeEngine was not prepared")
        if self._stop.wait(self.step_delay):
            raise RuntimeError("FakeEngine stopped")
        if self._index >= len(self.script):
            return Event("done", {"summary": "假引擎脚本结束"})
        event = deepcopy(self.script[self._index])
        self._index += 1
        return event

    def answer(self, answer: str) -> None:
        self._answers.append(answer)

    def stop(self, reason: str) -> None:
        self.stop_reason = reason
        self._stop.set()

    def evidence(self) -> dict:
        return {"engine": "fake", "simulated": True, "steps": self._index,
                "answers": list(self._answers), "stopReason": self.stop_reason,
                "screenshots": [], "changedFiles": []}
