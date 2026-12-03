from __future__ import annotations

from conftest import PASSWORD, make_client, register, token_from

from app.auth import SESSION_COOKIE
from app.security import hash_password, verify_password


def test_password_hash_roundtrip_and_rejects_garbage():
    h = hash_password("s3cret-pass")
    assert h.startswith("scrypt$") and "s3cret-pass" not in h
    assert verify_password("s3cret-pass", h)
    assert not verify_password("wrong", h)
    assert not verify_password("x", "not-a-hash")


def test_signup_sends_link_and_blocks_login_until_verified(client, outbox):
    r = client.post("/api/auth/signup", json={"email": " CDT@WestPoint.edu ", "password": PASSWORD})
    assert r.status_code == 202
    assert len(outbox) == 1 and outbox[0].to == "cdt@westpoint.edu"
    assert "http://testserver/verify#token=" in outbox[0].text   # fragment: never sent to server logs

    r = client.post("/api/auth/login", json={"email": "cdt@westpoint.edu", "password": PASSWORD})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "unverified"
    assert client.get("/api/auth/me").status_code == 401


def test_verify_logs_in_and_token_is_single_use(client, outbox):
    client.post("/api/auth/signup", json={"email": "a@westpoint.edu", "displayName": "Al", "password": PASSWORD})
    token = token_from(outbox[0])
    r = client.post("/api/auth/verify", json={"token": token})
    assert r.status_code == 200 and r.json() == {"email": "a@westpoint.edu", "displayName": "Al"}
    assert SESSION_COOKIE in r.cookies
    assert client.get("/api/auth/me").json()["displayName"] == "Al"
    assert client.post("/api/auth/verify", json={"token": token}).status_code == 400


def test_session_cookie_is_httponly_and_lax(client, outbox):
    client.post("/api/auth/signup", json={"email": "a@westpoint.edu", "password": PASSWORD})
    r = client.post("/api/auth/verify", json={"token": token_from(outbox[0])})
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie


def test_login_logout_and_generic_errors(client, outbox):
    register(client, outbox)
    client.post("/api/auth/logout")
    assert client.get("/api/auth/me").status_code == 401

    bad_pw = client.post("/api/auth/login", json={"email": "cdt@westpoint.edu", "password": "wrong-pass"})
    no_user = client.post("/api/auth/login", json={"email": "ghost@westpoint.edu", "password": "wrong-pass"})
    assert bad_pw.status_code == no_user.status_code == 401
    assert bad_pw.json() == no_user.json()

    r = client.post("/api/auth/login", json={"email": "CDT@westpoint.edu", "password": PASSWORD})
    assert r.status_code == 200 and client.get("/api/auth/me").status_code == 200


def test_signup_for_existing_verified_email_reveals_nothing_and_sends_nothing(client, outbox):
    register(client, outbox)
    before = len(outbox)
    r = client.post("/api/auth/signup", json={"email": "cdt@westpoint.edu", "password": "another-pass"})
    assert r.status_code == 202 and len(outbox) == before
    client.post("/api/auth/logout")
    ok = client.post("/api/auth/login", json={"email": "cdt@westpoint.edu", "password": PASSWORD})
    assert ok.status_code == 200   # original password unchanged


def test_validation_errors_are_friendly(client):
    r = client.post("/api/auth/signup", json={"email": "a@westpoint.edu", "password": "short"})
    assert r.status_code == 422 and r.json()["detail"]["message"] == "Password must be at least 8 characters."
    r = client.post("/api/auth/signup", json={"email": "not-an-email", "password": PASSWORD})
    assert r.status_code == 422 and "valid email" in r.json()["detail"]["message"]


def test_domain_allowlist(tmp_path, outbox):
    c = make_client(tmp_path, allowed_email_domains=("westpoint.edu", "army.mil"))
    assert c.post("/api/auth/signup", json={"email": "a@gmail.com", "password": PASSWORD}).status_code == 422
    assert c.post("/api/auth/signup", json={"email": "a@westpoint.edu", "password": PASSWORD}).status_code == 202
    assert c.post("/api/auth/signup", json={"email": "b@usma.army.mil", "password": PASSWORD}).status_code == 202
    assert c.post("/api/auth/signup", json={"email": "c@notarmy.mil", "password": PASSWORD}).status_code == 422


def test_resend_verification_only_for_unverified(client, outbox):
    client.post("/api/auth/signup", json={"email": "a@westpoint.edu", "password": PASSWORD})
    old = token_from(outbox[-1])
    assert client.post("/api/auth/resend-verification", json={"email": "a@westpoint.edu"}).status_code == 202
    assert len(outbox) == 2
    assert client.post("/api/auth/verify", json={"token": old}).status_code == 400   # old link revoked
    assert client.post("/api/auth/verify", json={"token": token_from(outbox[-1])}).status_code == 200
    client.post("/api/auth/resend-verification", json={"email": "a@westpoint.edu"})
    client.post("/api/auth/resend-verification", json={"email": "nobody@westpoint.edu"})
    assert len(outbox) == 2


def test_password_reset_changes_password_and_signs_out_other_sessions(client, outbox):
    register(client, outbox)
    other = client.cookies.get(SESSION_COOKIE)
    r = client.post("/api/auth/forgot-password", json={"email": "cdt@westpoint.edu"})
    assert r.status_code == 202 and "/reset#token=" in outbox[-1].text
    r = client.post("/api/auth/reset-password", json={"token": token_from(outbox[-1]), "password": "brand-new-pass"})
    assert r.status_code == 200
    assert client.cookies.get(SESSION_COOKIE) != other
    client.cookies.clear()   # otherwise the new session cookie is sent too
    client.cookies.set(SESSION_COOKIE, other)
    assert client.get("/api/auth/me").status_code == 401   # old session revoked
    client.cookies.clear()
    assert client.post("/api/auth/login", json={"email": "cdt@westpoint.edu", "password": PASSWORD}).status_code == 401
    assert client.post("/api/auth/login", json={"email": "cdt@westpoint.edu", "password": "brand-new-pass"}).status_code == 200


def test_forgot_password_unknown_email_same_response(client, outbox):
    r = client.post("/api/auth/forgot-password", json={"email": "nobody@westpoint.edu"})
    assert r.status_code == 202 and outbox == []


def test_login_is_rate_limited(client, outbox):
    register(client, outbox)
    codes = [client.post("/api/auth/login", json={"email": "cdt@westpoint.edu", "password": "nope-nope"}).status_code
             for _ in range(11)]
    assert codes[:10] == [401] * 10 and codes[10] == 429


def test_cross_site_post_is_blocked(client):
    body = {"email": "x@y.zz", "password": "whatever1"}
    assert client.post("/api/auth/login", json=body, headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.post("/api/auth/login", json=body,
                       headers={"Referer": "https://evil.example/page"}).status_code == 403
    same = client.post("/api/auth/login", json=body, headers={"Origin": "http://testserver"})
    assert same.status_code == 401   # same-origin passes the check (then fails auth)


def test_rate_limit_ignores_spoofed_forwarded_chain(tmp_path, outbox):
    """With CLIENT_IP_HEADER set, a client can't mint new rate-limit buckets via X-Forwarded-For."""
    c = make_client(tmp_path, client_ip_header="CF-Connecting-IP")
    codes = [c.post("/api/auth/login",
                    json={"email": f"u{i}@westpoint.edu", "password": "nope-nope"},
                    headers={"CF-Connecting-IP": "203.0.113.7", "X-Forwarded-For": f"10.0.0.{i}"}).status_code
             for i in range(21)]
    assert codes[:20] == [401] * 20 and codes[20] == 429


def test_security_headers_present(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["referrer-policy"] == "no-referrer"
    assert r.headers["x-frame-options"] == "DENY"
    assert client.get("/static/js/app.js").headers["cache-control"] == "no-cache"
