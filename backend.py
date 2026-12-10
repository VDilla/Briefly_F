"""
backend.py - THE ONLY FILE THE FRONT END USES TO TALK TO THE BACK END.

Automatically selects:
  - RealBackend when DATABASE_URL is present in st.secrets or env
  - MockBackend when DATABASE_URL is absent (local demo mode)
"""
from __future__ import annotations

import copy
import io
import json
import os
import re
import threading
import uuid
import zipfile
from dataclasses import asdict, dataclass, field, fields
from typing import Any, Optional, Protocol

from briefly_backend.auth import GENERIC_RESET_MESSAGE, SESSION_CHOICES, password_problems  # noqa: F401 (used by app.py)
from briefly_backend.errors import BackendError, PasswordRequired, SessionExpired, TwoFactorRequired  # noqa: F401


@dataclass
class Assignment:
    id: str
    name: str
    step: int = 0
    brief_name: Optional[str] = None
    rubric_name: Optional[str] = None
    rubric_mode: str = "sep"
    final_name: Optional[str] = None
    summary: Optional[dict] = None
    criteria: Optional[list] = None
    plan: Optional[dict] = None
    review: Optional[dict] = None
    due: str = ""
    hours: str = ""
    size: str = "Medium"
    bars: Optional[list] = None
    checks: list = field(default_factory=lambda: [False, False, False])
    chat: list = field(default_factory=list)

    @classmethod
    def from_api(cls, d: dict) -> "Assignment":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in known})


class BrieflyBackend(Protocol):
    requires_login: bool

    def sign_in(self, email: str = "", password: str = "") -> bool: ...
    def sign_up(self, email: str, password: str = "", name: str = "", course: str = "",
                password_confirm: Optional[str] = None) -> bool: ...
    def set_password_enabled(self, enabled: bool, new_password: str = "") -> dict: ...
    def sign_out(self) -> None: ...
    def get_profile(self) -> dict: ...
    def save_profile(self, name: str, course: str) -> dict: ...
    def save_settings(self, settings: dict) -> dict: ...
    def change_password(self, old: str, new: str, confirm: Optional[str] = None) -> None: ...
    def delete_account(self) -> None: ...
    def list_assignments(self) -> list[Assignment]: ...
    def create_assignment(self, name: str, brief: Optional[tuple[str, bytes]] = None) -> Assignment: ...
    def rename_assignment(self, aid: str, name: str) -> Assignment: ...
    def delete_assignment(self, aid: str) -> None: ...
    def update_assignment(self, aid: str, **fields_: Any) -> Assignment: ...
    def upload_document(self, aid: str, kind: str, filename: Optional[str] = None,
                        data: Optional[bytes] = None, text: Optional[str] = None) -> Assignment: ...
    def list_documents(self, aid: str) -> list[dict]: ...
    def download_document(self, doc_id: str) -> tuple[str, bytes]: ...
    def delete_document(self, doc_id: str) -> Assignment: ...
    def explain_brief(self, aid: str) -> Assignment: ...
    def extract_criteria(self, aid: str) -> Assignment: ...
    def make_plan(self, aid: str, *, hours_unit: Optional[str] = None, days: Optional[list[int]] = None) -> Assignment: ...
    def set_task_done(self, aid: str, task_id: str, done: bool) -> Assignment: ...
    def save_sticky(self, aid: str, text: str, ts: float = 0) -> Assignment: ...
    def verify_login_code(self, challenge: str, code: str) -> bool: ...
    def resend_login_code(self, challenge: str) -> str: ...
    def request_password_reset(self, email: str) -> str: ...
    def reset_password(self, email: str, code: str, new_password: str, confirm: Optional[str] = None) -> None: ...
    def resume_session(self, token: str) -> bool: ...
    def start_two_step_setup(self) -> dict: ...
    def confirm_two_step(self, code: str) -> dict: ...
    def disable_two_step(self, password: str) -> dict: ...
    def ask(self, aid: str, question: str) -> Assignment: ...
    def review_final(self, aid: str) -> Assignment: ...
    def ask_voice(self, aid: str, audio: bytes) -> Assignment: ...
    def transcribe(self, audio: bytes) -> str: ...
    def storage_usage(self) -> tuple[float, float]: ...
    def storage_breakdown(self) -> dict[str, float]: ...
    def clear_old_drafts(self) -> int: ...
    def export_all(self) -> bytes: ...
    def list_notifications(self, limit: int = 50) -> list[dict]: ...
    def mark_notifications_read(self, ids: Optional[list[str]] = None) -> None: ...
    def search_history(self, query: str = "", aid: Optional[str] = None, limit: int = 50) -> list[dict]: ...
    def retention_info(self) -> dict: ...


# --------------------------------------------------------------------------- mock data
_R = dict(
    type="report", words="2,000",
    job="Write a report that analyses how AI is used in one real industry and compares two approaches.",
    steps=["Pick one real industry", "Find two AI approaches to compare", "Write and reference your report"],
    watch=[["Analyse", "look closely and explain why."], ["Compare", "show how two things are alike and different."]],
    stages=[
        dict(name="Research", share=.25, do="Pick one industry (for example healthcare, banking or retail). Find 4 to 6 current sources and note two AI approaches to compare.", done="A source list and two approaches chosen", crit="Use of references"),
        dict(name="Plan your answer", share=.15, do="Outline the report: introduction, approach A, approach B, comparison, conclusion. Give each section a word target.", done="A one-page outline", crit="Structure and clarity"),
        dict(name="Write", share=.40, do="Draft section by section. For every point, say why it matters, not just what happens.", done="A full first draft near 2,000 words", crit="Analysis of the industry"),
        dict(name="Check", share=.12, do="Tick every marking point, fix citations and trim to the word limit.", done="Every marking point ticked", crit="Length and format"),
        dict(name="Hand in", share=.08, do="Export to PDF and submit at least a day early.", done="Submitted", crit="Format")],
    sections=[["Introduction", 200], ["Approach A", 500], ["Approach B", 500], ["Comparison and analysis", 550], ["Conclusion", 250]],
    crit=[("Analysis of the industry", 30, "Explains why AI is used, with evidence.", "Describes only, never explains why.", "met", "Sections 2 and 3 give clear reasons backed by evidence."),
          ("Comparison of two approaches", 25, "Weighs both approaches against the same points.", "Covers one approach in depth and the other briefly.", "part", "Approach B gets about a third of the space. Add its limits and costs."),
          ("Use of references", 20, "Current sources, cited the same way throughout.", "Missing or inconsistent citations.", "part", "3 in-text citations have no year. Check them against your reference list."),
          ("Structure and clarity", 15, "Clear sections in the order the brief asks.", "Ideas jump around.", "met", "Your headings follow the order of the brief."),
          ("Length and format", 10, "Within 10% of the word limit.", "Over or under the limit.", "miss", "Your draft is about 2,340 words. Trim roughly 140 words.")],
    req=[("Names one real industry", "met"), ("Compares exactly two approaches", "met"), ("Reference list included", "met"), ("Referencing style matches the brief", "part")],
    ans=[("The word limit is 2,000 words, plus or minus 10%.", "your assignment brief, page 1"),
         ("An introduction, two compared approaches, analysis, a conclusion and a reference list.", "your assignment brief, page 1"),
         ("Analysis is worth 30%, comparison 25%, references 20%, structure 15% and length 10%.", "your marking guide, page 1"),
         ("Yes. Use the referencing style named in the brief.", "your assignment brief, page 2")])
_E = dict(
    type="essay", words="1,500",
    job="Write an essay that explains the main causes of a historical event and argues which cause mattered most.",
    steps=["Choose the event and three causes", "Write a one-sentence thesis", "Write, cite and edit your essay"],
    watch=[["Argue", "take a clear position and defend it with evidence."], ["Evaluate", "weigh the causes and decide which mattered most."]],
    stages=[
        dict(name="Read sources", share=.25, do="Read 3 to 5 sources. For each, note the causes it gives and the page number.", done="Notes on three causes with page numbers", crit="Use of evidence"),
        dict(name="Build argument", share=.15, do="Write a one-sentence thesis, then plan one paragraph per cause.", done="A thesis and paragraph plan", crit="Argument and thesis"),
        dict(name="Write", share=.40, do="Draft each paragraph as point, evidence, why it matters. Add a short counter-argument.", done="A full draft near 1,500 words", crit="Structure"),
        dict(name="Edit and cite", share=.12, do="Read aloud, cut repetition, and check every citation.", done="Citations checked", crit="Referencing"),
        dict(name="Hand in", share=.08, do="Export to PDF and submit at least a day early.", done="Submitted", crit="Format")],
    sections=[["Introduction and thesis", 150], ["Cause one", 350], ["Cause two", 350], ["Cause three", 350], ["Counter-argument", 150], ["Conclusion", 150]],
    crit=[("Argument and thesis", 30, "A clear thesis defended throughout.", "A list of facts with no position.", "met", "Your thesis is clear in the introduction."),
          ("Use of evidence", 30, "Specific, relevant evidence for each cause.", "General claims with no sources.", "part", "Cause three has no direct evidence. Add one source."),
          ("Structure", 15, "Each paragraph has one clear point.", "Points are mixed together.", "met", "One cause per paragraph, in a clear order."),
          ("Referencing", 15, "Every source cited the same way.", "Missing or inconsistent citations.", "miss", "5 quotes have no page number."),
          ("Writing quality", 10, "Clear, formal and easy to follow.", "Long sentences hide the point.", "part", "A few sentences run past 40 words. Split them.")],
    req=[("States a clear thesis", "met"), ("Covers three causes", "met"), ("Includes a counter-argument", "part"), ("Bibliography included", "miss")],
    ans=[("The word limit is 1,500 words, plus or minus 10%.", "your assignment brief, page 1"),
         ("A thesis, three causes with evidence, a counter-argument and a bibliography.", "your assignment brief, page 1"),
         ("Argument and evidence are worth 30% each. Structure and referencing are 15% each.", "your marking guide, page 1"),
         ("Yes. Cite every source in the style named in the brief.", "your assignment brief, page 2")])
_ASK_PATTERNS = [r"word|long|length|limit", r"includ|contain|structure|need in", r"mark|grade|rubric|criteria|worth", r"referenc|cite|citation"]
_HOURS = {"Small": 8, "Medium": 18, "Big": 32}
_NO_ANSWER = "I cannot find this in your documents. Your lecturer is the best person to ask."


def _kit(name: str) -> dict:
    return _E if re.search(r"essay|history|english|lit", name, re.I) else _R


def default_bars(stages: list) -> list:
    out, c = [], 0.0
    for s in stages:
        out.append([round(c * 100), round(s["share"] * 100)])
        c += s["share"]
    return out


class MockBackend:
    requires_login = False

    def __init__(self, db: dict):
        self.db = db
        db.setdefault("assignments", [asdict(Assignment(id=uuid.uuid4().hex[:8], name="AI in Industry report", brief_name="AI in Industry report brief.pdf")),
                                      asdict(Assignment(id=uuid.uuid4().hex[:8], name="History essay"))])
        db.setdefault("profile", {"name": "Student", "course": ""})
        db.setdefault("settings", dict(two_step=False, require_password=True, lock=False, remind=True, plan=True, ann=True,
                                       review=True, dark=False, session_hours=24))
        db.setdefault("used_mb", 46.0)
        db.setdefault("docs", {})
        db.setdefault("nread", False)

    def _row(self, aid: str) -> dict:
        for r in self.db["assignments"]:
            if r["id"] == aid:
                return r
        raise BackendError("That assignment no longer exists.")

    def _out(self, aid: str) -> Assignment:
        return Assignment.from_api(copy.deepcopy(self._row(aid)))

    # Demo mode has no accounts or email: codes are shown on screen (see demo_codes).
    session_token = None
    session_expires_at = None
    email_ready = True

    @property
    def demo_codes(self) -> dict:
        return self.db.setdefault("demo_codes", {})

    def _demo_code(self, purpose: str) -> str:
        import secrets
        code = f"{secrets.randbelow(1_000_000):06d}"
        self.demo_codes[purpose] = code
        return code

    def sign_in(self, email="", password="", totp_code=None): return True
    def sign_up(self, email, password="", name="", course="", password_confirm=None):
        probs = password_problems(password)
        if probs: raise BackendError("Password: " + " ".join(probs))
        if password_confirm is not None and password_confirm != password: raise BackendError("The passwords do not match.")
        return True
    def verify_login_code(self, challenge, code): return True
    def resend_login_code(self, challenge): self._demo_code("login"); return challenge
    def request_password_reset(self, email): self._demo_code("reset"); return GENERIC_RESET_MESSAGE
    def reset_password(self, email, code, new_password, confirm=None):
        if code != self.demo_codes.get("reset"): raise BackendError("That code is not right.")
        probs = password_problems(new_password)
        if probs: raise BackendError("Password: " + " ".join(probs))
    def resume_session(self, token): return False
    def start_two_step_setup(self):
        self._demo_code("enable_2fa")
        return {"masked_email": "your email (demo)", "resend_in": 30, "minutes": 10}
    def confirm_two_step(self, code):
        if code.strip() != self.demo_codes.get("enable_2fa"): raise BackendError("That code is not right.")
        self.db["settings"]["two_step"] = True
        return self.get_profile()
    def disable_two_step(self, password):
        if not password: raise BackendError("Your password is incorrect.")
        self.db["settings"]["two_step"] = False
        return self.get_profile()
    def set_password_enabled(self, enabled: bool, new_password: str = ""):
        if not enabled: raise BackendError("A password is required for every account, so it cannot be turned off.")
        return self.get_profile()
    def sign_out(self): pass
    def get_profile(self): return {**self.db["profile"], "settings": dict(self.db["settings"])}
    def save_profile(self, name, course):
        self.db["profile"] = {"name": name.strip() or "Student", "course": course.strip()}
        return self.get_profile()
    def save_settings(self, settings):
        clean = {k: v for k, v in settings.items() if k != "two_step"}
        if "session_hours" in clean and int(clean["session_hours"]) not in SESSION_CHOICES:
            raise BackendError("Choose one of the listed sign-in durations.")
        self.db["settings"].update(clean)
        return self.get_profile()
    def change_password(self, old, new, confirm=None):
        if not old: raise BackendError("Enter your current password.")
        probs = password_problems(new)
        if probs: raise BackendError("Password: " + " ".join(probs))
        if confirm is not None and confirm != new: raise BackendError("The passwords do not match.")
    def delete_account(self): self.db.clear()

    def list_assignments(self): return [Assignment.from_api(copy.deepcopy(r)) for r in self.db["assignments"]]
    def create_assignment(self, name, brief=None):
        a = Assignment(id=uuid.uuid4().hex[:8], name=name, brief_name=brief[0] if brief else None)
        self.db["assignments"].append(asdict(a))
        return a
    def rename_assignment(self, aid, name): self._row(aid)["name"] = name; return self._out(aid)
    def delete_assignment(self, aid): self.db["assignments"] = [r for r in self.db["assignments"] if r["id"] != aid]
    def update_assignment(self, aid, **f):
        r = self._row(aid)
        ok = {x.name for x in fields(Assignment)} - {"id"}
        bad = set(f) - ok
        if bad: raise BackendError(f"Unknown field(s): {', '.join(sorted(bad))}")
        r.update(f)
        return self._out(aid)

    def upload_document(self, aid, kind, filename=None, data=None, text=None):
        r = self._row(aid)
        label = filename or "Pasted text"
        key = {"brief": "brief_name", "rubric": "rubric_name", "final": "final_name"}.get(kind)
        if key:
            r[key] = label
            if kind == "brief": r["summary"] = None
            if kind == "rubric": r["criteria"] = None
            if kind == "final": r["review"] = None
        raw = data if data is not None else (text or "").encode("utf-8")
        self.db["docs"].setdefault(aid, []).append({"id": uuid.uuid4().hex[:8], "kind": kind, "filename": label, "size_kb": round(len(raw) / 1024, 1), "created_at": "2026-12-04T00:00:00Z", "data": raw})
        return self._out(aid)

    def list_documents(self, aid):
        return [{k: v for k, v in d.items() if k != "data"} for d in self.db["docs"].get(aid, [])]
    def download_document(self, doc_id):
        for docs in self.db["docs"].values():
            for d in docs:
                if d["id"] == doc_id: return d["filename"], d["data"]
        raise BackendError("Document not found.")
    def delete_document(self, doc_id):
        for aid, docs in self.db["docs"].items():
            for i, d in enumerate(docs):
                if d["id"] == doc_id:
                    docs.pop(i)
                    return self._out(aid)
        raise BackendError("Document not found.")

    def explain_brief(self, aid):
        r = self._row(aid)
        if not r["brief_name"]: raise BackendError("Add your assignment first.")
        k = _kit(r["name"])
        r["summary"] = dict(job=k["job"], type=k["type"], words=k["words"], due="14 Nov", steps=k["steps"], watch=k["watch"])
        return self._out(aid)
    def extract_criteria(self, aid):
        r = self._row(aid)
        if not (r["brief_name"] if r["rubric_mode"] == "inc" else r["rubric_name"]): raise BackendError("Add your marking guide first.")
        r["criteria"] = [dict(name=c[0], weight=c[1], top=c[2], lose=c[3]) for c in _kit(r["name"])["crit"]]
        return self._out(aid)
    def _doc_text(self, aid: str, kind: str) -> str:
        from briefly_ai.ingest.processor import DocumentProcessor
        docs = [d for d in self.db["docs"].get(aid, []) if d["kind"] == kind]
        if not docs:
            return ""
        d = docs[-1]
        try:
            if d["filename"] == "Pasted text":
                return DocumentProcessor().process(text=d["data"].decode("utf-8", "replace")).text
            return DocumentProcessor().process(filename=d["filename"], data=d["data"]).text
        except Exception:
            return ""

    def _demo_brief(self, r: dict) -> str:
        """Demo assignments have no real file: build a small brief from the sample kit so plans stay specific."""
        k = _kit(r["name"])
        lines = [r["name"], f"Word limit: {k['words']} words (+/- 10%)", k["job"]]
        crit = {c[0]: c[1] for c in k["crit"]}
        for i, (n, w) in enumerate(k["sections"], 1):
            lines.append(f"Section {i}: {n} ({w} words)")
        lines.append("Marking criteria: " + ", ".join(f"{n} {w}%" for n, w in crit.items()))
        return "\n".join(lines)

    def make_plan(self, aid, *, hours_unit=None, days=None):
        from briefly_ai.features.planner import Planner
        r = self._row(aid)
        brief = self._doc_text(aid, "brief") or (self._demo_brief(r) if r["brief_name"] else "")
        prev = r.get("plan") or {}
        inputs = prev.get("inputs") or {}
        try:
            hrs = float(r.get("hours") or 0)
        except ValueError:
            hrs = 0.0
        pl = Planner(llm=None)
        bd = pl.analyse_brief(brief, criteria=r.get("criteria") or [], assignment_type=(r.get("summary") or {}).get("type", ""))
        plan = pl.schedule(bd, assignment_name=r["name"], due_iso=r.get("due", ""), difficulty=r.get("size", "Medium"), hours=hrs,
                           hours_unit=hours_unit or inputs.get("hours_unit", "week"),
                           days=days if days is not None else inputs.get("days"), job=_kit(r["name"])["job"], previous=prev)
        r["plan"], r["bars"] = plan, plan["bars"]
        if not r.get("due"):
            r["due"] = plan["due"]
        return self._out(aid)

    def set_task_done(self, aid, task_id, done):
        r = self._row(aid)
        for t in (r.get("plan") or {}).get("tasks", []):
            if t["id"] == task_id:
                t["done"] = bool(done)
        return self._out(aid)

    def save_sticky(self, aid, text, ts=0):
        r = self._row(aid)
        p = r.get("plan")
        if p and float(ts or 0) >= float(p.get("note_ts") or 0):
            p["note"], p["note_ts"] = (text or "")[:4000], float(ts or 0)
        return self._out(aid)

    def ask(self, aid, question):
        from briefly_ai.features.ask import AskEngine
        from briefly_ai.rag.chunker import chunk_document
        from briefly_ai.schemas import PageText, ParsedDocument, RetrievedChunk
        r = self._row(aid)
        q = question.strip()
        r["chat"].append(dict(role="me", text=q, source=None))
        brief = self._doc_text(aid, "brief") or (self._demo_brief(r) if r["brief_name"] else "")
        chunks, cid = [], 1
        for kind, txt in (("brief", brief), ("rubric", self._doc_text(aid, "rubric"))):
            if txt:
                for c in chunk_document(ParsedDocument(filename=kind, mime_type="text/plain", page_count=1, text=txt,
                                                       pages=[PageText(page=1, text=txt)]), kind):
                    chunks.append(RetrievedChunk(id=cid, doc_kind=kind, page=c.page, section=c.section, text=c.text, score=1.0))
                    cid += 1
        res = AskEngine(llm=None).answer(user_id="demo", assignment_id=aid, question=q, chat_history=r["chat"][:-1],
                                         brief_text=brief, all_chunks=chunks)
        if res.role == "no" and res.text.startswith("I cannot find") and r["brief_name"] and not self._doc_text(aid, "brief"):
            i = next((n for n, p in enumerate(_ASK_PATTERNS) if re.search(p, q.lower())), None)  # demo sample answers
            if i is not None:
                t, s_ = _kit(r["name"])["ans"][i]
                r["chat"].append(dict(role="bot", text=t, source=s_))
                return self._out(aid)
        r["chat"].append(dict(role=res.role, text=res.text, source=res.source))
        return self._out(aid)
    def ask_voice(self, aid, audio):
        import base64
        r = self._row(aid)
        r["chat"].append(dict(role="me", text="🎤 Voice message", source=None, audio=base64.b64encode(audio).decode()))
        r["chat"].append(dict(role="no", text="I got your voice message, but this demo cannot turn speech into text yet.", source=None))
        return self._out(aid)
    def review_final(self, aid):
        r = self._row(aid)
        if not r["final_name"]: raise BackendError("Add your finished assignment first.")
        k = _kit(r["name"])
        score = sum(c[1] if c[4] == "met" else c[1] / 2 if c[4] == "part" else 0 for c in k["crit"])
        r["review"] = dict(score=round(score), criteria=[dict(name=c[0], weight=c[1], status=c[4], note=c[5]) for c in k["crit"]], requirements=[dict(text=q[0], status=q[1]) for q in k["req"]])
        return self._out(aid)
    def transcribe(self, audio): return ""

    def storage_usage(self): return (self.db["used_mb"], 200.0)
    def storage_breakdown(self): return {"brief": 12.0, "rubric": 4.0, "notes": 10.0, "final": 15.0, "chats": 3.0, "audio": 2.0}
    def clear_old_drafts(self): self.db["used_mb"] = max(0.0, self.db["used_mb"] - 12); return 3
    def export_all(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for r in self.db["assignments"]:
                z.writestr(f"{re.sub(r'[^A-Za-z0-9_-]+', '_', r['name'])}.json", json.dumps(r, indent=2))
        return buf.getvalue()

    def list_notifications(self, limit=50):
        return [{"id": "n1", "ic": "📣", "title": "Demo notification", "sub": "Check your marking criteria.", "created_at": "2026-12-04T00:00:00Z", "read": self.db["nread"]}]
    def mark_notifications_read(self, ids=None): self.db["nread"] = True
    def search_history(self, query="", aid=None, limit=50):
        out = []
        for r in self.db["assignments"]:
            if aid and r["id"] != aid: continue
            for i, m in enumerate(r["chat"]):
                if not query or query.lower() in m["text"].lower():
                    out.append({"aid": r["id"], "assignment_name": r["name"], "message_id": f"{r['id']}_{i}", "role": m["role"], "text": m["text"], "created_at": "2026-12-04T00:00:00Z", "expires_on": "2027-03-04"})
        return out[:limit]
    def retention_info(self): return {"chat_days": 90, "expiring_soon": 0, "oldest_expiry": None}


# --------------------------------------------------------------------------- factory & auto-init
_INIT_LOCK = threading.Lock()


def _has_database_url() -> bool:
    try:
        import streamlit as st
        if "DATABASE_URL" in st.secrets and str(st.secrets["DATABASE_URL"]).strip():
            return True
    except Exception:
        pass
    return bool(os.getenv("DATABASE_URL", "").strip())


def _shared_resources():
    import streamlit as st
    from briefly_ai.config import AIConfig
    from briefly_ai.exceptions import BrieflyAIError
    from briefly_ai.llm.client import HybridLLMClient
    from briefly_backend.config import BackendConfig
    from briefly_backend.db import create_pool
    from briefly_backend.migrate import run_migrations

    @st.cache_resource
    def _init_once():
        with _INIT_LOCK:
            try:
                cfg = BackendConfig.load()
            except RuntimeError as exc:
                raise BackendError(f"Configuration error: {exc}") from exc

            try:
                run_migrations(cfg.database_url_direct)
                pool = create_pool(cfg.database_url)
            except Exception as exc:
                raise BackendError(
                    "Could not connect to the Neon database or run migrations. "
                    "Check DATABASE_URL in your Streamlit secrets and confirm pgvector is enabled."
                ) from exc

            ai_cfg = AIConfig(
                main_model=cfg.main_model,
                lite_model=cfg.lite_model,
                embedding_model=cfg.embedding_model,
                speech_model=cfg.speech_model,
                ocr_model=cfg.ocr_model,
                groq_api_key=cfg.groq_api_key,
                groq_model=cfg.groq_model,
                groq_speech_model=cfg.groq_speech_model,
                gemini_text_model=cfg.gemini_text_model,
                ask_mode=cfg.ask_mode,
            )
            llm = HybridLLMClient(
                groq_api_key=cfg.groq_api_key,
                gemini_api_key=cfg.gemini_api_key,
                config=ai_cfg,
            )
            try:
                llm.verify_text_model(cfg.main_model)
            except BrieflyAIError as exc:
                raise BackendError(str(exc)) from exc

            return cfg, pool, llm

    return _init_once()


def get_backend() -> BrieflyBackend:
    if _has_database_url():
        from briefly_backend.facade import RealBackend

        cfg, pool, llm = _shared_resources()
        return RealBackend(pool=pool, llm=llm, config=cfg, assignment_cls=Assignment)

    import streamlit as st
    return MockBackend(st.session_state.setdefault("_mock_db", {}))
