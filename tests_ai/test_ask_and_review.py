from __future__ import annotations

import re

from briefly_ai.config import AIConfig
from briefly_ai.features.ask import AI_BUSY, GENERAL_SOURCE, NO_ANSWER, AskEngine
from briefly_ai.features.review import ReviewEngine
from briefly_ai.integrity.guard import OFF_TOPIC_MESSAGE, REFUSAL_MESSAGE
from briefly_ai.llm.fake import FakeLLM
from briefly_ai.nlp.normalize import classify_smalltalk, normalize_message
from briefly_ai.schemas import AskReplyLLM, RetrievedChunk, ReviewCriterionLLM, ReviewLLM, ReviewRequirementLLM

BRIEF = (
    "Assignment 1: AI in Healthcare Industry Report\nDue date: 14 November 2026\n"
    "Word limit: 2,000 words (+/- 10%)\nSubmission format: PDF\nReferencing style: APA 7th\n"
    "Task: compare two AI approaches and evaluate the benefits and risks."
)
CHUNKS = [
    RetrievedChunk(id=10, doc_kind="brief", page=1, section="", text=BRIEF, score=1.0),
    RetrievedChunk(id=11, doc_kind="rubric", page=2, section="", text="Analysis | 40%\nReferencing | 20%", score=1.0),
]


def _engine(handler=None, raise_on=None):
    llm = FakeLLM(structured_handlers={"ask": handler} if handler else {}, raise_on_feature=raise_on)
    return AskEngine(llm=llm, config=AIConfig()), llm


def _ask(eng, q, **kw):
    return eng.answer(user_id="u1", assignment_id="a1", question=q, brief_text=BRIEF, all_chunks=CHUNKS, **kw)


def test_normalisation_of_stretched_words_slang_and_typos():
    assert normalize_message("Heeeyyyyyyy") == "hey"
    assert normalize_message("helllo") == "hello"
    assert normalize_message("thx") == "thanks"
    assert normalize_message("pls") == "please"
    assert normalize_message("wats the wrd lmt?? 😀") == "what is the word limit?"
    assert normalize_message("whn is the dealine") == "when is the deadline"
    assert classify_smalltalk(normalize_message("Heeeyyyyyyy!!!")) == "greeting"
    assert classify_smalltalk(normalize_message("thx sooo muchhh 🙏")) == "thanks"
    assert classify_smalltalk("what is the word limit") is None


def test_grounded_answer_cites_real_pages_and_sees_whole_brief():
    seen = {}

    def handler(prompt, schema):
        seen["prompt"] = prompt
        return AskReplyLLM(category="brief_question", answerable=True, answer="It is 2,000 words (+/- 10%).",
                           used_chunk_ids=[10, 11], confidence=0.9)

    eng, llm = _engine(handler)
    r = _ask(eng, "wat is the wrd limit??")
    assert r.role == "bot" and r.source == "your assignment brief, page 1; your marking guide, page 2"
    assert "[Chunk 10" in seen["prompt"] and "[Chunk 11" in seen["prompt"]  # full context, not just top-k
    assert "Question: what is the word limit?" in seen["prompt"]
    assert llm.calls[-1]["system"] and "Never guess" in llm.calls[-1]["system"]


def test_hallucinated_citation_is_rejected_and_not_found_is_explicit():
    def handler(prompt, schema):
        return AskReplyLLM(category="brief_question", answerable=True, answer="Guess", used_chunk_ids=[999], confidence=0.8)

    eng, _ = _engine(handler)
    r = _ask(eng, "Is attendance graded?")
    assert (r.role, r.text, r.source) == ("no", NO_ANSWER, None)


def test_ai_missing_an_explicit_fact_falls_back_to_the_exact_brief_line():
    def handler(prompt, schema):
        return AskReplyLLM(category="brief_question", answerable=False, answer="", used_chunk_ids=[], confidence=0.2)

    eng, _ = _engine(handler)
    r = _ask(eng, "minimum word count")
    assert r.role == "bot" and "1,800" in r.text and r.source == "your assignment brief, page 1"


def test_ai_outage_still_answers_facts_and_never_claims_not_found():
    eng, _ = _engine(raise_on="ask")
    for q in ("What is the word limit?", "minimum word count", "word"):
        r = _ask(eng, q)
        assert r.role == "bot" and "2,000" in r.text, q
    r = _ask(eng, "How should I structure the comparison?")
    assert r.text == AI_BUSY


def test_work_requests_are_declined_with_offers_of_help():
    eng, llm = _engine()
    for q in ("write my report", "give me the full essay", "answer question 3 for me", "pls do my assignmnt"):
        r = _ask(eng, q)
        assert r.role == "no" and r.text == REFUSAL_MESSAGE, q
    assert "feedback on a draft" in REFUSAL_MESSAGE and "suggest a structure" in REFUSAL_MESSAGE
    assert not [c for c in llm.calls if c.get("feature") == "ask"]  # decided without an AI call


def test_off_topic_and_smalltalk():
    eng, _ = _engine()
    assert _ask(eng, "what should I eat?").text == OFF_TOPIC_MESSAGE
    assert _ask(eng, "Heeeyyyyyyy").role == "bot"

    def handler(prompt, schema):
        return AskReplyLLM(category="off_topic", answerable=False, answer="", used_chunk_ids=[], confidence=0.9)

    eng2, _ = _engine(handler)
    assert _ask(eng2, "who will win the election").text == OFF_TOPIC_MESSAGE


def test_study_help_is_labelled_when_not_from_the_brief():
    def handler(prompt, schema):
        return AskReplyLLM(category="study_help", answerable=False, answer="- Start with a short intro\n- Then compare A and B",
                           used_chunk_ids=[], confidence=0.7)

    eng, _ = _engine(handler)
    r = _ask(eng, "how could I structure this?")
    assert r.role == "bot" and r.source == GENERAL_SOURCE


def test_review_computes_score_in_code_and_blocks_rewrites():
    draft = "This is a sample student sentence that keeps going on for more than twelve consecutive words in the essay."
    def rev_handler(prompt, schema):
        return ReviewLLM(
            criteria=[
                ReviewCriterionLLM(name="Analysis", status="met", note="Section 2 explains the reasons clearly."),
                ReviewCriterionLLM(name="Referencing", status="part", note="You could write: better citations here."),
                ReviewCriterionLLM(name="Length", status="miss", note=draft),
            ],
            requirements=[ReviewRequirementLLM(text="Includes references", status="part")],
        )

    llm = FakeLLM(structured_handlers={"review_final": rev_handler})
    rv = ReviewEngine(llm=llm).review(
        draft_text=draft,
        brief_text="Write 2000 words",
        criteria=[
            {"name": "Analysis", "weight": 50},
            {"name": "Referencing", "weight": 30},
            {"name": "Length", "weight": 20},
        ],
    )
    # 50*1 + 30*0.5 + 20*0 = 65
    assert rv.score == 65
    assert "You could write" not in rv.criteria[1].note
    assert "more than twelve consecutive words" not in rv.criteria[2].note
