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

## Deploy (Render + Neon + Resend)

You need three free accounts; each takes a few minutes. Nothing secret goes in the repo.

1. **Neon (database)** — https://neon.tech → New project → copy the connection string
   (`postgresql://…?sslmode=require`).
2. **Resend (email)** — https://resend.com → Domains → add a domain you control and
   add the DNS records it shows (verification needs a real domain; the sandbox sender
   `onboarding@resend.dev` only delivers to your own Resend login email). Then API Keys → create key.
3. **GitHub** — push this folder to a (private is fine) GitHub repository.
4. **Render (hosting)** — https://render.com → New + → Blueprint → select the repo.
   Render reads `render.yaml` and asks for:
   | Variable | Value |
   |---|---|
   | `DATABASE_URL` | Neon connection string |
   | `APP_URL` | `https://<service-name>.onrender.com` (shown after first deploy; update it, then redeploy) |
   | `RESEND_API_KEY` | Resend API key |
   | `EMAIL_FROM` | `Azimuth <no-reply@your-verified-domain>` |

   `ALLOWED_EMAIL_DOMAINS` defaults to `westpoint.edu,army.mil` (subdomains included);
   change it in Render → Environment. Every push to the repo redeploys automatically.

Free Render instances sleep after 15 minutes idle; the first visit afterwards takes ~30 s.

## Layout

```
app/
  main.py           App factory, security headers, same-origin check, /api/chat (SSE)
  auth.py           Sign up, email verification, login/logout, forgot/reset password
  conversations.py  Per-user chat storage API; refuses to store PII/CUI chats
  db.py             SQLAlchemy models (SQLite locally, Postgres in production)
  security.py       scrypt password hashing, tokens, rate limiter
  emailer.py        Resend or console email backend + templates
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
