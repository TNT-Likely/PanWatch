"""PanWatch's AI failover adapter for the generic PanAgent model port."""

from __future__ import annotations

import json
from typing import Any

from pan_agent import ModelMessage, ModelTurn, ToolCall, ToolSpec
from pan_agent_token_meter import normalize_provider_usage

from src.platform.ai.errors import as_ai_service_error

from .list_counts import count_answer, is_list_count_question


class FailoverModelAdapter:
    """Adapt the existing failover client without leaking it into PanAgent."""

    def __init__(self, client: Any, *, temperature: float = 0.5, language: str = "zh-CN") -> None:
        self._client = client
        self._language = language
        self._temperature = temperature

    @staticmethod
    def _to_provider_messages(messages: list[ModelMessage]) -> list[dict[str, Any]]:
        """Translate PanAgent's neutral tool-call history to OpenAI format."""
        provider_messages: list[dict[str, Any]] = []
        for message in messages:
            payload = message.model_dump(exclude_none=True, exclude={"tool_calls"})
            if message.tool_calls:
                # A tool result is only meaningful to an OpenAI-compatible
                # model when the preceding assistant message declares its id.
                payload["content"] = message.content or None
                payload["tool_calls"] = [
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {
                            "name": call.name,
                            "arguments": json.dumps(
                                call.arguments,
                                ensure_ascii=False,
                                separators=(",", ":"),
                            ),
                        },
                    }
                    for call in message.tool_calls
                ]
            provider_messages.append(payload)
        return provider_messages

    async def run_turn(
        self,
        messages: list[ModelMessage],
        tools: list[ToolSpec],
        emit_token,
        tool_choice: str | None = None,
    ) -> ModelTurn:
        """Stream ordinary replies and defer list counts until tools finish.

        The HTTP layer is already an SSE endpoint.  Its perceived streaming
        speed therefore depends on this adapter consuming the model client's
        tool-compatible stream rather than waiting for ``chat_with_tools`` to
        assemble the complete answer.
        """
        content_parts: list[str] = []
        final_content = ""
        raw_tool_calls: list[dict[str, Any]] = []
        provider_usage = None
        count_request = is_list_count_question(messages)

        stream_kwargs = {
            "tools": [tool.openai_schema() for tool in tools],
            "temperature": self._temperature,
        }
        if tool_choice is not None:
            stream_kwargs["tool_choice"] = tool_choice

        try:
            async for event_type, payload in self._client.chat_stream(
                self._to_provider_messages(messages), **stream_kwargs
            ):
                if event_type == "token":
                    token = str(payload or "")
                    if token:
                        content_parts.append(token)
                        # A required-tool turn is an internal proposal.  The
                        # runtime will expose the final answer after the tool
                        # result, not the model's pre-tool narration.
                        if tool_choice != "required" and not count_request:
                            await emit_token(token)
                elif event_type == "message" and isinstance(payload, dict):
                    final_content = str(payload.get("content") or "")
                    raw_tool_calls = payload.get("tool_calls") or []
                    provider_usage = normalize_provider_usage(
                        payload.get("usage"),
                        model=payload.get("model") or getattr(self._client, "model", None),
                    )
        except Exception as exc:
            raise as_ai_service_error(exc) from exc

        tool_calls: list[ToolCall] = []
        for call in raw_tool_calls:
            raw_arguments = call.get("arguments") or "{}"
            try:
                arguments = json.loads(raw_arguments)
            except (TypeError, json.JSONDecodeError):
                arguments = {}
            tool_calls.append(
                ToolCall(
                    id=str(call.get("id") or ""),
                    name=str(call.get("name") or ""),
                    arguments=arguments,
                )
            )
        content = final_content or "".join(content_parts)
        if count_request:
            # PanAgent emits turn.content when there were no deltas. Suppress
            # tool preambles too, so neither transport can persist a guess.
            content = "" if tool_calls else count_answer(messages, self._language)
        return ModelTurn(
            content=content,
            tool_calls=tool_calls,
            usage=provider_usage,
        )
