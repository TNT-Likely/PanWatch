"""Request-scoped model metadata and attempt accounting over the existing candidate route."""
import asyncio
import logging
import re
from urllib.parse import urlsplit

import httpx

from pan_investment_research import ModelReply

from src.platform.ai.ai_failover import ERR_FATAL, ERR_SWITCH, _mark_fail, _mark_ok, classify_ai_error
from src.platform.ai.errors import classify_ai_service_error
from src.platform.ai.reasoning import (
    apply_thinking_kwargs,
    candidate_protocols,
    extract_reasoning_info,
    is_thinking_param_error,
    remember_protocol,
    resolve_thinking_mode,
)
from .context_limits import estimate_input_tokens, minimum_output_tokens, parse_context_limit

logger = logging.getLogger(__name__)
DEFAULT_PER_CALL_TIMEOUT_S = 120.0
STREAM_IDLE_TIMEOUT_S = 45.0


class ResearchProviderError(RuntimeError):
    """All available candidates failed or returned an unusable protocol response."""


def _bad_request_code(error):
    body = getattr(error, "body", None)
    if isinstance(body, dict):
        nested = body.get("error")
        body = nested if isinstance(nested, dict) else body
        return str(getattr(error, "code", None) or body.get("code") or "")
    return str(getattr(error, "code", None) or "")


def _responses_input(messages):
    items = []
    for message in messages:
        if message.get("response_items"):
            items.extend(message["response_items"])
        elif message["role"] == "tool":
            items.append({"type": "function_call_output", "call_id": message["tool_call_id"],
                          "output": message["content"]})
        else:
            if message.get("content"):
                items.append({"role": message["role"], "content": message["content"]})
            items.extend({"type": "function_call", "call_id": call["id"], **call["function"]}
                         for call in message.get("tool_calls", []))
    return items


async def _consume_stream(stream, label, *, idle_timeout):
    content_parts, tool_calls_acc = [], {}
    model_name, finish_reason, raw_usage = label, "", None
    reasoning_chars = 0
    iterator = stream.__aiter__()
    while True:
        try:
            chunk = await (asyncio.wait_for(iterator.__anext__(), idle_timeout) if idle_timeout else iterator.__anext__())
        except StopAsyncIteration:
            break
        if getattr(chunk, "model", None):
            model_name = str(chunk.model)
        if getattr(chunk, "usage", None):
            raw_usage = chunk.usage
        if not getattr(chunk, "choices", None):
            continue
        choice = chunk.choices[0]
        if getattr(choice, "finish_reason", None):
            finish_reason = choice.finish_reason
        delta = getattr(choice, "delta", None)
        if delta is None:
            continue
        r_chunk = getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None)
        if not r_chunk and isinstance(getattr(delta, "model_extra", None), dict):
            r_chunk = delta.model_extra.get("reasoning_content") or delta.model_extra.get("reasoning")
        if isinstance(r_chunk, str) and r_chunk:
            reasoning_chars += len(r_chunk)
        if getattr(delta, "content", None):
            content_parts.append(delta.content)
        for tc in getattr(delta, "tool_calls", None) or []:
            acc = tool_calls_acc.setdefault(
                tc.index, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}}
            )
            if tc.id:
                acc["id"] = tc.id
            if tc.function:
                if tc.function.name:
                    acc["function"]["name"] = tc.function.name
                if tc.function.arguments:
                    acc["function"]["arguments"] += tc.function.arguments
    usage = {"input_tokens": raw_usage.prompt_tokens, "output_tokens": raw_usage.completion_tokens} if raw_usage else {}
    info = extract_reasoning_info(None, raw_usage, streamed_reasoning_chars=reasoning_chars)
    calls = [tool_calls_acc[i] for i in sorted(tool_calls_acc)]
    return ModelReply("".join(content_parts), model_name, calls, usage, finish_reason), info


class ResearchModelGateway:
    def __init__(self, client, *, thinking_mode: str = "model_default"):
        self.client = client
        self.thinking_mode = thinking_mode
        self.context_limits = {}
        self.demoted_candidates: set[str] = set()
        self.failover_events: list[dict] = []
        self.reasoning_tokens: int = 0
        self._last_label_by_role: dict[str, str] = {}

    def _raw_candidates(self):
        return self.client._iter_candidates() if hasattr(self.client, "_iter_candidates") else [(self.client, self.client.model)]

    def report_contract_failure(self, model_name: str, role: str, reason: str = "") -> bool:
        """Demote a candidate that failed schema validation within this run; return True if another exists."""
        label = self._last_label_by_role.get(role) or model_name
        if label:
            self.demoted_candidates.add(label)
            self.failover_events.append({"role": role, "from": label, "reason": f"schema_validation_failed: {reason[:120]}"})
        return any(lbl not in self.demoted_candidates for _, lbl in self._raw_candidates())

    @staticmethod
    def _extras(tools):
        # Research roles always answer with one JSON object; request JSON mode from every
        # OpenAI-compatible endpoint unless tool schemas occupy the response. Endpoints that
        # reject it fall back to the bare request below.
        return {} if tools else {"response_format": {"type": "json_object"}}

    @staticmethod
    def _reply(reply, label):
        if not reply.choices:
            raise ResearchProviderError("Model returned no choices")
        message = reply.choices[0].message
        usage = {"input_tokens": reply.usage.prompt_tokens, "output_tokens": reply.usage.completion_tokens} if reply.usage else {}
        calls = [c.model_dump() for c in (message.tool_calls or [])]
        info = extract_reasoning_info(message, reply.usage)
        return ModelReply(message.content or "", str(getattr(reply, "model", None) or label), calls, usage, reply.choices[0].finish_reason or ""), info

    @staticmethod
    def _responses_reply(reply, label):
        calls = [{"type": "function", "id": item.call_id,
                  "function": {"name": item.name, "arguments": item.arguments}}
                 for item in reply.output if item.type == "function_call"]
        details = getattr(reply, "incomplete_details", None)
        truncated = getattr(details, "reason", None) == "max_output_tokens"
        if reply.status != "completed" and not truncated:
            raise ResearchProviderError(f"Responses returned status {reply.status}")
        usage = {"input_tokens": reply.usage.input_tokens, "output_tokens": reply.usage.output_tokens} if reply.usage else {}
        info = extract_reasoning_info(None, reply.usage)
        return ModelReply(reply.output_text, reply.model or label, calls, usage,
                          "length" if truncated else "tool_calls" if calls else "stop",
                          [item.model_dump(mode="json", exclude_none=True) for item in reply.output]), info

    @staticmethod
    def _adjust_options(kwargs, error):
        """Negotiate rejected options without exceeding the requested output budget."""
        message = str(error).lower()
        if "stream_options" in message and "stream_options" in kwargs:
            kwargs.pop("stream_options")
            return True
        if re.search(r"\bstream(?:ing)?\b", message) and kwargs.get("stream"):
            kwargs.pop("stream", None)
            kwargs.pop("stream_options", None)
            return True
        if "response_format" in message and "response_format" in kwargs:
            kwargs.pop("response_format")
            return True
        token_keys = ("max_tokens", "max_completion_tokens", "max_output_tokens")
        token_key = next((key for key in token_keys if key in kwargs), None)
        if not token_key or not any(key in message for key in token_keys):
            return False
        cap = re.search(r"(?:at most|less than or equal to|<=)\s*(\d+)|\[\s*\d+\s*,\s*(\d+)\s*\]", message)
        if cap:
            limit = int(cap.group(1) or cap.group(2))
            if 0 < limit < kwargs[token_key]:
                kwargs[token_key] = limit
                return True
        if token_key == "max_tokens" and "max_completion_tokens" in message:
            kwargs["max_completion_tokens"] = kwargs.pop("max_tokens")
            return True
        return False

    async def complete(self, *, role, messages, tools, schema, max_output_tokens, timeout, before_attempt):
        from openai import AsyncOpenAI, BadRequestError

        raw_candidates = self._raw_candidates()
        healthy = [item for item in raw_candidates if item[1] not in self.demoted_candidates]
        candidates = healthy or raw_candidates
        last_error = None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout if timeout is not None else None

        async def call(client, kwargs, responses):
            options = {"max_retries": 0}
            per_call_cap = float(getattr(client, "request_timeout_seconds", None) or DEFAULT_PER_CALL_TIMEOUT_S)
            call_budget = None
            idle_timeout = None
            if deadline is not None:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise TimeoutError("research model deadline")
                call_budget = min(remaining, per_call_cap)
                if kwargs.get("stream"):
                    idle_timeout = min(call_budget, STREAM_IDLE_TIMEOUT_S)
                    options["timeout"] = httpx.Timeout(
                        connect=min(call_budget, 10.0), read=idle_timeout,
                        write=min(call_budget, 15.0), pool=min(call_budget, 10.0),
                    )
                else:
                    options["timeout"] = call_budget
            sdk = client.client.with_options(**options)
            async def _invoke():
                if responses:
                    return await sdk.responses.create(**kwargs)
                raw = await sdk.chat.completions.create(**kwargs)
                if kwargs.get("stream") and hasattr(raw, "__aiter__"):
                    return await _consume_stream(raw, getattr(client, "model", ""), idle_timeout=idle_timeout)
                return raw
            return await (asyncio.wait_for(_invoke(), call_budget) if call_budget is not None else _invoke())

        required_output = minimum_output_tokens(schema)
        context_errors = []
        for client, label in candidates:
            identity = (getattr(client, "base_url", ""), client.model)
            use_responses = (
                urlsplit(str(identity[0])).hostname == "api.openai.com"
                and client.model.lower().startswith("gpt-6")
                and (tools or any(message.get("tool_calls") for message in messages))
            )
            use_stream = (not use_responses) and bool(
                getattr(client, "stream_research", isinstance(getattr(client, "client", None), AsyncOpenAI))
            )
            token_key = "max_output_tokens" if use_responses else "max_tokens"
            if use_responses:
                kwargs = {"model": client.model, "input": _responses_input(messages), "store": False,
                          "include": ["reasoning.encrypted_content"]}
                if tools:
                    kwargs["tools"] = [{"type": "function", **tool["function"]} for tool in tools]
                else:
                    kwargs["text"] = {"format": {"type": "json_object"}}
            else:
                chat_messages = [{k: v for k, v in message.items() if k != "response_items"} for message in messages]
                kwargs = {"model": client.model, "messages": chat_messages, **self._extras(tools)}
                if use_stream:
                    kwargs["stream"] = True
                    kwargs["stream_options"] = {"include_usage": True}
                if tools:
                    kwargs["tools"] = tools
            if max_output_tokens is not None:
                kwargs[token_key] = max_output_tokens
            known_limit = self.context_limits.get(identity)
            if known_limit:
                estimated = estimate_input_tokens(messages, tools)
                available = known_limit.available_output(estimated)
                if available < required_output:
                    context_errors.append(f"{label}: estimated input {estimated}, window {known_limit.window}")
                    logger.warning("Research context skip: role=%s candidate=%s estimated_input=%s window=%s required_output=%s",
                                   role, label, estimated, known_limit.window, required_output)
                    continue
                kwargs[token_key] = min(max_output_tokens or available, available)

            eff_mode = resolve_thinking_mode(getattr(client, "thinking_mode", "default"), self.thinking_mode)
            protocols = candidate_protocols(
                identity[0], client.model, eff_mode, getattr(client, "thinking_protocol", "auto")
            )
            proto_idx = 0
            kwargs = apply_thinking_kwargs(kwargs, protocols[proto_idx], eff_mode, for_responses=use_responses)
            context_retried = False
            for negotiation in range(7):
                await before_attempt()
                try:
                    raw_reply = await call(client, kwargs, use_responses)
                    if isinstance(raw_reply, tuple):
                        reply, info = raw_reply
                    else:
                        reply, info = self._responses_reply(raw_reply, label) if use_responses else self._reply(raw_reply, label)
                except Exception as exc:
                    bad_request = isinstance(exc, BadRequestError)
                    provider_code = _bad_request_code(exc) if bad_request else ""
                    if bad_request and (provider_code in {"1300", "1301"} or
                                        classify_ai_service_error(exc).code == "ai_content_rejected"):
                        raise
                    limit = parse_context_limit(exc) if bad_request else None
                    if limit:
                        self.context_limits[identity] = limit
                        available = limit.available_output(limit.input_tokens) if limit.input_tokens is not None else 0
                        context_errors.append(f"{label}: input {limit.input_tokens}, window {limit.window}")
                        capacity_key = "max_completion_tokens" if "max_completion_tokens" in kwargs else token_key
                        feasible = min(kwargs.get(capacity_key, available), available)
                        retry = not context_retried and feasible >= required_output and negotiation < 6
                        logger.warning("Research context limit: role=%s candidate=%s input=%s window=%s output=%s action=%s",
                                       role, label, limit.input_tokens, limit.window, feasible, "retry" if retry else "switch")
                        last_error = exc
                        if retry:
                            kwargs[capacity_key] = feasible
                            context_retried = True
                            continue
                        break
                    if bad_request and negotiation < 6:
                        if self._adjust_options(kwargs, exc):
                            continue
                        active_proto = protocols[proto_idx]
                        thinking_rejected = active_proto is not None and is_thinking_param_error(exc)
                        if thinking_rejected and active_proto == "openai_reasoning" and kwargs.get("reasoning_effort") == "none":
                            remember_protocol(identity[0], client.model, eff_mode, active_proto, rejected=True)
                            kwargs["reasoning_effort"] = "low"
                            continue
                        if thinking_rejected:
                            remember_protocol(identity[0], client.model, eff_mode, active_proto, rejected=True)
                            proto_idx += 1
                            next_proto = protocols[proto_idx] if proto_idx < len(protocols) else None
                            kwargs = apply_thinking_kwargs(kwargs, next_proto, eff_mode, for_responses=use_responses)
                            continue
                    kind = classify_ai_error(exc)
                    # Zhipu uses 1210 for invalid API parameters without naming a field.
                    # Fall back to the next model and leave the request and shared cooldown intact.
                    if kind == ERR_FATAL and provider_code != "1210":
                        raise
                    if kind == ERR_SWITCH:
                        _mark_fail(label)
                    last_error = exc
                    reason = "HTTP 400 · API parameter error (1210)" if provider_code == "1210" else type(exc).__name__
                    self.failover_events.append({"role": role, "from": label, "reason": reason})
                    logger.warning("Research candidate failed: role=%s candidate=%s error=%s; trying next candidate",
                                   role, label, reason)
                    break
                active_proto = protocols[proto_idx] if proto_idx < len(protocols) else None
                request_mode = eff_mode
                if active_proto is None or (use_responses and active_proto != "openai_reasoning"):
                    request_mode = "default"
                elif eff_mode == "off" and (use_responses or kwargs.get("reasoning_effort") == "low"):
                    request_mode = "low"
                if eff_mode == "off" and (request_mode != "off" or info.get("has_reasoning_content")):
                    logger.warning("Research thinking off not confirmed: role=%s candidate=%s request_mode=%s",
                                   role, label, request_mode)
                if active_proto is not None and request_mode != "default":
                    ignored = request_mode == "off" and info.get("has_reasoning_content", False)
                    remember_protocol(identity[0], client.model, request_mode, active_proto, rejected=ignored)
                self.reasoning_tokens += int(info.get("reasoning_tokens") or 0)
                self._last_label_by_role[role] = label
                _mark_ok(label)
                return reply
        detail = "; context capacity: " + "; ".join(context_errors) if context_errors else ""
        raise ResearchProviderError("All configured research model candidates failed" + detail) from last_error


class EvidenceTools:
    def __init__(self, details):
        self.details = details

    def schemas(self, role):
        return self.scoped_schemas(role, {e.stock_key for e in self.details})

    def scoped_schemas(self, role, stock_keys):
        if role not in {"technical", "flow", "events"}:
            return []
        keys = sorted({e.stock_key for e in self.details if e.domain == role and e.stock_key in stock_keys})
        if not keys:
            return []
        return [{"type": "function", "function": {
            "name": f"read_{role}_details", "description": "Read complete captured source details in ONE batch. Include all required target securities in stock_keys instead of separate calls. Read-only, no new market time.",
            "parameters": {"type": "object", "properties": {"stock_keys": {
                "type": "array", "items": {"type": "string", "enum": keys}, "minItems": 1, "uniqueItems": True}},
                           "required": ["stock_keys"], "additionalProperties": False}}}]

    async def execute(self, name, arguments, *, stock_keys):
        if not isinstance(arguments, dict):
            raise ValueError("detail query arguments must be an object")
        # Accept the previous single-target shape for in-flight model responses.
        requested = arguments.get("stock_keys") if set(arguments) == {"stock_keys"} else (
            [arguments["stock_key"]] if set(arguments) == {"stock_key"} else None)
        if not isinstance(requested, list) or not requested or any(
            not isinstance(key, str) or key not in stock_keys for key in requested
        ) or len(requested) != len(set(requested)):
            raise ValueError("detail query outside research scope")
        domain = name.removeprefix("read_").removesuffix("_details")
        if name != f"read_{domain}_details" or domain not in {"technical", "flow", "events"}:
            raise ValueError("unsupported research tool")
        return [e for e in self.details if e.stock_key in requested and e.domain == domain]
