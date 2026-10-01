"""One-time helper: authorize Azimuth to send mail as your Gmail account.

Prints the GMAIL_REFRESH_TOKEN to paste into Render. Run it on your own computer:

    python scripts/gmail_token.py

It asks for the OAuth client ID and secret from Google Cloud Console (a "Desktop app"
client), opens your browser to Google's consent page, catches the redirect on
localhost, and trades the code for a refresh token. The only permission requested
is gmail.send: the app can send mail but can't read your inbox.
"""
from __future__ import annotations

import base64
import getpass
import hashlib
import http.server
import secrets
import urllib.parse
import webbrowser

import httpx

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/gmail.send"
TIMEOUT_S = 15


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def _wait_for_code(server: http.server.HTTPServer, expected_state: str) -> str:
    """Serves requests on localhost until Google's redirect arrives; returns its code."""
    result: dict[str, str] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 (stdlib name)
            params = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if "code" not in params and "error" not in params:
                # Stray request (favicon, prefetch): not Google's redirect, keep waiting.
                self.send_response(404)
                self.end_headers()
                return
            if params.get("state", [""])[0] != expected_state:
                result["error"] = "state mismatch (possible forged redirect)"
            elif "error" in params:
                result["error"] = params["error"][0]
            else:
                result["code"] = params.get("code", [""])[0]
            ok = "code" in result
            self.send_response(200 if ok else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(("Done. You can close this tab and return to the terminal." if ok
                              else f"Authorization failed: {result['error']}").encode())

        def log_message(self, *args: object) -> None:   # keep the terminal quiet
            pass

    server.RequestHandlerClass = Handler
    while not result:
        server.handle_request()
    if "error" in result:
        raise SystemExit(f"Authorization failed: {result['error']}")
    return result["code"]


def main() -> None:
    client_id = input("OAuth client ID: ").strip()
    client_secret = getpass.getpass("OAuth client secret (hidden): ").strip()
    if not client_id or not client_secret:
        raise SystemExit("Both the client ID and secret are required.")

    server = http.server.HTTPServer(("127.0.0.1", 0), http.server.BaseHTTPRequestHandler)
    redirect_uri = f"http://127.0.0.1:{server.server_port}"
    verifier, challenge = _pkce_pair()
    state = secrets.token_urlsafe(16)
    url = AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code",
        "scope": SCOPE, "access_type": "offline", "prompt": "consent", "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256",
    })
    print("\nOpening your browser. If it doesn't open, visit:\n" + url + "\n")
    webbrowser.open(url)
    code = _wait_for_code(server, state)
    server.server_close()

    resp = httpx.post(TOKEN_URL, data={
        "client_id": client_id, "client_secret": client_secret, "code": code,
        "code_verifier": verifier, "grant_type": "authorization_code", "redirect_uri": redirect_uri,
    }, timeout=TIMEOUT_S)
    if resp.status_code >= 400:
        raise SystemExit(f"Token exchange failed: HTTP {resp.status_code} {resp.text[:300]}")
    refresh_token = resp.json().get("refresh_token")
    if not refresh_token:
        raise SystemExit("Google returned no refresh token. Remove Azimuth's access at "
                         "https://myaccount.google.com/permissions and run this again.")
    print("Success. Set these in Render > Environment (keep them secret):\n")
    print(f"GMAIL_CLIENT_ID={client_id}")
    print("GMAIL_CLIENT_SECRET=<the secret you just entered>")
    print(f"GMAIL_REFRESH_TOKEN={refresh_token}")


if __name__ == "__main__":
    main()
