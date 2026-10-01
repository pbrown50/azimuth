# Azimuth — Web UI (Phase 1)

*Find your bearing.* A claude.ai-style chat interface (FastAPI + vanilla JS)
with real accounts and a mock orchestrator. No model API keys needed yet; the
backend streams placeholder answers so the UI, policy gate, and event
contract can be tested end to end.

## Run locally

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
uvicorn app.main:app --reload
```

Open http://localhost:8000 and sign up. Locally no configuration is needed:
data goes to SQLite in `data/`, any email domain can register, and emails are
**printed to the server console** — copy the confirmation link from there.

## Test

```bash
pytest tests_py      # backend: auth, sessions, conversations, PII/CUI storage rule
npm test             # frontend units (Node 20+, no dependencies)
```

## Deploy (Render + Neon + Gmail)

Live site: https://azimuth-upkj.onrender.com. Nothing secret goes in the repo.

1. **Neon (database)** — https://neon.tech → New project → copy the connection string
   (`postgresql://…?sslmode=require`).
2. **Gmail (email)** — Render's free plan blocks SMTP, so the app sends through the
   Gmail API over HTTPS. One-time setup in https://console.cloud.google.com:
   1. Create a project → APIs & Services → Library → enable **Gmail API**.
   2. OAuth consent screen → External → fill in the app name and your email → add
      yourself as a test user → then **Publish app** (in "Testing" status Google
      expires the token after 7 days; the unverified-app warning is fine for your own account).
   3. Credentials → Create credentials → OAuth client ID → **Desktop app** → copy the ID and secret.
   4. Run `python scripts/gmail_token.py`, sign in with the Gmail account that should
      send the emails, and copy the three `GMAIL_*` values it prints.

   (Alternative: Resend with a verified domain — set `RESEND_API_KEY` instead of `GMAIL_*`.
   Its sandbox sender `onboarding@resend.dev` only delivers to your own Resend login email.)
3. **GitHub** — push this folder to a (private is fine) GitHub repository.
4. **Render (hosting)** — https://render.com → New + → Blueprint → select the repo.
   Render reads `render.yaml` and asks for:
   | Variable | Value |
   |---|---|
   | `DATABASE_URL` | Neon connection string |
   | `APP_URL` | `https://azimuth-upkj.onrender.com` (Render adds a suffix to the name; use the URL it shows) |
   | `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`, `GMAIL_REFRESH_TOKEN` | From step 2 |
   | `EMAIL_FROM` | `Azimuth <the-gmail-address-you-authorized>` |

   `ALLOWED_EMAIL_DOMAINS` defaults to `westpoint.edu,army.mil` (subdomains included);
   change it in Render → Environment. Every push to the repo redeploys automatically.

Free Render instances sleep after 15 minutes idle; the first visit afterwards takes ~30 s.

## Layout

```
scripts/
  gmail_token.py    One-time Gmail authorization; prints the GMAIL_* values
app/
  main.py           App factory, security headers, same-origin check, /api/chat (SSE)
  auth.py           Sign up, email verification, login/logout, forgot/reset password
  conversations.py  Per-user chat storage API; refuses to store PII/CUI chats
  db.py             SQLAlchemy models (SQLite locally, Postgres in production)
  security.py       scrypt password hashing, tokens, rate limiter
  emailer.py        Gmail API, Resend, or console email backend + templates
  labels.py         Sticky per-user conversation sensitivity labels
  config.py         Environment settings
  policy.py         Data policy gate (sticky, fail-closed)
  orchestrator.py   MOCK planner/search/model calls
  static/           index.html, style.css, js/ (app, auth, chat, sidebar, store, markdown, icons)
tests_py/           pytest suite for the backend
tests/              Node test runner specs for the frontend
render.yaml         Render Blueprint;  .env.example lists every setting
```

## Features

- **Accounts:** email sign-up (allowed domains only) with a confirmation link, login,
  logout, forgot/reset password; sessions in HttpOnly cookies, 7-day expiry
- **Sidebar:** new chat, search, chats grouped Starred / Today / Yesterday / Previous
  7 / 30 days / Older, star, rename, delete; collapsible; mobile drawer
- **Chat:** streaming Markdown answers, code blocks with copy, stop (`Esc`), retry,
  edit & resend, copy, thumbs up/down, text-file attachments, `/chat/<id>` links
- **Settings:** theme, shortcuts (`Ctrl+Shift+O`, `Ctrl+K`, `Ctrl+B`), delete all chats
- **Policy gate:** labels only escalate (Unrestricted → Official → PII → CUI); banner turns
  purple for CUI; classified markings are rejected and never saved

## Data handling on the public site

The hosted site is **not approved for classified information, CUI, or PII.**
As a safeguard, any conversation the policy gate labels PII or CUI is **never
stored**: it lives only in the open browser tab (with a notice), a previously
saved copy is deleted when a chat escalates, and the server independently
refuses to store it using its own label for that conversation. The regex gate
is a first layer only — it will miss things, so the warning stands.

Security measures: scrypt password hashes; single-use, hashed, expiring email
tokens; no account enumeration; per-IP and per-email rate limits; SameSite
cookies plus an Origin check against CSRF; CSP, no-referrer, and frame-deny headers.

## Next steps

1. Replace `call_model()` in `orchestrator.py` with real provider adapters (LiteLLM recommended)
2. Send conversation history to `/api/chat` so follow-ups have context
3. Replace `search()` with an approved search API + RAG store; `plan()` with the GenAI.mil planner
4. Add Presidio + a GenAI.mil semantic classifier to `policy.py`
5. CAC/OIDC login for official use; Alembic migrations; Redis for rate limits if scaled out
