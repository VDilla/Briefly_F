"""
Briefly - Streamlit front end.   Run:  streamlit run app.py

All data goes through `backend.py` (see its docstring). This file contains UI only.
"""
from __future__ import annotations

import base64
import html
import math
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import streamlit as st

import bridge
from backend import (GENERIC_RESET_MESSAGE, SESSION_CHOICES, Assignment, BackendError, PasswordRequired, SessionExpired,
                     TwoFactorRequired, default_bars, get_backend, password_problems)
from pdfgen import make_pdf
from theme import css

st.set_page_config(page_title="Briefly - Assignment guide", page_icon="📝", layout="wide")
ss = st.session_state
ROOT = Path(__file__).parent
STEPS = [("Read", "Read your assignment"), ("Marking", "See what earns marks"), ("Plan", "Plan your time"),
         ("Ask", "Ask questions"), ("Review", "Review your work")]
NOTE = '<div class="note">I help you understand and plan. I never write your assignment for you.</div>'
PAL = ["#6b72e0", "#78d2c4", "#828aeb", "#5fd39a", "#c43d2f", "#828aeb", "#e0b400"]
ICON = {"met": "✓", "part": "!", "miss": "✕"}
LBL = {"met": "Met", "part": "Partly met", "miss": "Missing"}
FAQ = [
    ("How do I upload my assignment brief?", "Open the assignment and go to Step 1, Read. Use the upload box. PDF and Word files both work, and you can change the file later."),
    ("How do I add my marking rubric?", "In Step 2, pick Separate file and upload the rubric. If the marking criteria are written inside the brief, pick Inside my brief instead, so you only need one file."),
    ("What is the difference between a separate rubric and one inside the brief?", "A separate rubric is its own file. When the criteria are inside the brief, Briefly reads them from the brief, so there is nothing extra to upload."),
    ("How do I make a study plan?", "In Step 3, enter the due date, how hard the task is for you, how many hours you can spend (per week or per day) and which days you are free, then press Make my plan. Briefly reads your brief and gives you dated tasks for each part."),
    ("Can I download my plan?", "Yes. After making a plan, press PDF to save it, or Sticky note to pin a short version on your screen."),
    ("How do I change a due date or my free time?", "Change the date, hours or days in Step 3 and the plan updates itself. Tasks you have already ticked stay ticked. Change my plan starts again from the beginning."),
    ("How does the sticky note work?", "Press Sticky note in Step 3. Drag it by its top bar to anywhere on the screen and drag its corner to resize it. Press the arrow button to pop it out so it stays on top of other tabs and windows (Chrome or Edge 116 and newer). What you type saves automatically."),
    ("I forgot my password. What do I do?", "On the sign-in screen, press Forgot password? and enter your email. If you have an account, we email you a 6-digit code that works for 15 minutes. Enter it with your new password."),
    ("What is two-step verification?", "When it is on, after your password Briefly emails you a 6-digit code to finish signing in. Turn it on in Settings. We send a code first to check your email works."),
    ("How long do I stay signed in?", "Choose in Settings under Keep me signed in for, from 1 hour to 30 days. It applies from your next sign-in. Refreshing or reopening Briefly will not ask you to sign in again until that time is up."),
    ("How does voice input work when I ask questions?", "In Step 4, open Ask with your voice, record your question and stop. Your browser may ask for microphone permission the first time."),
    ("How do I check my final work?", "In Step 5, upload your finished file or paste the text, then press Check my assignment. You get a match score, what is met, partly met or missing, and what to change first."),
    ("What do the colours on the progress percentages mean?", "Red means 0 to 35 percent, yellow means 36 to 70 percent, and green means 71 to 100 percent."),
    ("How do I rename or delete an assignment?", "Open My assignments in the sidebar. Use the pencil icon to rename or the bin icon to delete. Deleting asks you to confirm first and cannot be undone."),
]


# ------------------------------------------------------------------ small helpers
def E(s) -> str: return html.escape(str(s), quote=True)
def H(s: str): st.markdown("".join(x.strip() for x in s.splitlines()), unsafe_allow_html=True)
def col(p: int) -> str: return "#c43d2f" if p <= 35 else "#e0b400" if p <= 70 else "#2f9e5b"
def ini(n: str) -> str: return "".join(w[0] for w in n.split())[:2].upper() or "?"
def fmt(d: date) -> str: return f"{d.day} {d:%b}"
def flash(msg: str): ss.flash = msg
def tag(t: str, ok=False) -> str: return f'<span class="tag">{t}</span>'


def cur() -> Assignment:
    return next((a for a in ss.A if a.id == ss.cur), ss.A[0])


def put(a: Assignment): ss.A = [a if x.id == a.id else x for x in ss.A]


def call(fn, *args, msg: str | None = None, **kw):
    """Run a backend method. Shows a spinner, turns BackendError into a toast, stores returned Assignments."""
    try:
        if msg:
            with st.spinner(msg):
                res = fn(*args, **kw)
        else:
            res = fn(*args, **kw)
    except SessionExpired as e:
        st.toast(f"🔒 {e}")
        ss.authed, ss.view, ss.loaded, ss.sticky = False, "out", False, False
        ss.cookie_op = bridge.cookie_clear()
        st.rerun()
    except BackendError as e:
        st.toast(f"⚠️ {e}")
        return None
    if isinstance(res, Assignment):
        put(res)
    return True if res is None else res   # None is reserved for "failed"; success-without-value becomes True


# ------------------------------------------------------------------ callbacks
def nav(view: str): ss.view = view
def open_a(aid: str): ss.cur, ss.view = aid, "work"
def open_dlg(name: str, *args): ss.dlg = (name, args)
def toggle_hist(): ss.hist = not ss.hist
def toggle_sticky(aid: str = ""):
    if ss.sticky and (not aid or ss.get("sticky_aid") == aid): ss.sticky = False
    else: ss.sticky, ss.sticky_aid = True, aid or ss.get("sticky_aid")
def mark_read(): ss.nread |= {n["title"] for n in notifs()}
def set_step(i: int): call(ss.be.update_assignment, cur().id, step=i)
def go_next():
    a = cur()
    if a.step >= len(STEPS) - 1: flash("All done. Good luck with your assignment!")
    else: set_step(a.step + 1)
def toggle_open(aid: str, i: int):
    k = f"open_{aid}"; ss[k] = -1 if ss.get(k, 0) == i else i
def save_check(aid: str, i: int):
    a = next(x for x in ss.A if x.id == aid); c = list(a.checks); c[i] = ss[f"chk_{aid}_{i}"]
    call(ss.be.update_assignment, aid, checks=c)
def do_ask(aid: str, q: str): call(ss.be.ask, aid, q)
def save_setting(k: str):
    ss.profile["settings"][k] = ss[f"set_{k}"]; call(ss.be.save_settings, {k: ss[f"set_{k}"]}); flash("Setting saved")
def set_dark(d: bool):
    ss.dark = d; ss.profile["settings"]["dark"] = d; call(ss.be.save_settings, {"dark": d})
def shift_bar(aid: str, i: int):
    a = next(x for x in ss.A if x.id == aid); bars = [list(b) for b in (a.bars or default_bars(a.plan["stages"]))]
    orig = default_bars(a.plan["stages"])[i]; l, w = bars[i]
    l = min(100 - w, l + 6)
    if l >= 100 - w: l = orig[0]
    bars[i][0] = l; call(ss.be.update_assignment, aid, bars=bars)
def reset_plan(aid: str):
    call(ss.be.update_assignment, aid, plan=None, due="", hours="", bars=None)
    if ss.get("sticky_aid") == aid: ss.sticky = False
    for k in [k for k in ss.keys() if isinstance(k, str) and k.startswith((f"tk_{aid}_", f"due_{aid}", f"hrs_{aid}", f"days_{aid}", f"unit_{aid}", f"diff_{aid}"))]:
        del ss[k]
# ------------------------------------------------------------------ state
def init():
    if "be" not in ss:
        try:
            ss.be = get_backend()
        except BackendError as e:
            st.error(f"⚠️ Startup error: {e}")
            st.stop()
        ss.authed = not ss.be.requires_login
        ss.update(view="home", cur=None, hist=True, nread=set(), sticky=False, sticky_aid=None, dlg=None, flash=None, A=[],
                  dark=False, loaded=False, auth_view="signin", mfa=None, cookie_op=None, bridge_seen=set(),
                  resume_tried=False, tfa_flow=None, tfa_n=0)
    if not ss.authed and ss.be.requires_login and not ss.resume_tried:
        # Stay signed in: a valid session cookie restores the session after a refresh or reopening the site.
        ss.resume_tried = True
        tok = bridge.read_session_cookie()
        if tok and ss.be.resume_session(tok):
            ss.authed, ss.view, ss.loaded = True, "home", False
        elif tok:
            ss.cookie_op = bridge.cookie_clear()          # expired or signed out elsewhere
        elif not bridge.cookie_supported_server_side():
            ss.cookie_op = bridge.cookie_read()           # older Streamlit: ask the browser for the cookie
    if ss.authed and not ss.loaded:
        ss.A = ss.be.list_assignments() or [ss.be.create_assignment("My first assignment")]
        ss.cur = ss.A[0].id
        ss.profile = ss.be.get_profile()
        ss.dark = bool(ss.profile["settings"].get("dark"))
        ss.loaded = True


def after_login():
    """Called once a sign-in / sign-up / 2-step code succeeded."""
    ss.authed, ss.view, ss.loaded, ss.mfa, ss.auth_view = True, "home", False, None, "signin"
    for k in ("si_err", "su_tried", "si_pw", "su_pw", "su_pw2", "mfa_code", "mfa_err"):
        ss.pop(k, None)
    tok, exp = getattr(ss.be, "session_token", None), getattr(ss.be, "session_expires_at", None)
    ss.cookie_op = bridge.cookie_set(tok, exp) if tok and exp else None


def sticky_args() -> dict | None:
    if not (ss.authed and ss.sticky and ss.get("sticky_aid")):
        return None
    a = next((x for x in ss.A if x.id == ss.sticky_aid), None)
    if not a or not a.plan:
        return None
    p = a.plan
    nxt = [f"{fmt(date.fromisoformat(t['start']))}: {t['title']}"[:90] for t in p.get("tasks", []) if not t.get("done")][:3]
    due = fmt(date.fromisoformat(a.due)) if a.due else ""
    return dict(aid=a.id, title=a.name, due=due, next=nxt, text=p.get("note", ""), ts=float(p.get("note_ts") or 0), open=True)


def handle_bridge(ev):
    """Events coming back from the browser (sticky note saves / close, cookie read on old Streamlit)."""
    if not isinstance(ev, dict):
        return
    key = (ev.get("type"), ev.get("aid"), ev.get("ts"), ev.get("nonce"))
    if key in ss.bridge_seen:
        return
    ss.bridge_seen.add(key)
    t = ev.get("type")
    if t == "save" and ss.authed:
        call(ss.be.save_sticky, ev.get("aid"), ev.get("text", ""), ev.get("ts", 0))
    elif t == "close":
        ss.sticky = False
    elif t == "cookie" and not ss.authed:
        tok = ev.get("token") or ""
        ss.cookie_op = None
        if tok and ss.be.resume_session(tok):
            ss.authed, ss.view, ss.loaded = True, "home", False
            st.rerun()
        elif tok:
            ss.cookie_op = bridge.cookie_clear()


# ------------------------------------------------------------------ derived data
def prog(a: Assignment) -> dict:
    it = [("Brief", bool(a.brief_name)), ("Marking criteria", bool(a.brief_name if a.rubric_mode == "inc" else a.rubric_name)),
          ("Plan", bool(a.plan)), ("Questions asked", len(a.chat) > 0), ("Final check", bool(a.review))]
    done = sum(1 for _, ok in it if ok)
    idx = next((i for i, (_, ok) in enumerate(it) if not ok), None)
    nxt = ["Add the brief", "Add the marking criteria", "Make your plan", "Ask a question", "Check your final work"]
    return dict(it=it, done=done, pct=round(done / 5 * 100), next=nxt[idx] if idx is not None else "")


DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
DIFF = ["Easy", "Medium", "Hard"]
MODE_LBL = {"compressed": "Compressed plan (short deadline)", "standard": "Standard pace", "spread": "Spread out, with buffer days"}


def is_v2(a: Assignment) -> bool:
    return bool(a.plan) and a.plan.get("version") == 2


def diff_of(a: Assignment) -> str:
    return {"Small": "Easy", "Big": "Hard"}.get(a.size, a.size if a.size in DIFF else "Medium")


def plan_data(a: Assignment) -> dict:
    if is_v2(a):
        p = a.plan
        start = date.fromisoformat(p["start_date"])
        rows = [{"name": m["name"], "start": date.fromisoformat(m["start"]), "end": date.fromisoformat(m["end"]),
                 "hours": m["hours"], "l": b[0], "w": b[1], "do": "", "done": "", "crit": ""}
                for m, b in zip(p["milestones"], p.get("bars") or [[0, 0]] * len(p["milestones"]))]
        due = date.fromisoformat(p["due"])
        weeks = max(1, (due - start).days / 7)
        return dict(rows=rows, due=due, tot=p["total_hours"], weeks=weeks, need=p.get("hours_per_week_needed", 0),
                    sections=p["sections"])
    start_str = (a.plan or {}).get("start_date")
    today = date.fromisoformat(start_str) if start_str else date.today()
    due = date.fromisoformat(a.due) if a.due else today + timedelta(days=28)
    span = max(3, (due - today).days)
    stages, tot = a.plan["stages"], a.plan["total_hours"]
    bars = a.bars or default_bars(stages)
    rows = []
    for s_, (l, w) in zip(stages, bars):
        rows.append({**s_, "l": l, "w": w, "start": today + timedelta(days=l / 100 * span),
                     "end": today + timedelta(days=min(100, l + w) / 100 * span), "hours": max(1, round(tot * s_["share"]))})
    weeks = max(1, span / 7)
    return dict(rows=rows, due=due, tot=tot, weeks=weeks, need=math.ceil(tot / weeks), sections=a.plan["sections"])


def events() -> list[tuple[date, str]]:
    out = []
    for a in ss.A:
        if a.due: out.append((date.fromisoformat(a.due), f"Due: {a.name}"))
        if a.plan: out += [(r["start"], f"{r['name']}: {a.name}") for r in plan_data(a)["rows"]]
    return out


def notifs() -> list[dict]:
    L, s, T = [], ss.profile["settings"], date.today()
    for a in ss.A:
        if a.due and s.get("remind"):
            d = (date.fromisoformat(a.due) - T).days
            if 0 <= d <= 3:
                L.append(dict(ic="⏰", title=f"{a.name} is due {'today' if d == 0 else 'tomorrow' if d == 1 else f'in {d} days'}", sub="Check your plan in Step 3."))
        if a.plan and s.get("plan"):
            p = prog(a)
            if p["pct"] < 100: L.append(dict(ic="🗓️", title=f"Next step for {a.name}: {p['next']}", sub=f"{p['done']} of 5 steps done so far."))
        if a.review and s.get("review"):
            L.append(dict(ic="✅", title=f"Final check ready for {a.name}", sub="Open Step 5 to see your match score."))
    if s.get("ann"):
        L.append(dict(ic="📣", title="New announcement from your lecturer", sub="Check the marking criteria before your next draft. (Sample)"))
    return L


# ------------------------------------------------------------------ svg / html pieces
def ring(p: int, size=110, r=44, sw=9) -> str:
    C = 2 * math.pi * r
    return (f'<div><svg viewBox="0 0 100 100" width="{size}" height="{size}" role="img" aria-label="{p}% complete">'
            f'<circle cx="50" cy="50" r="{r}" fill="none" stroke="var(--bar)" stroke-width="{sw}"/>'
            f'<circle class="ring" cx="50" cy="50" r="{r}" fill="none" stroke="{col(p)}" stroke-width="{sw}" stroke-linecap="round" '
            f'stroke-dasharray="{C * p / 100:.1f} {C:.1f}" transform="rotate(-90 50 50)"/>'
            f'<text x="50" y="56" text-anchor="middle" font-size="22" font-weight="700" fill="var(--ink)">{p}%</text></svg></div>')


def pie(crit: list) -> str:
    import math as m
    a0, r, cx, cy, paths = -m.pi / 2, 60, 70, 70, ""
    for i, x in enumerate(crit):
        ang = x["weight"] / 100 * 2 * m.pi; a1 = a0 + ang
        p1, p2 = (cx + r * m.cos(a0), cy + r * m.sin(a0)), (cx + r * m.cos(a1), cy + r * m.sin(a1))
        d = (f"M{cx} {cy - r}A{r} {r} 0 1 1 {cx - .01} {cy - r}Z" if len(crit) == 1
             else f"M{cx} {cy}L{p1[0]:.2f} {p1[1]:.2f}A{r} {r} 0 {1 if ang > m.pi else 0} 1 {p2[0]:.2f} {p2[1]:.2f}Z")
        paths += f'<path d="{d}" fill="{PAL[i % len(PAL)]}" stroke="var(--card)" stroke-width="2"><title>{E(x["name"])}: {x["weight"]}%</title></path>'
        a0 = a1
    leg = "".join(f'<li><i style="background:{PAL[i % len(PAL)]}"></i>{E(x["name"])} <b>{x["weight"]}%</b></li>' for i, x in enumerate(crit))
    return f'<div class="pie"><svg viewBox="0 0 140 140" width="140" height="140" role="img" aria-label="Pie chart of marking weights">{paths}</svg><ul class="lg2">{leg}</ul></div>'


def head(a: Assignment, n: int, title: str, sub: str):
    H(f'<p class="eyebrow">{E(a.name)} · Step {n} of {len(STEPS)}</p><h1>{title}</h1><p class="sub">{sub}</p>')


def card(inner: str, cls: str = ""): H(f'<div class="card {cls}">{inner}</div>')
PH = '<div class="ph"></div><div class="ph" style="width:60%"></div>'


def _wrap(prefix: str, text: str, width: int = 88) -> list[str]:
    out, line = [], prefix
    for w in str(text).split():
        if len(line) + len(w) + 1 > width: out.append(line); line = "    " + w
        else: line = (line + " " + w) if line.strip() else line + w
    return out + [line]


def plan_lines(a: Assignment) -> list[str]:
    d = plan_data(a)
    if not is_v2(a):
        L = [f"#Briefly study plan: {a.name}", f"Task: {a.plan.get('job', '')}", f"Due: {fmt(d['due'])}   Total: about {d['tot']} hours   About {d['need']} hours a week", ""]
        for i, r in enumerate(d["rows"], 1):
            L += [f"#{i}. {r['name']} ({fmt(r['start'])} to {fmt(r['end'])}, about {r['hours']} h)"]
            L += _wrap("What to do:", r["do"]) + [f"Done when: {r['done']}", f"Marks link: {r['crit']}", ""]
        L.append("#Word targets")
        return L + [f"{n}: {w} words" for n, w in d["sections"]]
    p = a.plan
    inp = p.get("inputs", {})
    days = ", ".join(DAYS[i] for i in inp.get("days", range(7)))
    L = [f"#Briefly study plan: {a.name}", f"Due: {fmt(d['due'])} ({p['days_left']} days from {fmt(date.fromisoformat(p['start_date']))})",
         f"Work: about {p['total_hours']} hours ({p['difficulty'].lower()}).  Available: about {p['available_hours']:g} hours "
         f"({inp.get('hours', '')} h per {inp.get('hours_unit', 'week')}, {days}).", f"Plan type: {MODE_LBL.get(p['mode'], p['mode'])}", ""]
    if p.get("infeasible_warning"):
        L += _wrap("WARNING:", p["infeasible_warning"]) + [f"  - {x}" for x in p.get("priorities", [])] + [""]
    week = None
    for t in p["tasks"]:
        st_, en = date.fromisoformat(t["start"]), date.fromisoformat(t["end"])
        wk = st_ - timedelta(days=st_.weekday())
        if wk != week:
            week = wk; L += ["", f"#Week of {fmt(wk)}"]
        when = fmt(st_) if st_ == en else f"{fmt(st_)} - {fmt(en)}"
        L += _wrap(f"[{'x' if t.get('done') else ' '}] {when} (about {t['hours']:g} h)", t["title"])
        L += _wrap("     ", t["detail"])
    L += ["", "#Word targets"] + [f"{n}: {w} words" for n, w in d["sections"]]
    return L


# ------------------------------------------------------------------ file widgets
def uploader(a: Assignment, kind: str, label: str):
    name = {"brief": a.brief_name, "rubric": a.rubric_name, "final": a.final_name}.get(kind)
    if name: H(f'<div class="okfile">✓ {E(name)} added</div>')
    f = st.file_uploader("Change file" if name else label, type=["pdf", "docx", "doc", "txt"], key=f"up_{kind}_{a.id}")
    if f is not None:
        sig, k = (f.name, f.size), f"seen_{kind}_{a.id}"
        if ss.get(k) != sig:
            ss[k] = sig
            call(ss.be.upload_document, a.id, kind, f.name, f.getvalue(), msg="Uploading…")
            st.rerun()


def paste_box(a: Assignment, kind: str, ph: str):
    with st.expander("or paste the text instead"):
        t = st.text_area(ph, key=f"pt_{kind}_{a.id}", height=120, placeholder=ph, label_visibility="collapsed")
        if st.button("Use this text", key=f"pb_{kind}_{a.id}"):
            if t.strip():
                call(ss.be.upload_document, a.id, kind, None, None, text=t, msg="Saving…"); st.rerun()
            else: st.toast("Paste some text first")


# ------------------------------------------------------------------ dialogs
@st.dialog("New assignment")
def dlg_new():
    st.caption("Each assignment keeps its own brief, marking guide and chat.")
    name = st.text_input("Assignment name", placeholder="For example, Biology lab report")
    f = st.file_uploader("Assignment brief (PDF or Word). You can also add it later.", type=["pdf", "docx", "doc"])
    c1, c2 = st.columns(2)
    if c1.button("Cancel", use_container_width=True): st.rerun()
    if c2.button("Create and continue", type="primary", use_container_width=True):
        a = call(ss.be.create_assignment, name.strip() or f"Assignment {len(ss.A) + 1}", (f.name, f.getvalue()) if f else None, msg="Creating…")
        if a:
            ss.A.append(a); ss.cur, ss.view = a.id, "work"; flash("Created. Now read your assignment."); st.rerun()


@st.dialog("Rename assignment")
def dlg_rename(aid: str):
    a = next(x for x in ss.A if x.id == aid)
    v = st.text_input("Assignment name", value=a.name)
    c1, c2 = st.columns(2)
    if c1.button("Cancel", use_container_width=True): st.rerun()
    if c2.button("Save", type="primary", use_container_width=True) and v.strip():
        call(ss.be.rename_assignment, aid, v.strip()); flash("Renamed"); st.rerun()


@st.dialog("Delete this assignment?")
def dlg_delete(aid: str):
    a = next(x for x in ss.A if x.id == aid)
    st.markdown(f"**{a.name}** will be removed, together with its brief, marking guide and chat. This cannot be undone.")
    c1, c2 = st.columns(2)
    if c1.button("Keep it", use_container_width=True): st.rerun()
    with c2:
        if st.button("Delete", key="danger", use_container_width=True):
            if call(ss.be.delete_assignment, aid, msg="Deleting…"):
                ss.A = [x for x in ss.A if x.id != aid]
                if not ss.A: ss.A = [ss.be.create_assignment("My first assignment")]
                if ss.cur == aid: ss.cur = ss.A[0].id
                flash(f"Deleted {a.name}"); st.rerun()


@st.dialog("Your profile")
def dlg_profile():
    name = st.text_input("Your name", value=ss.profile["name"])
    course = st.text_input("Course or class", value=ss.profile.get("course", ""), placeholder="For example, Business Year 2")
    c1, c2 = st.columns(2)
    if c1.button("Cancel", use_container_width=True): st.rerun()
    if c2.button("Save", type="primary", use_container_width=True):
        p = call(ss.be.save_profile, name, course)
        if p: ss.profile = p; flash("Profile saved"); st.rerun()


@st.dialog("Log out of Briefly?")
def dlg_logout():
    st.write("Your assignments stay saved. You can sign back in at any time.")
    c1, c2 = st.columns(2)
    if c1.button("Stay signed in", use_container_width=True): st.rerun()
    with c2:
        if st.button("Log out", key="danger", use_container_width=True):
            ss.be.sign_out(); ss.authed, ss.view, ss.sticky = False, "out", False
            ss.cookie_op = bridge.cookie_clear(); st.rerun()


@st.dialog("Change password")
def dlg_pw():
    old = st.text_input("Current password", type="password", key="cp_old")
    new = st.text_input("New password", type="password", key="cp_new")
    pw_checklist(new)
    new2 = st.text_input("Repeat new password", type="password", key="cp_new2")
    if new2 and new2 != new: ferr("The new passwords do not match.")
    c1, c2 = st.columns(2)
    if c1.button("Cancel", use_container_width=True): st.rerun()
    if c2.button("Save", type="primary", use_container_width=True):
        if password_problems(new): ferr("Choose a new password that meets the rules above.")
        elif new != new2: ferr("The new passwords do not match.")
        elif call(ss.be.change_password, old, new, new2):
            flash("Password changed"); st.rerun()


DIALOGS = dict(new=dlg_new, rename=dlg_rename, delete=dlg_delete, profile=dlg_profile, logout=dlg_logout, pw=dlg_pw)


def show_dialog():
    d, ss.dlg = ss.dlg, None          # clear first so a closed dialog never re-opens on the next run
    if d: DIALOGS[d[0]](*d[1])


# ------------------------------------------------------------------ chrome
def sidebar():
    with st.sidebar:
        st.button("🏠  Overview", key="n_home", on_click=nav, args=("home",), type="primary" if ss.view == "home" else "secondary", use_container_width=True)
        st.button("＋  New assignment", key="n_new", on_click=open_dlg, args=("new",), use_container_width=True)
        st.button(f"📁  My assignments   {'▾' if ss.hist else '▸'}", key="n_hist", on_click=toggle_hist, use_container_width=True)
        if ss.hist:
            for a in ss.A:
                p = prog(a)
                c = st.columns([6, 1.3, 1.3], vertical_alignment="center")
                c[0].button(f"{a.name} · {p['pct']}%", key=f"as_{a.id}", on_click=open_a, args=(a.id,), help=f"{p['done']} of 5 steps",
                            type="primary" if a.id == ss.cur and ss.view == "work" else "secondary", use_container_width=True)
                c[1].button("✎", key=f"re_{a.id}", on_click=open_dlg, args=("rename", a.id), help="Rename")
                c[2].button("🗑", key=f"de_{a.id}", on_click=open_dlg, args=("delete", a.id), help="Delete")
        st.button("⚙️  Settings", key="n_set", on_click=nav, args=("settings",), type="primary" if ss.view == "settings" else "secondary", use_container_width=True)
        st.button("❓  Help", key="n_help", on_click=nav, args=("help",), type="primary" if ss.view == "help" else "secondary", use_container_width=True)



def header():
    c = st.columns([6, 1.2, 1.2], vertical_alignment="center")
    c[0].image(str(ROOT / "assets" / ("logo_dark.png" if ss.dark else "logo_light.png")), width=190)
    u = notifs(); unread = [n for n in u if n["title"] not in ss.nread]
    with c[1].popover(f"🔔 {len(unread)}" if unread else "🔔", use_container_width=True):
        st.markdown("**Notifications**")
        for n in u:
            new = "" if n["title"] in ss.nread else " new"
            H(f'<div class="nitem{new}"><span class="nic">{n["ic"]}</span><div><b>{E(n["title"])}</b><span class="sub">{E(n["sub"])}</span></div></div>')
        if not u: st.caption("No notifications right now.")
        if unread: st.button("Mark all read", key="mr", on_click=mark_read)
    with c[2]:
        with st.popover(f"👤 {ini(ss.profile['name'])}", use_container_width=True):
            H(f'<div class="pd-h"><b>{E(ss.profile["name"])}</b><span class="sub">{E(ss.profile.get("course") or "Add your course")}</span></div>')
            st.button("✎ Edit profile", key="ep", on_click=open_dlg, args=("profile",), use_container_width=True)
            st.button("⎋ Log out", key="lo", on_click=open_dlg, args=("logout",), use_container_width=True)


def footer():
    a = cur()
    sumtxt = (f"{a.name}. Brief: {'added' if a.brief_name else 'not added yet'}. Marking criteria: "
              f"{'inside the brief' if a.rubric_mode == 'inc' else ('separate file added' if a.rubric_name else 'not added yet')}. "
              f"Due: {fmt(date.fromisoformat(a.due)) if a.due else 'not set'}. Step {a.step + 1} of {len(STEPS)}: {STEPS[a.step][1]}.")
    st.divider()
    c = st.columns([3, 4, 2])
    c[0].image(str(ROOT / "assets" / ("logo_dark.png" if ss.dark else "logo_light.png")), width=160)
    c[0].caption("Understand the assignment before you start. Your work stays yours.")
    c[1].markdown("**ASSIGNMENT SUMMARY**"); c[1].caption(sumtxt)
    c[2].markdown("**HELP**")
    c[2].button("How Briefly works", key="f1", on_click=nav, args=("help",)); c[2].button("Get help", key="f2", on_click=nav, args=("help",))
    st.caption("© 2026 Code Masters. All rights reserved. A learning-support platform. Briefly helps students understand assignments. It does not complete academic work for submission.")


# ------------------------------------------------------------------ overview / progress / settings / help
def home_view():
    L = [(a, prog(a)) for a in ss.A]
    tot = round(sum(p["pct"] for _, p in L) / len(L))
    pend = [x for x in L if x[1]["pct"] < 100]
    items, done = sum(5 - p["done"] for _, p in L), len(L) - len(pend)
    now = datetime.now(); greet = "Good morning" if now.hour < 12 else "Good afternoon" if now.hour < 18 else "Good evening"
    H(f'<p class="eyebrow">{now:%A} {now.day} {now:%B}</p><h1>{greet}, {E(ss.profile["name"])}.</h1><p class="sub">Welcome to Briefly. Here is where all your assignments stand today.</p>')
    l, r = st.columns([2, 3])
    with l:
        card(f'<div class="ringw">{ring(tot, 120)}<div><h3 style="margin:0 0 6px">Overall progress</h3><p class="sub">Across {len(L)} assignment{"" if len(L) == 1 else "s"}</p></div></div>')
        st.button("Open individual progress", key="toprog", on_click=nav, args=("progress",), use_container_width=True)
        card(f'<h3>Pending work</h3><span class="chip">{items} step{"" if items == 1 else "s"} to go</span><span class="chip">{done} finished</span>')
        for a, p in pend:
            with st.container(border=True, key=f"card_pend_{a.id}"):
                H(f'<div class="pend"><b>{E(a.name)}</b><div class="bar2"><i style="width:{p["pct"]}%;background:{col(p["pct"])}"></i></div><span class="sub" style="font-size:13px">Next: {p["next"]}</span></div>')
                st.button("Continue", key=f"cont_{a.id}", on_click=open_a, args=(a.id,))
        if not pend: st.caption("Everything is up to date.")
        card('<h3>Quick start</h3><p class="sub">Create a new assignment, then add its brief and marking criteria.</p>')
        st.button("+ New assignment", key="qs_new", type="primary", on_click=open_dlg, args=("new",), use_container_width=True)
    with r:
        t = date.today(); days = (date(t.year + (t.month == 12), t.month % 12 + 1, 1) - date(t.year, t.month, 1)).days
        off = date(t.year, t.month, 1).weekday(); ev = [e for e in events() if (e[0].year, e[0].month) == (t.year, t.month)]
        g = "".join(f'<div class="ch">{d}</div>' for d in "MTWTFSS") + "<div></div>" * off
        for d in range(1, days + 1):
            e = [x for x in ev if x[0].day == d]
            g += f'<div class="cd {"today" if d == t.day else ""} {"has" if e else ""}" title="{E(chr(10).join(x[1] for x in e))}">{d}{f"<i>{len(e)}</i>" if e else ""}</div>'
        card(f'<h3>{t:%B %Y}</h3><div class="cgrid">{g}</div>')
        up = sorted([e for e in events() if e[0] >= t], key=lambda e: e[0])[:5]
        card("<h3>Coming up</h3>" + ("".join(f'<div class="ev"><b>{fmt(d)}</b><span>{E(lbl)}</span></div>' for d, lbl in up)
                                      or '<p class="sub">No dates yet. Set a due date in Step 3 to see it here.</p>'))
        card('<h3>Tip</h3><p style="margin:0">Briefly never writes your assignment. Use Step 5 to check your draft against the marking criteria before you hand it in.</p>', "watch")


def progress_view():
    H('<p class="eyebrow">Overview · Individual progress</p><h1>Progress by assignment</h1><p class="sub">Each assignment is scored across five steps. The colour shows how far along it is.</p>'
      '<div class="legend"><span class="lgd red">0–35% just started</span><span class="lgd yel">36–70% in progress</span><span class="lgd grn">71–100% nearly done</span></div>')
    cols = st.columns(2)
    for i, a in enumerate(ss.A):
        p = prog(a)
        with cols[i % 2], st.container(border=True, key=f"card_prog_{a.id}"):
            steps = "".join(f'<span class="s5 {"ok" if ok else ""}">{"✓" if ok else "○"} {n}</span>' for n, ok in p["it"])
            H(f'<div class="ringw">{ring(p["pct"], 84, 42, 10)}<div style="flex:1"><h3 style="margin:0 0 2px">{E(a.name)}</h3><span class="sub">{p["done"]} of 5 steps done</span>'
              f'<div class="bar2"><i style="width:{p["pct"]}%;background:{col(p["pct"])}"></i></div></div></div><div class="steps5">{steps}</div>')
            st.button("Open this assignment", key=f"op_{a.id}", on_click=open_a, args=(a.id,))
    st.button("← Back to overview", key="bk1", on_click=nav, args=("home",))


def two_step_block(S: dict) -> None:
    """2-step toggle. Turning it on first emails a code to prove the inbox works; turning it off needs the password."""
    on, flow = bool(S.get("two_step")), ss.get("tfa_flow")
    shown = (not on) if flow else on
    v = st.toggle("Two-step verification", value=shown, key=f"tfa_t_{ss.tfa_n}")
    st.caption("After your password, enter a 6-digit code we email you. Codes expire after 10 minutes.")

    def reset():
        ss.tfa_flow = None; ss.tfa_n += 1
        for k in ("tfa_code", "tfa_pw", "tfa_err"): ss.pop(k, None)
    if flow is None and v != on:
        if v:
            try:
                ss.tfa_info = ss.be.start_two_step_setup(); ss.tfa_sent = time.time(); ss.tfa_flow = "enable"
            except BackendError as e:
                st.toast(f"⚠️ {e}"); ss.tfa_n += 1
        else:
            ss.tfa_flow = "disable"
        st.rerun()
    if flow and v == on:          # switched back: cancel
        reset(); st.rerun()
    if flow == "enable":
        info = ss.get("tfa_info") or {}
        st.info(f"We sent a code to {info.get('masked_email', 'your email')}. Enter it to turn on two-step verification.")
        if getattr(ss.be, "demo_codes", None): st.caption(f"Demo mode, no email is sent. Code: **{ss.be.demo_codes.get('enable_2fa', '')}**")
        code = st.text_input("6-digit code", key="tfa_code", max_chars=6)
        c1, c2 = st.columns(2)
        if c1.button("Turn on", key="tfa_ok", type="primary", use_container_width=True):
            try:
                ss.profile = ss.be.confirm_two_step(code); reset(); flash("Two-step verification is on"); st.rerun()
            except BackendError as e:
                ss.tfa_err = str(e)

        def _again():
            try:
                ss.be.start_two_step_setup(); return True
            except BackendError as e:
                st.toast(f"⚠️ {e}"); return False
        with c2: resend_box("tfa", ss.get("tfa_sent", 0.0), 30, _again)
        ferr(ss.get("tfa_err"))
    elif flow == "disable":
        pw = st.text_input("Enter your password to turn it off", type="password", key="tfa_pw")
        c1, c2 = st.columns(2)
        if c1.button("Turn off", key="tfa_off", use_container_width=True):
            try:
                ss.profile = ss.be.disable_two_step(pw); reset(); flash("Two-step verification is off"); st.rerun()
            except BackendError as e:
                ss.tfa_err = str(e)
        if c2.button("Keep it on", key="tfa_keep", use_container_width=True): reset(); st.rerun()
        ferr(ss.get("tfa_err"))


def settings_view():
    S = ss.profile["settings"]
    H('<p class="eyebrow">Settings</p><h1>Settings</h1><p class="sub">Storage, security, notifications and how Briefly looks.</p>')
    l, r = st.columns(2)

    def tg(k, t, d): st.toggle(t, value=bool(S.get(k)), key=f"set_{k}", help=d, on_change=save_setting, args=(k,)); st.caption(d)
    with l:
        used, quota = ss.be.storage_usage()
        with st.container(border=True, key="card_storage"):
            H(f'<h3>Storage</h3><p class="sub">Space used by your briefs, marking guides and chats.</p><div class="bar2 big"><i style="width:{used / quota * 100:.0f}%;background:var(--blue)"></i></div><p><b>{used:g} MB</b> of {quota:g} MB used</p>')
            c1, c2 = st.columns(2)
            if c1.button("Clear old drafts", key="clr", use_container_width=True):
                n = call(ss.be.clear_old_drafts); flash(f"Cleared {n} old draft(s)"); st.rerun()
            c2.download_button("Export all", data=ss.be.export_all(), file_name="briefly-export.zip", mime="application/zip", use_container_width=True)
        with st.container(border=True, key="card_security"):
            st.markdown("### Security")
            if ss.be.requires_login and not getattr(ss.be, "email_ready", True):
                st.warning("Email sending isn't set up on this server yet, so two-step codes and password resets "
                           "can't be sent. The app owner adds it in the Streamlit secrets (see SETUP.md).")
            st.button("🔑 Change password", key="pw", on_click=open_dlg, args=("pw",))
            hrs = list(SESSION_CHOICES)
            cur_h = int(S.get("session_hours") or 24)
            st.selectbox("Keep me signed in for", hrs, index=hrs.index(cur_h) if cur_h in hrs else hrs.index(24),
                         format_func=lambda h: SESSION_CHOICES[h], key="set_session_hours", on_change=save_setting,
                         args=("session_hours",))
            st.caption("Applies from your next sign-in. Until then, refreshing or reopening Briefly keeps you signed in.")
            two_step_block(S)
            tg("lock", "Lock after 10 minutes idle", "Sign out after 10 minutes without activity, even if the time above has not run out")
    with r:
        with st.container(border=True, key="card_notif"):
            st.markdown("### Notifications")
            tg("remind", "Due date reminders", "A reminder 3 days and 1 day before a due date")
            tg("plan", "Plan updates", "When a plan stage starts or runs late")
            tg("ann", "Class announcements", "Messages from your lecturer")
            tg("review", "Review results", "When your final check is ready")
        with st.container(border=True, key="card_look"):
            st.markdown("### Appearance"); st.caption("Choose light or dark mode for the whole app.")
            c1, c2 = st.columns(2)
            c1.button("☀️ Light", key="lt", on_click=set_dark, args=(False,), type="primary" if not ss.dark else "secondary", use_container_width=True)
            c2.button("🌙 Dark", key="dk", on_click=set_dark, args=(True,), type="primary" if ss.dark else "secondary", use_container_width=True)


def help_view():
    H('<p class="eyebrow">Help</p><h1>Common questions</h1><p class="sub">Tap a question to see the answer.</p>')
    for q, a in FAQ:
        with st.expander(q): st.write(a)
    st.button("← Back to overview", key="bk2", on_click=nav, args=("home",))


def pw_checklist(pw: str, confirm: str | None = None) -> None:
    """Live password rules under the field (inline validation)."""
    if not pw and not confirm:
        return
    rules = [("At least 8 characters", len(pw) >= 8), ("At least one letter", any(c.isalpha() for c in pw)),
             ("At least one number", any(c.isdigit() for c in pw))]
    if confirm is not None and confirm:
        rules.append(("Passwords match", confirm == pw))
    H('<ul class="pwrules" aria-live="polite">' + "".join(
        f'<li class="{"ok" if ok else "bad"}">{"✓" if ok else "✕"} {t}</li>' for t, ok in rules) + "</ul>")


def ferr(msg: str | None) -> None:
    if msg: H(f'<p class="ferr" role="alert">{E(msg)}</p>')


def resend_box(key: str, sent_at: float, cooldown: int, on_resend) -> None:
    """'Resend code' with a live countdown (a fragment re-runs every second, the rest of the page doesn't)."""
    @st.fragment(run_every=1)
    def _box():
        left = int(ss.get(f"{key}_sent", sent_at) + cooldown - time.time())
        if left > 0:
            st.button(f"Resend code ({left}s)", key=f"{key}_btn_wait", disabled=True, use_container_width=True)
        elif st.button("Resend code", key=f"{key}_btn", use_container_width=True):
            if on_resend():
                ss[f"{key}_sent"] = time.time()
                st.toast("📧 A new code is on its way.")
            st.rerun(scope="fragment")
    _box()


# ---- sign in
def do_sign_in():
    email, pw = (ss.get("si_email") or "").strip(), ss.get("si_pw") or ""
    if ss.get("_forgot_clicked"):
        return
    if not email:
        ss.si_err = "Enter your email address."; return
    if not pw:
        ss.si_err = "Enter your password."; return
    try:
        ss.be.sign_in(email, pw)
    except TwoFactorRequired as e:
        ss.mfa = dict(challenge=e.challenge, email=e.masked_email, msg=str(e), sent=time.time(), cooldown=e.resend_in)
        ss.si_err = None
        return
    except BackendError as e:
        ss.si_err = str(e); return
    after_login()


def pw_enter():
    """Enter in the password box signs in (unless a button click in the same run already handles it)."""
    if ss.get("forgot_link") or ss.get("si_btn"):
        return
    if ss.get("si_email") and ss.get("si_pw"):
        do_sign_in()


def goto(view: str):
    ss._forgot_clicked = view == "forgot"
    ss.auth_view, ss.si_err = view, None
    if view == "forgot":
        ss.fp = dict(step="email", email=(ss.get("si_email") or "").strip(), sent=0.0)


def signin_form():
    ss._forgot_clicked = False
    st.text_input("Email", key="si_email", placeholder="you@university.edu", autocomplete="email")
    st.text_input("Password", type="password", key="si_pw", on_change=pw_enter, autocomplete="current-password",
                  help="Use the eye icon to show or hide your password.")
    st.button("Forgot password?", key="forgot_link", on_click=goto, args=("forgot",))
    st.button("Sign in", key="si_btn", type="primary", on_click=do_sign_in, use_container_width=True)
    ferr(ss.get("si_err"))


# ---- sign up (live inline validation)
def do_sign_up():
    ss.su_tried = True
    name, course = ss.get("su_name", ""), ss.get("su_course", "")
    email, pw, pw2 = (ss.get("su_email") or "").strip(), ss.get("su_pw") or "", ss.get("su_pw2") or ""
    if not email or "@" not in email or password_problems(pw) or pw != pw2:
        return
    try:
        ss.be.sign_up(email, pw, name, course, password_confirm=pw2)
    except BackendError as e:
        ss.su_err = str(e); return
    ss.su_err = None
    after_login()
    ss.flash = "Welcome to Briefly! Your account is ready."


def signup_form():
    tried = ss.get("su_tried")
    st.text_input("Full name", key="su_name", autocomplete="name")
    st.text_input("Course (optional)", key="su_course", placeholder="For example, Business Year 2")
    email = st.text_input("Email", key="su_email", placeholder="you@university.edu", autocomplete="email")
    if (email or tried) and (not email.strip() or "@" not in email or "." not in email.split("@")[-1]):
        ferr("Enter a valid email address, like name@university.edu.")
    pw = st.text_input("Password", type="password", key="su_pw", autocomplete="new-password",
                       help="At least 8 characters with a letter and a number. Use the eye icon to show it.")
    if tried and not pw:
        ferr("Choose a password.")
    pw_checklist(pw)
    pw2 = st.text_input("Confirm password", type="password", key="su_pw2", autocomplete="new-password")
    if pw2 and pw2 != pw:
        ferr("The passwords do not match.")
    elif tried and not pw2:
        ferr("Type your password again to confirm it.")
    st.button("Create account", key="su_btn", type="primary", on_click=do_sign_up, use_container_width=True)
    ferr(ss.get("su_err"))


# ---- forgot password
def fp_enter():
    if not ss.get("fp_send"):
        fp_send()


def fp_send():
    fp = ss.fp
    email = (ss.get("fp_email") or "").strip()
    if not email or "@" not in email:
        ss.fp_err = "Enter the email address you signed up with."; return
    try:
        ss.fp_msg = ss.be.request_password_reset(email)
    except BackendError as e:
        ss.fp_err = str(e); return
    fp.update(step="code", email=email, sent=time.time())
    ss.fp_err = None


def fp_reset():
    fp = ss.fp
    code, pw, pw2 = (ss.get("fp_code") or "").strip(), ss.get("fp_pw") or "", ss.get("fp_pw2") or ""
    ss.fp_tried = True
    if len(code) != 6 or not code.isdigit():
        ss.fp_err = "Enter the 6-digit code from the email."; return
    if password_problems(pw) or pw != pw2:
        ss.fp_err = None; return
    try:
        ss.be.reset_password(fp["email"], code, pw, pw2)
    except BackendError as e:
        ss.fp_err = str(e); return
    for k in ("fp_code", "fp_pw", "fp_pw2", "fp_err", "fp_msg", "fp_tried"):
        ss.pop(k, None)
    ss.auth_view, ss.flash = "signin", "Password updated. Sign in with your new password."
    ss.si_email = fp["email"]


def forgot_view():
    fp = ss.setdefault("fp", dict(step="email", email="", sent=0.0))
    st.markdown("### Reset your password")
    if fp["step"] == "email":
        st.caption("Enter the email you signed up with. If it has an account, we'll email you a 6-digit code.")
        if "fp_email" not in ss: ss.fp_email = fp.get("email", "")
        st.text_input("Email", key="fp_email", autocomplete="email", on_change=fp_enter)
        st.button("Send reset code", key="fp_send", type="primary", on_click=fp_send, use_container_width=True)
    else:
        st.success(ss.get("fp_msg") or GENERIC_RESET_MESSAGE)
        st.caption(f"Sent to {fp['email']}. The code works once and expires in 15 minutes. Check your spam folder too.")
        if getattr(ss.be, "demo_codes", None): st.info(f"Demo mode, no email is sent. Your code is **{ss.be.demo_codes.get('reset', '')}**")
        st.text_input("6-digit code", key="fp_code", max_chars=6, placeholder="123456")
        pw = st.text_input("New password", type="password", key="fp_pw", autocomplete="new-password")
        pw_checklist(pw)
        pw2 = st.text_input("Confirm new password", type="password", key="fp_pw2", autocomplete="new-password")
        if pw2 and pw2 != pw: ferr("The passwords do not match.")
        elif ss.get("fp_tried") and (not pw or password_problems(pw)): ferr("Choose a new password that meets the rules above.")
        st.button("Reset password", key="fp_reset", type="primary", on_click=fp_reset, use_container_width=True)

        def _again():
            try:
                ss.be.request_password_reset(fp["email"]); return True
            except BackendError as e:
                st.toast(f"⚠️ {e}"); return False
        c1, c2 = st.columns(2)
        with c1: resend_box("fp", fp["sent"], 60, _again)
        c2.button("Use a different email", key="fp_other", on_click=lambda: fp.update(step="email"), use_container_width=True)
    ferr(ss.get("fp_err"))
    st.button("← Back to sign in", key="fp_back", on_click=goto, args=("signin",))


# ---- two-step code at sign in
def mfa_enter():
    if not ss.get("mfa_btn"):
        mfa_verify()


def mfa_verify():
    if not ss.get("mfa"):
        return
    code = (ss.get("mfa_code") or "").strip()
    if len(code) != 6 or not code.isdigit():
        ss.mfa_err = "Enter the 6-digit code from the email."; return
    try:
        ss.be.verify_login_code(ss.mfa["challenge"], code)
    except BackendError as e:
        ss.mfa_err = str(e); return
    after_login()


def mfa_cancel():
    ss.mfa, ss.mfa_err = None, None
    ss.pop("mfa_code", None)


def mfa_view():
    m = ss.mfa
    st.markdown("### Check your email")
    st.write(m["msg"])
    if getattr(ss.be, "demo_codes", None): st.info(f"Demo mode, no email is sent. Your code is **{ss.be.demo_codes.get('login', '')}**")
    st.text_input("6-digit code", key="mfa_code", max_chars=6, placeholder="123456", on_change=mfa_enter, autocomplete="one-time-code")
    st.button("Verify and sign in", key="mfa_btn", type="primary", on_click=mfa_verify, use_container_width=True)

    def _again():
        try:
            m["challenge"] = ss.be.resend_login_code(m["challenge"]); ss.mfa_err = None; return True
        except BackendError as e:
            st.toast(f"⚠️ {e}"); return False
    resend_box("mfa", m["sent"], m.get("cooldown", 30), _again)
    ferr(ss.get("mfa_err"))
    st.button("← Back to sign in", key="mfa_back", on_click=mfa_cancel)


def out_view():
    first = not ss.loaded
    H(f'<div class="outp"><div class="bigic">👋</div><h1>{"Welcome to Briefly" if first else "You are signed out"}</h1><p class="sub">'
      f'{"Sign in to see your assignments." if first else "Your assignments stay saved."}</p></div>')
    if not ss.be.requires_login:
        st.button("Sign back in", type="primary", on_click=after_login)
        return
    _, mid, _ = st.columns([1, 1.6, 1])
    with mid, st.container(border=True, key="card_auth"):
        if ss.get("mfa"):
            mfa_view()
        elif ss.auth_view == "forgot":
            forgot_view()
        else:
            t1, t2 = st.tabs(["Sign in", "Create account"])
            with t1: signin_form()
            with t2: signup_form()


# ------------------------------------------------------------------ the 5 steps
def step_read(a: Assignment):
    head(a, 1, "Let's read your assignment", "Add it and I will explain it in simple words.")
    l, r = st.columns([2, 3]); s = a.summary
    with l:
        uploader(a, "brief", "Drop your assignment here (PDF or Word)")
        paste_box(a, "brief", "Paste your assignment text here")
        if st.button("Explain it to me", key="explain", type="primary", use_container_width=True):
            if not a.brief_name: st.toast("Add your assignment first")
            elif call(ss.be.explain_brief, a.id, msg="Reading your assignment…"): st.rerun()
    with r:
        job = f'<p style="margin:0">{E(s["job"])}</p>' if s else PH
        card(f"<h3>Your main job</h3>{job}")
        card("<h3>The basics</h3>" + (f'<span class="chip">Due: {E(s["due"])}</span><span class="chip">Length: {E(s["words"])} words</span><span class="chip">Type: {E(s["type"])}</span>'
             if s else '<span class="chip">Due: [date]</span><span class="chip">Length: [words]</span><span class="chip">Type: [report, essay]</span>'))
        steps = s["steps"] if s else ["", "", ""]
        card('<h3>Steps to do</h3><div class="steps">' + "".join(f'<div><span class="dot">{i}</span>{E(t) or PH}</div>' for i, t in enumerate(steps, 1)) + "</div>")
        if s: card("<h3>Words to watch</h3>" + "".join(f'<p style="margin:0 0 6px"><b>{E(w[0])}:</b> {E(w[1])}</p>' for w in s["watch"]), "watch")


def step_mark(a: Assignment):
    head(a, 2, "What earns the marks", "Tell me where your marking guide is and I will show what teachers look for.")
    inc, crit = a.rubric_mode == "inc", a.criteria
    l, r = st.columns([2, 3])
    with l:
        with st.container(border=True, key=f"card_rm_{a.id}"):
            ch = st.radio("Where is your marking guide?", ["Separate file", "Inside my brief"], index=int(inc), horizontal=True, key=f"rm_{a.id}")
            want = "inc" if ch == "Inside my brief" else "sep"
            if want != a.rubric_mode:
                call(ss.be.update_assignment, a.id, rubric_mode=want, criteria=None); st.rerun()
        if inc:
            card(f'<b>{"✓ I will use the marking criteria written inside your brief" if a.brief_name else "Your brief is not added yet"}</b>'
                 f'<p class="sub" style="margin-top:6px">{E(a.brief_name) if a.brief_name else "Go back to Step 1 and add it first."}</p>')
            btn, need = "Find the marking criteria in my brief", a.brief_name
        else:
            uploader(a, "rubric", "Add your marking guide (PDF or Word)"); paste_box(a, "rubric", "Paste your marking guide here")
            btn, need = "Show me what teachers look for", a.rubric_name
        if st.button(btn, key="mark", type="primary", use_container_width=True):
            if not need: st.toast("Add your marking guide first")
            elif call(ss.be.extract_criteria, a.id, msg="Finding the marking criteria…"): st.rerun()
        card("<h3>Weight of each marking point</h3>" + (pie(crit) if crit else '<p class="sub">Your marking weights will appear here.</p>'))
    with r:
        op = ss.get(f"open_{a.id}", 0)
        for i, x in enumerate(crit or [None] * 3):
            with st.container(border=True, key=f"card_mp_{a.id}_{i}"):
                if x is None:
                    H(f'<div class="mp"><span>[Marking point {i + 1}]</span></div>{PH}'); continue
                H(f'<div class="mp"><span>{E(x["name"])} <span class="chip">{x["weight"]}%</span></span></div>')
                if op == i: H(f'<div class="two"><div class="top1"><b>Top marks</b>{E(x["top"])}</div><div class="lose"><b>Loses marks</b>{E(x["lose"])}</div></div>')
                st.button("Close" if op == i else "Open", key=f"mpb_{a.id}_{i}", on_click=toggle_open, args=(a.id, i))
        with st.container(border=True, key=f"card_chk_{a.id}"):
            st.markdown("**Check before you hand in**")
            names = [(crit[0]["name"] + " done") if crit else "First marking point done", (crit[1]["name"] + " done") if crit else "Second marking point done", "Length and format checked"]
            for i, t in enumerate(names):
                st.checkbox(t, value=a.checks[i], key=f"chk_{a.id}_{i}", on_change=save_check, args=(a.id, i))


def tick(aid: str, tid: str):
    call(ss.be.set_task_done, aid, tid, bool(ss.get(f"tk_{aid}_{tid}")))


def clear_task_keys(aid: str):
    for k in [k for k in ss.keys() if isinstance(k, str) and k.startswith(f"tk_{aid}_")]:
        del ss[k]


def build_plan(a: Assignment, inp: dict, why: str) -> bool:
    if not inp["due"]:
        st.toast("⚠️ Pick your due date first."); return False
    if not inp["hours"]:
        st.toast("⚠️ Enter how many hours you can spend."); return False
    if not inp["days"]:
        st.toast("⚠️ Choose at least one day you are free."); return False
    ok = call(ss.be.update_assignment, a.id, due=inp["due"], hours=f"{inp['hours']:g}", size=inp["difficulty"], bars=None) \
        and call(ss.be.make_plan, a.id, hours_unit=inp["hours_unit"], days=inp["days"], msg="Building your plan from your brief…")
    if ok:
        clear_task_keys(a.id); flash(why)
    return bool(ok)


def step_plan(a: Assignment):
    head(a, 3, "Plan your time", "Tell me the due date and your free time. I'll turn your brief into dated tasks.")
    l, r = st.columns([2, 3])
    p = a.plan if is_v2(a) else None
    pin = (a.plan or {}).get("inputs") or {}
    with l:
        with st.container(border=True, key=f"card_due_{a.id}"):
            due = st.date_input("When is it due?", value=date.fromisoformat(a.due) if a.due and date.fromisoformat(a.due) >= date.today() else None,
                                min_value=date.today(), key=f"due_{a.id}", format="DD/MM/YYYY")
            diff = st.radio("How hard is this assignment for you?", DIFF, index=DIFF.index(diff_of(a)), horizontal=True,
                            key=f"diff_{a.id}", help="Harder assignments get more research and drafting time.")
            c1, c2 = st.columns([3, 2], vertical_alignment="bottom")
            try:
                h0 = float(a.hours) if a.hours else None
            except ValueError:
                h0 = None
            hrs = c1.number_input("Hours you can spend", min_value=0.5, max_value=100.0, step=0.5, value=h0,
                                  placeholder="For example, 6", key=f"hrs_{a.id}")
            unit = c2.radio("Per", ["week", "day"], index=1 if pin.get("hours_unit") == "day" else 0, horizontal=True,
                            key=f"unit_{a.id}")
            d0 = [DAYS[i] for i in pin.get("days", range(7))]
            if hasattr(st, "pills"):
                sel = st.pills("Which days are you free?", DAYS, selection_mode="multi", default=d0, key=f"days_{a.id}")
            else:
                sel = st.multiselect("Which days are you free?", DAYS, default=d0, key=f"days_{a.id}")
            if unit == "day" and hrs and hrs > 16:
                ferr("That's more than 16 hours a day. Check the number.")
        inp = dict(due=due.isoformat() if due else "", difficulty=diff, hours=float(hrs or 0), hours_unit=unit,
                   days=sorted(DAYS.index(x) for x in (sel or [])))
        changed = bool(p) and (inp["due"] != pin.get("due") or inp["difficulty"] != pin.get("difficulty")
                               or abs(inp["hours"] - float(pin.get("hours") or 0)) > 1e-9
                               or inp["hours_unit"] != pin.get("hours_unit") or inp["days"] != sorted(pin.get("days", [])))
        if st.button("Update my plan" if a.plan else "Make my plan", key="mkplan", type="primary", use_container_width=True):
            if build_plan(a, inp, "Plan ready. Tick tasks off as you go."): st.rerun()
        elif changed and inp["due"] and inp["hours"] and inp["days"]:
            # inputs changed: regenerate automatically (the brief analysis is cached, so this is quick)
            if build_plan(a, inp, "Plan updated for your new dates and hours. Ticked tasks are kept."): st.rerun()
        if a.plan:
            c1, c2 = st.columns(2)
            c1.download_button("⬇ PDF", data=make_pdf(plan_lines(a)), file_name="briefly-plan.pdf", mime="application/pdf",
                               use_container_width=True, key="pdf")
            open_now = ss.sticky and ss.get("sticky_aid") == a.id
            c2.button("✕ Close sticky note" if open_now else ("📌 Reopen sticky note" if ss.get("sticky_aid") == a.id else "📌 Sticky note"),
                      key="stk", on_click=toggle_sticky, args=(a.id,), use_container_width=True, disabled=not p)
            if open_now:
                st.caption("Drag the note by its top bar anywhere on screen; drag its corner to resize. "
                           "Press ↗ on the note to keep it on top of other tabs and windows (Chrome or Edge 116+).")
    with r:
        if a.plan and not p:
            card('<h3>Update your plan</h3><p class="sub">This plan was made by an older version of Briefly. Press '
                 '<b>Update my plan</b> to get dated tasks built from your brief.</p>')
            st.button("Change my plan", key="rst", on_click=reset_plan, args=(a.id,))
            return
        if not p:
            card('<h3>Your timeline</h3><p class="sub">Fill in the boxes and press Make my plan. I read your brief and marking '
                 'guide, then split the work into specific, dated tasks.</p>' + PH + '<div class="ph" style="width:70%"></div>')
            if not a.brief_name:
                st.caption("Tip: add your brief in Step 1 first so the tasks match your assignment exactly.")
            return
        tasks = p["tasks"]
        tot_h = sum(t["hours"] for t in tasks) or 1
        done_h = sum(t["hours"] for t in tasks if t.get("done"))
        pct = round(done_h / tot_h * 100)
        due_d = date.fromisoformat(p["due"])
        left = (due_d - date.today()).days
        when = "today" if left == 0 else "tomorrow" if left == 1 else f"in {left} days" if left > 0 else f"{-left} days ago"
        ok_chip = "" if p.get("infeasible_warning") else '<span class="chip">✓ Fits your time</span>'
        card(f'<div class="ringw">{ring(pct, 96, 42, 10)}<div style="flex:1"><h3 style="margin:0 0 4px">{E(a.name)}: your plan</h3>'
             f'<span class="chip">Due {fmt(due_d)} ({when})</span><span class="chip">{E(MODE_LBL.get(p["mode"], p["mode"]))}</span>'
             f'<span class="chip">≈ {p["total_hours"]} h of work</span><span class="chip">{p["available_hours"]:g} h available</span>{ok_chip}'
             f'<div class="bar2"><i style="width:{pct}%;background:{col(pct)}"></i></div>'
             f'<span class="sub" style="font-size:13px">{sum(1 for t in tasks if t.get("done"))} of {len(tasks)} tasks done</span></div></div>')
        if p.get("infeasible_warning"):
            card(f'<h3>⚠ Not enough time</h3><p style="margin:0 0 6px">{E(p["infeasible_warning"])}</p><b>What to prioritise</b>'
                 '<ol style="margin:4px 0 0;padding-left:20px">' + "".join(f"<li>{E(x)}</li>" for x in p.get("priorities", [])) + "</ol>", "watch")
        rows = plan_data(a)["rows"]
        tl = "".join(f'<label>{E(x["name"])} <i>{fmt(x["start"])}{"" if x["start"] == x["end"] else " to " + fmt(x["end"])} · ≈{x["hours"]:g} h</i></label>'
                     f'<div class="track"><b style="left:{x["l"]}%;width:{x["w"]}%"></b></div>' for x in rows)
        card(f'<h3>Your timeline</h3><div class="gantt">{tl}</div>')
        weeks: dict[date, list] = {}
        for t in tasks:
            sd = date.fromisoformat(t["start"]); weeks.setdefault(sd - timedelta(days=sd.weekday()), []).append(t)
        for wi, (wk, items) in enumerate(sorted(weeks.items()), 1):
            wh = sum(t["hours"] for t in items)
            with st.container(border=True, key=f"card_wk_{a.id}_{wi}"):
                H(f'<div class="mp"><span>Week {wi} · {fmt(wk)} to {fmt(wk + timedelta(days=6))}</span><span class="chip">≈ {wh:g} h</span></div>')
                for t in items:
                    sd, ed = date.fromisoformat(t["start"]), date.fromisoformat(t["end"])
                    rng = f"{DAYS[sd.weekday()]} {fmt(sd)}" + ("" if sd == ed else f" to {DAYS[ed.weekday()]} {fmt(ed)}")
                    k = f"tk_{a.id}_{t['id']}"
                    st.checkbox(t["title"], value=bool(t.get("done")), key=k, on_change=tick, args=(a.id, t["id"]))
                    H(f'<p class="tdet">{rng} · ≈{t["hours"]:g} h · {E(t["detail"])}</p>')
        card("<h3>Word targets</h3>" + "".join(f'<div class="mp" style="padding:3px 0"><span style="font-weight:400">{E(n)}</span><span>{w:,}</span></div>'
                                              for n, w in p["sections"]))
        src = (p.get("brief") or {}).get("source")
        st.caption("Tasks were read from your brief by AI." if src == "ai" else
                   "Tasks were read from your brief's headings and marking criteria." if a.brief_name else
                   "Add your brief in Step 1 and press Update my plan to get tasks specific to it.")
        st.button("Change my plan", key="rst", on_click=reset_plan, args=(a.id,))


def step_ask(a: Assignment):
    head(a, 4, "Ask me anything", "Type or record your question. I answer using only your own documents.")
    l, r = st.columns([2, 3])
    with l:
        dot = '<span class="dot ok">✓</span>'
        card(f'<h3>I answer using only:</h3><div class="steps"><div>{dot}Your assignment brief</div><div>{dot}Your marking guide{" (in the brief)" if a.rubric_mode == "inc" else ""}</div><div>{dot}This assignment\'s chat</div></div>')
        with st.expander("+ Add class notes"):
            f = st.file_uploader("Class notes", type=["pdf", "docx", "doc", "txt"], key=f"up_notes_{a.id}", label_visibility="collapsed")
            if f is not None and ss.get(f"seen_notes_{a.id}") != (f.name, f.size):
                ss[f"seen_notes_{a.id}"] = (f.name, f.size); call(ss.be.upload_document, a.id, "notes", f.name, f.getvalue(), msg="Uploading…"); flash("Class notes added"); st.rerun()
    with r:
        st.caption("Try asking:")
        for c, q in zip(st.columns(3), ["What is the word limit?", "What should I include?", "How is it marked?"]):
            c.button(q, key=f"sug_{q}", on_click=do_ask, args=(a.id, q), use_container_width=True)
        for m in a.chat:
            if m["role"] == "me": H(f'<div class="chat"><div class="me">{E(m["text"])}</div></div>')
            else:
                src = f'<br><span class="chip" style="margin-top:8px">From: {E(m["source"])}</span>' if m.get("source") else ""
                H(f'<div class="chat"><div class="bot {"no" if m["role"] == "no" else ""}">{E(m["text"])}{src}</div></div>')
            if m.get("audio"): st.audio(base64.b64decode(m["audio"]), format="audio/wav")
        with st.form(f"askf_{a.id}", clear_on_submit=True):
            c1, c2 = st.columns([5, 1])
            q = c1.text_input("Your question", placeholder="Type your question", label_visibility="collapsed")
            sent = c2.form_submit_button("Send", use_container_width=True)
        if sent and q.strip() and call(ss.be.ask, a.id, q.strip(), msg="Looking in your documents…"): st.rerun()
        with st.expander("🎤 Ask with your voice"):
            n = ss.get(f"aud_n_{a.id}", 0)
            audio = st.audio_input("Record your question", key=f"aud_{a.id}_{n}")
            if audio is not None:
                ss[f"aud_n_{a.id}"] = n + 1            # new key = fresh, empty recorder next run
                call(ss.be.ask_voice, a.id, audio.getvalue(), msg="Sending your voice message…")
                st.rerun()


def step_review(a: Assignment):
    head(a, 5, "Check your final work", "Upload your finished assignment and I will check it against your brief and marking guide.")
    l, r = st.columns([2, 3]); rv = a.review
    with l:
        uploader(a, "final", "Drop your finished assignment here (PDF or Word)")
        paste_box(a, "final", "Paste your final text here")
        card(f'<b>I will check it against:</b><p class="sub" style="margin-top:4px">Your brief{" (with its marking criteria)" if a.rubric_mode == "inc" else " and your marking guide"}</p>')
        if st.button("Check my assignment", key="review", type="primary", use_container_width=True):
            if not a.final_name: st.toast("Add your finished assignment first")
            elif call(ss.be.review_final, a.id, msg="Checking your work…"): st.rerun()
    with r:
        if not rv:
            card(PH); card(PH + '<div class="ph"></div>'); return
        pct, c = rv["score"], rv["criteria"]
        cnt = lambda s: sum(1 for x in c if x["status"] == s)
        card(f'<div class="ringw">{ring(pct)}<div><h3 style="margin:0 0 6px">{"Looking strong" if pct >= 75 else "A few things to fix"}</h3>'
             f'<span class="chip">{cnt("met")} met</span><span class="chip">{cnt("part")} partly</span><span class="chip">{cnt("miss")} missing</span></div></div>')
        row = lambda s, body: f'<div class="rv {s}"><span class="ic">{ICON[s]}</span><div>{body}</div></div>'
        card("<h3>Marking criteria</h3>" + "".join(row(x["status"], f'<b>{E(x["name"])}</b> <span class="chip">{LBL[x["status"]]}</span><br><span class="sub">{E(x["note"])}</span>') for x in c))
        card("<h3>Brief requirements</h3>" + "".join(row(x["status"], E(x["text"])) for x in rv["requirements"]))
        first = sorted([x for x in c if x["status"] != "met"], key=lambda x: -x["weight"])
        card("<h3>Change these first</h3><ol style='margin:0;padding-left:20px'>" + "".join(f'<li>{E(x["name"])} (worth {x["weight"]}%)</li>' for x in first) + "</ol>", "watch")
        st.caption("I point out what to improve. I never rewrite your work for you.")


def work_view():
    a = cur()
    c = st.columns(5)
    for i, (s, _) in enumerate(STEPS):
        c[i].button(f"{'✓' if i < a.step else i + 1} {s}", key=f"st{i}", on_click=set_step, args=(i,), type="primary" if i == a.step else "secondary", use_container_width=True, help=STEPS[i][1])
    [step_read, step_mark, step_plan, step_ask, step_review][a.step](a)
    H(NOTE)
    n1, n2 = st.columns(2)
    if a.step: n1.button("← Back", key="back", on_click=set_step, args=(a.step - 1,))
    nx = ["Next: see what earns marks", "Next: plan your time", "Next: ask questions", "Next: review your work", "All done"][a.step]
    n2.button(nx, key="next", on_click=go_next)


# ------------------------------------------------------------------ main
def main():
    want = st.query_params.get("auth") if "auth" in st.query_params else None   # e.g. ?auth=forgot
    if want:
        del st.query_params["auth"]
    init()
    if want in ("signin", "forgot") and not ss.authed:
        goto(want)
    handle_bridge(bridge.render(cookie=ss.cookie_op, sticky=sticky_args()))
    a_step = cur().step if ss.authed and ss.view == "work" and ss.A else 0
    st.markdown(css(ss.dark, a_step), unsafe_allow_html=True)
    if ss.flash: st.toast(ss.flash); ss.flash = None
    if not ss.authed:
        out_view(); return
    sidebar(); header(); show_dialog()
    {"home": home_view, "progress": progress_view, "settings": settings_view, "help": help_view, "work": work_view}[ss.view]()
    footer()


main()
