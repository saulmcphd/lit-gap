"""Provider-agnostic LLM layer.

The analysis code talks to one of three back ends, chosen with LLM_PROVIDER
(anthropic | openai | gemini). Claude uses the native Anthropic SDK; OpenAI and
Google Gemini both go through the OpenAI SDK — OpenAI directly, Gemini via its
OpenAI-compatible endpoint — so there is a single, well-tested non-Anthropic path.

Two entry points, both returning schema-constrained JSON as text:
  - complete_json(): a full structured-JSON completion (query gen, full-text mining)
  - stream_json():   the same, but yields text deltas as they arrive (gap analysis,
                     so the UI can show progress on the multi-minute call)

Model choice is cost-driven: economy_model() runs the two cheap/easy steps,
premium_model() runs the judgment-heavy gap analysis. Override either in .env with
LITGAP_FAST_MODEL / LITGAP_MODEL.
"""

from __future__ import annotations

import json  # noqa: F401  (kept for callers importing json helpers via this module)
import os
from dataclasses import dataclass
from typing import AsyncIterator

from .models import PipelineError

GEMINI_OPENAI_BASE = "https://generativelanguage.googleapis.com/v1beta/openai/"

# Cost-conscious defaults per provider: economy = query gen + full-text mining
# (cheap, easy); premium = the gap analysis (judgment-heavy). Prices change often —
# see .env.example for current picks. Any of these can be overridden in .env.
_DEFAULTS = {
    "anthropic": {"economy": "claude-haiku-4-5", "premium": "claude-sonnet-5"},
    "openai":    {"economy": "gpt-5.4-mini",      "premium": "gpt-5.6-luna"},
    "gemini":    {"economy": "gemini-2.5-flash-lite", "premium": "gemini-2.5-pro"},
}

_AUTH_HELP = {
    "anthropic": ("Could not authenticate with the Anthropic API. Add ANTHROPIC_API_KEY to .env "
                  "(sk-ant-… — https://platform.claude.com/settings/keys) or run `ant auth login`, "
                  "then restart the server."),
    "openai": ("Could not authenticate with OpenAI. Add OPENAI_API_KEY to .env "
               "(sk-… — https://platform.openai.com/api-keys), then restart the server."),
    "gemini": ("Could not authenticate with Google Gemini. Add GEMINI_API_KEY to .env "
               "(https://aistudio.google.com/apikey), then restart the server."),
}


def provider() -> str:
    p = (os.getenv("LLM_PROVIDER") or "anthropic").strip().lower()
    if p not in _DEFAULTS:
        raise PipelineError(
            f"Unknown LLM_PROVIDER '{p}'. Set it to one of: anthropic, openai, gemini.")
    return p


def premium_model() -> str:
    """Model for the gap analysis (step 3)."""
    return os.getenv("LITGAP_MODEL") or _DEFAULTS[provider()]["premium"]


def economy_model() -> str:
    """Model for query generation + full-text mining (steps 1–2)."""
    return os.getenv("LITGAP_FAST_MODEL") or _DEFAULTS[provider()]["economy"]


@dataclass
class Completion:
    text: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    stop: str = "end"      # "end" | "length" (hit max tokens) | "refusal"


# --------------------------------------------------------------- public API

async def stream_json(*, system: str, user: str, schema: dict, model: str,
                      max_tokens: int) -> AsyncIterator[dict]:
    """Yield {"type": "delta", "text": str} as output streams, then a single
    {"type": "done", "completion": Completion}. Raises PipelineError on failure."""
    p = provider()
    gen = (_anthropic_stream(system, user, schema, model, max_tokens) if p == "anthropic"
           else _openai_stream(p, system, user, schema, model, max_tokens))
    async for event in gen:
        yield event


async def complete_json(*, system: str, user: str, schema: dict, model: str,
                        max_tokens: int) -> Completion:
    """A structured-JSON completion, non-streaming from the caller's point of view."""
    comp = Completion()
    async for event in stream_json(system=system, user=user, schema=schema,
                                   model=model, max_tokens=max_tokens):
        if event["type"] == "done":
            comp = event["completion"]
    return comp


# --------------------------------------------------------------- Anthropic (native)

_anthropic_client = None


def _get_anthropic():
    global _anthropic_client
    if _anthropic_client is None:
        try:
            from anthropic import AsyncAnthropic
        except ImportError:
            raise PipelineError("The 'anthropic' package is not installed. Run: pip install anthropic")
        _anthropic_client = AsyncAnthropic()
    return _anthropic_client


def _anthropic_thinking(model: str) -> dict:
    # Adaptive thinking where supported; Haiku doesn't accept it.
    return {} if "haiku" in model.lower() else {"thinking": {"type": "adaptive"}}


async def _anthropic_stream(system, user, schema, model, max_tokens) -> AsyncIterator[dict]:
    import anthropic
    comp = Completion()
    parts: list[str] = []
    try:
        client = _get_anthropic()
        async with client.messages.stream(
            model=model,
            max_tokens=max_tokens,
            system=system,
            output_config={"format": {"type": "json_schema", "schema": schema}},
            messages=[{"role": "user", "content": user}],
            **_anthropic_thinking(model),
        ) as stream:
            async for event in stream:
                if event.type == "content_block_delta" and event.delta.type == "text_delta":
                    parts.append(event.delta.text)
                    yield {"type": "delta", "text": event.delta.text}
            final = await stream.get_final_message()
    except (anthropic.AuthenticationError, TypeError):
        # The SDK raises TypeError when it finds no credentials at all.
        raise PipelineError(_AUTH_HELP["anthropic"])
    except anthropic.RateLimitError:
        raise PipelineError("Anthropic API rate limit hit. Wait a minute and try again.")
    except anthropic.APIConnectionError:
        raise PipelineError("Could not reach the Anthropic API. Check your internet connection.")
    except anthropic.APIStatusError as e:
        raise PipelineError(f"Anthropic API error ({e.status_code}). Try again.")

    if final.stop_reason == "refusal":
        comp.stop = "refusal"
    elif final.stop_reason == "max_tokens":
        comp.stop = "length"
    # Prefer the SDK's assembled text (covers anything the delta capture missed).
    comp.text = "".join(b.text for b in final.content if b.type == "text") or "".join(parts)
    comp.input_tokens = final.usage.input_tokens
    comp.output_tokens = final.usage.output_tokens
    yield {"type": "done", "completion": comp}


# ------------------------------------------------- OpenAI + Gemini (OpenAI SDK)

_openai_clients: dict[str, object] = {}


def _get_openai(p: str):
    if p not in _openai_clients:
        try:
            from openai import AsyncOpenAI
        except ImportError:
            raise PipelineError("The 'openai' package is not installed. Run: pip install openai")
        if p == "gemini":
            _openai_clients[p] = AsyncOpenAI(api_key=os.getenv("GEMINI_API_KEY"),
                                             base_url=GEMINI_OPENAI_BASE)
        else:
            _openai_clients[p] = AsyncOpenAI(api_key=os.getenv("OPENAI_API_KEY"))
    return _openai_clients[p]


async def _openai_stream(p, system, user, schema, model, max_tokens) -> AsyncIterator[dict]:
    import openai
    comp = Completion()
    parts: list[str] = []
    # OpenAI enforces the schema in strict mode; Gemini's compat layer is best-effort,
    # so we don't send strict there (it still follows the schema, and the JSON is parsed
    # defensively downstream).
    request = {
        "model": model,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "response_format": {"type": "json_schema", "json_schema": {
            "name": "result", "schema": schema, "strict": p == "openai"}},
        "stream": True,
    }
    if p == "openai":
        # Newer OpenAI models require max_completion_tokens (not max_tokens) and
        # accept stream usage. Gemini's compat layer speaks the older max_tokens.
        request["max_completion_tokens"] = max_tokens
        request["stream_options"] = {"include_usage": True}
    else:
        request["max_tokens"] = max_tokens

    label = "OpenAI" if p == "openai" else "Gemini"
    try:
        stream = await _get_openai(p).chat.completions.create(**request)
        async for chunk in stream:
            if getattr(chunk, "usage", None):
                comp.input_tokens = chunk.usage.prompt_tokens or 0
                comp.output_tokens = chunk.usage.completion_tokens or 0
            for choice in (chunk.choices or []):
                if choice.delta and choice.delta.content:
                    parts.append(choice.delta.content)
                    yield {"type": "delta", "text": choice.delta.content}
                if choice.finish_reason == "length":
                    comp.stop = "length"
                elif choice.finish_reason == "content_filter":
                    comp.stop = "refusal"
    except openai.AuthenticationError:
        raise PipelineError(_AUTH_HELP[p])
    except openai.RateLimitError:
        raise PipelineError(f"{label} rate limit hit. Wait a minute and try again.")
    except openai.APIConnectionError:
        raise PipelineError(f"Could not reach the {label} API. Check your internet connection.")
    except openai.APIStatusError as e:
        raise PipelineError(f"{label} API error ({e.status_code}). Check the model name in .env "
                            "and your account access, then try again.")

    comp.text = "".join(parts)
    yield {"type": "done", "completion": comp}
