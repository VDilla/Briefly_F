# What changed in this update

## Bug fix: "I cannot find this in your documents" for every question
Root cause: `GROQ_MODEL = "qwen/qwen3.8-27b"` is a reasoning model. On Groq it writes `<think>…</think>` into its reply
and rejects JSON mode with raw reasoning, so every structured AI call failed, and the Ask feature turned *any* failure
into "I cannot find this in your documents" (voice questions too). The same silent failure made plans fall back to the
generic template.
- `briefly_ai/llm/client.py`: strips `<think>` text, tries the right reasoning settings for Qwen/DeepSeek/gpt-oss and
  remembers what the model accepts, falls back to Gemini automatically, and sends schemas as instructions (Gemini rejected
  some schemas).
- Chat now sees the **whole brief + marking guide** when they fit (instead of 6 search chunks), and exact facts (word
  limits incl. +/- %, minimums, ranges, due dates, referencing, format) are cross-checked against the brief text.
  If the AI is down, those facts are still answered and other questions say "try again", never a false "not found".
- Replacing a brief no longer leaves the old brief's text searchable (answers could mix versions).
- PDF extraction uses pdfplumber (proper word spacing, tables kept as rows) with pypdf as a per-page fallback; DOCX keeps
  document order, headings, tables and real page breaks, so cited page numbers are right. Rubric tables keep weights.

## 1. Authentication
Sign-up with password + confirm (8+ chars, a letter, a number, inline messages, show/hide eye), Argon2id hashes only.
Email + password login with **Forgot password?** (6-digit code, 15 min, single use, 5 attempts, generic message).
Settings: **Keep me signed in for** 1 h … 30 days (applies from next login; session cookie survives refresh/reopen),
real **two-step verification** by email (confirm code before enabling; 10-minute single-use codes, 5 attempts, resend
with 30 s countdown). Email via SMTP, Resend or SendGrid (`briefly_backend/mailer.py`).

## 2. Sticky note
Floating note on the page: drag anywhere, resize from the corner, ✕ to close, Reopen button, auto-saves. **↗ pops it out**
with Document Picture-in-Picture (stays on top of other tabs/windows), with fallbacks and a browser-support message.
Both copies stay in sync. (`components/briefly_bridge/index.html`, `bridge.py`)

## 3. Plans
Inputs: due date, difficulty (Easy/Medium/Hard), hours per week **or** per day, free days. Briefly reads the brief's real
parts, word counts, marks and named theories, estimates hours, gives harder/higher-mark parts more time, and puts every
task on a real date on the student's free days. ≤ 9 days → compressed; ≥ 28 days → spread out with buffer days. Not
enough time → warning + what to prioritise. Tasks tick off with a progress ring; changing inputs regenerates the plan and
keeps ticks. PDF export includes the dated tasks. (`briefly_ai/features/planner.py`)

## 4. Chat
Input normalisation (stretched letters, slang, typos, emojis), grounded answers with page citations, clear "the brief
doesn't say" answers, polite refusals for "do it for me" requests with offers of help, polite off-topic redirect, new
system prompt `briefly_ai/prompts/ask_system_v1.txt`.

## 5. Light mode
5-step row and sidebar lists are white with dark text, subtle borders/shadows and a clear selected state. Brand blue,
muted text and accent colours deepened so all light-mode text passes WCAG AA (measured ratios in `theme.py`).
Dark mode colours unchanged.

## Tests
`pytest tests_ai tests_backend`: 51 tests (new: auth flows, reasoning-model regression, extraction, chat behaviours,
planner scenarios). The UI was also driven end-to-end headlessly, and the sticky note/cookie component was tested in Chrome.
