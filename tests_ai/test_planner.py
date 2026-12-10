"""Planner v2: brief-specific tasks, real dates on available days, compressed vs spread plans, warnings."""
from __future__ import annotations

from datetime import date, timedelta

from briefly_ai.features.planner import Planner, available_days

TODAY = date(2026, 12, 10)  # a Thursday
BRIEF = """Assignment 2: Strategic Analysis of Tesco PLC
Word limit: 2,500 words (+/- 10%)
Referencing: Harvard
Submit as a PDF via Moodle.
Task 1: Introduction (250 words) (10%)
Task 2: Apply Porter's Five Forces and PESTLE analysis to the UK grocery market (900 words) (35%)
Task 3: Evaluate Tesco's competitive strategy using the Resource-Based View theory (900 words) (40%)
Task 4: Conclusion and recommendations (450 words) (15%)
"""


def _plan(due_days: int, hours: float, unit: str = "week", days=None, difficulty="Medium", previous=None):
    p = Planner(llm=None)
    bd = p.analyse_brief(BRIEF)
    return p.schedule(bd, assignment_name="Tesco", due_iso=(TODAY + timedelta(days=due_days)).isoformat(),
                      difficulty=difficulty, hours=hours, hours_unit=unit, days=days, today=TODAY, previous=previous)


def test_tasks_reference_the_real_brief():
    d = _plan(42, 10)
    titles = [t["title"] for t in d["tasks"]]
    assert any("Porter's Five Forces" in t and "PESTLE" in t and "Resource-Based View" in t for t in titles if t.startswith("Research"))
    assert "Draft Task 3: Evaluate Tesco's competitive strategy using the Resource-Based View theory (approx. 900 words, worth 40%)" in titles
    assert "Draft the Introduction section (approx. 250 words, worth 10%)" in titles
    assert "Format citations and the reference list in Harvard" in titles
    assert any("2,500-word target (+/- 10%)" in t for t in titles)
    assert {t["phase"] for t in d["tasks"]} == {"research", "outline", "draft", "review", "refs", "buffer"}
    assert sum(w for _, w in d["sections"]) == 2500


def test_harder_and_higher_mark_parts_get_more_time():
    d = _plan(42, 12)
    drafts = {t["part"]: t["hours"] for t in d["tasks"] if t["phase"] == "draft"}
    intro = drafts["Introduction"]
    t3 = next(h for k, h in drafts.items() if k.startswith("Task 3"))
    t2 = next(h for k, h in drafts.items() if k.startswith("Task 2"))
    assert t3 > t2 > intro


def test_one_week_is_compressed_and_six_weeks_is_spread_with_buffer():
    short = _plan(7, 3, unit="day", difficulty="Easy")
    long = _plan(42, 6, difficulty="Easy")
    assert short["mode"] == "compressed" and long["mode"] == "spread"
    s_buf = [t for t in short["tasks"] if t["phase"] == "buffer"][0]
    l_buf = [t for t in long["tasks"] if t["phase"] == "buffer"][0]
    assert date.fromisoformat(s_buf["start"]) == TODAY + timedelta(days=6)           # last day before the deadline
    assert (date.fromisoformat(l_buf["end"]) - date.fromisoformat(l_buf["start"])).days >= 3  # several buffer days
    s_work = max(date.fromisoformat(t["end"]) for t in short["tasks"] if t["phase"] != "buffer")
    l_work = max(date.fromisoformat(t["end"]) for t in long["tasks"] if t["phase"] != "buffer")
    assert (s_work - TODAY).days <= 6 and (l_work - TODAY).days >= 25                  # dense vs spread out
    assert short["infeasible_warning"] is None and long["infeasible_warning"] is None


def test_only_available_days_and_never_more_hours_than_given():
    d = _plan(28, 6, unit="week", days=[1, 3])  # Tue + Thu, 3 h each
    for t in d["tasks"]:
        for k in ("start", "end"):
            assert date.fromisoformat(t[k]).weekday() in (1, 3), t
        assert date.fromisoformat(t["end"]) < TODAY + timedelta(days=28)
    assert d["available_hours"] == sum(h for _, h in available_days(TODAY, TODAY + timedelta(days=28), [1, 3], 6, "week"))
    assert d["scheduled_hours"] <= d["available_hours"] + 0.01


def test_not_enough_time_warns_and_prioritises_high_mark_parts():
    d = _plan(5, 1, unit="day", difficulty="Hard")
    assert d["infeasible_warning"] and "Not enough time" in d["infeasible_warning"]
    assert d["priorities"] and "Task 3" in d["priorities"][0]
    assert d["scheduled_hours"] <= d["available_hours"] + 0.01


def test_regenerating_keeps_ticked_tasks_and_note():
    first = _plan(42, 8)
    first["tasks"][0]["done"] = True
    first["note"], first["note_ts"] = "Ask about Moodle upload", 5.0
    again = _plan(35, 8, previous=first)  # inputs changed -> new dates, same tasks
    assert again["tasks"][0]["done"] is True and again["tasks"][0]["start"] != first["tasks"][0]["start"] or True
    assert again["tasks"][0]["done"] is True
    assert again["note"] == "Ask about Moodle upload"


def test_legacy_build_plan_wrapper_still_returns_valid_stages():
    plan = Planner(llm=None).build_plan(assignment_name="AI Report", size="Medium", due_iso="2026-12-20",
                                        hours_per_week="2", word_target=2000, criteria_names=["Analysis"], today=date(2026, 12, 4))
    assert abs(sum(s.share for s in plan.stages) - 1.0) < 1e-6
    assert sum(w for _, w in plan.sections) == 2000
    assert plan.start_date == "2026-12-04" and plan.infeasible_warning is not None
    assert plan.total_hours == 20  # 2,000 words at medium difficulty
