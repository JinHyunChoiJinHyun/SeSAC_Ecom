"""로그와 선택적 SQLite 운영 기록을 읽어 요청 목록, 상태, 통계와 결과 파일 참조를 구성합니다."""

from __future__ import annotations

import ast
import csv
import hashlib
import io
import json
import re
import sqlite3
import threading
import time
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any


# 로그 형식, 화면 표시 단계와 허용할 결과 파일 범위를 정의합니다.
LOG_LINE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s*\|\s*(\w+)\s*\|\s*run_id=([^|]+)\|\s?(.*)$")
STAGES = {
    "Supervisor Agent": "Supervisor", "Data Agent": "Data", "SQL Executor": "SQL 실행",
    "Prep Agent": "전처리", "Model Agent": "모델", "Experiment Agent": "실험",
    "Visualization Agent": "시각화", "Final Response": "최종 응답",
    # Orchestrator 구조: 총괄 에이전트와 Slack 전달 단계
    "Orchestrator": "총괄 에이전트", "Slack Delivery": "Slack 전달",
}
# 워크플로 단계에서 실행된 전문 에이전트 이름(registry name → 화면 표시 이름)
AGENT_TITLES = {
    "market_analysis": "시장 분석", "product_analysis": "상품 분석", "targeting": "고객 타깃 선정",
    "content_generation": "콘텐츠 생성", "validation": "검증", "reporting": "결과 정리",
    "campaign_execution": "캠페인 실행", "general_analysis": "일반 분석",
}
INTENT_TITLES = {"chitchat": "일반 대화", "analysis": "분석", "decision": "결정 반영", "workflow": "업무 흐름"}
WORKFLOW_EVENT = re.compile(r"^\[워크플로\] \S+ run=\S+ (\w+) (\{.*\})\s*$")
INTENT_LINE = re.compile(r"^intent\s*=\s*(\w+)\s*/\s*reason\s*=\s*(.*)$")
# LLM 판단 없이 총괄 에이전트가 규칙(버튼·재표시·단계 명령 등)으로 바로 처리한 턴
HANDLED_LINE = re.compile(r"^handled\s*=\s*(\w+)\s*/\s*reason\s*=\s*(.*)$")
HANDLED_TITLES = {"rule": "규칙 처리", "button": "버튼 응답", "slack": "Slack 명령 처리"}
# LLM이 이유를 비워 둔 과거 로그용 기본 설명
INTENT_DEFAULT_REASONS = {"chitchat": "분석·기획 요청이 아닌 일반 대화로 판단", "analysis": "데이터 조회·분석 요청으로 판단",
                          "decision": "기획전 확정값 변경 요청으로 판단", "workflow": "기획전 진행 요청으로 판단"}
GENERIC_SLACK_REASON = "Slack 단계 안내 응답 (세부 판단 이유 미기록)"
# 분석 요청: 총괄 에이전트가 고른 전문 에이전트와 그 실행 표시
ROUTE_LINE = re.compile(r"^route\s*=\s*(\w+)\s*/\s*(.*)$")
AGENT_RUN_LINE = re.compile(r"^\[[^\]]+ Agent\] (\w+) 실행")
# ADMIN_RESULT 실패 유형별 안내 (그 밖의 유형은 이름을 그대로 표시)
FAILURE_TEXT = {
    "WorkflowBlocked": "워크플로 단계가 멈췄습니다. 멈춘 이유는 최종 답변과 상세 로그에서 확인하세요.",
    "FileProcessingFailed": "첨부 파일을 처리하지 못했습니다.",
    "MailDeliveryUnknown": "메일 발송 결과를 확정하지 못했습니다(SMTP 오류 등). Gmail 발신함을 확인하세요. 자동으로 다시 보내지 않습니다.",
    "MailIntegrityError": "메일 문구 무결성 검사에 실패해 발송하지 않았습니다.",
    "ModelSettingsError": "LLM 모델 설정을 읽지 못해 요청을 처리하지 않았습니다.",
}
# 요청 하나에서 보여 줄 실행 SQL 최대 개수
MAX_SQL_RUNS = 200
# 종료 기록 없이 이 시간이 지나면 처리 중이 아니라 '종료 미확인'으로 봅니다.
RUNNING_LIMIT = timedelta(minutes=30)
ERROR_SIGNAL = re.compile(r"Traceback|\b(?:FileNotFoundError|ModuleNotFoundError|RuntimeError|ValueError|PermissionError)\b|\[(?:DuckDB 연결 오류|SQL 실행 오류)\]")
ALLOWED_SUFFIXES = {".png", ".jpg", ".jpeg", ".csv", ".json", ".pdf"}
OUTPUT_FOLDERS = ("visualization_output", "delivery_output")


# =========================================================
# 표시용 인증정보 가림 처리
# =========================================================

def redact(value: Any) -> str:
    """정규식에 정의된 토큰과 key=value 형식의 인증정보를 표시용으로 가립니다."""
    text = str(value)
    text = re.sub(r"\b(?:xox[baprs]-|xapp-|sk-)[A-Za-z0-9_\-]{8,}", "[인증정보 가림]", text)
    text = re.sub(r"(?i)((?:api[_ -]?key|access[_ -]?token|authorization|password|secret)\s*[=:]\s*)[^\s,;]+", r"\1[가림]", text)
    # 수신자 확인 답변 등에 들어가는 이메일 주소도 가립니다.
    text = re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "[이메일 가림]", text)
    return text


# =========================================================
# 요청 기본 구조 및 로그 해석
# =========================================================

def empty_run(run_id: str, source: str = "log") -> dict:
    """요청 기록을 합칠 때 사용할 기본 필드와 초기 상태를 만듭니다."""
    return {"id": run_id, "question": "질문 기록 없음", "started_at": None, "ended_at": None,
            "duration": None, "status": "unknown", "handler_status": "unknown",
            "delivery_status": "unknown", "analysis_status": "unknown",
            "outcome_recorded_at": None, "failure_notice_status": "unknown",
            "channel": "미기록", "answer": None, "llm_provider": None, "llm_model": None,
            "stages": [], "decisions": [], "sql": "", "sql_runs": [], "errors": [], "logs": [],
            "files": [], "origin": source, "warnings": []}


def _still_running(started_at: str | None) -> bool:
    """시작 후 RUNNING_LIMIT 안이면 아직 처리 중인 요청으로 봅니다(로그 시각은 이 PC 현지 시각)."""
    if not started_at:
        return False
    try:
        started = datetime.strptime(started_at, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return False
    return datetime.now() - started < RUNNING_LIMIT


# 기획전 워크플로에서 마케터 입력·승인을 기다리는 지점(Human-in-the-Loop)의 표시 이름.
# 같은 8단계도 상품군 확정 대기와 유형·색상 선택 대기가 있어 로그의 key를 먼저 봅니다.
WAIT_KEY_TITLES = {
    "campaign_period": "운영 기간 입력", "category": "상품군 선택", "category_confirmation": "상품군 확정",
    "subtype_colors": "유형·색상 선택", "products": "상품 구성 승인", "selling_points": "소구점 선택",
    "page": "대표 문구·페이지 틀 확정", "target": "고객 명단·문구 확정", "report": "보고서 확인",
    "page_url": "페이지 URL 등록",
}
WAIT_STEP_TITLES = {1: "운영 기간 입력", 4: "상품군 선택", 8: "상품군 확정·유형 선택", 10: "상품 구성 승인",
                    13: "소구점 선택", 16: "대표 문구·페이지 틀 확정", 22: "고객 명단·문구 확정",
                    24: "보고서 확인", 26: "팀장 승인", 28: "페이지 URL 등록"}


def wait_stage_title(kind: str, step: int, key: Any = None) -> str:
    """예: 입력 대기 · 상품 구성 승인. 단계 번호는 기획서 내부 번호라 화면에 표시하지 않습니다."""
    head = "입력 대기" if kind == "waiting_input" else "중단"
    label = WAIT_KEY_TITLES.get(str(key or "")) or WAIT_STEP_TITLES.get(step)
    return f"{head} · {label}" if label else head


def _add_stage(run: dict, title: str, stamp: str) -> None:
    """같은 단계가 연속으로 기록되면 한 번만 표시합니다."""
    if not run["stages"] or run["stages"][-1]["name"] != title:
        run["stages"].append({"name": title, "time": stamp})


def parse_logs(paths: list[Path], max_bytes: int = 4_000_000) -> tuple[list[dict], list[str]]:
    """파일별 용량 제한 내 로그를 요청 ID별로 묶고 최종 결과와 오류 신호를 해석합니다."""
    runs: dict[str, dict] = {}
    notices = []
    # 날짜별 보관 로그를 먼저 읽고 현재 로그를 마지막에 읽습니다.
    for path in sorted(paths, key=lambda p: (p.name == "app.log", p.name)):
        try:
            with path.open("rb") as handle:
                size = path.stat().st_size
                if size > max_bytes:
                    handle.seek(-max_bytes, 2)
                    handle.readline()
                    notices.append(f"{path.name}: 최근 약 {max_bytes // 1_000_000}MB만 조회했습니다.")
                content = handle.read(max_bytes).decode("utf-8-sig", errors="replace")
        except OSError:
            notices.append(f"{path.name}: 읽을 수 없습니다.")
            continue
        previous = None  # 여러 줄 레코드(트레이스백)의 이어지는 줄을 붙일 직전 레코드
        for line in content.splitlines():
            match = LOG_LINE.match(line)
            if not match:
                # 시각·요청 ID가 없는 줄은 직전 레코드(logger.exception 트레이스백 등)의 이어지는 줄입니다.
                if previous and line.strip():
                    prev_run, prev_stamp, prev_level, is_error = previous
                    text = redact(line)
                    prev_run["logs"].append({"time": prev_stamp, "level": prev_level, "message": text})
                    if is_error and prev_run["errors"]:
                        prev_run["errors"][-1] += "\n" + text
                continue
            stamp, level, run_id, message = match.groups()
            run_id = run_id.strip()
            if run_id == "-":
                previous = None
                continue  # 요청 ID 없는 Delivery 로그를 특정 요청에 추측해서 붙이지 않습니다.
            run = runs.setdefault(run_id, empty_run(run_id))
            # 구조화된 결과는 가림 처리 전 JSON으로 해석하고 표시할 때 가립니다.
            raw_message = message
            message = redact(message)
            run["logs"].append({"time": stamp, "level": level, "message": message})
            if message.startswith("REQUEST_START |"):
                run["started_at"] = stamp
                question = message.partition("question=")[2]
                if question:
                    run["question"] = question
            if message.startswith("REQUEST_END |"):
                run["ended_at"] = stamp
                status = re.search(r"status=(\w+)", message)
                duration = re.search(r"elapsed_sec=([\d.]+)", message)
                run["handler_status"] = status.group(1) if status else "unknown"
                run["duration"] = float(duration.group(1)) if duration else None
            for label, title in STAGES.items():
                if f"[{label}]" in message:
                    _add_stage(run, title, stamp)
            # 워크플로 이벤트에서 실제 실행된 전문 에이전트와 입력 대기·중단 단계를 읽습니다.
            event = WORKFLOW_EVENT.match(raw_message)
            if event:
                try:
                    payload = ast.literal_eval(event.group(2))
                except (ValueError, SyntaxError):
                    payload = {}
                payload = payload if isinstance(payload, dict) else {}
                kind, step = event.group(1), payload.get("step")
                if kind == "agent_call" and isinstance(payload.get("agent"), str):
                    title = AGENT_TITLES.get(payload["agent"], payload["agent"])
                    _add_stage(run, f"{title} (실패)" if payload.get("error") else title, stamp)
                elif kind in {"waiting_input", "blocked"} and isinstance(step, int):
                    _add_stage(run, wait_stage_title(kind, step, payload.get("key")), stamp)
            intent = INTENT_LINE.match(message)
            if intent:
                name, reason = intent.groups()
                reason = reason.strip() or INTENT_DEFAULT_REASONS.get(name, "기록 없음")
                run["decisions"].append(f"판단: {INTENT_TITLES.get(name, name)}\n이유: {reason}")
            elif HANDLED_LINE.match(message):
                kind, handled = HANDLED_LINE.match(message).groups()
                entry = f"판단: {HANDLED_TITLES.get(kind, '규칙 처리')}\n이유: {handled.strip() or '기록 없음'}"
                if entry not in run["decisions"]:
                    run["decisions"].append(entry)
            # 'reason = …' 단독 줄은 일반 분석 내부 단계(조회·전처리·시각화 계획)의 중간 판단이라
            # 요청의 판단 이유에 섞지 않습니다(로그 탭에는 그대로 남습니다).
            # 분석 요청: 총괄 에이전트가 고른 전문 에이전트와 실제 실행 표시
            route = ROUTE_LINE.match(message)
            if route:
                name, reason = route.groups()
                run["decisions"].append(f"담당: {AGENT_TITLES.get(name, name)}\n이유: {reason.strip() or '기록 없음'}")
            agent_run = AGENT_RUN_LINE.match(message)
            if agent_run:
                _add_stage(run, AGENT_TITLES.get(agent_run.group(1), agent_run.group(1)), stamp)
            # Slack에 올린 파일 경로는 업로드 완료 표시 다음 줄에 기록됩니다.
            # 파일 경로는 가림 처리 전 원문으로 저장합니다(icon@2x.png 같은 이름이 이메일로 오인돼 가려지지 않도록).
            # 화면에는 경로가 아니라 허용 폴더 안의 실제 파일 이름만 보여 줍니다(file_ref).
            if run.pop("_upload", False) and not message.startswith("["):
                if raw_message.strip() not in run["files"]:
                    run["files"].append(raw_message.strip())
            if message.startswith("[Slack 파일 업로드 완료]"):
                run["_upload"] = True
            is_error = level in {"ERROR", "CRITICAL"} or bool(ERROR_SIGNAL.search(message))
            if is_error:
                run["errors"].append(message)
            previous = (run, stamp, level, is_error)
            # 에이전트 도구가 DuckDB에서 실제 실행한 SQL (common/sql_log.py, 한 줄 JSON)
            if raw_message.startswith("[실행 SQL] "):
                try:
                    item = json.loads(raw_message.removeprefix("[실행 SQL] "))
                    if isinstance(item, dict) and isinstance(item.get("sql"), str) and len(run["sql_runs"]) < MAX_SQL_RUNS:
                        run["sql_runs"].append({"time": stamp, "sql": item["sql"], "params": item.get("params"),
                                                "ms": item.get("ms"), "error": str(item.get("error") or "")})
                except ValueError:
                    pass
                continue
            if "[생성된 SQL]" in message:
                run["_sql"] = True
                continue
            if run.get("_sql"):
                if message.startswith("[") or message.startswith(("REQUEST_END |", "ADMIN_RESULT ")):
                    run["_sql"] = False
                else:
                    run["sql"] += message + "\n"
            # 요청 시작 시 고정한 실제 제공 업체와 모델을 읽습니다. 키는 기록하지 않습니다.
            if raw_message.startswith("LLM_MODEL "):
                try:
                    data = json.loads(raw_message.removeprefix("LLM_MODEL "))
                    if isinstance(data.get("provider"), str) and isinstance(data.get("model"), str):
                        run["llm_provider"] = redact(data["provider"])
                        run["llm_model"] = redact(data["model"])
                except (ValueError, TypeError, AttributeError):
                    pass
            # 최종 처리 결과는 ADMIN_RESULT의 구조화된 JSON을 기준으로 읽습니다.
            if raw_message.startswith("ADMIN_RESULT "):
                try:
                    data = json.loads(raw_message.removeprefix("ADMIN_RESULT "))
                    # 같은 요청의 재시도는 시간순으로 가장 나중의 명시적 결과를 사용합니다.
                    if data.get("analysis_status") not in {"completed", "failed"}:
                        continue
                    if run["outcome_recorded_at"] and stamp < run["outcome_recorded_at"]:
                        continue
                    run["outcome_recorded_at"] = stamp
                    run["analysis_status"] = data["analysis_status"]
                    delivery = data.get("delivery_status", "unknown")
                    run["delivery_status"] = delivery if delivery in {
                        "success", "failed", "partial_success", "not_attempted"
                    } else "unknown"
                    notice = data.get("failure_notice_status", "unknown")
                    run["failure_notice_status"] = notice if notice in {"success", "failed"} else "unknown"
                    if isinstance(data.get("channel"), str):
                        run["channel"] = redact(data["channel"])
                    if isinstance(data.get("answer"), str):
                        run["answer"] = redact(data["answer"])
                    error_type = data.get("error_type")
                    run["error_type"] = redact(error_type) if isinstance(error_type, str) else None
                except (ValueError, TypeError, AttributeError):
                    pass

    for run in runs.values():
        run.pop("_sql", None)
        run.pop("_upload", None)
        if run.get("analysis_status") == "failed" and run.get("error_type"):
            run["warnings"].append(FAILURE_TEXT.get(run["error_type"], f"실패 유형: {run['error_type']}"))
        run["sql"] = run["sql"].strip()
        # 로그 구간의 정상 종료와 사용자 요청의 처리 결과는 별개입니다.
        if run["analysis_status"] in {"completed", "failed"}:
            run["status"] = run["analysis_status"]
            if run["status"] == "completed" and run["errors"]:
                run["warnings"].append("중간 오류 기록은 있지만 명시적인 최종 결과에 따라 요청 처리는 성공으로 분류합니다.")
            elif run["status"] == "failed":
                run["warnings"].append("명시적인 결과 기록으로 요청 처리 실패를 확인했습니다. 처리 로그의 success와는 별개입니다.")
        elif not run["ended_at"] and _still_running(run["started_at"]):
            # 종료 기록 전에는 중간 오류 줄이 있어도 처리 중으로 둡니다.
            run["status"] = "running"
        elif run["errors"] or run["handler_status"] == "error":
            run["status"] = "failed"
        elif run["ended_at"]:
            run["status"] = "unverified"
        elif run["started_at"]:
            run["status"] = "unfinished"
        if run["handler_status"] == "success" and run["errors"] and run["status"] != "completed":
            run["warnings"].append("처리 로그는 success이지만 오류 신호가 있습니다. 분석 성공으로 집계하지 않습니다.")
        if run["delivery_status"] in {"failed", "partial_success"}:
            run["warnings"].append("요청 처리 결과와 별개로 Slack 결과 전송에 실패 또는 일부 실패가 기록되었습니다.")
        if run["delivery_status"] == "not_attempted":
            run["warnings"].append("요청 처리에 실패하여 결과 전송은 시도하지 않았습니다. 실패 안내 전송과는 별개입니다.")
        if run["status"] == "unfinished":
            run["warnings"].append("종료 기록이 없습니다. 실제 실행 중인지 중단되었는지는 로그만으로 확정할 수 없습니다.")
        run["logs"] = run["logs"][-2000:]
        run["errors"] = list(dict.fromkeys(run["errors"]))[:30]
        # 구체적인 판단 이유가 있으면 '세부 이유 미기록' 대체 문구는 보이지 않게 합니다.
        specific = [d for d in run["decisions"] if GENERIC_SLACK_REASON not in d]
        if specific:
            run["decisions"] = specific
    return list(runs.values()), list(dict.fromkeys(notices))


# =========================================================
# 조회 설정 및 기록 서비스
# =========================================================

@dataclass
class Settings:
    """프로젝트 폴더와 선택적인 운영 기록 DB 경로를 보관합니다."""
    project: Path
    db: Path | None = None


class Dashboard:
    """기록 스냅샷을 캐시하고 화면에 공개할 요청과 파일 참조를 구성합니다."""
    def __init__(self, settings: Settings):
        """조회 설정, 동시 접근 잠금과 변경 감지용 캐시를 초기화합니다."""
        self.settings = settings
        self.lock = threading.Lock()
        self.cache_key = None
        self.cached = None

    def snapshot(self) -> dict:
        """로그와 기존 운영 DB의 변경을 확인해 제한된 조회 범위의 요청 목록을 반환합니다."""
        log_dir = self.settings.project / "logs"
        candidates = sorted(log_dir.glob("app.log*"), key=lambda p: (p.name == "app.log", p.name)) if log_dir.is_dir() else []
        # 최근 일반 로그 15개만 사용하고 심볼릭 링크와 gzip 파일은 제외합니다.
        paths = [p for p in candidates if p.is_file() and not p.is_symlink() and p.suffix != ".gz"][-15:]
        # 수정 시각과 파일 크기로 캐시 갱신 여부를 판단합니다.
        key = tuple((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in paths if p.exists())
        # '처리 중' 판정이 시간에 따라 바뀌므로 1분마다 다시 해석합니다.
        key += (int(time.time() // 60),)
        db = self.settings.db or self.settings.project / "admin_data" / "requests.sqlite3"
        if db.exists():
            key += ((str(db), db.stat().st_mtime_ns, db.stat().st_size),)
            # SQLite WAL 파일의 변경도 캐시 키에 반영합니다.
            wal = Path(str(db) + "-wal")
            if wal.exists():
                key += ((str(wal), wal.stat().st_mtime_ns, wal.stat().st_size),)
        # 동시 HTTP 요청에서도 캐시 재생성은 한 번씩 수행합니다.
        with self.lock:
            if self.cache_key == key and self.cached is not None:
                return self.cached
            runs, notices = parse_logs(paths)
            if len(candidates) > 15:
                notices.append("최근 로그 파일 15개만 조회합니다. 전체 기간 통계가 아닐 수 있습니다.")
            if db.exists():
                try:
                    # 기존 운영 DB는 읽기 전용으로 열어 최근 5,000건만 합칩니다.
                    with closing(sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=3)) as con:
                        observed = [json.loads(row[0]) for row in con.execute("SELECT payload FROM requests ORDER BY rowid DESC LIMIT 5000")]
                    indexed = {r["id"]: r for r in runs}
                    for record in observed:
                        old = indexed.get(record["id"], {})
                        record["logs"] = old.get("logs", record.get("logs", []))
                        record["stages"] = old.get("stages") or record.get("stages", [])
                        record["decisions"] = old.get("decisions", [])
                        record["sql"] = old.get("sql") or record.get("sql", "")
                        record["sql_runs"] = old.get("sql_runs") or record.get("sql_runs", [])
                        record["files"] = record.get("files") or old.get("files", [])
                        if old.get("answer") and not record.get("answer"):
                            record["answer"] = old["answer"]
                        if old.get("outcome_recorded_at") and old["outcome_recorded_at"] >= (record.get("ended_at") or ""):
                            for field in ("status", "analysis_status", "delivery_status", "failure_notice_status", "outcome_recorded_at", "warnings", "errors"):
                                record[field] = old.get(field)
                        for field in ("llm_provider", "llm_model"):
                            if old.get(field):
                                record[field] = old[field]
                        indexed[record["id"]] = record
                    runs = list(indexed.values())
                except (sqlite3.Error, ValueError, KeyError):
                    notices.append("요청 기록 DB를 읽지 못했습니다. 로그 기록만 표시합니다.")
            if not paths and not runs:
                notices.append("읽을 요청 기록이 없습니다. 프로젝트 경로와 logs/app.log를 확인해 주세요.")
            result = {"runs": sorted(runs, key=lambda r: r.get("started_at") or "", reverse=True), "notices": notices, "log_files": len(paths), "mode": "live"}
            self.cache_key, self.cached = key, result
            return result

    def file_ref(self, raw: str) -> dict | None:
        """프로젝트 내부 출력 폴더에서 허용 확장자의 실제 파일만 참조 정보로 만듭니다."""
        project = self.settings.project.resolve()
        path = Path(raw)
        path = path if path.is_absolute() else project / path
        # 상위 경로 이동과 링크를 해석한 실제 위치로 접근 범위를 확인합니다.
        path = path.resolve()
        if not path.is_relative_to(project):
            return None
        if path.suffix.lower() not in ALLOWED_SUFFIXES or not path.is_file():
            return None
        if not any(path.is_relative_to((project / folder).resolve()) for folder in OUTPUT_FOLDERS):
            return None
        # 프로젝트 상대 경로의 해시를 다운로드 식별자로 사용합니다.
        relative = path.relative_to(project).as_posix()
        return {"id": hashlib.sha256(relative.encode()).hexdigest()[:24], "name": path.name,
                "size": path.stat().st_size, "relative": relative, "kind": path.suffix.lower()[1:]}

    def public_run(self, run: dict, detail: bool = False) -> dict:
        """목록 또는 상세 화면에 필요한 필드를 선택하고 인증정보를 가립니다."""
        fields = ("id", "question", "started_at", "ended_at", "duration", "status", "handler_status", "delivery_status", "analysis_status", "failure_notice_status", "outcome_recorded_at", "channel", "origin", "llm_provider", "llm_model")
        out = {key: redact(run[key]) if isinstance(run.get(key), str) else run.get(key) for key in fields}
        out["error_count"] = len(run.get("errors", []))
        out["stages"] = run.get("stages", [])
        out["files"] = [ref for raw in run.get("files", []) if (ref := self.file_ref(raw))]
        if detail:
            for key in ("answer", "sql", "sql_runs", "decisions", "errors", "warnings", "logs"):
                out[key] = run.get(key)
            def clean(value):
                """중첩된 목록과 사전의 문자열에도 인증정보 가림 처리를 적용합니다."""
                if isinstance(value, str):
                    return redact(value)
                if isinstance(value, list):
                    return [clean(item) for item in value]
                if isinstance(value, dict):
                    return {key: clean(item) for key, item in value.items()}
                return value
            out = clean(out)
        return out


# =========================================================
# 검색 조건 및 통계 집계
# =========================================================

def select_runs(runs: list[dict], query: str = "", status: str = "all", start: str = "", end: str = "") -> list[dict]:
    """질문·요청 ID, 상태와 접수 날짜 조건에 맞는 요청을 반환합니다."""
    query = query.casefold().strip()
    return [r for r in runs if (not query or query in (r["question"] + " " + r["id"]).casefold())
            and (status == "all" or r["status"] == status)
            and (not start or (r.get("started_at") or "")[:10] >= start)
            and (not end or (r.get("started_at") or "9999")[:10] <= end)]


def summary(runs: list[dict]) -> dict:
    """필터 결과의 상태별 건수, 평균 시간, 일별 추이와 기록된 단계 횟수를 집계합니다."""
    counts = Counter(r["status"] for r in runs)
    # 소요 시간이 기록된 요청만 평균 계산에 포함합니다.
    durations = [r["duration"] for r in runs if isinstance(r.get("duration"), (float, int))]
    timeline: dict[str, dict] = {}
    agents = Counter()
    for run in runs:
        day = (run.get("started_at") or "")[:10]
        if day:
            bucket = timeline.setdefault(day, {"date": day, "total": 0, "failed": 0})
            bucket["total"] += 1
            bucket["failed"] += int(run["status"] == "failed")
        agents.update(s["name"] for s in run.get("stages", []))
    return {"total": len(runs), "counts": dict(counts), "average_duration": round(sum(durations) / len(durations), 2) if durations else None,
            "duration_count": len(durations), "delivery_failed": sum(r["delivery_status"] in {"failed", "partial_success"} for r in runs),
            "timeline": sorted(timeline.values(), key=lambda r: r["date"]), "agents": dict(agents)}


# =========================================================
# CSV 내보내기
# =========================================================

def export_csv(runs: list[dict]) -> str:
    """한글 호환 BOM과 수식 시작 문자 보호를 적용해 요청 목록을 CSV로 만듭니다."""
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(["요청 ID", "질문", "시작 시간", "종료 시간", "소요 시간(초)", "요청 처리 상태", "처리 로그 상태", "Slack 전달"])
    for run in runs:
        values = [run.get(k, "") for k in ("id", "question", "started_at", "ended_at", "duration", "status", "handler_status", "delivery_status")]
        # 스프레드시트가 문자열을 수식으로 해석할 수 있는 시작 문자를 보호합니다.
        writer.writerow([("'" + redact(v)) if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@")) else redact(v) if v is not None else "" for v in values])
    return "\ufeff" + stream.getvalue()
