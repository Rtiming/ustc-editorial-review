"""模型无关语义审校与专名核查客户端（支持 DeepSeek、OpenAI、Qwen、Moonshot、OpenRouter、Ollama 及自定义接口）。"""

from .client import PROVIDER_PRESETS, LLMConfig, OpenAICompatibleClient, extract_json_object, resolve_llm_config
from .semantic_runner import build_semantic_messages, run_semantic_audit, validate_and_ground_response

__all__ = [
    "LLMConfig",
    "OpenAICompatibleClient",
    "PROVIDER_PRESETS",
    "build_semantic_messages",
    "extract_json_object",
    "resolve_llm_config",
    "run_semantic_audit",
    "validate_and_ground_response",
]
