from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import pytest

# Keep `import app.main` (which builds a default app) off the real data/ folder.
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import emailer, labels  # noqa: E402
from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402

PASSWORD = "correct horse battery"


@pytest.fixture
def outbox(monkeypatch) -> list[emailer.Email]:
    sent: list[emailer.Email] = []
    monkeypatch.setattr(emailer, "send", lambda settings, email: sent.append(email) or True)
    return sent


def make_client(tmp_path: Path, **overrides) -> TestClient:
    settings = Settings(database_url=f"sqlite:///{(tmp_path / 'test.db').as_posix()}",
                        app_url="http://testserver", cookie_secure=False, **overrides)
    return TestClient(create_app(settings))


@pytest.fixture
def client(tmp_path, outbox) -> TestClient:
    labels.clear()
    return make_client(tmp_path)


def token_from(email: emailer.Email) -> str:
    return re.search(r"token=([\w-]+)", email.text).group(1)


def register(client: TestClient, outbox: list, email: str = "cdt@westpoint.edu",
             name: str = "Cadet Smith") -> dict:
    """Signs up and verifies; leaves the client logged in."""
    r = client.post("/api/auth/signup", json={"email": email, "displayName": name, "password": PASSWORD})
    assert r.status_code == 202, r.text
    r = client.post("/api/auth/verify", json={"token": token_from(outbox[-1])})
    assert r.status_code == 200, r.text
    return r.json()
