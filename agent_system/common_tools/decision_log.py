"""관리자 대시보드 '판단 이유' 기록.

한 요청(Slack 메시지·버튼)마다 '어떤 이유로 어떻게 처리했는지'를 로그 한 줄로 남깁니다.
- LLM 대화 판단: orchestrator가 `intent = … / reason = …`를 남깁니다(note()만 호출).
- 규칙·버튼·Slack 전용 처리: log_decision()으로 `handled = <종류> / reason = …`를 남깁니다.
Slack 요청 단위로 scope()를 열어, 아무 판단도 기록되지 않은 요청에만 마지막에 대체 이유를 남길 수 있게 합니다.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar

_BOX: ContextVar[dict | None] = ContextVar("cart_signal_decision_box", default=None)


def note() -> None:
    """현재 요청에 판단 이유가 기록되었음을 표시합니다."""
    box = _BOX.get()
    if box is not None:
        box["logged"] = True


def logged() -> bool:
    box = _BOX.get()
    return bool(box and box.get("logged"))


def log_decision(kind: str, reason: str) -> None:
    """kind: rule(총괄 노드 규칙 처리) / button(버튼 응답) / slack(Slack 전용 명령)."""
    text = " ".join(str(reason or "").split()) or "기록 없음"
    print(f"handled = {kind} / reason = {text}", flush=True)
    note()


@contextmanager
def scope():
    """Slack 요청 하나의 판단 기록 범위. 같은 객체를 공유하므로 하위 스레드에서 표시해도 보입니다."""
    box = {"logged": False}
    token = _BOX.set(box)
    try:
        yield box
    finally:
        _BOX.reset(token)
