# Deploying Azimuth

The hosted version runs on **Render** (web service), **Neon** (Postgres), and the **Gmail API** (email).
No secret belongs in the repository; every one is entered in the Render dashboard.

> [!WARNING]
> Render and Neon are not accredited for CUI or PII. The hosted site answers **Unrestricted chats only**
> (`HOSTED_MAX_LABEL=unrestricted`). Leave it that way unless your security manager approves a change.

## 1. Database (Neon)

Create a project at [neon.tech](https://neon.tech) and copy the connection string
(`postgresql://…?sslmode=require`).

## 2. Email (Gmail API)

Render's free plan blocks SMTP, so the app sends mail through the Gmail API over HTTPS.
In the [Google Cloud console](https://console.cloud.google.com):

1. Create a project, then enable **Gmail API** under APIs & Services → Library.
2. On the OAuth consent screen, choose **External**, fill in the app name and your email, and add
   yourself as a test user. Then **Publish app**: in "Testing" status Google expires the token after 7 days.
3. Under Credentials, create an OAuth client ID of type **Desktop app** and copy the ID and secret.
4. Run `python scripts/gmail_token.py`, sign in with the sending account, and copy the three
   `GMAIL_*` values it prints.

**Alternative:** set `RESEND_API_KEY` instead of `GMAIL_*`, with a domain verified at Resend. Its sandbox
sender, `onboarding@resend.dev`, only delivers to your own Resend login email.

## 3. Hosting (Render)

In [Render](https://render.com), choose New + → Blueprint and select this repository. Render reads
[`render.yaml`](../render.yaml) and asks for these values:

| Variable | Value |
|---|---|
| `DATABASE_URL` | Neon connection string |
| `APP_URL` | The public URL Render assigns, with no trailing slash |
| `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`, `GMAIL_REFRESH_TOKEN` | From step 2 |
| `EMAIL_FROM` | `Azimuth <the-gmail-address-you-authorized>` |
| `RESEND_API_KEY` | Only if you use Resend instead of Gmail |
| `ANTHROPIC_API_KEY` | Claude key; Claude answers the hosted site's chats |
| `STARK_API_KEY` | GenAI.mil key (optional) |
| `GENAI_MIL_ALLOW_HOSTED` | `true` only after approval; otherwise leave unset |

`ALLOWED_EMAIL_DOMAINS` defaults to `westpoint.edu,army.mil`, subdomains included.

## Operating notes

- **Every push to `main` redeploys the site** (`autoDeploy: true`).
- Free Render instances sleep after 15 idle minutes; the next visit takes about 30 seconds.
- Ollama is local only. The free instance can't run a model.
- Rate limits and live sensitivity labels are held in memory, so run a single instance.
- Hosting somewhere other than Render? Set `AZIMUTH_HOSTED=true` so the hosted data limits apply.
