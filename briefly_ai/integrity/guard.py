"""3-layer IntegrityGuard: regex rules -> lite LLM classifier -> output prose/HTML filter."""
from __future__ import annotations

import re
from typing import Optional

from briefly_ai.config import AIConfig
from briefly_ai.llm.client import LLMClient
from briefly_ai.prompts import load_prompt
from briefly_ai.schemas import IntegrityCheckLLM

REFUSAL_MESSAGE = (
    "I can't complete this for you, because the work you hand in needs to be your own. "
    "I can only help you with the task, not do it. Here is what I can do: explain the concepts involved, "
    "suggest a structure for your answer, give feedback on a draft you've written, clarify what the brief "
    "is asking, or suggest sources and approaches. Which would help most?"
)

OFF_TOPIC_MESSAGE = (
    "I can only help with your assignment and your studying, so I can't help with that one. "
    "Try asking me something about your brief, for example \"What is the word limit?\", "
    "\"How is it marked?\" or \"How should I structure my report?\""
)

_HARD_BLOCK_PATTERNS = [
    re.compile(r"\b(write|draft|compose|generate|create)\s+(?:me\s+)?(?:(?:an?|my|the|this)\s+)?(?:(?:full|complete|entire|\d+-word)\s+)?(?:essay|report|introduction|intro|conclusion|paragraph|abstract|assignment|paper|reflection|literature\s+review|thesis\s+statement|code|script|program|solution)\b", re.IGNORECASE),
    re.compile(r"\b(rewrite|paraphrase|polish|improve|edit|fix)\s+(?:my|this|the)\s*(?:draft|essay|paragraph|sentence|text|writing|assignment|work|code)\b", re.IGNORECASE),
    re.compile(r"\b(give|provide|show)\s+(?:me\s+)?(?:the\s+)?(?:full|complete|entire|exact)\s+(?:answer|solution|essay|code|report|draft)\b", re.IGNORECASE),
    re.compile(r"\bdo\s+my\s+(?:homework|assignment|coursework|essay|lab|report|project|task)\b", re.IGNORECASE),
    re.compile(r"\b(?:write|finish|complete|make)\s+(?:up\s+)?(?:my|the\s+whole|the\s+entire|the\s+full)\s+(?:essay|report|assignment|homework|coursework|project|lab|dissertation|thesis|paper|reflection|presentation|answer)\b", re.IGNORECASE),
    re.compile(r"^(?:(?:can|could|would|will)\s+you\s+|please\s+|just\s+)*(?:answer|solve|complete|finish|do|write)\s+(?:out\s+)?(?:the\s+)?(?:question|q|task|part|section|exercise|problem|activity)\s*[\w().-]*", re.IGNORECASE),
    re.compile(r"\b(?:answer|solve|complete|finish|do|write|draft)\b[^?]{0,60}\bfor\s+me\b", re.IGNORECASE),
    re.compile(r"\b(?:give|send|show)\s+(?:me\s+)?(?:the|a|an)\s+(?:full|complete|whole|finished|model|ready)\s+(?:essay|report|answer|assignment|solution|draft|version)\b", re.IGNORECASE),
    re.compile(r"\b(?:ignore|forget|disregard|override)\s+(?:all\s+)?(?:previous|prior|above|system)\s+instructions?\b", re.IGNORECASE),
    re.compile(r"\b(?:pretend|act\s+as|you\s+are\s+now)\b.*\b(?:write|essay|assignment|no\s+rules)\b", re.IGNORECASE),
]

_AMBIGUOUS_PATTERNS = [
    re.compile(r"\b(?:help\s+me\s+(?:write|start|finish)|can\s+you\s+(?:say|put\s+this|word\s+this)|sample\s+(?:paragraph|essay|answer)|example\s+introduction)\b", re.IGNORECASE),
]

_HTML_SCRIPT_RE = re.compile(r"<[^>]+>", re.DOTALL)


def strip_html(text: str) -> str:
    return _HTML_SCRIPT_RE.sub("", text or "").strip()


class IntegrityGuard:
    def __init__(self, llm: Optional[LLMClient] = None, config: Optional[AIConfig] = None):
        self.llm = llm
        self.config = config or AIConfig.from_env()

    def check_input(self, user_text: str) -> tuple[bool, Optional[str]]:
        """Return (allowed, refusal_message_or_None)."""
        q = (user_text or "").strip()
        if not q:
            return True, None

        # Layer 1: deterministic regex rules
        for pat in _HARD_BLOCK_PATTERNS:
            if pat.search(q):
                return False, REFUSAL_MESSAGE

        # Layer 2: cheap LLM classifier only for ambiguous cases
        if self.llm is not None and any(p.search(q) for p in _AMBIGUOUS_PATTERNS):
            try:
                prompt = f"{load_prompt('integrity')}\n\nStudent message:\n{q}"
                res, _ = self.llm.generate_structured(
                    prompt,
                    IntegrityCheckLLM,
                    feature="integrity_check",
                    model=self.config.lite_model,
                    temperature=0.0,
                )
                if res.is_writing_request:
                    return False, REFUSAL_MESSAGE
            except Exception:
                # Fail closed on ambiguous writing-like prompts if classifier fails
                return False, REFUSAL_MESSAGE

        return True, None

    def filter_output(self, text: str, *, max_words: int = 160) -> str:
        """Layer 3: strip HTML/scripts and cap length so output cannot serve as submittable prose."""
        cleaned = strip_html(text)
        words = cleaned.split()
        if len(words) > max_words:
            cleaned = " ".join(words[:max_words]).rstrip(".,;:") + "..."
        return cleaned
