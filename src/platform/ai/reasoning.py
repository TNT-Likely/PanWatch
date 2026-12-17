"""Provider-agnostic thinking/reasoning option negotiation without model-name hardcoding."""
from __future__ import annotations

import re
import threading
import time
from typing import Any
from urllib.parse import urlsplit

PROXY_MODES = ("inherit", "direct", "proxy")
MODEL_TYPES = ("chat", "vision", "specialized")
THINKING_MODES = ("default", "off", "low", "on")
THINKING_PROTOCOLS = ("auto", "enable_thinking", "openai_reasoning", "zhipu_thinking")

_THINKING_FIELD = re.compile(r"\b(?:enable_thinking|reasoning_effort|thinking|reasoning)\b")
_THINKING_PARAMETER_ERRORS = (
    "extra_forbidden", "extra fields", "unknown parameter", "unrecognized request argument",
    "unsupported", "does not support", "not supported", "invalid value", "must be one of",
    "不支持", "参数非法", "参数有误", "仅支持",
)

_CACHE_TTL_S = 1800.0
_CACHE_LOCK = threading.Lock()
# (base_url, model, mode) -> (expires_at, preferred_protocol_or_none, rejected_protocols)
_PROTOCOL_CACHE: dict[tuple[str, str, str], tuple[float, str | None, set[str]]] = {}


def clear_thinking_cache() -> None:
    """Reset learned protocol compatibility state (used in tests)."""
    with _CACHE_LOCK:
        _PROTOCOL_CACHE.clear()


def resolve_thinking_mode(model_mode: str | None, override: str | None = None) -> str:
    """Resolve effective thinking mode from optional run override and persisted model mode."""
    if override in ("off", "low", "on"):
        return override
    return model_mode if model_mode in THINKING_MODES else "default"


def candidate_protocols(base_url: str, model: str, mode: str, protocol: str = "auto") -> list[str | None]:
    """Return ordered thinking protocols to try; None represents a bare request."""
    if mode == "default":
        return [None]
    if protocol in THINKING_PROTOCOLS and protocol != "auto":
        return [protocol, None]
    default_order = (
        ["openai_reasoning", "enable_thinking", "zhipu_thinking"]
        if mode == "low"
        else ["enable_thinking", "openai_reasoning", "zhipu_thinking"]
    )
    host = urlsplit(base_url or "").hostname
    if host == "api.deepseek.com":
        default_order = ["openai_reasoning", "zhipu_thinking", "enable_thinking"]
    elif host in {"open.bigmodel.cn", "api.z.ai"}:
        default_order = ["zhipu_thinking", "openai_reasoning", "enable_thinking"]
        if mode in {"off", "low"}:
            default_order = ["openai_reasoning", "zhipu_thinking", "enable_thinking"]
    key = ((base_url or "").rstrip("/"), model or "", mode)
    with _CACHE_LOCK:
        cached = _PROTOCOL_CACHE.get(key)
        if cached and cached[0] > time.monotonic():
            preferred, rejected = cached[1], set(cached[2])
        else:
            preferred, rejected = None, set()
    ordered: list[str | None] = []
    if preferred is not None and preferred not in rejected:
        ordered.append(preferred)
    for item in default_order:
        if item not in rejected and item not in ordered:
            ordered.append(item)
    ordered.append(None)
    return ordered


def remember_protocol(base_url: str, model: str, mode: str, protocol: str | None, *, rejected: bool = False) -> None:
    """Cache an accepted or rejected/ignored thinking protocol per endpoint and model."""
    if mode == "default":
        return
    key = ((base_url or "").rstrip("/"), model or "", mode)
    expires = time.monotonic() + _CACHE_TTL_S
    with _CACHE_LOCK:
        prev = _PROTOCOL_CACHE.get(key)
        preferred = prev[1] if prev and prev[0] > time.monotonic() else None
        bad = set(prev[2]) if prev and prev[0] > time.monotonic() else set()
        if rejected and protocol:
            bad.add(protocol)
            if preferred == protocol:
                preferred = None
        elif not rejected:
            preferred = protocol
        _PROTOCOL_CACHE[key] = (expires, preferred, bad)


def apply_thinking_kwargs(kwargs: dict[str, Any], protocol: str | None, mode: str, *, for_responses: bool = False) -> dict[str, Any]:
    """Return a shallow copy of request kwargs with thinking controls applied."""
    out = dict(kwargs)
    strip_thinking_kwargs(out)
    if mode == "default" or not protocol:
        return out
    if for_responses:
        if protocol == "openai_reasoning":
            out["reasoning"] = {"effort": "low" if mode in ("off", "low") else "medium"}
        return out
    if protocol == "openai_reasoning":
        out["reasoning_effort"] = "none" if mode == "off" else ("low" if mode == "low" else "medium")
    elif protocol == "enable_thinking":
        body = dict(out.get("extra_body") or {})
        body["enable_thinking"] = mode == "on"
        out["extra_body"] = body
    elif protocol == "zhipu_thinking":
        body = dict(out.get("extra_body") or {})
        body["thinking"] = {"type": "enabled" if mode == "on" else "disabled"}
        out["extra_body"] = body
    return out


def strip_thinking_kwargs(kwargs: dict[str, Any]) -> None:
    """Remove all thinking-specific keys from request kwargs in-place."""
    kwargs.pop("reasoning_effort", None)
    kwargs.pop("reasoning", None)
    if isinstance(kwargs.get("extra_body"), dict):
        body = {k: v for k, v in kwargs["extra_body"].items() if k not in ("enable_thinking", "thinking")}
        if body:
            kwargs["extra_body"] = body
        else:
            kwargs.pop("extra_body", None)


def is_thinking_param_error(error: BaseException) -> bool:
    """Detect 400 errors caused by unsupported thinking/reasoning request parameters."""
    parameter = str(getattr(error, "param", "") or "").lower()
    if _THINKING_FIELD.search(parameter):
        return True
    message = str(error).lower()
    if "不支持关闭思考" in message or "仅支持开启思考" in message:
        return True
    return bool(_THINKING_FIELD.search(message)) and any(marker in message for marker in _THINKING_PARAMETER_ERRORS)


def extract_reasoning_info(message: Any = None, usage: Any = None, *, streamed_reasoning_chars: int = 0) -> dict[str, Any]:
    """Extract reasoning_tokens and reasoning_chars from OpenAI-compatible responses."""
    reasoning_tokens = 0
    if usage is not None:
        details = usage.get("completion_tokens_details") if isinstance(usage, dict) else getattr(usage, "completion_tokens_details", None)
        if details is not None:
            raw = details.get("reasoning_tokens") if isinstance(details, dict) else getattr(details, "reasoning_tokens", None)
            reasoning_tokens = int(raw or 0)
        if not reasoning_tokens:
            raw = usage.get("reasoning_tokens") if isinstance(usage, dict) else getattr(usage, "reasoning_tokens", None)
            reasoning_tokens = int(raw or 0)
    reasoning_chars = int(streamed_reasoning_chars or 0)
    if not reasoning_chars and message is not None:
        for attr in ("reasoning_content", "reasoning"):
            val = getattr(message, attr, None)
            if isinstance(val, str) and val.strip():
                reasoning_chars = len(val)
                break
        if not reasoning_chars:
            extra = getattr(message, "model_extra", None)
            if isinstance(extra, dict):
                for attr in ("reasoning_content", "reasoning"):
                    val = extra.get(attr)
                    if isinstance(val, str) and val.strip():
                        reasoning_chars = len(val)
                        break
    return {
        "reasoning_tokens": reasoning_tokens,
        "reasoning_chars": reasoning_chars,
        "has_reasoning_content": bool(reasoning_tokens > 0 or reasoning_chars > 0),
    }
