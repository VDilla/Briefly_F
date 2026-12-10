# Briefly: setup after this update

## 1. Secrets (Streamlit Community Cloud → your app → Settings → Secrets)

Keep everything you already have (`GROQ_API_KEY`, `GROQ_MODEL`, `GROQ_SPEECH_MODEL`, `GEMINI_API_KEY`,
`GEMINI_MODEL`, `DATABASE_URL`) and **add an email provider**. Without one, sign-up, login and everything else
still work, but password-reset and two-step codes can't be sent (Settings shows a warning).

| Secret | Required | What it is |
|---|---|---|
| `EMAIL_FROM` | yes | Sender, e.g. `Briefly <you@gmail.com>` |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD` | one provider | Any SMTP server. Port 587 (STARTTLS) or 465 (SSL). |
| `RESEND_API_KEY` | one provider | Resend API key (`re_...`) |
| `SENDGRID_API_KEY` | one provider | SendGrid API key (`SG...`) |
| `EMAIL_DEV_MODE = "console"` | optional, local only | Prints codes to the terminal instead of emailing |

If more than one provider is set, Briefly uses Resend, then SendGrid, then SMTP.
A full template is in `.streamlit/secrets.toml.example`.

### Easiest option: Gmail SMTP
1. Turn on 2-Step Verification for the Google account you'll send from.
2. Google Account → Security → **App passwords** → create one (e.g. "Briefly"). You get 16 characters.
3. Secrets:
   ```toml
   EMAIL_FROM = "Briefly <you@gmail.com>"
   SMTP_HOST = "smtp.gmail.com"
   SMTP_PORT = "587"
   SMTP_USER = "you@gmail.com"
   SMTP_PASSWORD = "abcdabcdabcdabcd"
   ```
Gmail allows about 500 emails a day, which is plenty for a class project.

### Resend instead
Resend's test sender (`onboarding@resend.dev`) only delivers to **your own** Resend account email. To email other
students you must verify a domain in Resend first, then use e.g. `EMAIL_FROM = "Briefly <no-reply@yourdomain.com>"`.

## 2. Database
Nothing to do by hand. On start-up the app runs `briefly_backend/migrations/003_auth_codes_and_planner.sql` once
(Neon, same as the earlier migrations). It:
- creates the `auth_codes` table (reset and two-step codes, stored hashed);
- adds `session_hours` (default 24 h) to every account and turns the old "Lock after 10 minutes idle" default **off**,
  because it would sign people out long before their chosen "Keep me signed in" time. Students can switch it back on;
- switches `two_step` off for everyone, because it used to be a cosmetic toggle. Anyone who wants it turns it on again
  (now with a real emailed code);
- allows the planner difficulties `Easy / Medium / Hard` (old `Small / Big` values keep working);
- deletes leftover search chunks from replaced briefs (they could mix old and new brief text into answers).

**Existing accounts without a password** (the old email-only sign-in) now use **Forgot password?** once to set one.

## 3. Deploy
Push the folder as before. `requirements.txt` now needs `streamlit>=1.42` (for reading the sign-in cookie) and adds
`pdfplumber`. Community Cloud installs them automatically.

## 4. Run the tests
```bash
pip install -r requirements.txt pytest
pytest tests_ai tests_backend          # offline, no keys or database needed
python smoke_test.py                   # against your real Neon DB + AI keys + email (uses DATABASE_URL etc. from env)
```

## 5. Manual test checklist
| Feature | How to check |
|---|---|
| Sign-up | Try `short1`, `onlyletters`, `12345678` and two different passwords: each shows an inline message. Eye icon shows/hides. A valid password creates the account. |
| Login | Wrong password → "Incorrect email or password". Right one → signed in. Enter in the password box also signs in. |
| Forgot password | Use an email with no account and one with an account: the message is identical. The real one gets a code; after 15 minutes or one use it stops working. |
| 2-step | Settings → turn on → code emailed → enter it. Sign out and in: after the password you need the emailed code. Five wrong codes → ask for a new one. Resend waits 30 seconds. |
| Stay signed in | Settings → Keep me signed in for → 1 hour. Sign out and in. Refresh and close/reopen the tab: still signed in. After the hour: back to sign-in. |
| Sticky note | Step 3 → make a plan → Sticky note. Drag it anywhere, resize it from the corner, type: it saves. Press ↗ (Chrome/Edge 116+) and switch tabs/windows: it stays on top. ✕ closes it; "Reopen sticky note" brings it back. |
| Plans | Same brief with a due date 7 days away and 6 weeks away: compressed vs spread out with buffer days. Set very few hours: a "Not enough time" warning with priorities. Tick tasks: progress updates; change hours: the plan updates and ticks stay. |
| Chat | "Heeeyyyyyyy", "thx", "wats the wrd lmt??", "minimum word count", "write my report", "what should I eat?", a question the brief doesn't answer. |

## 6. Known limits (honest notes)
- **Cookie:** Streamlit can't set `httpOnly` cookies (it doesn't expose response headers), so the session cookie is set
  by script. What it holds is a random 256-bit token; the database stores only its SHA-256 hash, it is `SameSite=Lax`
  and `Secure` on HTTPS, it expires at the chosen time and logout or a password reset revokes it server-side.
- **Always-on-top note:** real always-on-top needs Document Picture-in-Picture (Chrome / Edge 116+, tested in Chrome).
  Other browsers get a read-only picture-in-picture where supported, otherwise a small pop-out window that can go behind
  other windows (tested). The note tells the student which one they got.
- **Groq free tier** has low tokens-per-minute limits. Briefly keeps prompts small and falls back to Gemini automatically,
  but many questions in one minute can still be slowed down.
