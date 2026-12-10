"""Normalise chat input before intent detection and retrieval.

Handles the ways students really type:
  - stretched words:   "Heeeyyyyyyy" -> "hey", "helllo" -> "hello", "pleaseeee" -> "please"
  - chat shorthand:    "thx" -> "thanks", "pls" -> "please", "u" -> "you", "wrd lmt" -> "word limit"
  - common typos:      "dealine" -> "deadline", "refrence" -> "reference", "wrod" -> "word"
  - noise:             emojis, repeated punctuation ("??!!"), stray symbols

The original message is still what the student sees in the chat; only the processing uses this version.
Spelling correction is deliberately conservative: a word is changed only when it is not a known word and
exactly one known word is within a small edit distance. Words from the student's own brief count as known,
so names and subject terms are never "corrected" away.
"""
from __future__ import annotations

import re
from functools import lru_cache
from itertools import product
from typing import Iterable, Optional

# Chat shorthand and frequent misspellings -> intended words (applied to whole tokens only).
SLANG: dict[str, str] = {
    "thx": "thanks", "thnx": "thanks", "thanx": "thanks", "thanq": "thank you", "tnx": "thanks", "tx": "thanks",
    "ty": "thank you", "tysm": "thank you so much", "tq": "thank you", "thku": "thank you",
    "pls": "please", "plz": "please", "plss": "please", "pleas": "please", "plese": "please", "pleae": "please",
    "u": "you", "ya": "you", "yu": "you", "ur": "your", "urs": "yours", "r": "are", "y": "why", "n": "and",
    "hw": "homework", "assgn": "assignment", "assgmt": "assignment", "assignmnt": "assignment", "assigment": "assignment",
    "asignment": "assignment", "asg": "assignment", "wat": "what", "wut": "what", "wht": "what", "whats": "what is",
    "wats": "what is", "hows": "how is", "wheres": "where is", "whens": "when is", "idk": "i do not know",
    "dunno": "do not know", "gonna": "going to", "wanna": "want to", "gotta": "have to", "abt": "about",
    "bc": "because", "cuz": "because", "coz": "because", "cos": "because", "b4": "before", "2day": "today",
    "2moro": "tomorrow", "tmrw": "tomorrow", "tmr": "tomorrow", "pic": "picture", "msg": "message",
    "info": "information", "req": "requirement", "reqs": "requirements", "wrd": "word", "wrds": "words",
    "lmt": "limit", "wc": "word count", "wordcount": "word count", "wordlimit": "word limit", "ref": "reference",
    "refs": "references", "biblio": "bibliography", "intro": "introduction", "conc": "conclusion", "lit": "literature",
    "approx": "approximately", "min": "minimum", "max": "maximum", "esp": "especially", "ok": "okay", "k": "okay",
    "kk": "okay", "okie": "okay", "yep": "yes", "yup": "yes", "yeah": "yes", "ye": "yes", "nah": "no", "nope": "no",
    "hiya": "hi", "heya": "hey", "helo": "hello", "hii": "hi", "hai": "hi", "sup": "what is up", "gm": "good morning",
    "teh": "the", "adn": "and", "waht": "what", "hwo": "how", "whne": "when", "wehre": "where", "taht": "that",
    "recieve": "receive", "refrence": "reference", "refrences": "references", "referance": "reference",
    "dealine": "deadline", "deadine": "deadline", "dedline": "deadline", "critera": "criteria", "criterias": "criteria",
    "rubic": "rubric", "rubrik": "rubric", "essey": "essay", "eassy": "essay", "reprot": "report", "repot": "report",
    "submision": "submission", "submittion": "submission", "sumbit": "submit", "submitt": "submit",
    "lenght": "length", "lengh": "length", "wich": "which", "becuase": "because", "becasue": "because",
    "whn": "when", "wen": "when", "wer": "where", "shud": "should", "shld": "should", "cud": "could", "cld": "could",
    "wud": "would", "wld": "would", "ppl": "people", "gr8": "great", "thru": "through", "tho": "though",
    "bcoz": "because", "becoz": "because", "hv": "have", "hav": "have", "dont": "do not", "doesnt": "does not",
    "cant": "cannot", "wont": "will not", "im": "i am", "ive": "i have", "isnt": "is not", "whos": "who is",
    "definately": "definitely", "seperate": "separate", "untill": "until", "occured": "occurred",
}

# Small core vocabulary. It only needs the words students use when talking about assignments and
# the targets of stretched words; the brief's own words are added at runtime.
_CORE = """
a about above after again against all also am an and any are as ask asked at be because been before being
below between both but by can cannot could did do does doing done down during each few for from further get
give go going good got had has have having he her here hers him his how i if in into is it its just know
let like make many me might more most must my need no nor not now of off on once only or other our out over
own please put same say she should show so some such tell than thank thanks that the their them then there
these they this those through to too try under until up use very want was way we well were what when where
which while who whom why will with would yes yet you your yours yourself okay sure great cool nice awesome
hi hey hello hiya howdy morning afternoon evening night bye goodbye later cheers welcome sorry help helpful
assignment assignments brief briefs task tasks question questions answer answers essay essays report reports
word words limit limits count length minimum maximum least most page pages deadline due date dates submit
submission submitted format pdf docx file files reference references referencing citation citations cite style
apa harvard mla ieee chicago bibliography introduction conclusion abstract section sections chapter heading
headings structure plan planning outline draft drafts drafting write writing written read reading research
source sources evidence analysis analyse analyze evaluate evaluation compare comparison contrast discuss
discussion explain explanation describe description justify argue argument critically critical reflect
reflection marks mark marking grade grades graded grading rubric criteria criterion weight weighting worth
percent percentage pass fail distinction merit feedback lecturer tutor teacher module course class lecture
notes topic topics theory theories concept concepts method methods methodology results findings recommend
recommendations literature review appendix appendices table tables figure figures diagram data example
examples include included includes including required requirement requirements need needed allowed extension
late penalty plagiarism group individual presentation slides poster video code project lab case study portfolio
week weeks day days today tomorrow hour hours time first second third fourth fifth last next long short many
much one two three four five six seven eight nine ten hundred thousand approximately around roughly exactly
mean means meaning what's okay alright really very so much lot lots also another anything something nothing
""".split()

_GREETING_WORDS = {"hi", "hey", "hello", "howdy", "yo", "hiya", "greetings", "morning", "afternoon", "evening",
                   "good", "there", "bot", "briefly", "again", "everyone", "all", "what", "is", "up"}
_THANKS_WORDS = {"thanks", "thank", "you", "so", "much", "a", "lot", "very", "cheers", "great", "awesome",
                 "perfect", "okay", "cool", "nice", "got", "it", "that", "helps", "helped", "helpful", "appreciate",
                 "appreciated", "ok", "sure", "alright", "fine", "brilliant", "amazing", "love"}
_BYE_WORDS = {"bye", "goodbye", "later", "see", "you", "cya", "night", "good", "for", "now", "that", "is", "all",
              "thanks", "thank"}

_EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF\U00002190-\U000021FF\U00002B00-\U00002BFF"
    "\U0000FE0F\U0000200D]+"
)
_KEEP_CHARS_RE = re.compile(r"[^\w\s?.,'%/&+:-]")
_RUN_RE = re.compile(r"([a-z])\1+")
_PUNCT_RUN_RE = re.compile(r"([?.!,])\1+")
_TOKEN_RE = re.compile(r"[A-Za-z]+|\d[\d,]*(?:\.\d+)?|[^\sA-Za-z\d]")


def _variants(word: str, limit: int = 64) -> list[str]:
    """All ways to shrink each run of a repeated letter to one or two letters ('heeyy' -> hey, heyy, heey...)."""
    parts = [(m.group(1), len(m.group(0))) for m in re.finditer(r"([a-z])\1*", word)]
    choices = [[ch] if n == 1 else [ch, ch * 2] for ch, n in parts]
    out: list[str] = []
    for combo in product(*choices):
        out.append("".join(combo))
        if len(out) >= limit:
            break
    return out


def _osa_distance(a: str, b: str, cap: int = 3) -> int:
    """Optimal-string-alignment distance (Levenshtein + adjacent swaps), stopping early above cap."""
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev2: Optional[list[int]] = None
    prev = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if prev2 is not None and i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                cur[j] = min(cur[j], prev2[j - 2] + 1)
        if min(cur) > cap:
            return cap + 1
        prev2, prev = prev, cur
    return prev[-1]


@lru_cache(maxsize=1)
def _core_vocab() -> frozenset[str]:
    return frozenset(_CORE) | frozenset(SLANG.values()) | frozenset(
        w for v in SLANG.values() for w in v.split()
    )


def build_vocab(extra_texts: Iterable[str] = ()) -> frozenset[str]:
    words = set(_core_vocab())
    for t in extra_texts:
        words.update(w.lower() for w in re.findall(r"[A-Za-z]{2,}", t or ""))
    return frozenset(words)


def _fix_word(tok: str, vocab: frozenset[str]) -> str:
    low = tok.lower()
    if low in SLANG:
        return SLANG[low]
    if low in vocab:
        return low
    # Stretched letters: try every shrink and take the first that is a real word.
    if _RUN_RE.search(low):
        for v in sorted(_variants(low), key=len):
            if v in SLANG:
                return SLANG[v]
            if v in vocab:
                return v
        low = re.sub(r"([a-z])\1{2,}", r"\1\1", low)  # unknown word: at least cap runs at two letters
        if low in vocab:
            return low
    # Typos: only when exactly one known word is clearly closest.
    if len(low) >= 4 and low.isalpha():
        cap = 1 if len(low) <= 7 else 2
        best: list[tuple[int, str]] = []
        for w in vocab:
            if abs(len(w) - len(low)) > cap or w[0] != low[0] and len(low) <= 5:
                continue
            d = _osa_distance(low, w, cap)
            if d <= cap:
                best.append((d, w))
        if best:
            best.sort()
            if len(best) == 1 or best[0][0] < best[1][0]:
                return best[0][1]
    return low


def normalize_message(text: str, vocab: Optional[frozenset[str]] = None) -> str:
    """Return a cleaned, lower-case version of a chat message for intent detection and search."""
    if not text:
        return ""
    vocab = vocab or _core_vocab()
    t = _EMOJI_RE.sub(" ", text)
    t = t.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    t = _KEEP_CHARS_RE.sub(" ", t)
    t = _PUNCT_RUN_RE.sub(r"\1", t)
    out: list[str] = []
    for tok in _TOKEN_RE.findall(t):
        if tok.isalpha():
            out.append(_fix_word(tok, vocab))
        else:
            out.append(tok)
    s = " ".join(out)
    s = re.sub(r"\s+([?.,!%:])", r"\1", s)
    s = re.sub(r"\s*'\s*", "'", s)
    return re.sub(r"\s+", " ", s).strip()


def _only_words(norm: str, allowed: set[str]) -> bool:
    words = re.findall(r"[a-z]+", norm)
    return bool(words) and all(w in allowed for w in words)


def classify_smalltalk(norm: str) -> Optional[str]:
    """'greeting' | 'thanks' | 'bye' when the whole message is just that, else None."""
    if not norm:
        return None
    words = re.findall(r"[a-z]+", norm)
    if len(words) > 8:
        return None
    if _only_words(norm, _THANKS_WORDS) and ({"thanks", "thank", "cheers", "appreciate", "appreciated"} & set(words)):
        return "thanks"
    if _only_words(norm, _BYE_WORDS) and ({"bye", "goodbye", "later", "cya", "night"} & set(words)):
        return "bye"
    if _only_words(norm, _GREETING_WORDS) and ({"hi", "hey", "hello", "howdy", "yo", "hiya", "greetings", "morning",
                                                "afternoon", "evening", "up"} & set(words)):
        return "greeting"
    return None
