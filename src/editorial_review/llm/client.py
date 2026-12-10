"""零第三方依赖的 OpenAI 兼容 HTTP 客户端（原生适配 DeepSeek、Qwen、Kimi、OpenAI、Ollama）。"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

PROVIDER_PRESETS: dict[str, dict[str, Any]] = {
    "deepseek": {
        "base_url": "https://api.deepseek.com/v1",
        "default_model": "deepseek-chat",
        "api_key_env": "DEEPSEEK_API_KEY",
    },
    "openai": {
        "base_url": "https://api.openai.com/v1",
        "default_model": "gpt-4.1-mini",
        "api_key_env": "OPENAI_API_KEY",
    },
    "qwen": {
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "default_model": "qwen-plus",
        "api_key_env": "DASHSCOPE_API_KEY",
    },
    "moonshot": {
        "base_url": "https://api.moonshot.cn/v1",
        "default_model": "moonshot-v1-32k",
        "api_key_env": "MOONSHOT_API_KEY",
    },
    "openrouter": {
        "base_url": "https://openrouter.ai/api/v1",
        "default_model": "deepseek/deepseek-chat",
        "api_key_env": "OPENROUTER_API_KEY",
    },
    "ollama": {
        "base_url": "http://127.0.0.1:11434/v1",
        "default_model": "qwen2.5:14b",
        "api_key_env": None,
    },
    "custom": {
        "base_url": "",
        "default_model": "",
        "api_key_env": "OPENAI_API_KEY",
    },
}

_THINK_TAG = re.compile(r"<think>[\s\S]*?</think>", re.IGNORECASE)
_CODE_FENCE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)


@dataclass
class LLMConfig:
    """外部大模型调用配置（不存储明文密钥）。"""

    provider: str
    model: str
    base_url: str
    api_key_env: str | None = None
    timeout_sec: float = 120.0
    temperature: float = 0.1
    max_tokens: int = 4096
    max_retries: int = 2


def resolve_llm_config(
    provider: str,
    *,
    model: str | None = None,
    base_url: str | None = None,
    api_key_env: str | None = None,
    timeout_sec: float = 120.0,
    temperature: float = 0.1,
    max_tokens: int = 4096,
) -> LLMConfig:
    name = (provider or "").strip().lower()
    if name not in PROVIDER_PRESETS:
        supported = ", ".join(sorted(PROVIDER_PRESETS))
        raise ValueError(f"不支持的模型提供商 {provider!r}（可选：{supported}）")
    preset = PROVIDER_PRESETS[name]
    resolved_url = (base_url or os.environ.get("EDITORIAL_LLM_BASE_URL") or preset["base_url"]).strip()
    resolved_model = (model or os.environ.get("EDITORIAL_LLM_MODEL") or preset["default_model"]).strip()
    resolved_env = api_key_env if api_key_env is not None else preset["api_key_env"]
    if not resolved_url:
        raise ValueError(f"提供商 {name} 必须提供 --llm-base-url 或环境变量 EDITORIAL_LLM_BASE_URL")
    if not resolved_model:
        raise ValueError(f"提供商 {name} 必须提供 --llm-model 或环境变量 EDITORIAL_LLM_MODEL")
    return LLMConfig(
        provider=name,
        model=resolved_model,
        base_url=resolved_url,
        api_key_env=resolved_env,
        timeout_sec=timeout_sec,
        temperature=temperature,
        max_tokens=max_tokens,
    )


def _is_reasoning_model(model: str) -> bool:
    low = model.lower()
    return any(tag in low for tag in ("reasoner", "deepseek-r1", "/r1", "o1-", "o3-", "o4-")) or low in {
        "o1",
        "o3",
        "o4",
    }


def extract_json_object(text: str) -> dict[str, Any]:
    """容错解析模型返回的 JSON 对象：自动剥离 DeepSeek-R1 等推理模型的 <think> 与 Markdown 代码块。"""
    cleaned = _THINK_TAG.sub("", str(text or "")).strip()
    if not cleaned:
        raise ValueError("模型返回内容为空，无法解析 JSON")

    candidates = [cleaned]
    for m in _CODE_FENCE.finditer(cleaned):
        inner = m.group(1).strip()
        if inner:
            candidates.insert(0, inner)

    for cand in candidates:
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass

    # 兜底提取最外层平衡花括号片段
    start = cleaned.find("{")
    while start != -1:
        depth = 0
        in_str = False
        esc = False
        for idx in range(start, len(cleaned)):
            ch = cleaned[idx]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            else:
                if ch == '"':
                    in_str = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        snippet = cleaned[start : idx + 1]
                        try:
                            obj = json.loads(snippet)
                            if isinstance(obj, dict):
                                return obj
                        except ValueError:
                            break
        start = cleaned.find("{", start + 1)

    raise ValueError("未能从模型输出中提取合法的 JSON 对象")


class OpenAICompatibleClient:
    """OpenAI Chat Completions 兼容调用器（不依赖 openai SDK）。"""

    def __init__(self, config: LLMConfig, *, api_key: str | None = None) -> None:
        self.config = config
        self._explicit_key = api_key

    def _resolve_api_key(self) -> str:
        if self._explicit_key is not None:
            return self._explicit_key
        if not self.config.api_key_env:
            return ""
        val = os.environ.get(self.config.api_key_env, "").strip()
        if not val:
            raise RuntimeError(
                f"未检测到环境变量 {self.config.api_key_env}；请先设置对应密钥后再调用 {self.config.provider} 模型"
            )
        return val

    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        json_mode: bool = True,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | None = None,
    ) -> dict[str, Any]:
        api_key = self._resolve_api_key()
        endpoint = self.config.base_url.rstrip("/")
        if not endpoint.endswith("/chat/completions"):
            endpoint = f"{endpoint}/chat/completions"

        reasoning = _is_reasoning_model(self.config.model)
        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": messages,
            "max_tokens": self.config.max_tokens,
        }
        if not reasoning:
            payload["temperature"] = self.config.temperature
            if tools:
                payload["tools"] = tools
                payload["tool_choice"] = tool_choice or "auto"
            elif json_mode:
                payload["response_format"] = {"type": "json_object"}

        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "ustc-editorial-review/2.0",
        }
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        last_err: Exception | None = None
        tried_no_json_mode = False
        tried_no_tools = False
        for attempt in range(self.config.max_retries + 1):
            req = Request(
                endpoint,
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            try:
                with urlopen(req, timeout=self.config.timeout_sec) as resp:
                    raw_body = resp.read().decode("utf-8", errors="replace")
                data = json.loads(raw_body)
                choices = data.get("choices") or []
                if not choices:
                    raise RuntimeError("模型接口返回缺少 choices 字段")
                msg = choices[0].get("message") or {}
                return {
                    "content": msg.get("content") or "",
                    "reasoning_content": msg.get("reasoning_content") or "",
                    "tool_calls": msg.get("tool_calls") or [],
                    "model": data.get("model") or self.config.model,
                    "usage": data.get("usage") or {},
                }
            except HTTPError as exc:
                body_snippet = ""
                try:
                    body_snippet = exc.read().decode("utf-8", errors="replace")[:300]
                except OSError:
                    pass
                # 某些兼容端点或推理模型不支持 response_format / tools，遇 400 自动降级重试一次
                if exc.code == 400 and "response_format" in payload and not tried_no_json_mode:
                    payload.pop("response_format", None)
                    tried_no_json_mode = True
                    continue
                if exc.code == 400 and "tools" in payload and not tried_no_tools:
                    payload.pop("tools", None)
                    payload.pop("tool_choice", None)
                    tried_no_tools = True
                    continue
                if exc.code in (429, 500, 502, 503, 504) and attempt < self.config.max_retries:
                    time.sleep(1.5 * (attempt + 1))
                    last_err = exc
                    continue
                raise RuntimeError(
                    f"模型接口 HTTP {exc.code}（provider={self.config.provider}, model={self.config.model}）：{body_snippet}"
                ) from exc
            except (URLError, TimeoutError, OSError) as exc:
                last_err = exc
                if attempt < self.config.max_retries:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise RuntimeError(
                    f"模型接口连接失败（provider={self.config.provider}, model={self.config.model}）：{exc}"
                ) from exc
        raise RuntimeError(f"模型调用失败：{last_err}")
