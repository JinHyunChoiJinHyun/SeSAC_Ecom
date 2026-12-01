"""Slack 분석 세션 선택기. 기존 LangGraph 체크포인트를 삭제하지 않습니다."""
from __future__ import annotations

import re
import sqlite3
import threading
import uuid
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DB_PATH = PROJECT_ROOT / "runtime" / "analysis_sessions.sqlite"
_LOCK = threading.RLock()
_COMMAND = re.compile(r"^\s*새\s*분석\s*시작(?:\s*[:：]\s*(.*)|\s+(.+))?\s*$", re.S)


def parse_start_command(text: str) -> str | None:
    """명시적 시작 명령만 인정. None=일반 질문, ''=새 세션만 시작."""
    match = _COMMAND.fullmatch(str(text or ""))
    if not match:
        return None
    return (match.group(1) or match.group(2) or "").strip()


def _connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=10)
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute("CREATE TABLE IF NOT EXISTS active_sessions (base_thread_id TEXT PRIMARY KEY, active_thread_id TEXT NOT NULL)")
    return conn


def current(base_thread_id: str) -> str:
    with _LOCK, _connect() as conn:
        row = conn.execute("SELECT active_thread_id FROM active_sessions WHERE base_thread_id=?", (base_thread_id,)).fetchone()
        return row[0] if row else base_thread_id


def start(base_thread_id: str) -> str:
    """기존 이력 보존, 이후 메시지를 새 세션으로 이동."""
    with _LOCK, _connect() as conn:
        new_id = f"{base_thread_id}:analysis:{uuid.uuid4().hex}"
        conn.execute("INSERT INTO active_sessions (base_thread_id, active_thread_id) VALUES (?, ?) "
                     "ON CONFLICT(base_thread_id) DO UPDATE SET active_thread_id=excluded.active_thread_id",
                     (base_thread_id, new_id))
        return new_id


def switch_allowed(graph, thread_id: str) -> tuple[bool, str]:
    """'새 분석 시작' 전환 가능 여부와 안내문.

    진행 중이던 기획전·승인 대기가 있어도 새 세션으로 넘어갑니다(이전 세션은 삭제하지 않고 그대로 보관).
    이전 세션의 버튼은 세션 검사(approval_session_guard)로 막혀 새 분석에 간섭하지 않습니다.
    반환: (허용 여부, 이전 세션에 남겨 둔 내용 안내 — 없으면 '').
    """
    try:
        snapshot = graph.get_state({"configurable": {"thread_id": thread_id}})
    except Exception:
        return False, "기존 대화 상태를 확인하지 못해 새 세션을 시작하지 않았습니다."
    left = []
    if (getattr(snapshot, "interrupts", ()) or any(getattr(t, "interrupts", ()) for t in getattr(snapshot, "tasks", ()))
            or (dict(getattr(snapshot, "values", {}) or {})).get("pending_approval")):
        left.append("승인 대기 중이던 요청")
    values = dict(getattr(snapshot, "values", {}) or {})
    run = values.get("workflow_run") or {}
    status = run.get("status", "") if isinstance(run, dict) else ""
    if status in {"running", "waiting_input", "waiting_approval", "paused", "blocked"}:
        left.append("진행 중이던 기획전")
    if not left:
        return True, ""
    return True, (f"이전 분석의 {'·'.join(left)}은(는) 삭제하지 않고 그대로 보관했으며, 새 분석에는 이어지지 않습니다. "
                  "이전 메시지의 버튼은 더 이상 동작하지 않습니다.")
