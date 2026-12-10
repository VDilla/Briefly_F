"""Regression test for the 'I cannot find this in your documents' bug with Qwen/DeepSeek reasoning models on Groq."""
from __future__ import annotations

import types

from pydantic import BaseModel

from briefly_ai.config import AIConfig
from briefly_ai.llm.client import GroqClient, HybridLLMClient, strip_reasoning


class _Answer(BaseModel):
    answer: str


class _BadRequestError(Exception):
    status_code = 400


def _resp(content: str):
    msg = types.SimpleNamespace(content=content)
    return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)], usage=None)


class _FakeCompletions:
    """Behaves like Groq with a Qwen model: rejects reasoning_effort=none, accepts hidden, but still leaks <think>."""

    def __init__(self):
        self.calls: list[dict] = []

    def create(self, **kw):
        self.calls.append(kw)
        extra = kw.get("extra_body") or {}
        if extra.get("reasoning_effort") == "none":
            raise _BadRequestError("400 reasoning_effort 'none' is not supported for this model")
        if kw.get("response_format") and not extra:
            raise _BadRequestError("400 json mode is not supported with reasoning_format raw")
        return _resp('<think>The user wants the limit. Let me check.</think>{"answer": "2,000 words"}')


def _client() -> tuple[GroqClient, _FakeCompletions]:
    cfg = AIConfig(groq_model="qwen/qwen3.8-27b", max_retries=0)
    c = GroqClient.__new__(GroqClient)
    c.config, c.usage_hook, c._working_params = cfg, None, {}
    comp = _FakeCompletions()
    c._client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=comp))
    return c, comp


def test_strip_reasoning_closed_and_unclosed():
    assert strip_reasoning("<think>x</think> Hello") == "Hello"
    assert strip_reasoning("Answer <think>cut off mid-thought") == "Answer"
    assert strip_reasoning("") == ""


def test_qwen_json_call_negotiates_params_and_strips_think():
    c, comp = _client()
    out, _ = c.generate_structured("q", _Answer, feature="ask", model="qwen/qwen3.8-27b")
    assert out.answer == "2,000 words"
    assert comp.calls[0]["extra_body"] == {"reasoning_effort": "none"}
    assert comp.calls[1]["extra_body"] == {"reasoning_format": "hidden"}
    # The working option is remembered, so the next call goes straight to it.
    n = len(comp.calls)
    c.generate_structured("q2", _Answer, feature="ask", model="qwen/qwen3.8-27b")
    assert len(comp.calls) == n + 1 and comp.calls[-1]["extra_body"] == {"reasoning_format": "hidden"}


def test_qwen_text_call_has_no_think_text():
    c, _ = _client()
    txt, _ = c.generate_text("rewrite", feature="ask_rewrite", model="qwen/qwen3.8-27b")
    assert "<think>" not in txt and "Let me check" not in txt


def test_hybrid_falls_back_to_gemini_when_groq_fails():
    class Broken:
        def generate_structured(self, *a, **k):
            raise RuntimeError("groq down")

    class Gem:
        def __init__(self):
            self.model = "unset"

        def generate_structured(self, prompt, schema, *, feature, model=None, temperature=0.2, system=None):
            self.model = model
            return schema(answer="from gemini"), None

    gem = Gem()
    h = HybridLLMClient(groq_client=Broken(), gemini_client=gem, config=AIConfig())
    out, _ = h.generate_structured("p", _Answer, feature="ask", model="qwen/qwen3.8-27b", system="rules")
    assert out.answer == "from gemini"
    assert gem.model is None  # Gemini picks GEMINI_MODEL itself, never the Groq model id
