from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import pytest

from briefly_ai.llm.fake import FakeLLM
from briefly_ai.schemas import AskReplyLLM, BriefSummaryLLM, CriterionGuidanceLLM, CriterionGuidanceListLLM, ReviewCriterionLLM, ReviewLLM, ReviewRequirementLLM
from briefly_backend.auth import GENERIC_RESET_MESSAGE, password_problems
from briefly_backend.config import BackendConfig
from briefly_backend.errors import BackendError, SessionExpired, TwoFactorRequired
from briefly_backend.facade import RealBackend
from tests_backend.conftest import FakePool

PW = "Password123"


class FakeMailer:
    configured = True

    def __init__(self):
        self.sent: list[dict] = []

    def send(self, to, subject, text, html=None):
        self.sent.append({"to": to, "subject": subject, "text": text})

    def last_code(self) -> str:
        return re.search(r"\b(\d{6})\b", self.sent[-1]["text"]).group(1)


def _fake_llm() -> FakeLLM:
    def handler(prompt: str, schema):
        if schema is BriefSummaryLLM:
            return BriefSummaryLLM(job="Write a 1,500-word report.", type="report", steps=["Read brief", "Research", "Write"], requirements=["1,500 words"])
        if schema is CriterionGuidanceListLLM:
            return CriterionGuidanceListLLM(criteria=[CriterionGuidanceLLM(name="Analysis", top="Clear reasons.", lose="No reasons.")])
        if schema is AskReplyLLM:
            if "question: what is the word limit?" in prompt.lower():
                cid = int(re.search(r"\[Chunk (\d+)", prompt).group(1))
                return AskReplyLLM(category="brief_question", answerable=True, answer="The word limit is 1,500 words.", used_chunk_ids=[cid], confidence=0.9)
            return AskReplyLLM(category="brief_question", answerable=False, answer="", used_chunk_ids=[], confidence=0.1)
        if schema is ReviewLLM:
            return ReviewLLM(criteria=[ReviewCriterionLLM(name="Analysis", status="met", note="Section 1 is clear.")],
                             requirements=[ReviewRequirementLLM(text="1,500 words", status="part")])
        raise NotImplementedError(schema)

    return FakeLLM(structured_handlers={"explain_brief": handler, "extract_criteria": handler, "ask": handler, "review_final": handler})


def _be(pool=None, mailer=None):
    pool = pool or FakePool()
    cfg = BackendConfig(database_url="fake", database_url_direct="fake", gemini_api_key="fake", default_quota_mb=10.0)
    return RealBackend(pool=pool, llm=_fake_llm(), config=cfg, mailer=mailer or FakeMailer()), pool


def test_lockout_idle_lock_and_user_isolation():
    be_a, pool = _be()
    be_a.sign_up("alice@uni.edu", PW, "Alice", "CS")
    a = be_a.create_assignment("Alice Assignment")
    a = be_a.upload_document(a.id, "brief", text="Word limit is 1,500 words. Due 14 November 2026.")
    a = be_a.ask(a.id, "What is the word limit?")
    assert a.chat[-1]["role"] == "bot"

    be_b, _ = _be(pool)
    be_b.sign_up("bob@uni.edu", PW, "Bob", "Law")
    assert be_b.list_assignments() == [] and be_b.search_history("word") == []
    with pytest.raises(BackendError):
        be_b.rename_assignment(a.id, "Hacked")

    for _ in range(5):
        with pytest.raises(BackendError):
            be_b.sign_in("alice@uni.edu", "wrongpass1")
    with pytest.raises(BackendError, match="15 minutes"):
        be_b.sign_in("alice@uni.edu", PW)

    # Idle lock is optional now (off by default so "keep me signed in" works); when on it still applies.
    alice_sess = pool.db["sessions"][0]
    alice_sess["last_seen_at"] = datetime.now(timezone.utc) - timedelta(minutes=15)
    assert be_a.list_assignments()  # lock off: still signed in
    be_a.save_settings({"lock": True})
    alice_sess["last_seen_at"] = datetime.now(timezone.utc) - timedelta(minutes=15)
    with pytest.raises(SessionExpired):
        be_a.list_assignments()


def test_sign_up_validates_and_stores_only_a_hash():
    assert password_problems("short1") == ["Use at least 8 characters."]
    assert password_problems("longpassword") == ["Include at least one number."]
    assert password_problems("12345678") == ["Include at least one letter."]
    assert password_problems("abcdefg1") == []
    be, pool = _be()
    for pw, conf, msg in [("short1", "short1", "8 characters"), ("onlyletters", "onlyletters", "number"),
                          ("12345678", "12345678", "letter"), ("Password1", "Password2", "do not match")]:
        with pytest.raises(BackendError, match=msg):
            be.sign_up("new@uni.edu", pw, "N", password_confirm=conf)
    with pytest.raises(BackendError, match="valid email"):
        be.sign_up("not-an-email", PW, "N", password_confirm=PW)
    assert be.sign_up("new@uni.edu", PW, "N", password_confirm=PW)
    stored = pool.db["users"][0]["password_hash"]
    assert PW not in stored and stored.startswith(("$argon2", "pbkdf2_sha256$"))


def test_login_needs_email_and_correct_password():
    be, _ = _be()
    be.sign_up("x@uni.edu", PW, "X")
    be.sign_out()
    with pytest.raises(BackendError):
        be.sign_in("x@uni.edu", "")
    with pytest.raises(BackendError, match="Incorrect email or password"):
        be.sign_in("x@uni.edu", "Wrong12345")
    with pytest.raises(BackendError, match="Incorrect email or password"):
        be.sign_in("nobody@uni.edu", PW)  # same message: does not reveal which accounts exist
    assert be.sign_in("X@Uni.edu ", PW) is True


def test_forgot_password_flow():
    mail = FakeMailer()
    be, pool = _be(mailer=mail)
    be.sign_up("r@uni.edu", PW, "R")
    other, _ = _be(pool, mail)
    other.sign_in("r@uni.edu", PW)  # a second signed-in device

    assert be.request_password_reset("ghost@uni.edu") == GENERIC_RESET_MESSAGE and not mail.sent
    assert be.request_password_reset("r@uni.edu") == GENERIC_RESET_MESSAGE and len(mail.sent) == 1
    code = mail.last_code()
    assert "15 minutes" in mail.sent[-1]["text"]

    with pytest.raises(BackendError, match="8 characters"):
        be.reset_password("r@uni.edu", code, "short1", "short1")       # same rules as sign-up
    with pytest.raises(BackendError, match="not right"):
        be.reset_password("r@uni.edu", "000000" if code != "000000" else "111111", "NewPass456", "NewPass456")
    be.reset_password("r@uni.edu", code, "NewPass456", "NewPass456")
    with pytest.raises(BackendError):
        be.reset_password("r@uni.edu", code, "Another789", "Another789")  # single use
    with pytest.raises(SessionExpired):
        other.list_assignments()                                      # signed out everywhere
    with pytest.raises(BackendError):
        be.sign_in("r@uni.edu", PW)
    assert be.sign_in("r@uni.edu", "NewPass456")

    # expiry
    pool.db["auth_codes"].clear()
    be.request_password_reset("r@uni.edu")
    pool.db["auth_codes"][-1]["expires_at"] = datetime.now(timezone.utc) - timedelta(seconds=1)
    with pytest.raises(BackendError, match="expired"):
        be.reset_password("r@uni.edu", mail.last_code(), "Fresh1234", "Fresh1234")


def test_two_step_enable_login_attempts_resend_and_single_use():
    mail = FakeMailer()
    be, pool = _be(mailer=mail)
    be.sign_up("t@uni.edu", PW, "T")
    be.save_settings({"two_step": True})
    assert be.get_profile()["settings"]["two_step"] is False  # cannot be switched on without a verified code

    info = be.start_two_step_setup()
    assert info["masked_email"].endswith("@uni.edu")
    with pytest.raises(BackendError):
        be.confirm_two_step("999999" if mail.last_code() != "999999" else "888888")
    assert be.confirm_two_step(mail.last_code())["settings"]["two_step"] is True
    be.sign_out()

    with pytest.raises(TwoFactorRequired) as ei:
        be.sign_in("t@uni.edu", PW)
    ch = ei.value.challenge
    assert be.session_token is None and "10 minutes" in mail.sent[-1]["text"]
    wrong = "000000" if mail.last_code() != "000000" else "111111"
    for i in range(4):
        with pytest.raises(BackendError, match="attempt"):
            be.verify_login_code(ch, wrong)
    with pytest.raises(BackendError, match="Too many"):
        be.verify_login_code(ch, wrong)          # 5th wrong attempt kills the code
    with pytest.raises(BackendError):
        be.verify_login_code(ch, mail.last_code())

    with pytest.raises(BackendError, match="wait"):
        be.resend_login_code(ch)                 # cooldown
    pool.db["auth_codes"][-1]["created_at"] -= timedelta(seconds=31)
    ch2 = be.resend_login_code(ch)
    code = mail.last_code()
    assert be.verify_login_code(ch2, code) and be.session_token
    be.sign_out()
    with pytest.raises(BackendError):
        be.verify_login_code(ch2, code)          # single use

    # turning it off needs the password
    pool.db["auth_codes"][-1]["created_at"] -= timedelta(seconds=31)
    with pytest.raises(TwoFactorRequired) as ei:
        be.sign_in("t@uni.edu", PW)
    be.verify_login_code(ei.value.challenge, mail.last_code())
    with pytest.raises(BackendError, match="incorrect"):
        be.disable_two_step("wrong-password1")
    assert be.disable_two_step(PW)["settings"]["two_step"] is False
    be.sign_out()
    assert be.sign_in("t@uni.edu", PW) is True  # no code needed any more


def test_keep_me_signed_in_duration_and_cookie_resume():
    be, pool = _be()
    be.sign_up("s@uni.edu", PW, "S")
    assert be.get_profile()["settings"]["session_hours"] == 24
    with pytest.raises(BackendError):
        be.save_settings({"session_hours": 5})        # only the listed choices
    be.save_settings({"session_hours": 720})
    first = be.session_expires_at
    assert timedelta(hours=23) < first - datetime.now(timezone.utc) <= timedelta(hours=24)  # current session unchanged
    be.sign_out()
    be.sign_in("s@uni.edu", PW)                         # applies from the next login
    token = be.session_token
    assert timedelta(days=29) < be.session_expires_at - datetime.now(timezone.utc) <= timedelta(days=30)

    fresh, _ = _be(pool)                                # page refresh / reopened site: new app session
    assert fresh.resume_session(token) and fresh.get_profile()["name"] == "S"
    assert not fresh.resume_session("forged-token")

    sess = next(x for x in pool.db["sessions"] if x["user_id"] == fresh._active_user_id)
    sess["expires_at"] = datetime.now(timezone.utc) - timedelta(seconds=1)
    again, _ = _be(pool)
    assert not again.resume_session(token)              # expired -> back to login
    with pytest.raises(SessionExpired):
        fresh.list_assignments()


def test_signing_in_again_quickly_reuses_the_code_just_sent():
    mail = FakeMailer()
    be, pool = _be(mailer=mail)
    be.sign_up("q@uni.edu", PW, "Q")
    be.start_two_step_setup()
    be.confirm_two_step(mail.last_code())
    be.sign_out()
    with pytest.raises(TwoFactorRequired):
        be.sign_in("q@uni.edu", PW)
    n, code = len(mail.sent), mail.last_code()
    with pytest.raises(TwoFactorRequired) as ei:      # e.g. the student pressed Sign in twice
        be.sign_in("q@uni.edu", PW)
    assert len(mail.sent) == n                         # no second email
    assert be.verify_login_code(ei.value.challenge, code)
