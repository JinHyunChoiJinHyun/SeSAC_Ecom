"""선택한 LLM 모델을 외부 사정(장애·한도·인증·연결)으로 쓸 수 없는지 판별합니다.

이런 오류는 원문 그대로 다른 경로로 '대충 진행'하지 않고 요청을 멈춘 뒤,
Slack에 경고와 함께 다른 모델로 바꿀지 묻습니다(slack_bot.py).
요청 내용 자체의 오류(400 등)는 여기서 다루지 않고 기존 실패 처리로 둡니다.
"""
from __future__ import annotations

import re

# 401·403 인증/권한, 404 모델 없음, 408 시간 초과, 429 한도, 5xx 제공 업체 장애
_STATUS_REASONS = {
    401: "API 키 인증 실패", 403: "모델 사용 권한 없음", 404: "모델을 찾을 수 없음", 408: "응답 시간 초과",
    429: "사용량 한도 초과", 500: "제공 업체 서버 오류", 502: "제공 업체 게이트웨이 오류",
    503: "제공 업체 서비스 일시 중단", 504: "제공 업체 응답 시간 초과", 529: "제공 업체 과부하",
}
_NAME_REASONS = (
    ("Authentication", "API 키 인증 실패"), ("PermissionDenied", "모델 사용 권한 없음"),
    ("RateLimit", "사용량 한도 초과"), ("APIConnection", "제공 업체 연결 실패"),
    ("ConnectError", "제공 업체 연결 실패"), ("ConnectionError", "제공 업체 연결 실패"),
    ("APITimeout", "응답 시간 초과"), ("Timeout", "응답 시간 초과"),
    ("InternalServer", "제공 업체 서버 오류"), ("ServiceUnavailable", "제공 업체 서비스 일시 중단"),
)
_CODE_IN_TEXT = re.compile(r"(?:Error code|status(?:_code)?)\D{0,3}(\d{3})", re.I)


class ModelUnavailableError(RuntimeError):
    """선택한 모델을 지금 쓸 수 없어 요청을 멈춘 경우."""

    def __init__(self, provider: str, model: str, reason: str, cause: str = ""):
        self.provider, self.model, self.reason, self.cause = provider, model, reason, cause
        super().__init__(f"MODEL_UNAVAILABLE {provider}/{model}: {reason} ({cause})")


def classify_text(text: str) -> str | None:
    """오류 문자열에서 모델 사용 불가 사유를 찾습니다. 아니면 None."""
    text = str(text or "")
    if "MODEL_UNAVAILABLE" in text:
        return "모델 사용 불가"
    if "insufficient_quota" in text:
        return "사용량 한도 초과"
    match = _CODE_IN_TEXT.search(text)
    if match and int(match.group(1)) in _STATUS_REASONS:
        return _STATUS_REASONS[int(match.group(1))]
    for hint, reason in _NAME_REASONS:
        if hint in text:
            return reason
    return None


def classify(exc: BaseException | None) -> str | None:
    """예외(원인 연쇄 포함)가 모델 사용 불가 오류이면 사유를, 아니면 None을 돌려줍니다."""
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, ModelUnavailableError):
            return exc.reason
        status = getattr(exc, "status_code", None) or getattr(getattr(exc, "response", None), "status_code", None)
        if isinstance(status, int) and status in _STATUS_REASONS:
            return _STATUS_REASONS[status]
        reason = classify_text(f"{type(exc).__name__}: {exc}")
        if reason:
            return reason
        exc = exc.__cause__ or exc.__context__
    return None


def raise_if_unavailable(exc: BaseException) -> None:
    """모델 사용 불가 오류이면 현재 요청 모델 정보를 담아 ModelUnavailableError로 다시 던집니다."""
    if isinstance(exc, ModelUnavailableError):
        raise exc
    reason = classify(exc)
    if not reason:
        return
    try:
        from env.model_settings import get_request_config
        config = get_request_config()
        provider, model = config.provider, config.model
    except Exception:
        provider, model = "unknown", "unknown"
    raise ModelUnavailableError(provider, model, reason, type(exc).__name__) from exc


def alternatives(provider: str) -> list[dict]:
    """API 키가 설정된 다른 모델 목록 (현재 모델 제외)."""
    from env.model_settings import MODEL_OPTIONS, environment_value
    return [{"provider": p, "model": o["model"], "label": o["label"]}
            for p, o in MODEL_OPTIONS.items()
            if p != provider and environment_value(o["key_env"]).strip()]
