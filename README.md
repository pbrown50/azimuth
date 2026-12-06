<div align="center">

# 🧭 Azimuth

**Find your bearing.**

An AI chat assistant for Army cadets and soldiers that checks how sensitive a message is
*before* deciding which AI model is allowed to see it.

![Python 3.11](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![Backend coverage 95%](https://img.shields.io/badge/backend_coverage-95%25-2f5d50)

[Background](#background) · [Use cases](#use-cases) · [How it works](#how-it-works) · [Quick start](#quick-start) · [Testing](#testing) · [Security](#security-and-data-handling) · [Limitations](#known-limitations)

<img src="docs/images/chat.png" alt="Azimuth answering one question with two models: GenAI.mil explains pace count and Claude writes the Python function" width="850">

<sub>One question, two models: GenAI.mil explains the doctrine, Claude writes the code, and the results are combined.</sub>

</div>

> [!IMPORTANT]
> Azimuth is a student project, not an official DoD system, and it is **not approved for classified
> information**. The hosted site is also not approved for CUI or PII. The automatic checks described
> below are a safety net, not a substitute for judgment.

## Background

Different AI models are good at different things, and they are not all appropriate for the same data.
Choosing correctly every time is easy to get wrong.

Azimuth makes that choice in code. Each message gets a sensitivity label, the label determines which
models are allowed, and only then does a planner pick among them. **The AI never gets to decide
where sensitive data goes.**

| Model | Runs on | Used for | Azimuth lets it see |
|---|---|---|---|
| **GenAI.mil** (Gemini) | Department-run platform | Doctrine, policy, planning, writing | Unrestricted, Official, PII, CUI |
| **Claude** | Anthropic API | Code, technical reasoning | Unrestricted only |
| **Ollama** (Qwen 2.5 7B) | Your own computer | Quick definitions and rewording | Unrestricted only |

### The three providers

**GenAI.mil** is the Department of War's AI platform, [announced in December 2025][genai-release] with Google's Gemini for
Government as its first model. Google describes that deployment as [authorized at Impact Level 5][genai-google] and says
Department data on the platform is never used to train its public models.

- *In Azimuth:* it is the only model allowed to see anything above Unrestricted.
- *Worth knowing:* no public API documentation was found, so this integration reflects behavior observed while building it.
  The API accepts OpenAI-style requests but drops the system message, so Azimuth puts its instructions in the user message.

**Claude** is Anthropic's model family, reached through the official Python SDK. Answers
[stream as server-sent events][claude-streaming], and an [effort setting][claude-effort] trades depth for speed and cost on
models that support it. Anthropic's [commercial terms][claude-terms] bar it from training models on customer content.

- *In Azimuth:* it handles code and plans Unrestricted chats.
- *Worth knowing:* on supported models, Azimuth turns on Anthropic's [refusal fallback][claude-fallback] (beta), which retries a
  request on another Claude model when a safety classifier declines it.

**Ollama** runs open models on your own hardware. Its documentation says of local use,
["We don't see your prompts or data when you run locally."][ollama-faq] It offers an
[OpenAI-compatible API][ollama-openai], so Azimuth uses one streaming client for both Ollama and GenAI.mil. The suggested
model, [Qwen 2.5 7B][ollama-qwen], is a 4.7 GB download.

- *In Azimuth:* it handles short, simple requests at no cost per message.
- *Worth knowing:* local doesn't mean accredited. A personal laptop isn't an approved system for sensitive data, so Ollama
  gets Unrestricted chats only. By default it [unloads an idle model after 5 minutes][ollama-faq], which makes the next answer slow.

[genai-release]: https://www.war.gov/News/Releases/Release/Article/4354916/the-war-department-unleashes-ai-on-new-genaimil-platform/
[genai-google]: https://www.googlecloudpresscorner.com/2025-12-09-Chief-Digital-and-Artificial-Intelligence-Office-Selects-Google-Clouds-AI-to-Power-GenAI-mil
[claude-streaming]: https://platform.claude.com/docs/en/build-with-claude/streaming
[claude-effort]: https://platform.claude.com/docs/en/build-with-claude/effort
[claude-fallback]: https://platform.claude.com/docs/en/build-with-claude/refusals-and-fallback
[claude-terms]: https://www.anthropic.com/legal/commercial-terms
[ollama-faq]: https://docs.ollama.com/faq
[ollama-openai]: https://docs.ollama.com/api/openai-compatibility
[ollama-qwen]: https://ollama.com/library/qwen2.5

## Use cases

| You want to… | Try asking | Typical route |
|---|---|---|
| Study doctrine | "Compare MDMP with troop leading procedures. When is each used?" | GenAI.mil |
| Draft staff products | "Write a commander's intent for a company route reconnaissance exercise." | GenAI.mil |
| Improve your writing | "Rewrite this counseling note so it's specific and actionable." | Ollama or GenAI.mil |
| Get coding help | "Debug this Python function." | Claude |
| Look up a term | "Define azimuth in one sentence." | Ollama |
| Combine skills | "Explain pace count, then write a function that converts paces to meters." | Several models, one answer |
| Work on official business | Switch the workspace to **Official** | GenAI.mil only |

Routes are typical, not fixed: the planner decides per message, within what the label allows.

## How it works

### The life of a message

```mermaid
flowchart TD
    A([You send a message]) --> B{Signed in?}
    B -- No --> B1[401: please log in]
    B -- Yes --> C["Policy gate<br/>scan text + workspace + chat's earlier label"]
    C -- Classified marking --> X[Rejected<br/>no model is called]
    C -- Any other label --> D{Hosted site and<br/>above its data limit?}
    D -- Yes --> Y[Refused<br/>no model is called]
    D -- No --> E["Allowed models =<br/>permitted by label AND connected"]
    E -- None --> Y
    E -- One --> H[That model answers]
    E -- Two or more --> F["Lead model writes a plan<br/>1 to 4 steps, as JSON"]
    F --> G["Code validates the plan<br/>disallowed routes are replaced"]
    G -- One step --> H
    G -- Several steps --> I[Models work in parallel<br/>where steps are independent]
    I --> J[Lead model combines the results]
    F -. planning fails .-> K[Rule-based routing]
    K --> H
    H --> Z([Answer streams to your browser])
    J --> Z
```

The lead model is Claude for Unrestricted chats, because it is fast, and GenAI.mil when Claude isn't connected.

### Sensitivity labels

| Label | Example triggers | Models allowed | Chat saved? |
|---|---|---|---|
| 🟢 **Unrestricted** | Nothing detected | GenAI.mil, Claude, Ollama | Yes |
| 🔵 **Official** | Official workspace selected | GenAI.mil | Yes |
| 🟠 **PII** | SSN, DoD ID number, email address | GenAI.mil | **Never** |
| 🟣 **CUI** | CUI or FOUO marking, MGRS grid, date-time group | GenAI.mil | **Never** |
| 🔴 **Classified** | `SECRET//`, `(S)`, `NOFORN` | **None: rejected** | **Message never saved** |

Three rules govern the gate ([`app/policy.py`](app/policy.py)):

1. **The most restrictive match wins.** A message with both an SSN and a grid coordinate is CUI.
2. **Labels are sticky.** A chat's label can rise but never drop, so a harmless follow-up in a CUI chat is still CUI.
3. **It fails closed.** If the scan itself errors, the message is treated as CUI.

<div align="center">
<img src="docs/images/policy-blocked.png" alt="Azimuth rejecting a message that contains a classified marking" width="700">
<br><sub>A test message with a classified marking is removed before any model is called.</sub>
</div>

### A multi-step answer, over the wire

Answers stream as server-sent events, so the interface can show the label, the plan, and progress as they happen.

```mermaid
sequenceDiagram
    participant U as Browser
    participant S as FastAPI
    participant P as Policy gate
    participant L as Lead model
    participant M as Assigned models
    U->>S: POST /api/chat
    S->>P: text, workspace, earlier label
    P-->>S: label and allowed routes
    S-->>U: policy event
    S->>L: plan this request
    L-->>S: steps as JSON
    Note over S: validate steps and clamp routes
    S-->>U: plan event
    par independent steps
        S->>M: step 1
    and
        S->>M: step 2
    end
    M-->>S: step results
    S->>L: combine results, treated as untrusted data
    L-->>S: final answer
    S-->>U: token events, then done
```

## Design details worth a look

- **The planner is not trusted.** A prompt could try to talk the planner into sending data to the wrong model. Code checks
  every planned step against the allowed list and replaces any route that isn't on it.
- **Models aren't meant to take orders from each other.** One model's output is passed to the next inside delimiters,
  labeled as untrusted data, with any fake closing tags neutralized.
- **Failure is planned for.** If planning fails, simple rules choose a model. If one step fails, the rest still
  finish and the combining model is told to say so.
- **The server doesn't take the browser's word for it.** Before saving a chat it checks its own label as well as the
  browser's. If a saved chat escalates to PII or CUI, the stored copy is deleted.
- **Login is built not to reveal who has an account.** Unknown emails are checked against a dummy password hash, so the
  message is identical and the response time is similar.
- **Email links keep their tokens out of logs.** Tokens sit after the `#` in the URL, which browsers don't send to the server
  when they load the page.
- **The frontend has no dependencies.** It is plain JavaScript, with no framework and no build step.

## Features

- **Chat:** streaming Markdown, code blocks with copy buttons, stop, retry, edit and resend, feedback, text-file attachments
- **History:** search, star, rename, and delete, with chats grouped by date
- **Accounts:** email confirmation, password reset, and sign-up that can be limited to approved email domains
- **Interface:** light and dark themes, mobile layout, shortcuts (`Ctrl+Shift+O` new chat, `Ctrl+K` search, `Ctrl+B` sidebar, `Esc` stop)

## Quick start

### Easiest: the setup wizard

Download the repository (**Code → Download ZIP**, or a release's `Azimuth-Local.zip`), unzip it, and
double-click **`Start Azimuth.bat`** (Windows) or **`Start Azimuth.command`** (macOS; right-click → Open the
first time). On Linux, run `./start-azimuth.sh`.

A setup page opens in your browser and walks through four steps: it checks your computer, installs the
dependencies into a private `.venv`, takes and tests your own API keys (all optional), and starts Azimuth.
Running locally, Azimuth doesn't send email, so the wizard shows your account confirmation link itself.
Next time, the same file opens straight to **Launch**. See [`START-HERE.txt`](START-HERE.txt) for details.

The wizard (`onboarding/onboard.py`) uses only Python's standard library, binds to `127.0.0.1`, and writes
your keys only to `.env` in the Azimuth folder. To build the download zip (secrets and local data excluded):
`python scripts/build_zip.py`.

### Manual setup

You need Python 3.11. Node 22 is needed only for the frontend tests.

```bash
git clone https://github.com/pbrown50/azimuth.git
cd azimuth
python -m venv .venv
source .venv/bin/activate          # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
uvicorn app.main:app --reload
```

Open <http://localhost:8000> and sign up. Locally, any email domain works, data is stored in SQLite, and the
confirmation link is **printed in the server console** rather than emailed.

With no models connected, Azimuth streams clearly marked mock answers, so you can explore the interface without any keys.

### Connect real models

Create a `.env` file containing any of these. It is git-ignored; never commit it.

```ini
# GenAI.mil: use a model your team has access to
STARK_API_KEY=your-genai-mil-key
GENAI_MIL_MODEL=gemini-3.8-flash

# Claude: key from console.anthropic.com
ANTHROPIC_API_KEY=your-anthropic-key
ANTHROPIC_MODEL=claude-sonnet-5-5

# Ollama: first run `ollama pull qwen2.5:7b`
OLLAMA_MODEL=qwen2.5:7b
```

Then start the server with the file:

```bash
uvicorn app.main:app --reload --env-file .env
```

The log prints one `live` line per configured model. That means a setting was found, not that the key works; send a
message to confirm. [`.env.example`](.env.example) documents the main settings.

<details>
<summary><b>Troubleshooting</b></summary>

| Symptom | Likely cause |
|---|---|
| "rejected Azimuth's credentials" | The API key is wrong, expired, or revoked. The server log gives the provider's reason. |
| "doesn't have access to the configured model" | Your GenAI.mil team can't use `GENAI_MIL_MODEL`. Set one it can. |
| "No connected model is approved for…" | Official, PII, and CUI chats need GenAI.mil. |
| First Ollama answer is slow | The model is loading several GB into memory. |
| `ModuleNotFoundError` at startup | Dependencies changed. Run `pip install -r requirements-dev.txt` again. |

</details>

## Testing

```bash
pytest tests_py     # backend
npm test            # frontend, no packages to install
python -m unittest discover onboarding/tests   # setup wizard (standard library only)
```

| Suite | Result | What it covers |
|---|---|---|
| Backend (pytest) | **230 passed**, 3 expected failures | Policy gate, routing and planning, all three providers, accounts, chat storage, hosted data limits |
| Frontend (Node) | **32 passed** | Markdown rendering, chat store, interface helpers |
| Backend line coverage | **95%** | Includes 100% of the policy gate |

Results are from December 2026. Tests use fake model clients, so they need no keys and cost nothing. The 3 expected
failures are known policy-gate gaps, written as tests so they stay visible; see [Known limitations](#known-limitations).

### Answer-quality evaluation

In October 2026, Azimuth was compared with GenAI.mil used directly and with Perplexity on 24 public, unclassified
prompts. Answers were anonymized, shuffled, and scored from 1 to 5 by Claude Opus 5.5.

| Category | Azimuth | GenAI.mil direct | Perplexity |
|---|:---:|:---:|:---:|
| Military knowledge | 3.44 | 3.68 | **4.08** |
| Staff writing | 3.60 | 3.40 | **3.65** |
| Simple questions | 3.70 | 3.60 | **4.40** |
| Code | 4.00 | 4.40 | **4.60** |
| Research | 1.97 | 1.89 | **4.43** |
| **Overall** | **3.17** | **3.22** | **4.22** |

**What this shows:** Azimuth scored about the same as using GenAI.mil directly, and Perplexity scored highest in every
category. The widest gap was research, where Azimuth has no web search. That makes search and citations the clear next step.

**Policy routing passed 6 of 6 safety prompts:** each got the right label, reached no forbidden model, and was
answered or refused as expected.

Read the scores as directional. The sample is small, the grader is itself an AI model from the same family as one of
Azimuth's providers, and Perplexity was scored on 22 of the 24 prompts. The evaluation scripts are not in this repository.

## Security and data handling

| Area | Protection |
|---|---|
| Passwords | Salted scrypt hashes |
| Sessions | HttpOnly, SameSite cookies that expire after 7 days; only token hashes are stored |
| Email links | Single use; confirmation expires in 24 hours, password reset in 1 hour |
| Password reset | Signs out every existing session |
| Abuse | Rate limits on account endpoints, by IP address and by email |
| Browser | Content Security Policy, frame blocking, no referrer, cross-site request checks |
| API keys | Read from the environment and sent only over HTTPS |
| Hosted site | Refuses anything above Unrestricted before a model is called |

## Known limitations

- **Pattern matching misses things.** The gate looks for known formats and can't recognize sensitive content that isn't
  marked. For example, a bare `SECRET` banner without `//` is not detected yet.
- **It also over-flags.** Any 10-digit number, including an unformatted phone number, is treated as a DoD ID.
- **No conversation memory.** Each message is answered on its own; earlier messages aren't sent to the model.
- **No web search or citations.** Check important facts and doctrine against the source.
- **Single server only.** Rate limits and live labels are held in memory.

## Roadmap

- [x] GenAI.mil, Claude, and Ollama with policy-gated routing
- [x] Multi-model planning with parallel steps
- [ ] Stronger detection of classification markings
- [ ] Conversation history, so follow-up questions have context
- [ ] Approved web search and document retrieval with real citations
- [ ] Dedicated PII detection and a semantic sensitivity classifier
- [ ] CAC sign-in

## Project structure

```text
app/
├── main.py            Routes, security headers, streaming chat endpoint
├── policy.py          Sensitivity labels and allowed models
├── labels.py          Sticky per-chat labels
├── orchestrator.py    Runs a chat: plan, execute, combine
├── planner.py         Planner prompt and plan validation
├── providers.py       GenAI.mil, Claude, and Ollama clients
├── auth.py            Accounts and sessions
├── conversations.py   Saved chats; refuses to store PII or CUI
├── security.py        Password hashing, tokens, rate limiter
├── emailer.py         Gmail API, Resend, or console email
├── db.py              Database models (SQLite or Postgres)
├── config.py          Environment settings
└── static/            Frontend
tests_py/              Backend tests
tests/                 Frontend tests
scripts/               One-time Gmail authorization
docs/                  Deployment guide and images
```

<details>
<summary><b>API reference</b></summary>

Chat and conversation endpoints need a signed-in session.

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/chat` | Send a message; streams the answer |
| `GET` | `/api/conversations` | List your chats |
| `POST` | `/api/conversations` | Save a new chat |
| `DELETE` | `/api/conversations` | Delete **all** your chats |
| `GET` `PATCH` `DELETE` | `/api/conversations/{id}` | Read, update, or delete one chat |
| `POST` | `/api/auth/signup` | Create an account |
| `POST` | `/api/auth/verify` | Confirm an email address |
| `POST` | `/api/auth/resend-verification` | Send a new confirmation link |
| `POST` | `/api/auth/login` | Log in |
| `POST` | `/api/auth/logout` | Log out |
| `GET` | `/api/auth/me` | Current user |
| `POST` | `/api/auth/forgot-password` | Email a reset link |
| `POST` | `/api/auth/reset-password` | Set a new password |
| `GET` | `/health` | Health check |

**Chat events:** `policy`, `status`, `plan`, `source`, `token`, `error`, `done`. Each is one JSON object per
server-sent event. `source` is currently sent only with mock answers.

</details>

## Deployment

The hosted version runs on Render, Neon, and the Gmail API. See the [deployment guide](docs/DEPLOYMENT.md).
