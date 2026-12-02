"""Slack 진행 상태 전달. 활성 Agent만 실행 시점에 표시합니다."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Callable, Iterator
from threading import RLock

_reporter: ContextVar[Callable[[str], bool | None] | None] = ContextVar("cart_signal_progress_reporter", default=None)

# 실제 실행 경로에서 호출될 때만 표시한다.
AGENT_PROGRESS = {
    "general_analysis": "📊 일반 분석 에이전트 | 데이터 조회 및 분석 중...",
    "market_analysis": "🔎 시장 분석 에이전트 | 시장 트렌드와 경쟁 상품 분석 중...",
    "product_analysis": "🛍️ 상품 분석 에이전트 | 상품 검색 및 판매 실적 비교 중...",
    "targeting": "🎯 타깃 선정 에이전트 | 고객 구매 가능성 예측 중...",
    "content_generation": "✍️ 콘텐츠 생성 에이전트 | 기획전 문구와 콘텐츠 생성 중...",
    "validation": "🔍 검증 에이전트 | 데이터 근거 및 실행 조건 확인 중...",
    "reporting": "📄 결과 정리 에이전트 | 분석 결과 정리 및 보고서 처리 중...",
    "campaign_execution": "📤 캠페인 실행 에이전트 | 승인 상태 및 실행 조건 확인 중...",
}

@contextmanager
def progress_scope(reporter: Callable[[str], bool | None] | None) -> Iterator[None]:
    # 요청별로 마지막 성공 표시를 기억한다. 그래프 작업 스레드에도 같은 콜백이 전달된다.
    lock = RLock()
    last = None

    def unique_reporter(text: str) -> None:
        nonlocal last
        with lock:
            if text == last:
                return
            if reporter(text) is not False:
                last = text

    token = _reporter.set(unique_reporter if reporter is not None else None)
    try:
        yield
    finally:
        _reporter.reset(token)

def emit_progress(text: str) -> None:
    reporter = _reporter.get()
    if reporter is not None:
        try:
            reporter(text)
        except Exception:
            # Slack 상태 표시 오류로 본 분석 실패를 일으키지 않음.
            pass

def agent_progress(name: str) -> str:
    return AGENT_PROGRESS.get(name, "⚙️ 전문 에이전트 처리 중...")
