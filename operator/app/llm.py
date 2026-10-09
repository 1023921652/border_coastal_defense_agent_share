"""LLM 调用封装：AsyncOpenAI 单例 + JSON 结构化输出。

三层防御（算子是跨系统 HTTP 边界，输出必须可机器消费）：
1. 网络层：超时 llm_timeout_sec + 网络类错误重试 1 次（指数退避）
2. 解析层：markdown 围栏剥离 + json.loads
3. 校验层：pydantic schema 校验，失败把错误信息拼进消息重问 LLM 一次

三层全过才返回；最终失败抛 OperatorLLMError（端点统一转 502）。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import TypeVar

from openai import (
    APIConnectionError,
    APIError,
    APITimeoutError,
    AsyncOpenAI,
    BadRequestError,
    RateLimitError,
)
from pydantic import BaseModel, ValidationError

from app.config import settings

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

_client: AsyncOpenAI | None = None

# markdown 围栏剥离：```json {...} ``` → {...}
_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$")

# 网络类可重试错误（4xx 语义错误重试无意义，直接抛）
_RETRYABLE = (APIConnectionError, APITimeoutError, RateLimitError, APIError)

# 端点不支持 response_format=json_object 时进程内永久降级（只付一次失败代价）
_json_mode_enabled = True


class OperatorLLMError(Exception):
    """LLM 调用最终失败（网络 / 解析 / 校验）"""


def init_llm_client() -> None:
    """lifespan 启动期构建单例 client（缺 key 直接抛，让服务起不来而不是静默失败）。"""
    global _client
    if not settings.llm_api_key:
        raise RuntimeError("OPERATOR_LLM_API_KEY 未配置：请在 operator/.env 填入 LLM key")
    if _client is None:
        _client = AsyncOpenAI(
            api_key=settings.llm_api_key,
            base_url=settings.llm_base_url,
            timeout=settings.llm_timeout_sec,
            max_retries=0,  # 重试策略自己控制（见 _chat_with_retry）
        )


async def close_llm_client() -> None:
    global _client
    if _client is not None:
        await _client.close()
        _client = None


def _client_or_raise() -> AsyncOpenAI:
    if _client is None:
        raise OperatorLLMError("LLM client 未初始化（lifespan 未执行）")
    return _client


def _extract_json(raw: str) -> dict:
    s = _FENCE_RE.sub("", raw.strip())
    return json.loads(s)


async def _chat_once(system: str, user: str, json_mode: bool) -> str:
    kwargs: dict = {}
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}
    resp = await _client_or_raise().chat.completions.create(
        model=settings.llm_model,
        temperature=settings.llm_temperature,
        max_tokens=settings.llm_max_tokens,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        **kwargs,
    )
    content = resp.choices[0].message.content or ""
    if not content.strip():
        # 混合推理模型思考耗尽 max_tokens 时 content 为空（finish_reason=length），
        # 重试无意义，直接抛带诊断信息的错误
        raise OperatorLLMError(
            f"LLM 返回空 content（finish_reason={resp.choices[0].finish_reason}，"
            f"疑似 max_tokens={settings.llm_max_tokens} 被思考耗尽）"
        )
    return content


async def _chat_with_retry(system: str, user: str) -> str:
    """网络层重试：可重试错误最多 2 次尝试（首次 + 重试 1 次），退避 1s。

    BadRequestError 且疑似 response_format 不支持 → 关闭 json_mode 降级重试。
    """
    global _json_mode_enabled
    err: Exception | None = None
    for attempt in range(2):
        try:
            return await _chat_once(system, user, _json_mode_enabled)
        except BadRequestError as e:
            msg = str(e)
            if _json_mode_enabled and ("response_format" in msg or "json" in msg.lower()):
                logger.warning("端点疑似不支持 response_format=json_object，降级为纯 prompt 约束：%s", msg)
                _json_mode_enabled = False
                continue
            raise OperatorLLMError(f"LLM 请求被拒绝（400）：{msg}") from e
        except _RETRYABLE as e:
            err = e
            logger.warning("LLM 调用失败（第 %d 次）：%r", attempt + 1, e)
            if attempt == 0:
                await asyncio.sleep(1.0)
    raise OperatorLLMError(f"LLM 调用重试后仍失败：{err!r}") from err


async def chat_json(*, system: str, user: str, schema: type[T]) -> T:
    """结构化输出：system 约定 JSON 格式，输出经解析 + pydantic 校验。

    校验/解析失败时把错误拼进消息重问 LLM 一次（比盲目重试命中率高）。
    """
    prompt = user
    last_err: Exception | None = None
    for attempt in range(2):
        raw = await _chat_with_retry(system, prompt)
        try:
            data = _extract_json(raw)
            return schema.model_validate(data)
        except (json.JSONDecodeError, ValidationError) as e:
            last_err = e
            logger.warning(
                "LLM 输出未通过校验（第 %d 次）：%s；原文=%.200s", attempt + 1, e, raw
            )
            prompt = (
                f"{user}\n\n"
                f"你上一次的输出未通过 schema 校验，错误：{e}\n"
                f"请严格只输出一个符合约定字段的 JSON 对象，禁止任何其他文字或 markdown 围栏。"
            )
    raise OperatorLLMError(f"LLM 结构化输出两次未通过校验：{last_err}") from last_err
