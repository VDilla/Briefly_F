"""Planner v2: brief-specific tasks, scheduled onto the student's real available days.

Two clearly separated steps:
  1. analyse_brief(): what the assignment actually asks for - its parts/sections, word counts, mark weights,
     named topics/theories, deliverables. Uses the AI when available (result cached per brief), otherwise a
     rule-based reading of headings, numbered tasks and the marking criteria.
  2. schedule(): pure arithmetic, no AI. Estimates hours from length and difficulty, gives more time to harder
     parts and to parts worth more marks, then places every task on a real date using only the days and hours
     the student said they have. Short deadlines get a compressed plan; long ones are spread out with buffer days.
     If the time is not enough, it says so and suggests what to prioritise.
"""
from __future__ import annotations

import math
import re
from datetime import date, timedelta
from typing import Literal, Optional

from pydantic import BaseModel, Field

from briefly_ai.config import AIConfig
from briefly_ai.integrity.guard import strip_html
from briefly_ai.llm.client import LLMClient
from briefly_ai.nlp.extractors import (
    extract_due_date,
    extract_headings,
    extract_referencing_style,
    extract_submission_format,
    extract_word_requirements,
)
from briefly_ai.pii import redact_pii
from briefly_ai.prompts import content_cache_key, load_prompt
from briefly_ai.schemas import AssignmentPlan, PlanStage

DIFFICULTIES = ("Easy", "Medium", "Hard")
_LEGACY_SIZE = {"Small": "Easy", "Medium": "Medium", "Big": "Hard"}
_HOURS_PER_1000 = {"Easy": 7.0, "Medium": 10.0, "Hard": 14.0}
_PHASE_SHARES = {
    "Easy":   {"research": 0.20, "outline": 0.10, "draft": 0.44, "review": 0.15, "refs": 0.06},
    "Medium": {"research": 0.24, "outline": 0.10, "draft": 0.40, "review": 0.14, "refs": 0.06},
    "Hard":   {"research": 0.28, "outline": 0.11, "draft": 0.36, "review": 0.13, "refs": 0.06},
}
_PART_DIFF = {"low": 0.85, "medium": 1.0, "high": 1.3}
_DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
PHASES = [
    ("research", "Research"),
    ("outline", "Outline"),
    ("draft", "Draft"),
    ("review", "Review and edit"),
    ("refs", "Referencing"),
    ("buffer", "Final buffer"),
]


# ---------------------------------------------------------------------- brief breakdown schema
class BriefPartLLM(BaseModel):
    name: str
    words: int
    marks: int
    difficulty: Literal["low", "medium", "high"]
    research_focus: str
    what_to_do: str


class BriefBreakdownLLM(BaseModel):
    assignment_type: str
    deliverables: list[str]
    total_words: int
    parts: list[BriefPartLLM]
    topics: list[str]
    research_items: list[str]


class BriefPart(BaseModel):
    name: str
    words: int = 0
    marks: float = 0.0
    difficulty: str = "medium"
    research_focus: str = ""
    what_to_do: str = ""


class BriefBreakdown(BaseModel):
    assignment_type: str = "report"
    deliverables: list[str] = Field(default_factory=list)
    total_words: int = 0
    word_tolerance_pct: Optional[int] = None
    parts: list[BriefPart] = Field(default_factory=list)
    topics: list[str] = Field(default_factory=list)
    research_items: list[str] = Field(default_factory=list)
    referencing_style: Optional[str] = None
    submission_format: Optional[str] = None
    due_iso: Optional[str] = None
    source: str = "rules"  # "ai" | "rules"


# ---------------------------------------------------------------------- helpers
def normalise_difficulty(value: str) -> str:
    v = (value or "Medium").strip().capitalize()
    return _LEGACY_SIZE.get(v, v if v in DIFFICULTIES else "Medium")


def _clean(s: str, n: int = 140) -> str:
    s = re.sub(r"\s+", " ", strip_html(s or "")).strip(" -:;,.")
    return s[:n].rstrip() + ("…" if len(s) > n else "")


def _fmt(d: date) -> str:
    return f"{d.day} {d:%b}"


def _sim(a: str, b: str) -> float:
    wa = set(re.findall(r"[a-z]{3,}", a.lower()))
    wb = set(re.findall(r"[a-z]{3,}", b.lower()))
    return len(wa & wb) / max(1, min(len(wa), len(wb)))


_LIST_INCLUDE_RE = re.compile(r"\b(?:include|including|must contain|should contain|consist of|structure[d]?(?: as)?)\b:?\s+(.{10,260}?)(?:\.|\n|$)", re.I)
_TASK_LINE_RE = re.compile(r"^\s*(?:(?:task|part|question|section|q)\s*\d+[a-z]?|\d+[.)]|[a-z][.)])\s*[:.\-–)]?\s*(.{4,140})$", re.I | re.M)
_PAREN_WORDS_RE = re.compile(r"\((?:approx\.?\s*|about\s*|c\.\s*)?(\d{2,5})\s*words?\)", re.I)
_PAREN_MARKS_RE = re.compile(r"\(?(\d{1,3})\s*(?:%|marks?)\)?", re.I)
_TOPIC_RE = re.compile(
    r"((?:[A-Z][\w'’-]+\s+){0,4}(?:theory|theories|model|framework|matrix|analysis|approach|approaches|principle|"
    r"principles|act|regulation|case study|concept))\b",
)
_GENERIC_SECTIONS = {
    "report": [("Introduction", 0.10), ("Main analysis", 0.35), ("Discussion", 0.30), ("Recommendations", 0.12), ("Conclusion", 0.13)],
    "essay": [("Introduction", 0.10), ("First main argument", 0.27), ("Second main argument", 0.27), ("Counter-argument", 0.21), ("Conclusion", 0.15)],
}


_SECTION_WORDS = re.compile(
    r"^(?:the\s+)?(introduction|intro|conclusions?|summary|executive summary|abstract|background|literature review|"
    r"methodology|methods?|results|findings|discussion|analysis|recommendations?|limitations|evaluation|reflection|"
    r"references?|reference list|bibliography|appendix|appendices|context|overview|rationale|"
    r"conclusion and recommendations|discussion and analysis|aims and objectives|research questions?)$",
    re.I,
)
_NO_RESEARCH_RE = re.compile(r"^(?:task\s*\d+[a-z]?:\s*)?(?:introduction|intro|conclusions?|summary|executive summary|abstract|reflection|references?|reference list|bibliography|appendix|appendices|conclusion and recommendations)\b", re.I)
_FRAMEWORKS_RE = re.compile(
    r"\b(Porter'?s?\s+(?:Five|5)\s+Forces|Porter'?s?\s+Generic\s+Strateg(?:y|ies)|Porter'?s?\s+Value\s+Chain|SWOT|PESTLE|PESTEL|"
    r"PEST|VRIO|Ansoff(?:\s+Matrix)?|BCG\s+Matrix|McKinsey\s+7-?S|Balanced\s+Scorecard|Triple\s+Bottom\s+Line|"
    r"Maslow'?s?\s+Hierarchy(?:\s+of\s+Needs)?|Hofstede'?s?\s+(?:Cultural\s+)?Dimensions|Kotter'?s?\s+8-?Step\s+Model|"
    r"Lewin'?s?\s+Change\s+Model|Gibbs'?\s+Reflective\s+Cycle|Kolb'?s?\s+(?:Learning\s+)?Cycle|Resource-Based\s+View|"
    r"Stakeholder\s+Theory|Agency\s+Theory|Marketing\s+Mix|4Ps|7Ps|CAGE\s+Framework|Diamond\s+Model|Blue\s+Ocean\s+Strategy)\b",
    re.I,
)
_NUM_WORDS = {2: "two", 3: "three", 4: "four", 5: "five", 6: "six"}


def _is_section_noun(name: str) -> bool:
    n = re.sub(r"\s+section$", "", (name or "").strip(" :-.").lower())
    return bool(_SECTION_WORDS.match(n)) or (len(n.split()) <= 3 and not re.match(
        r"(?:apply|analy[sz]e|evaluate|compare|discuss|explain|describe|critically|assess|identify|design|develop|"
        r"create|produce|write|reflect|justify|examine|investigate|propose|recommend|outline|summari[sz]e|"
        r"calculate|implement|build|present|review)\b", n))


def rule_based_breakdown(brief_text: str, criteria: Optional[list[dict]] = None, assignment_type: str = "") -> BriefBreakdown:
    """Read the brief without AI: word rules, numbered tasks/headings, 'include X, Y and Z' lists, criteria."""
    text = brief_text or ""
    wr = extract_word_requirements(text) or {}
    total = wr.get("target") or wr.get("max") or wr.get("min") or 0
    atype = (assignment_type or ("essay" if re.search(r"\bessay\b", text[:800], re.I) else "report")).lower()

    parts: list[BriefPart] = []
    seen: set[str] = set()

    def add(name: str, words: int = 0, marks: float = 0.0):
        nm = _clean(name, 110)
        key = nm.lower()
        if len(nm) < 3 or key in seen or re.search(r"due|deadline|word limit|word count|submission|referenc|contact|lecturer|module code", key):
            return
        seen.add(key)
        parts.append(BriefPart(name=nm, words=words, marks=marks))

    for m in _TASK_LINE_RE.finditer(text):
        line = m.group(0)
        words = _PAREN_WORDS_RE.search(line)
        marks = _PAREN_MARKS_RE.search(_PAREN_WORDS_RE.sub("", line))
        label = re.match(r"\s*((?:task|part|question|section|q)\s*\d+[a-z]?)", line, re.I)
        name = _PAREN_WORDS_RE.sub("", m.group(1))
        name = _PAREN_MARKS_RE.sub("", name) if marks else name
        if label and not _is_section_noun(name):
            name = f"{label.group(1).strip().capitalize()}: {name.strip(' :-')}"
        add(name, int(words.group(1)) if words else 0, float(marks.group(1)) if marks else 0.0)

    if len(parts) < 2:
        for h in extract_headings(text):
            add(h)
    if len(parts) < 2:
        m = _LIST_INCLUDE_RE.search(text)
        if m:
            for item in re.split(r",\s*|\s+and\s+|;\s*", m.group(1)):
                item = re.sub(r"^(?:an?|the|two|three)\s+", "", item.strip(), flags=re.I)
                if 3 <= len(item) <= 60:
                    add(item[:1].upper() + item[1:])
    if len(parts) < 2 and criteria:
        for c in criteria:
            add(c.get("name", ""), 0, float(c.get("weight") or 0))
    if len(parts) < 2:
        parts = [BriefPart(name=n, words=round((total or 1500) * sh)) for n, sh in _GENERIC_SECTIONS["essay" if atype == "essay" else "report"]]

    topics: list[str] = []
    for m in _FRAMEWORKS_RE.finditer(text):
        t = _clean(m.group(1), 60)
        if t.lower() not in {x.lower() for x in topics}:
            topics.append(t)
    for m in _TOPIC_RE.finditer(text):
        t = _clean(m.group(1), 60)
        if len(t.split()) >= 2 and not any(t.lower() in x.lower() or x.lower() in t.lower() for x in topics):
            topics.append(t)
    deliverables = []
    fmt = extract_submission_format(text)
    for kw, label in (("presentation", "Presentation"), ("slides", "Slides"), ("poster", "Poster"), ("video", "Video"),
                      ("code", "Code"), ("appendix", "Appendix"), ("reflection", "Reflection"), ("portfolio", "Portfolio")):
        if re.search(rf"\b{kw}\b", text, re.I):
            deliverables.append(label)
    due_disp, due_iso = extract_due_date(text)
    return BriefBreakdown(
        assignment_type=atype, deliverables=deliverables, total_words=int(total or 0),
        word_tolerance_pct=wr.get("tolerance_pct"), parts=parts[:10], topics=topics[:8], research_items=[],
        referencing_style=extract_referencing_style(text), submission_format=fmt, due_iso=due_iso, source="rules",
    )


def _attach_marks(parts: list[BriefPart], criteria: Optional[list[dict]]) -> None:
    """Give each part the weight of the marking criterion it matches best (when the brief itself has no marks)."""
    if not criteria or any(p.marks for p in parts):
        return
    for p in parts:
        best = max(criteria, key=lambda c: _sim(p.name, c.get("name", "")), default=None)
        if best and _sim(p.name, best.get("name", "")) >= 0.5:
            p.marks = float(best.get("weight") or 0)


# ---------------------------------------------------------------------- availability
def available_days(today: date, due: date, days: list[int], hours: float, unit: str) -> list[tuple[date, float]]:
    """Working days from today up to the day before the due date, each with the hours the student has."""
    days = sorted({d for d in (days or []) if 0 <= d <= 6}) or list(range(7))
    per_day = hours if unit == "day" else hours / len(days)
    out = []
    d = today
    while d < due:
        if d.weekday() in days:
            out.append((d, round(per_day, 2)))
        d += timedelta(days=1)
    if not out and today <= due:  # due today/tomorrow with no listed day left: use what remains
        out.append((today, round(per_day, 2)))
    return out


# ---------------------------------------------------------------------- planner
class Planner:
    def __init__(self, llm: Optional[LLMClient] = None, config: Optional[AIConfig] = None):
        self.llm = llm
        self.config = config or AIConfig.from_env()

    def cache_key(self, brief_text: str, criteria: Optional[list[dict]] = None) -> str:
        crit = "|".join(f"{c.get('name')}:{c.get('weight')}" for c in (criteria or []))
        return content_cache_key(redact_pii(brief_text or "") + "\n#crit:" + crit, "planner", self.config.main_model)

    def analyse_brief(self, brief_text: str, *, criteria: Optional[list[dict]] = None, assignment_type: str = "") -> BriefBreakdown:
        rules = rule_based_breakdown(brief_text, criteria, assignment_type)
        if self.llm is None or not (brief_text or "").strip():
            _attach_marks(rules.parts, criteria)
            return rules
        crit_txt = "\n".join(f"- {c.get('name')} ({c.get('weight')}%)" for c in (criteria or [])) or "(none extracted yet)"
        prompt = (
            f"Marking criteria already extracted:\n{crit_txt}\n\n"
            f"<DOCUMENT_DATA>\n{redact_pii(brief_text)[:10000]}\n</DOCUMENT_DATA>"
        )
        try:
            out, _ = self.llm.generate_structured(
                prompt, BriefBreakdownLLM, feature="plan_breakdown", model=self.config.main_model,
                temperature=0.1, system=load_prompt("planner_breakdown"),
            )
        except Exception:
            _attach_marks(rules.parts, criteria)
            return rules
        parts = [
            BriefPart(name=_clean(p.name, 110), words=max(0, int(p.words or 0)), marks=max(0.0, float(p.marks or 0)),
                      difficulty=p.difficulty if p.difficulty in _PART_DIFF else "medium",
                      research_focus=_clean(p.research_focus, 160), what_to_do=_clean(p.what_to_do, 180))
            for p in out.parts if _clean(p.name, 110)
        ][:10]
        if len(parts) < 1:
            _attach_marks(rules.parts, criteria)
            return rules
        bd = rules.model_copy(update={
            "assignment_type": _clean(out.assignment_type, 30).lower() or rules.assignment_type,
            "deliverables": [_clean(d, 80) for d in out.deliverables if _clean(d, 80)][:6] or rules.deliverables,
            # the exact word rule from the brief text wins over the AI's number
            "total_words": rules.total_words or max(0, int(out.total_words or 0)),
            "parts": parts,
            "topics": [_clean(t, 60) for t in out.topics if _clean(t, 60)][:8] or rules.topics,
            "research_items": [_clean(r, 160) for r in out.research_items if _clean(r, 160)][:6],
            "source": "ai",
        })
        _attach_marks(bd.parts, criteria)
        return bd

    # ------------------------------------------------------------------ scheduling
    def schedule(
        self,
        bd: BriefBreakdown,
        *,
        assignment_name: str,
        due_iso: str,
        difficulty: str,
        hours: float,
        hours_unit: str = "week",
        days: Optional[list[int]] = None,
        job: str = "",
        today: Optional[date] = None,
        previous: Optional[dict] = None,
    ) -> dict:
        start = today or date.today()
        diff = normalise_difficulty(difficulty)
        unit = "day" if hours_unit == "day" else "week"
        days = sorted({int(d) for d in (days if days is not None else list(range(7))) if 0 <= int(d) <= 6}) or list(range(7))

        due: Optional[date] = None
        for cand in (due_iso, bd.due_iso):
            try:
                due = date.fromisoformat(cand) if cand else None
            except ValueError:
                due = None
            if due:
                break
        if due is None:
            due = start + timedelta(days=28)
        if due < start:
            due = start
        days_left = (due - start).days
        mode = "compressed" if days_left <= 9 else "spread" if days_left >= 28 else "standard"

        if not hours or hours <= 0:
            hours = 2.0 if unit == "day" else 8.0
        slots = available_days(start, due, days, float(hours), unit)
        capacity = round(sum(h for _, h in slots), 1)

        # ---- 1. how much work
        words = bd.total_words or (1500 if bd.assignment_type == "essay" else 2000)
        need = max(4.0, words / 1000.0 * _HOURS_PER_1000[diff])
        extra_deliv = [d for d in bd.deliverables if re.search(r"presentation|slides|poster|video|code|portfolio", d, re.I)]
        need += 3.0 * len(extra_deliv)
        need = round(min(150.0, need), 1)

        # ---- 2. buffer before the deadline
        if len(slots) <= 1:
            buffer_slots: list[tuple[date, float]] = []
        elif mode == "compressed":
            buffer_slots = slots[-1:]
        elif mode == "standard":
            buffer_slots = slots[-2:]
        else:
            n = max(3, round(len(slots) * 0.15))
            buffer_slots = slots[-n:]
        work_slots = slots[: len(slots) - len(buffer_slots)]
        work_cap = sum(h for _, h in work_slots)
        buffer_hours = round(min(sum(h for _, h in buffer_slots), max(1.0, need * 0.1)), 1) if buffer_slots else 0.0

        # ---- 3. tasks (hours before any scaling)
        tasks = self._make_tasks(bd, diff, need, words, due, assignment_name)

        # ---- 4. fit to time
        warning: Optional[str] = None
        priorities: list[str] = []
        total_task_h = sum(t["hours"] for t in tasks)
        if work_cap <= 0:
            work_cap = capacity
            work_slots, buffer_slots, buffer_hours = slots, [], 0.0
        if total_task_h > work_cap + 0.01:
            short = round(total_task_h + buffer_hours - capacity, 1)
            per_wk = math.ceil((total_task_h + buffer_hours) / max(1.0, len(slots)) * len(days)) if slots else 0
            warning = (
                f"Not enough time: this {diff.lower()} assignment needs about {round(total_task_h + buffer_hours)} hours, "
                f"but you have about {round(capacity)} hours before {_fmt(due)} (short by about {max(1, round(short))} h). "
                + (f"You would need about {per_wk} hours a week on your chosen days, or more study days." if unit == "week"
                   else f"You would need about {math.ceil((total_task_h + buffer_hours) / max(1, len(slots)))} hours a day, or more study days.")
            )
            tasks = self._scale_by_priority(tasks, work_cap)
            ranked = sorted([t for t in tasks if t["phase"] == "draft"], key=lambda t: -(t.get("marks") or 0))
            if ranked:
                priorities.append("Write the parts worth the most marks first: " + ", ".join(
                    f"{t['part']}" + (f" ({t['marks']:g}%)" if t.get("marks") else "") for t in ranked[:3]) + ".")
            priorities += [
                "Keep research to the essential sources the brief names; skip extra reading.",
                "Make a quick bullet outline instead of a detailed plan.",
                "Leave detailed polishing for last; first make sure every required part exists.",
                "If you can, ask your lecturer early about an extension.",
            ]

        # ---- 5. place tasks on dates (paced so a long deadline is spread out, a short one is dense)
        total_task_h = sum(t["hours"] for t in tasks)
        pace = min(1.0, total_task_h / work_cap) if work_cap else 1.0
        day_queue = [[d, round(h * pace, 2)] for d, h in work_slots]
        qi = 0
        for t in tasks:
            remaining = t["hours"]
            t_start: Optional[date] = None
            t_end: Optional[date] = None
            while remaining > 0.01 and qi < len(day_queue):
                d, free = day_queue[qi]
                if free <= 0.01:
                    qi += 1
                    continue
                take = min(free, remaining)
                day_queue[qi][1] = round(free - take, 2)
                remaining = round(remaining - take, 2)
                t_start = t_start or d
                t_end = d
                if day_queue[qi][1] <= 0.01:
                    qi += 1
            if remaining > 0.01:  # could not be placed: never pretend those hours exist
                t["hours"] = round(max(0.0, t["hours"] - remaining), 1)
                t["short_by"] = round(remaining, 1)
            last = work_slots[-1][0] if work_slots else start
            t["start"] = (t_start or last).isoformat()
            t["end"] = (t_end or t_start or last).isoformat()
            t["date"] = t["start"]

        if buffer_slots:
            b0, b1 = buffer_slots[0][0], buffer_slots[-1][0]
            fmt = bd.submission_format or "the required format"
            tasks.append(dict(
                id="buffer-1", phase="buffer", part="", marks=0, hours=buffer_hours,
                title=f"Final buffer: proofread once more and submit as {fmt}",
                detail=f"Kept free on purpose for anything that runs late. Submit before {_fmt(due)}; don't leave it to the last hour.",
                start=b0.isoformat(), end=b1.isoformat(), date=b0.isoformat(),
            ))

        # ---- 6. keep ticks from the previous plan (same task id and title)
        prev_done = {(t.get("id"), t.get("title")) for t in (previous or {}).get("tasks", []) if t.get("done")}
        prev_done_ids = {i for i, _ in prev_done}
        prev_titles = {t.get("id"): t.get("title") for t in (previous or {}).get("tasks", [])}
        for t in tasks:
            t["done"] = (t["id"], t["title"]) in prev_done or (t["id"] in prev_done_ids and prev_titles.get(t["id"]) == t["title"])

        # ---- 7. summaries used by the UI, PDF, calendar and notifications
        milestones = []
        for key, label in PHASES:
            ph = [t for t in tasks if t["phase"] == key]
            if not ph:
                continue
            milestones.append(dict(key=key, name=label, start=min(t["start"] for t in ph), end=max(t["end"] for t in ph),
                                   hours=round(sum(t["hours"] for t in ph), 1)))
        total_h = round(sum(t["hours"] for t in tasks), 1)
        stages = self._stages(milestones, tasks, total_h, bd)
        sections = self._sections(bd, words)
        span = max(1, (due - start).days)
        bars = []
        for ms in milestones:
            l = (date.fromisoformat(ms["start"]) - start).days / span * 100
            r = ((date.fromisoformat(ms["end"]) - start).days + 1) / span * 100
            bars.append([max(0, min(99, round(l))), max(1, min(100, round(r)) - max(0, min(99, round(l))))])

        weeks = max(1.0, days_left / 7.0)
        return dict(
            version=2,
            job=job or f"Complete {assignment_name}",
            total_hours=max(1, round(need)),            # honest estimate of the work itself
            scheduled_hours=round(total_h, 1),          # what fits in the calendar (incl. buffer)
            needed_hours=round(need + buffer_hours, 1),
            available_hours=capacity,
            hours_per_week_needed=math.ceil(total_h / weeks),
            start_date=start.isoformat(),
            due=due.isoformat(),
            days_left=days_left,
            mode=mode,
            difficulty=diff,
            inputs=dict(due=due.isoformat(), difficulty=diff, hours=hours, hours_unit=unit, days=days),
            tasks=tasks,
            milestones=milestones,
            bars=bars,
            stages=stages,
            sections=sections,
            infeasible_warning=warning,
            priorities=priorities,
            brief=dict(
                words=words, word_tolerance_pct=bd.word_tolerance_pct, parts=[p.model_dump() for p in bd.parts],
                topics=bd.topics, deliverables=bd.deliverables, referencing_style=bd.referencing_style,
                submission_format=bd.submission_format, source=bd.source,
            ),
            note=(previous or {}).get("note", ""),
            note_ts=(previous or {}).get("note_ts", 0),
        )

    # ------------------------------------------------------------------ task generation
    def _make_tasks(self, bd: BriefBreakdown, diff: str, need: float, words: int, due: date, name: str) -> list[dict]:
        shares = dict(_PHASE_SHARES[diff])
        parts = bd.parts or [BriefPart(name="Main body", words=words)]
        n = len(parts)
        # Part weights: share of words + share of marks, times how hard the part is.
        w_known = sum(p.words for p in parts)
        m_known = sum(p.marks for p in parts)
        weights = []
        for p in parts:
            ws = (p.words / w_known) if w_known else 1 / n
            ms = (p.marks / m_known) if m_known else ws
            weights.append((0.5 * ws + 0.5 * ms) * _PART_DIFF.get(p.difficulty, 1.0))
        tw = sum(weights) or 1.0
        weights = [w / tw for w in weights]
        # Word targets for parts that have none: split the remaining words by weight.
        missing = [i for i, p in enumerate(parts) if not p.words]
        rest = max(0, words - w_known)
        if missing:
            mw = sum(weights[i] for i in missing) or 1.0
            for i in missing:
                parts[i] = parts[i].model_copy(update={"words": max(50, int(round(rest * weights[i] / mw / 10.0) * 10))})

        tasks: list[dict] = []

        def add(phase: str, title: str, detail: str, hours: float, part: str = "", marks: float = 0.0):
            tasks.append(dict(id=f"{phase}-{sum(1 for t in tasks if t['phase'] == phase) + 1}", phase=phase,
                              title=title, detail=detail, hours=round(max(0.5, hours), 1), part=part, marks=marks))

        # Research
        r_h = need * shares["research"]
        items = list(bd.research_items)
        if bd.topics and not items:
            t = bd.topics[:4]
            if len(t) == 1:
                items.append(f"Research {t[0]}, which the brief names, and how it applies to your topic")
            else:
                items.append(f"Research the {_NUM_WORDS.get(len(t), len(t))} frameworks/theories named in the brief: "
                             + ", ".join(t[:-1]) + " and " + t[-1])
        hi = sorted(range(n), key=lambda i: -weights[i])
        for i in hi:
            if len(items) >= 4:
                break
            p = parts[i]
            if _NO_RESEARCH_RE.match(p.name):
                continue
            if p.research_focus:
                items.append(f"Research for {p.name}: {p.research_focus}")
            else:
                items.append(f"Find evidence and sources for {p.name}")
        items = [re.sub(r"\s{2,}", " ", x) for x in items[:4]]
        src_n = max(4, min(12, round(words / 300)))
        for j, it in enumerate(items):
            share = 0.4 if j == 0 and len(items) > 1 else (0.6 / max(1, len(items) - 1) if len(items) > 1 else 1.0)
            add("research", it[:1].upper() + it[1:], f"Aim for about {src_n} good academic sources overall. Note the page numbers "
                f"and the full reference as you go{(' (' + bd.referencing_style + ')') if bd.referencing_style else ''}.",
                r_h * share)

        # Outline
        sec_list = ", ".join(f"{p.name} (~{p.words} words)" for p in parts[:6])
        add("outline", f"Outline the {bd.assignment_type}: one main point per section",
            f"Plan these sections with word targets: {sec_list}. Under each, list the evidence you'll use.",
            need * shares["outline"])

        # Drafting, ordered as in the brief, harder / higher-mark parts get more hours
        d_h = need * shares["draft"]
        for p, w in zip(parts, weights):
            marks_txt = f", worth {p.marks:g}%" if p.marks else ""
            diff_txt = " This is one of the harder parts, so it has extra time." if p.difficulty == "high" else ""
            detail = (p.what_to_do + "." if p.what_to_do and not p.what_to_do.endswith(".") else p.what_to_do) or \
                f"Write the {p.name.lower()} in your own words using the evidence from your notes."
            title = (f"Draft the {re.sub(r'(?i)\s+section$', '', p.name)} section" if _is_section_noun(p.name)
                     else f"Draft {p.name}")
            add("draft", f"{title} (approx. {p.words} words{marks_txt})", detail + diff_txt, d_h * w,
                part=p.name, marks=p.marks)

        # Review and editing
        rv_h = need * shares["review"]
        top = sorted([p for p in parts if p.marks], key=lambda p: -p.marks)[:3]
        crit_txt = ", ".join(f"{p.name} ({p.marks:g}%)" for p in top) if top else "each marking criterion"
        add("review", "Check the draft against the marking criteria",
            f"Go through {crit_txt} and the brief's requirements one by one; fix anything missing.", rv_h * 0.55)
        tol = f" (+/- {bd.word_tolerance_pct}%)" if bd.word_tolerance_pct else ""
        add("review", f"Edit for clarity and fit the {words:,}-word target{tol}",
            "Read it aloud, cut repetition, check each paragraph makes one clear point.", rv_h * 0.45)

        # Referencing
        style = bd.referencing_style or "the referencing style your module uses"
        add("refs", f"Format citations and the reference list in {style}",
            "Check every in-text citation has a matching reference entry, and the reverse.", need * shares["refs"])

        for d in bd.deliverables:
            if re.search(r"presentation|slides|poster|video|code|portfolio", d, re.I):
                add("draft", f"Prepare the {d.lower()}", f"Build the {d.lower()} the brief asks for, using your finished sections.", 3.0)
        return tasks

    @staticmethod
    def _scale_by_priority(tasks: list[dict], cap: float) -> list[dict]:
        """Shrink tasks to fit the time, cutting low-priority work (extra research, polishing) more than
        drafting the parts that carry the most marks."""
        prio = {"draft": 1.0, "review": 0.7, "refs": 0.75, "outline": 0.6, "research": 0.55}
        total = sum(t["hours"] for t in tasks)
        if total <= cap or cap <= 0:
            return tasks
        maxm = max([t.get("marks") or 0 for t in tasks] + [1])
        for _ in range(30):
            weights = [prio.get(t["phase"], 0.7) * (1 + 0.5 * (t.get("marks") or 0) / maxm) for t in tasks]
            over = sum(t["hours"] for t in tasks) - cap
            if over <= 0.05:
                break
            inv = [t["hours"] / w for t, w in zip(tasks, weights)]
            s = sum(inv) or 1.0
            for t, v in zip(tasks, inv):
                t["hours"] = round(max(0.3, t["hours"] - over * v / s), 1)
        total = sum(t["hours"] for t in tasks)
        if total > cap:  # floors still too big (very little time): scale everything evenly
            f = cap / total
            for t in tasks:
                t["hours"] = max(0.1, math.floor(t["hours"] * f * 10) / 10)
        return tasks

    @staticmethod
    def _stages(milestones: list[dict], tasks: list[dict], total: float, bd: BriefBreakdown) -> list[dict]:
        crit = [p.name for p in sorted(bd.parts, key=lambda p: -p.marks) if p.marks] or [p.name for p in bd.parts] or ["Marking criteria"]
        done_txt = {"research": "Sources and notes ready for every part", "outline": "Section-by-section outline with word targets",
                    "draft": "Full first draft of every part", "review": "Every marking point checked, length on target",
                    "refs": "Citations and reference list complete", "buffer": "Submitted on time"}
        out = []
        for i, ms in enumerate(milestones):
            ph = [t for t in tasks if t["phase"] == ms["key"]]
            out.append(dict(name=ms["name"], share=ms["hours"] / total if total else 1 / len(milestones),
                            do="; ".join(t["title"] for t in ph[:3]), done=done_txt.get(ms["key"], "Done"),
                            crit=crit[i % len(crit)]))
        s = sum(x["share"] for x in out) or 1.0
        for x in out:
            x["share"] = x["share"] / s
        if out:
            out[-1]["share"] = 1.0 - sum(x["share"] for x in out[:-1])
        return out

    @staticmethod
    def _sections(bd: BriefBreakdown, words: int) -> list[list]:
        parts = bd.parts
        if not parts:
            return [["Whole assignment", words]]
        secs = [[p.name, int(p.words or 0)] for p in parts]
        known = sum(w for _, w in secs)
        if known and known != words and words:
            # scale so the targets add up exactly to the brief's word count
            secs = [[n, max(10, round(w * words / known))] for n, w in secs]
            diff = words - sum(w for _, w in secs)
            i = max(range(len(secs)), key=lambda k: secs[k][1])
            secs[i][1] += diff
        return secs

    # ------------------------------------------------------------------ one-call wrapper (compatibility)
    def build_plan(
        self,
        *,
        assignment_name: str,
        size: str = "Medium",
        due_iso: str = "",
        hours_per_week: str = "",
        word_target: Optional[int] = None,
        assignment_type: str = "report",
        summary_job: str = "",
        criteria_names: Optional[list[str]] = None,
        today: Optional[date] = None,
        brief_text: str = "",
        criteria: Optional[list[dict]] = None,
        hours_unit: str = "week",
        days: Optional[list[int]] = None,
        previous: Optional[dict] = None,
        breakdown: Optional[BriefBreakdown] = None,
    ) -> AssignmentPlan:
        crit = criteria or [{"name": n, "weight": 0} for n in (criteria_names or [])]
        bd = breakdown or self.analyse_brief(brief_text, criteria=crit, assignment_type=assignment_type)
        if word_target and not bd.total_words:
            bd = bd.model_copy(update={"total_words": int(word_target)})
        try:
            hrs = float(str(hours_per_week).strip() or 0)
        except ValueError:
            hrs = 0.0
        d = self.schedule(bd, assignment_name=assignment_name, due_iso=due_iso, difficulty=size, hours=hrs,
                          hours_unit=hours_unit, days=days, job=summary_job, today=today, previous=previous)
        return AssignmentPlan(
            total_hours=d["total_hours"], job=d["job"],
            stages=[PlanStage(**s) for s in d["stages"]], sections=d["sections"], start_date=d["start_date"],
            infeasible_warning=d["infeasible_warning"], fallback_used=bd.source != "ai" and self.llm is not None,
            extra=d,
        )
