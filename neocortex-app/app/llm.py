"""Model layer. One place that knows which endpoint and model are in use, so swapping to a
self-hosted model later is a config change. NVIDIA_API_KEY selects NVIDIA's API catalog, otherwise Gemini is used."""
from __future__ import annotations

from agents import ModelSettings, OpenAIChatCompletionsModel
from openai import AsyncOpenAI

from contextlib import contextmanager

from .config import EVAL_MODEL_ACTIVE, settings


@contextmanager
def for_evals():
    """Everything started inside uses the evals' NVIDIA Nemotron model, including tasks and threads it creates."""
    token = EVAL_MODEL_ACTIVE.set(True)
    try:
        yield
    finally:
        EVAL_MODEL_ACTIVE.reset(token)


def model_name() -> str:
    return settings.active_model if settings.llm_mode == "live" else "scripted-demo-model"


def make_model() -> OpenAIChatCompletionsModel:
    if settings.llm_mode == "live":
        client = AsyncOpenAI(base_url=settings.active_base_url, api_key=settings.active_api_key,
                             timeout=120, max_retries=2)
        name = settings.active_model
    else:
        client = AsyncOpenAI(base_url=f"http://127.0.0.1:{settings.port}/fake-llm/v1", api_key="demo",
                             timeout=60, max_retries=0)
        name = "scripted-demo-model"
    return OpenAIChatCompletionsModel(model=name, openai_client=client)


def make_settings(max_tokens: int = 4096, think: bool = False) -> ModelSettings:
    """think: let the model reason first, for work where quality matters more than speed."""
    extra, body = {}, None
    if settings.llm_mode == "live" and settings.active_provider == "gemini" and settings.reasoning_effort:
        extra["reasoning_effort"] = settings.reasoning_effort
    elif settings.llm_mode == "live" and settings.active_provider == "nvidia" and not think \
            and settings.reasoning_effort in ("low", "none", ""):
        # Nemotron thinks by default: several times slower, and its structured answers then often fail to parse.
        body = {"chat_template_kwargs": {"enable_thinking": False}}
    return ModelSettings(max_tokens=max_tokens, extra_args=extra or None, extra_body=body, parallel_tool_calls=False)
