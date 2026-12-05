"""LLM subsystem: chat completions, streaming, prompt templates."""

from services.llm.llm_service import OpenAILLMClient
from services.llm.prompts import (
    FALLBACK_ANSWER,
    build_chat_messages,
    build_query_rewrite_messages,
    build_verification_messages,
)

__all__ = [
    "FALLBACK_ANSWER",
    "OpenAILLMClient",
    "build_chat_messages",
    "build_query_rewrite_messages",
    "build_verification_messages",
]
