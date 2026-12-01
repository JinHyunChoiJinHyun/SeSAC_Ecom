"""실행 SQL 기록 (관리자 대시보드 '실행 SQL').

DuckDB 연결을 얇게 감싸서 execute / sql / query 로 실행한 SQL을 로그 한 줄로 남깁니다.
    [실행 SQL] {"sql": "SELECT …", "params": [...], "ms": 12.3, "error": ""}

- 쿼리 결과와 동작은 바꾸지 않습니다. 나머지 속성·메서드는 원래 연결에 그대로 넘깁니다.
- 연결 준비용 명령(ATTACH·SET 등)은 기록하지 않습니다.
- print로 남기며 env/logger.py가 요청 ID(run_id)와 함께 logs/app.log에 기록합니다.
"""
from __future__ import annotations

import json
import re
import time

MARKER = "[실행 SQL]"
MAX_SQL_CHARS = 4000
MAX_PARAM_CHARS = 500
_SKIP = re.compile(r"^\s*(?:ATTACH|DETACH|SET|RESET|PRAGMA|INSTALL|LOAD|USE)\b", re.I)


def _params_text(params) -> list | dict | None:
    if params is None:
        return None
    try:
        text = json.dumps(params, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = repr(params)
    return json.loads(text) if len(text) <= MAX_PARAM_CHARS else [text[:MAX_PARAM_CHARS] + "…"]


def log_sql(sql, params=None, elapsed_ms: float = 0.0, error: str = "") -> None:
    if not isinstance(sql, str) or not sql.strip() or _SKIP.match(sql):
        return
    text = sql.strip()
    if len(text) > MAX_SQL_CHARS:
        text = text[:MAX_SQL_CHARS] + "\n-- (이하 생략)"
    record = {"sql": text, "params": _params_text(params), "ms": round(elapsed_ms, 1), "error": error}
    print(MARKER + " " + json.dumps(record, ensure_ascii=False, default=str), flush=True)


class LoggedConnection:
    """DuckDB 연결 대리 객체. 실행한 SQL만 기록하고 나머지는 원래 연결에 넘깁니다."""

    def __init__(self, connection):
        object.__setattr__(self, "_connection", connection)

    def _run(self, method: str, query, *args, **kwargs):
        params = args[0] if args else kwargs.get("parameters", kwargs.get("params"))
        start = time.perf_counter()
        try:
            result = getattr(self._connection, method)(query, *args, **kwargs)
        except Exception as exc:
            log_sql(query, params, (time.perf_counter() - start) * 1000, type(exc).__name__)
            raise
        log_sql(query, params, (time.perf_counter() - start) * 1000)
        return result

    def execute(self, query, *args, **kwargs):
        return self._run("execute", query, *args, **kwargs)

    def sql(self, query, *args, **kwargs):
        return self._run("sql", query, *args, **kwargs)

    def query(self, query, *args, **kwargs):
        return self._run("query", query, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._connection, name)

    def __setattr__(self, name, value):
        setattr(self._connection, name, value)

    def __enter__(self):
        self._connection.__enter__()
        return self

    def __exit__(self, *exc):
        return self._connection.__exit__(*exc)


def wrap(connection):
    """연결을 기록용으로 감쌉니다. None이면 그대로 돌려줍니다."""
    return LoggedConnection(connection) if connection is not None else None
