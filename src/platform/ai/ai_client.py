import base64
import logging
from pathlib import Path

import httpx
from pan_agent_token_meter import normalize_provider_usage

from src.platform.ai.reasoning import (
    apply_thinking_kwargs,
    candidate_protocols,
    extract_reasoning_info,
    is_thinking_param_error,
    remember_protocol,
    resolve_thinking_mode,
)
from src.platform.observability import otel

logger = logging.getLogger(__name__)


class AIClient:
    """OpenAI 协议兼容的 AI 客户端"""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str = "",
        proxy: str = "",
        *,
        proxy_mode: str = "inherit",
        model_type: str = "chat",
        thinking_mode: str = "default",
        thinking_protocol: str = "auto",
        request_timeout_seconds: int | None = None,
    ):
        from openai import AsyncOpenAI

        kwargs = {
            "base_url": base_url,
            "api_key": api_key,
        }
        mode_norm = proxy_mode if proxy_mode in ("inherit", "direct", "proxy") else "inherit"
        if mode_norm == "direct":
            kwargs["http_client"] = httpx.AsyncClient(trust_env=False)
        elif mode_norm == "proxy" and (proxy or "").strip():
            kwargs["http_client"] = httpx.AsyncClient(proxy=proxy.strip(), trust_env=False)
        self.client = AsyncOpenAI(**kwargs)
        # 保留原始配置作为实例属性,供需要桥接到第三方 LLM 框架的 agent 使用
        # (e.g. TradingAgents 需要 base_url+api_key 重新构造 langchain 的 LLM)
        self.base_url = base_url
        self.api_key = api_key
        self.model = model
        self.proxy_mode = mode_norm
        self.model_type = model_type or "chat"
        self.thinking_mode = thinking_mode or "default"
        self.thinking_protocol = thinking_protocol or "auto"
        self.request_timeout_seconds = request_timeout_seconds
        self.total_tokens_used = 0
        self.last_usage = None
        self.last_reasoning_info = {"reasoning_tokens": 0, "reasoning_chars": 0, "has_reasoning_content": False}
        self.last_thinking_protocol: str | None = None
        self.last_requested_thinking_mode: str | None = None

    async def _create_completion(self, create_kwargs: dict, *, thinking_override: str | None = None):
        from openai import BadRequestError

        mode = resolve_thinking_mode(self.thinking_mode, thinking_override)
        protocols = candidate_protocols(self.base_url, self.model, mode, self.thinking_protocol)
        for proto in protocols:
            req = apply_thinking_kwargs(create_kwargs, proto, mode)
            try:
                return await self.client.chat.completions.create(**req), proto, mode if proto else "default"
            except BadRequestError as exc:
                if proto == "openai_reasoning" and req.get("reasoning_effort") == "none" and is_thinking_param_error(exc):
                    try:
                        req_low = {**req, "reasoning_effort": "low"}
                        response = await self.client.chat.completions.create(**req_low)
                        remember_protocol(self.base_url, self.model, mode, proto, rejected=True)
                        return response, proto, "low"
                    except BadRequestError as exc2:
                        exc = exc2
                if proto is not None and is_thinking_param_error(exc):
                    remember_protocol(self.base_url, self.model, mode, proto, rejected=True)
                    continue
                raise
        return await self.client.chat.completions.create(**create_kwargs), None, "default"

    def _record_thinking_result(self, proto: str | None, mode: str, info: dict) -> None:
        self.last_reasoning_info = info
        self.last_thinking_protocol = proto
        self.last_requested_thinking_mode = mode
        if mode != "default" and proto is not None:
            ignored = mode == "off" and info.get("has_reasoning_content", False)
            remember_protocol(self.base_url, self.model, mode, proto, rejected=ignored)

    async def chat(
        self,
        system_prompt: str,
        user_content: str,
        images: list[str] | None = None,
        temperature: float | None = 0.4,
    ) -> str:
        """
        调用 LLM 获取文本回复。

        Args:
            system_prompt: 系统提示词
            user_content: 用户输入内容
            images: 图片路径列表（用于多模态，可选）
            temperature: 生成温度
        """
        messages = [
            {"role": "system", "content": system_prompt},
        ]

        # 构建 user message
        if images:
            content_parts = [{"type": "text", "text": user_content}]
            for img_path in images:
                img_data = self._encode_image(img_path)
                if img_data:
                    content_parts.append({
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{img_data}"}
                    })
            messages.append({"role": "user", "content": content_parts})
        else:
            messages.append({"role": "user", "content": user_content})

        try:
            create_kwargs = {"model": self.model, "messages": messages}
            if temperature is not None:
                create_kwargs["temperature"] = temperature
            # OTel gen_ai span(默认关闭时为 no-op);token 用量在拿到 usage 后回填。
            with otel.llm_span(self.model, operation="chat") as _span:
                response, proto, mode = await self._create_completion(create_kwargs)
                # 记录 token 用量
                if response.usage:
                    self.last_usage = normalize_provider_usage(response.usage, model=self.model)
                    self.total_tokens_used += response.usage.total_tokens
                    _span.set_response(
                        model=getattr(response, "model", None) or self.model,
                        input_tokens=response.usage.prompt_tokens,
                        output_tokens=response.usage.completion_tokens,
                    )
                    logger.debug(
                        f"Token usage: {response.usage.prompt_tokens} + "
                        f"{response.usage.completion_tokens} = {response.usage.total_tokens}"
                    )
                self._record_thinking_result(
                    proto, mode, extract_reasoning_info(response.choices[0].message, response.usage)
                )

            return response.choices[0].message.content or ""

        except Exception as e:
            logger.error(f"AI 调用失败: {e}")
            raise

    async def chat_multi(
        self,
        messages: list[dict],
        temperature: float | None = 0.4,
        max_tokens: int | None = None,
    ) -> str:
        """
        多轮对话：传入完整 messages 列表。

        Args:
            messages: [{"role": "system"/"user"/"assistant", "content": "..."}]
            temperature: 生成温度；传 None 时不下发该参数
                （用于 failover 对"参数不兼容"错误的摘参重试）
        """
        try:
            create_kwargs: dict = {"model": self.model, "messages": messages}
            if temperature is not None:
                create_kwargs["temperature"] = temperature
            if max_tokens is not None:
                create_kwargs["max_tokens"] = max_tokens
            with otel.llm_span(self.model, operation="chat") as _span:
                response, proto, mode = await self._create_completion(create_kwargs)
                if response.usage:
                    self.last_usage = normalize_provider_usage(response.usage, model=self.model)
                    self.total_tokens_used += response.usage.total_tokens
                    _span.set_response(
                        model=getattr(response, "model", None) or self.model,
                        input_tokens=response.usage.prompt_tokens,
                        output_tokens=response.usage.completion_tokens,
                    )
                    logger.debug(
                        f"Token usage: {response.usage.prompt_tokens} + "
                        f"{response.usage.completion_tokens} = {response.usage.total_tokens}"
                    )
                self._record_thinking_result(
                    proto, mode, extract_reasoning_info(response.choices[0].message, response.usage)
                )
            return response.choices[0].message.content or ""
        except Exception as e:
            logger.error(f"AI 多轮对话调用失败: {e}")
            raise

    async def chat_with_tools(
        self,
        messages: list[dict],
        tools: list[dict],
        temperature: float | None = 0.4,
    ):
        """带 tool use 的对话调用，返回原始 message 对象。

        temperature 传 None 时不下发该参数（供 failover 摘参重试）。
        """
        try:
            create_kwargs: dict = {
                "model": self.model,
                "messages": messages,
                "tools": tools,
            }
            if temperature is not None:
                create_kwargs["temperature"] = temperature
            with otel.llm_span(self.model, operation="chat") as _span:
                response, proto, mode = await self._create_completion(create_kwargs)
                if response.usage:
                    self.last_usage = normalize_provider_usage(response.usage, model=self.model)
                    self.total_tokens_used += response.usage.total_tokens
                    _span.set_response(
                        model=getattr(response, "model", None) or self.model,
                        input_tokens=response.usage.prompt_tokens,
                        output_tokens=response.usage.completion_tokens,
                    )
                self._record_thinking_result(
                    proto, mode, extract_reasoning_info(response.choices[0].message, response.usage)
                )
            return response.choices[0].message
        except Exception as e:
            logger.error(f"AI tool use 调用失败: {e}")
            raise

    async def chat_stream(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        temperature: float | None = 0.4,
        tool_choice: str | None = None,
    ):
        """流式对话通道（stream=True），支持可选 tool use。

        异步生成器，产出二元组事件：
        - ("token", str)：增量文本片段，边生成边产出；
        - ("message", dict)：流结束后产出一次完整消息，
          形如 {"content": 全量文本, "tool_calls": [{"id", "name", "arguments"}, ...]}，
          无工具调用时 tool_calls 为空列表。

        调用方（如 chat SSE 端点）根据 tool_calls 是否为空决定继续工具循环还是结束。
        """
        create_kwargs: dict = {
            "model": self.model,
            "messages": messages,
            "stream": True,
        }
        if temperature is not None:
            create_kwargs["temperature"] = temperature
        if tools:
            create_kwargs["tools"] = tools
        if tool_choice is not None:
            create_kwargs["tool_choice"] = tool_choice
        # OpenAI-compatible providers that support streaming usage return a
        # final usage-only chunk. Providers that reject this optional field
        # are retried without it below.
        create_kwargs["stream_options"] = {"include_usage": True}

        try:
            stream, proto, mode = await self._create_completion(create_kwargs)
        except Exception as e:
            message = str(e).lower()
            unsupported_stream_options = any(
                marker in message
                for marker in ("stream_options", "unsupported parameter", "unknown parameter")
            )
            if "stream_options" in create_kwargs and unsupported_stream_options:
                create_kwargs.pop("stream_options")
                try:
                    stream, proto, mode = await self._create_completion(create_kwargs)
                except Exception:
                    logger.error(f"AI 流式调用失败: {e}")
                    raise
            else:
                logger.error(f"AI 流式调用失败: {e}")
                raise

        content_parts: list[str] = []
        # OpenAI 流式协议下 tool_calls 按 index 分片下发（arguments 逐段拼接）
        tool_calls_acc: dict[int, dict] = {}
        provider_usage = None
        raw_usage = None
        reasoning_chars = 0

        async for chunk in stream:
            # 部分兼容服务会在末尾单发一个只含 usage 的 chunk
            usage = getattr(chunk, "usage", None)
            if usage:
                raw_usage = usage
                self.total_tokens_used += usage.total_tokens
                provider_usage = normalize_provider_usage(usage, model=self.model)
                self.last_usage = provider_usage
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if delta is None:
                continue
            r_chunk = getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None)
            if not r_chunk and isinstance(getattr(delta, "model_extra", None), dict):
                r_chunk = delta.model_extra.get("reasoning_content") or delta.model_extra.get("reasoning")
            if isinstance(r_chunk, str) and r_chunk:
                reasoning_chars += len(r_chunk)
            if delta.content:
                content_parts.append(delta.content)
                yield ("token", delta.content)
            for tc in delta.tool_calls or []:
                acc = tool_calls_acc.setdefault(
                    tc.index, {"id": "", "name": "", "arguments": ""}
                )
                if tc.id:
                    acc["id"] = tc.id
                if tc.function:
                    if tc.function.name:
                        acc["name"] = tc.function.name
                    if tc.function.arguments:
                        acc["arguments"] += tc.function.arguments

        self._record_thinking_result(
            proto, mode, extract_reasoning_info(None, raw_usage, streamed_reasoning_chars=reasoning_chars)
        )

        yield (
            "message",
            {
                "content": "".join(content_parts),
                "tool_calls": [tool_calls_acc[i] for i in sorted(tool_calls_acc)],
                "usage": provider_usage.model_dump(mode="json") if provider_usage else None,
            },
        )

    async def list_models(self) -> list[str]:
        """通过 OpenAI 兼容的 /v1/models 拉取可用模型 id 列表。"""
        resp = await self.client.models.list()
        return sorted(m.id for m in resp.data)

    def _encode_image(self, image_path: str) -> str | None:
        """将图片文件编码为 base64"""
        path = Path(image_path)
        if not path.exists():
            logger.warning(f"图片不存在: {image_path}")
            return None
        with open(path, "rb") as f:
            return base64.b64encode(f.read()).decode("utf-8")
