"""AskEngine: grounded answers about the student's own documents, with integrity and topic rules.

Flow for every message:
  1. Normalise the text (stretched words, slang, typos, emojis) - see nlp/normalize.py.
  2. Deterministic rules first (no AI call needed): requests to do the work, greetings/thanks, obvious off-topic.
  3. Build the context: the whole brief + marking guide when they fit, otherwise the best-matching chunks.
  4. One structured AI call with the system prompt (prompts/ask_system_v1.txt). The AI also classifies the
     message (brief question / study help / greeting / work request / off-topic).
  5. Validate: cited chunk ids must exist; brief answers without valid citations become "not in your documents".
  6. If the AI is unavailable, simple fact questions (word count, due date, referencing, format) are still
     answered directly from the brief text; anything else gets an honest "try again" message rather than a
     false "not in your documents".
"""
from __future__ import annotations

import re
from typing import Optional

from briefly_ai.config import AIConfig
from briefly_ai.integrity.guard import OFF_TOPIC_MESSAGE, REFUSAL_MESSAGE, IntegrityGuard
from briefly_ai.llm.client import LLMClient
from briefly_ai.nlp.extractors import (
    extract_due_date,
    extract_referencing_style,
    extract_submission_format,
    extract_word_requirements,
)
from briefly_ai.nlp.normalize import build_vocab, classify_smalltalk, normalize_message
from briefly_ai.prompts import load_prompt
from briefly_ai.rag.retriever import HybridRetriever
from briefly_ai.schemas import AskReplyLLM, AskResult, RetrievedChunk

NO_ANSWER = "I cannot find this in your documents. Your lecturer is the best person to ask."
AI_BUSY = "I couldn't check your documents just now because the AI service did not respond. Please try again in a moment."
NO_DOCS = "Add your assignment brief in Step 1 first, then I can answer questions about it."
GENERAL_SOURCE = "general study guidance (not from your brief)"

SMALLTALK_REPLIES = {
    "greeting": "Hi! I'm here to help you understand and plan this assignment. Ask me anything about your brief, "
                "for example the word limit, the deadline or how it is marked.",
    "thanks": "You're welcome! Ask me anything else about your assignment whenever you need.",
    "bye": "Good luck with your assignment! Come back any time you have a question about it.",
}

_KIND_LABELS = {
    "brief": "your assignment brief",
    "rubric": "your marking guide",
    "notes": "your class notes",
    "final": "your draft",
}
_KIND_ORDER = {"brief": 0, "rubric": 1, "notes": 2, "final": 3}

# Strong off-topic signals, used only when nothing in the message is about study or the brief.
_OFFTOPIC_RE = re.compile(
    r"\b(eat|eating|food|dinner|lunch|breakfast|recipe|cook|restaurant|pizza|burger|weather|movie|film|netflix|"
    r"series|song|music|lyrics|game|gaming|football|cricket|nba|match score|girlfriend|boyfriend|crush|date night|"
    r"dating|joke|meme|horoscope|lottery|crypto|bitcoin|stock price|shopping|buy shoes|outfit|wear today|"
    r"holiday trip|vacation|travel to)\b",
    re.I,
)
_STUDY_RE = re.compile(
    r"\b(assignment|brief|essay|report|task|question|word|words|limit|deadline|due|submit|submission|mark|marks|"
    r"grade|rubric|criteria|criterion|section|structure|plan|draft|reference|referencing|cite|citation|source|"
    r"sources|research|study|studying|exam|lecture|lecturer|module|course|topic|theory|concept|explain|analy[sz]e|"
    r"evaluate|compare|discuss|introduction|conclusion|methodology|literature|format|page|pages|feedback|project|"
    r"lab|presentation|homework|coursework|nutrition|diet|health|business|economics)\b",
    re.I,
)

_WORD_Q_RE = re.compile(r"\b(word|words|length|how long|word count|word limit)\b", re.I)
_DUE_Q_RE = re.compile(r"\b(due|deadline|hand in|hand it in|submit by|submission date|when (?:do|should|must) i submit|when is it|closing date)\b", re.I)
_REF_Q_RE = re.compile(r"\b(referenc\w*|citation|citations|cite|citing|harvard|apa|mla|ieee|chicago|bibliography)\b", re.I)
_FMT_Q_RE = re.compile(r"\b(format|file type|pdf|docx|word document|powerpoint|what file)\b", re.I)


def format_source_label(chunk: RetrievedChunk) -> str:
    base = _KIND_LABELS.get(chunk.doc_kind, "your document")
    return f"{base}, page {chunk.page}"


def _sources_label(chunks: list[RetrievedChunk]) -> str:
    seen: list[str] = []
    for c in sorted(chunks, key=lambda c: (_KIND_ORDER.get(c.doc_kind, 9), c.page)):
        lbl = format_source_label(c)
        if lbl not in seen:
            seen.append(lbl)
    return "; ".join(seen[:3])


def _fmt_n(n: int) -> str:
    return f"{n:,}"


def _evidence_chunk(chunks: list[RetrievedChunk], evidence: list[str]) -> Optional[RetrievedChunk]:
    for ev in evidence:
        probe = re.sub(r"\s+", " ", ev.strip())[:60].lower()
        for c in sorted(chunks, key=lambda c: _KIND_ORDER.get(c.doc_kind, 9)):
            if probe and probe in re.sub(r"\s+", " ", c.text).lower():
                return c
    return None


def answer_fact_question(norm_q: str, brief_text: str, chunks: list[RetrievedChunk]) -> Optional[AskResult]:
    """Directly answer word-count / due-date / referencing / format questions from the brief text.

    Returns None when the question is not one of these or the brief does not state the fact clearly.
    """
    text = brief_text or ""
    if not text.strip():
        return None
    q = norm_q.lower()

    if _WORD_Q_RE.search(q):
        req = extract_word_requirements(text)
        if not req:
            return AskResult(role="no", text="Your brief does not state a word count or word limit. "
                                              "Your lecturer is the best person to ask.", source=None)
        mn, mx, tg, tol = req["min"], req["max"], req["target"], req["tolerance_pct"]
        parts: list[str] = []
        if "minimum" in q or "at least" in q or "least" in q or re.search(r"\bmin\b", q):
            if mn:
                parts.append(f"The minimum is {_fmt_n(mn)} words.")
            elif tg and tol:
                parts.append(f"Your brief doesn't give a separate minimum. It sets {_fmt_n(tg)} words (+/- {tol}%), "
                             f"so aim for at least {_fmt_n(round(tg * (1 - tol / 100)))} words.")
            else:
                parts.append("Your brief doesn't state a minimum word count.")
                if tg or mx:
                    parts.append(f"It gives a {'word limit' if mx else 'word count'} of {_fmt_n(mx or tg)} words.")
        else:
            if mn and mx:
                parts.append(f"Your assignment should be between {_fmt_n(mn)} and {_fmt_n(mx)} words.")
            elif mx:
                parts.append(f"The maximum is {_fmt_n(mx)} words.")
                if mn:
                    parts.append(f"The minimum is {_fmt_n(mn)} words.")
            elif tg:
                parts.append(f"The word limit is {_fmt_n(tg)} words" + (f" (+/- {tol}%)." if tol else "."))
                if tol:
                    lo, hi = round(tg * (1 - tol / 100)), round(tg * (1 + tol / 100))
                    parts.append(f"That means roughly {_fmt_n(lo)} to {_fmt_n(hi)} words.")
            elif mn:
                parts.append(f"The minimum is {_fmt_n(mn)} words.")
        ch = _evidence_chunk(chunks, req["evidence"])
        return AskResult(role="bot", text=" ".join(parts), source=format_source_label(ch) if ch else "your assignment brief")

    if _DUE_Q_RE.search(q):
        disp, _iso = extract_due_date(text)
        if disp == "Not stated":
            return None
        line = _find_line(text, r"due|deadline|submi|hand[\s-]?in") or _find_line(text, re.escape(disp.split()[0]))
        ch = _evidence_chunk(chunks, [line]) if line else None
        extra = f" The brief says: \"{line}\"" if line and len(line) <= 120 else ""
        return AskResult(role="bot", text=f"Your brief gives the due date as {disp}.{extra}",
                         source=format_source_label(ch) if ch else "your assignment brief")

    if _REF_Q_RE.search(q):
        style = extract_referencing_style(text)
        if not style:
            return None
        ch = _evidence_chunk(chunks, [style])
        return AskResult(role="bot", text=f"Your brief asks for {style} referencing.",
                         source=format_source_label(ch) if ch else "your assignment brief")

    if _FMT_Q_RE.search(q):
        fmt = extract_submission_format(text)
        if not fmt:
            return None
        ch = _evidence_chunk(chunks, [fmt])
        return AskResult(role="bot", text=f"Your brief asks you to submit it as {fmt}.",
                         source=format_source_label(ch) if ch else "your assignment brief")
    return None


def _find_line(text: str, pattern: str) -> str:
    for ln in (text or "").splitlines():
        if re.search(pattern, ln, re.I) and re.search(r"\d", ln):
            return ln.strip()
    return ""


def _lexical_rank(query: str, chunks: list[RetrievedChunk], top_k: int) -> list[RetrievedChunk]:
    terms = {w for w in re.findall(r"[a-z0-9]{3,}", query.lower())}
    scored = []
    for c in chunks:
        low = c.text.lower()
        score = sum(low.count(t) for t in terms)
        scored.append((score, -_KIND_ORDER.get(c.doc_kind, 9), -c.id, c))
    scored.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
    return [x[3] for x in scored[:top_k]]


class AskEngine:
    def __init__(
        self,
        llm: Optional[LLMClient],
        retriever: Optional[HybridRetriever] = None,
        config: Optional[AIConfig] = None,
        guard: Optional[IntegrityGuard] = None,
    ):
        self.llm = llm
        self.retriever = retriever
        self.config = config or AIConfig.from_env()
        self.guard = guard or IntegrityGuard(llm=llm, config=self.config)

    # ------------------------------------------------------------------ context
    def build_context(
        self,
        *,
        user_id: str,
        assignment_id: str,
        query: str,
        all_chunks: Optional[list[RetrievedChunk]] = None,
    ) -> list[RetrievedChunk]:
        """Whole brief + marking guide when they fit the budget; otherwise the best-matching chunks.
        Notes and the student's draft are added by relevance with whatever budget is left."""
        budget = self.config.full_context_char_budget
        if all_chunks is None:
            if self.retriever is None:
                return []
            try:
                return self.retriever.retrieve(user_id=user_id, assignment_id=assignment_id, query=query,
                                               top_k=self.config.rag_top_k)
            except Exception:
                return []
        core = sorted([c for c in all_chunks if c.doc_kind in ("brief", "rubric")],
                      key=lambda c: (_KIND_ORDER[c.doc_kind], c.id))
        extra = [c for c in all_chunks if c.doc_kind not in ("brief", "rubric")]
        chosen: list[RetrievedChunk] = []
        used = 0
        if sum(len(c.text) for c in core) <= budget:
            chosen, used = list(core), sum(len(c.text) for c in core)
            pool = extra
        else:
            pool = list(all_chunks)
            first_brief = next((c for c in core if c.doc_kind == "brief"), None)
            if first_brief:  # title, deadline and word limit usually live at the top of the brief
                chosen, used = [first_brief], len(first_brief.text)
        ranked: list[RetrievedChunk] = []
        if pool:
            if self.retriever is not None:
                try:
                    ids = {c.id for c in pool}
                    hits = self.retriever.retrieve(user_id=user_id, assignment_id=assignment_id, query=query,
                                                   top_k=max(self.config.rag_top_k, 8))
                    ranked = [c for c in hits if c.id in ids]
                except Exception:
                    ranked = []
            rest = [c for c in _lexical_rank(query, pool, len(pool)) if c.id not in {r.id for r in ranked}]
            ranked += rest
        for c in ranked:
            if c.id in {x.id for x in chosen}:
                continue
            if used + len(c.text) > budget:
                continue
            chosen.append(c)
            used += len(c.text)
        return sorted(chosen, key=lambda c: (_KIND_ORDER.get(c.doc_kind, 9), c.id))

    # ------------------------------------------------------------------ main entry
    def answer(
        self,
        *,
        user_id: str,
        assignment_id: str,
        question: str,
        chat_history: Optional[list[dict]] = None,
        doc_kind: Optional[str] = None,
        full_context_docs: Optional[list[RetrievedChunk]] = None,
        mode_override: Optional[str] = None,
        brief_text: str = "",
        all_chunks: Optional[list[RetrievedChunk]] = None,
    ) -> AskResult:
        raw = (question or "").strip()
        vocab = build_vocab([brief_text] + [c.text for c in (all_chunks or full_context_docs or [])[:40]])
        norm = normalize_message(raw, vocab) or raw.lower()

        # 1. Integrity: never do the work for them (checked on both the raw and normalised text).
        for variant in (norm, raw):
            allowed, refusal = self.guard.check_input(variant)
            if not allowed:
                return AskResult(role="no", text=refusal or REFUSAL_MESSAGE, source=None, rewritten_query=norm)

        # 2. Small talk needs no documents and no AI call.
        small = classify_smalltalk(norm)
        if small:
            return AskResult(role="bot", text=SMALLTALK_REPLIES[small], source=None, rewritten_query=norm)

        # 3. Obvious off-topic questions.
        if _OFFTOPIC_RE.search(norm) and not _STUDY_RE.search(norm):
            return AskResult(role="no", text=OFF_TOPIC_MESSAGE, source=None, rewritten_query=norm)

        # 4. Context.
        prev_q = next((m.get("text", "") for m in reversed(chat_history or []) if m.get("role") == "me"), "")
        retrieval_q = f"{norm} {normalize_message(prev_q, vocab)}".strip() if len(norm.split()) <= 3 else norm
        if full_context_docs is not None and (mode_override or "").lower() == "full_context":
            chunks = list(full_context_docs)
        else:
            chunks = self.build_context(user_id=user_id, assignment_id=assignment_id, query=retrieval_q,
                                        all_chunks=all_chunks if all_chunks is not None else full_context_docs)
            if doc_kind:
                chunks = [c for c in chunks if c.doc_kind == doc_kind]

        fact = answer_fact_question(norm, brief_text, chunks)

        if not chunks and not brief_text.strip():
            return AskResult(role="no", text=NO_DOCS, source=None, rewritten_query=norm)

        if self.llm is None:
            if fact:
                return fact.model_copy(update={"rewritten_query": norm})
            return AskResult(role="no", text=NO_ANSWER if chunks else NO_DOCS, source=None, rewritten_query=norm)

        # 5. One grounded AI call.
        chunk_map = {c.id: c for c in chunks}
        docs = "\n\n".join(f"[Chunk {c.id} | {format_source_label(c)}]\n{c.text}" for c in chunks)
        hints = self._hints(brief_text)
        hist = "\n".join(
            f"{'Student' if m.get('role') == 'me' else 'Briefly'}: {str(m.get('text', ''))[:300]}"
            for m in (chat_history or [])[-6:] if m.get("text")
        )
        prompt = (
            f"<CHAT>\n{hist or '(no earlier messages)'}\n</CHAT>\n\n"
            f"<HINTS>\n{hints or '(none)'}\n</HINTS>\n\n"
            f"<DOCUMENTS>\n{docs or '(no documents uploaded)'}\n</DOCUMENTS>\n\n"
            f"Student's message (as typed): {raw}\n"
            f"Student's message (cleaned): {norm}\n"
            f"Question: {norm}"
        )
        try:
            res, _ = self.llm.generate_structured(
                prompt,
                AskReplyLLM,
                feature="ask",
                model=self.config.main_model,
                temperature=0.1,
                system=load_prompt("ask_system"),
            )
        except Exception:
            if fact:
                return fact.model_copy(update={"rewritten_query": norm})
            return AskResult(role="no", text=AI_BUSY, source=None, rewritten_query=norm)

        valid = [cid for cid in res.used_chunk_ids if cid in chunk_map]
        used_chunks = [chunk_map[c] for c in valid]
        answer = self.guard.filter_output(res.answer or "", max_words=170)
        conf = max(0.0, min(1.0, float(res.confidence or 0.0)))

        if res.category == "work_request":
            return AskResult(role="no", text=REFUSAL_MESSAGE, source=None, rewritten_query=norm, confidence=conf)
        if res.category == "off_topic":
            return AskResult(role="no", text=OFF_TOPIC_MESSAGE, source=None, rewritten_query=norm, confidence=conf)
        if res.category == "greeting":
            return AskResult(role="bot", text=answer or SMALLTALK_REPLIES["greeting"], source=None,
                             rewritten_query=norm, confidence=conf)
        if res.category == "study_help":
            if not answer:
                return AskResult(role="no", text=AI_BUSY, source=None, rewritten_query=norm)
            src = _sources_label(used_chunks) if used_chunks else GENERAL_SOURCE
            return AskResult(role="bot", text=answer, source=src, used_chunk_ids=valid, confidence=conf,
                             rewritten_query=norm)

        # brief_question
        if res.answerable and valid and answer:
            return AskResult(role="bot", text=self.guard.filter_output(answer, max_words=130),
                             source=_sources_label(used_chunks), used_chunk_ids=valid, confidence=conf,
                             rewritten_query=norm)
        if fact and fact.role == "bot":
            # The AI missed a fact that the brief states explicitly; the extractor found the exact line.
            return fact.model_copy(update={"rewritten_query": norm})
        if not res.answerable and valid and answer:
            return AskResult(role="no", text=self.guard.filter_output(answer, max_words=80),
                             source=_sources_label(used_chunks), used_chunk_ids=valid, confidence=conf,
                             rewritten_query=norm)
        return AskResult(role="no", text=NO_ANSWER, source=None, rewritten_query=norm, confidence=conf)

    @staticmethod
    def _hints(brief_text: str) -> str:
        """Facts found by exact pattern matching, given to the AI as a cross-check (it must still read the text)."""
        if not brief_text:
            return ""
        out: list[str] = []
        wr = extract_word_requirements(brief_text)
        if wr:
            out.append(f"Word-count line(s) found in the brief: {' | '.join(wr['evidence'][:2])}")
        due, _ = extract_due_date(brief_text)
        if due != "Not stated":
            out.append(f"Due date found in the brief: {due}")
        ref = extract_referencing_style(brief_text)
        if ref:
            out.append(f"Referencing style mentioned: {ref}")
        return "\n".join(out)
