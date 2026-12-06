#!/usr/bin/env python3
"""Azimuth setup wizard.

Opens a page in your browser that installs Azimuth's dependencies, saves your API
keys to .env in this folder, and starts the chat server on this computer.

Standard library only, so it runs before anything is installed:
    python onboarding/onboard.py            (or double-click a "Start Azimuth" file)
"""
from __future__ import annotations

import sys

MIN_PYTHON = (3, 11)
if sys.version_info < MIN_PYTHON:
    sys.exit(f"Azimuth needs Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} or newer; this is "
             f"{sys.version.split()[0]}. Install a newer Python from https://www.python.org/downloads/")

import argparse
import atexit
import codecs
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import signal
import socket
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent
UI_DIR = HERE / "ui"


def is_app_dir(path: Path) -> bool:
    return (path / "app" / "main.py").is_file() and (path / "requirements.txt").is_file()


def find_app_root(start: Path) -> Path:
    """The folder holding app/ and requirements.txt: next to the launcher, nested, beside it, or above."""
    candidates = [start, start / "Azimuth", start.parent]
    try:
        candidates += sorted(p for p in start.iterdir() if p.is_dir())
        candidates += sorted(p for p in start.parent.iterdir() if p.is_dir() and p != start)
    except OSError:
        pass
    return next((c for c in candidates if is_app_dir(c)), start)


def user_home() -> Path:
    """Per-user app data folder, outside the (possibly read-only, synced, or shared) Azimuth folder."""
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "Azimuth"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Azimuth"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "azimuth"


def install_id(root: Path) -> str:
    """Separate copies of Azimuth on one computer get separate environments."""
    key = str(root).lower() if os.name == "nt" else str(root)
    return f"{root.name[:20]}-{hashlib.sha256(key.encode()).hexdigest()[:10]}"


def writable(folder: Path) -> bool:
    try:
        probe = folder / f".azimuth-write-test-{os.getpid()}"
        probe.write_text("")
        probe.unlink()
        return True
    except OSError:
        return False


ROOT = find_app_root(HERE.parent)
REQUIREMENTS = ROOT / "requirements.txt"
INSTALL_HOME = user_home() / install_id(ROOT)
VENV_DIR = INSTALL_HOME / "venv"
DEPS_MARKER = VENV_DIR / ".azimuth-deps"
# Settings and chats live with the app when its folder is writable, else in the per-user folder.
DATA_IN_ROOT = writable(ROOT)
ENV_FILE = (ROOT if DATA_IN_ROOT else INSTALL_HOME) / ".env"
DATABASE_FILE = None if DATA_IN_ROOT else INSTALL_HOME / "azimuth.db"

WIZARD_PORTS = range(8765, 8785)
APP_PORTS = range(8000, 8020)
HTTP_TIMEOUT_S = 15
HEALTH_TIMEOUT_S = 90
STOP_TIMEOUT_S = 8
LOG_TAIL = 400
MAX_BODY_BYTES = 64 * 1024
MAX_LINKS = 10
MASK_MIN_LEN = 24             # shorter keys are shown as dots only

ANTHROPIC_MODELS = ("claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
DEFAULTS = {
    "ANTHROPIC_MODEL": "claude-sonnet-5-5",
    "ANTHROPIC_EFFORT": "low",
    "GENAI_MIL_MODEL": "gemini-2.5-flash",
    "OLLAMA_MODEL": "qwen2.5:7b",
}
GENAI_DEFAULT_URL = "https://api.genai.mil/v1"
GENAI_DOMAIN = "genai.mil"
OLLAMA_URL = "http://127.0.0.1:11434"
ANTHROPIC_MODELS_URL = "https://api.anthropic.com/v1/models?limit=1000"

SECRET_KEYS = ("ANTHROPIC_API_KEY", "STARK_API_KEY")
MANAGED_KEYS = SECRET_KEYS + ("ANTHROPIC_MODEL", "ANTHROPIC_EFFORT", "GENAI_MIL_MODEL", "OLLAMA_MODEL")
# Inherited variables that would change where data goes; only .env decides these locally.
STRIPPED_FROM_ENV = MANAGED_KEYS + ("RENDER", "AZIMUTH_HOSTED", "DATABASE_URL", "APP_URL",
                                    "COOKIE_SECURE", "GENAI_MIL_BASE_URL", "OLLAMA_BASE_URL")
LABELS = {
    "ANTHROPIC_API_KEY": "Anthropic API key", "STARK_API_KEY": "GenAI.mil API key",
    "ANTHROPIC_MODEL": "Claude model", "ANTHROPIC_EFFORT": "Claude effort",
    "GENAI_MIL_MODEL": "GenAI.mil model", "OLLAMA_MODEL": "Ollama model",
}
VALUE_RE = re.compile(r"^[A-Za-z0-9._:/@+=\-]{1,512}$")
ENV_HEADER = ("# Azimuth settings, written by the setup wizard (onboarding/onboard.py).\n"
              "# Keep this file private: it holds your API keys. Never share or commit it.\n")

EMAIL_RE = re.compile(r"\[console email\] to=(\S+) subject=(.*)$")
LINK_RE = re.compile(r"(https?://[^\s\"'<>]+/(verify|reset)#token=[A-Za-z0-9_\-]+)")
PROGRESS_RE = re.compile(r"\d+(\.\d+)?\s?%")
IS_WINDOWS = os.name == "nt"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

UI_FILES = {
    "/static/onboard.css": ("onboard.css", "text/css; charset=utf-8"),
    "/static/onboard.js": ("onboard.js", "text/javascript; charset=utf-8"),
}
SECURITY_HEADERS = {
    "Content-Security-Policy": ("default-src 'self'; img-src 'self' data:; style-src 'self'; "
                                "script-src 'self'; connect-src 'self'; frame-ancestors 'none'; "
                                "base-uri 'none'; form-action 'none'"),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


class UserError(ValueError):
    """A problem with the user's input, safe to show on the page."""


# ---------------------------------------------------------------- .env handling

def parse_env(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value
    return values


def read_env_text(path: Path) -> str:
    """Tolerates a .env re-saved by an editor as UTF-16 or ANSI rather than failing every request."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return ""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")
    return raw.decode("utf-8-sig", errors="replace")


def read_env(path: Path | None = None) -> dict[str, str]:
    return parse_env(read_env_text(path or ENV_FILE))


def validate_value(key: str, value: str) -> str:
    value = value.strip()
    if key == "ANTHROPIC_EFFORT" and value not in EFFORTS:
        raise UserError(f"Claude effort must be one of: {', '.join(EFFORTS)}.")
    if not VALUE_RE.match(value):
        raise UserError(f"{LABELS.get(key, key)} has spaces or characters that aren't allowed. "
                        "Paste it again, without quotes.")
    return value


def build_updates(payload: dict) -> dict[str, str | None]:
    """Payload value per key: null = keep, "" = remove, text = set (validated)."""
    if not isinstance(payload, dict):
        raise UserError("Expected a JSON object.")
    updates: dict[str, str | None] = {}
    for key in MANAGED_KEYS:
        value = payload.get(key)
        if value is None:
            continue
        if not isinstance(value, str):
            raise UserError(f"{LABELS[key]} must be text.")
        updates[key] = validate_value(key, value) if value.strip() else None
    return updates


def merge_env(text: str, updates: dict[str, str | None]) -> str:
    """Return new .env text: updated keys replaced in place, removed keys dropped, rest kept."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in text.splitlines():
        key = raw.split("=", 1)[0].strip().removeprefix("export ").strip() if "=" in raw else None
        if key in updates and not raw.lstrip().startswith("#"):
            seen.add(key)
            if updates[key] is not None:
                out.append(f"{key}={updates[key]}")
            continue
        out.append(raw)
    for key, value in updates.items():
        if key not in seen and value is not None:
            out.append(f"{key}={value}")
    body = "\n".join(out).strip("\n")
    if not text.strip():
        body = ENV_HEADER + body
    return body + "\n"


def write_env(updates: dict[str, str | None], path: Path | None = None) -> None:
    path = path or ENV_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    text = merge_env(read_env_text(path), updates)
    tmp = path.with_name(path.name + ".tmp")
    # Created owner-only (0600 on macOS/Linux) before any key is written into it.
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def mask(secret: str) -> str:
    return f"{secret[:4]}…{secret[-4:]}" if len(secret) >= MASK_MIN_LEN else "••••"


def public_config(env: dict[str, str]) -> dict:
    config: dict = {}
    for key in SECRET_KEYS:
        value = env.get(key, "")
        config[key] = {"set": bool(value), "masked": mask(value) if value else ""}
    for key in ("ANTHROPIC_MODEL", "ANTHROPIC_EFFORT", "GENAI_MIL_MODEL"):
        config[key] = env.get(key) or DEFAULTS[key]
    config["OLLAMA_MODEL"] = env.get("OLLAMA_MODEL", "")
    return config


# ---------------------------------------------------------------- environment checks

def app_problem() -> str | None:
    """Why Azimuth can't be set up from here (its app files weren't found nearby), or None."""
    if is_app_dir(ROOT):
        return None
    return ("Setup couldn't find Azimuth's app files (app/ and requirements.txt) near this setup program. "
            "If you opened Start Azimuth from inside the zip, first extract it: right-click "
            "Azimuth-Local.zip, choose Extract All, then run Start Azimuth from the extracted folder.")


def require_app() -> None:
    problem = app_problem()
    if problem:
        raise UserError(problem)


def venv_python() -> Path:
    return VENV_DIR / ("Scripts/python.exe" if IS_WINDOWS else "bin/python")


def requirements_hash() -> str:
    return hashlib.sha256(REQUIREMENTS.read_bytes()).hexdigest()


def deps_installed() -> bool:
    try:
        return venv_python().exists() and DEPS_MARKER.read_text().strip() == requirements_hash()
    except OSError:
        return False


def find_ollama() -> str | None:
    found = shutil.which("ollama")
    if found:
        return found
    candidates = [Path("/Applications/Ollama.app/Contents/Resources/ollama"), Path("/usr/local/bin/ollama")]
    if os.environ.get("LOCALAPPDATA"):
        candidates.insert(0, Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Ollama" / "ollama.exe")
    return next((str(c) for c in candidates if c.exists()), None)


def os_name() -> str:
    return {"Darwin": "macOS", "Windows": "Windows"}.get(platform.system(), platform.system() or "Unknown")


def free_port(ports: range) -> int | None:
    for port in ports:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return None


def child_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in STRIPPED_FROM_ENV}
    env.update({"PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"})
    env.update(extra or {})
    return env


# ---------------------------------------------------------------- background jobs

def echo(line: str) -> None:
    """Mirror output to the setup window; a console that can't show a character must not break a job."""
    try:
        print(line, flush=True)
    except (UnicodeEncodeError, OSError, ValueError):
        pass


def make_console_safe() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass


class Job:
    """A sequence of commands run in the background, with a log the page can poll."""

    def __init__(self, name: str, on_line=None, echo: bool = False) -> None:
        self.name = name
        self.status = "idle"          # idle | running | ok | failed
        self.proc: subprocess.Popen | None = None
        self._lines: list[str] = []
        self._lock = threading.Lock()
        self._on_line = on_line
        self._echo = echo

    def log(self, line: str) -> None:
        line = line.rstrip()
        if not line:
            return
        with self._lock:
            # Download progress redraws one line; keep only the newest copy.
            if self._lines and PROGRESS_RE.search(line) and PROGRESS_RE.search(self._lines[-1]):
                self._lines[-1] = line
            else:
                self._lines.append(line)
            del self._lines[:-LOG_TAIL]
        if self._echo:
            echo(line)
        if self._on_line:
            self._on_line(line)

    def snapshot(self) -> dict:
        with self._lock:
            return {"status": self.status, "lines": list(self._lines)}

    def start(self, steps: list[tuple[str, list[str], str]], env=None, on_success=None) -> bool:
        """steps: (title, command, hint shown on failure). Returns False if already running."""
        with self._lock:
            if self.status == "running":
                return False
            self.status = "running"
            self._lines = []
        threading.Thread(target=self._run_steps, args=(steps, env, on_success), daemon=True).start()
        return True

    def _run_steps(self, steps, env, on_success) -> None:
        try:
            self._run_steps_inner(steps, env, on_success)
        except Exception as exc:   # never leave the page waiting on a job that died
            self.log(f"✗ Setup error: {exc!r}")
            self.status = "failed"

    def _run_steps_inner(self, steps, env, on_success) -> None:
        for title, cmd, hint in steps:
            self.log(f"▸ {title}")
            try:
                code = self.run(cmd, env)
            except OSError as exc:
                self.log(f"Could not start: {exc}")
                code = -1
            if code != 0:
                self.log(f"✗ Failed (exit code {code}). {hint}".rstrip())
                self.status = "failed"
                return
        if on_success:
            on_success()
        self.log("✓ Done.")
        self.status = "ok"

    def run(self, cmd: list[str], env=None) -> int:
        self.proc = subprocess.Popen(cmd, cwd=ROOT, env=env or child_env(), stdin=subprocess.DEVNULL,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     creationflags=NO_WINDOW)
        with self.proc.stdout:
            self.pump(self.proc)
        return self.proc.wait()

    def pump(self, proc: subprocess.Popen) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        pending = ""
        for chunk in iter(lambda: proc.stdout.read1(4096), b""):
            pending += decoder.decode(chunk)
            *complete, pending = re.split(r"\r\n|\r|\n", pending)
            for line in complete:
                self.log(line)
        self.log(pending + decoder.decode(b"", final=True))


# ---------------------------------------------------------------- the Azimuth server

class AppServer:
    """Runs uvicorn from .venv with the settings in .env, and spots emailed links in its log."""

    def __init__(self) -> None:
        self.state = "stopped"        # stopped | starting | running | failed
        self.port: int | None = None
        self.links: list[dict] = []
        self.job = Job("server", on_line=self._scan, echo=True)
        self._last_email: tuple[str, str] | None = None
        self._lock = threading.Lock()
        self._generation = 0          # bumps on every start/stop; stale watchers bail out

    @property
    def url(self) -> str | None:
        return f"http://localhost:{self.port}" if self.port and self.state in ("starting", "running") else None

    def start(self) -> None:
        with self._lock:
            if self.state in ("starting", "running"):
                return
            if self.job.status == "running":
                raise UserError("Azimuth is still shutting down. Try again in a few seconds.")
            require_app()
            if not deps_installed():
                raise UserError("Install the dependencies first (step 2).")
            port = free_port(APP_PORTS)
            if port is None:
                raise UserError(f"Ports {APP_PORTS.start}-{APP_PORTS.stop - 1} are all in use. "
                                "Close other local servers and try again.")
            location = {"DATABASE_URL": f"sqlite:///{DATABASE_FILE.as_posix()}"} if DATABASE_FILE else {}
            env = child_env({**location, **read_env(), "APP_URL": f"http://localhost:{port}"})
            cmd = [str(venv_python()), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)]
            if not self.job.start([("Starting Azimuth", cmd, "Check the log above for the error.")], env=env):
                raise UserError("Azimuth is still shutting down. Try again in a few seconds.")
            self._generation += 1
            self.port, self.state = port, "starting"
            generation = self._generation
        threading.Thread(target=self._watch, args=(port, generation), daemon=True).start()

    def _set_state(self, generation: int, state: str) -> None:
        with self._lock:
            if generation == self._generation:
                self.state = state

    def _watch(self, port: int, generation: int) -> None:
        deadline = time.monotonic() + HEALTH_TIMEOUT_S
        healthy = False
        while not healthy and time.monotonic() < deadline and self.job.status == "running":
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as resp:
                    healthy = resp.status == 200
            except OSError:
                time.sleep(0.5)
        if healthy:
            self._set_state(generation, "running")
        elif self.job.status == "running":       # real timeout: still alive but never healthy
            self._terminate()
        while self.job.status == "running":
            time.sleep(0.5)
        self._set_state(generation, "failed")     # exited without the user pressing Stop

    def _terminate(self) -> None:
        proc = self.job.proc
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=STOP_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                proc.kill()

    def stop(self) -> None:
        with self._lock:
            self._generation += 1                 # the watcher must not call this a crash
            self.state = "stopped"
        self._terminate()

    def _scan(self, line: str) -> None:
        email = EMAIL_RE.search(line)
        if email:
            self._last_email = (email.group(1), email.group(2).strip())
            return
        link = LINK_RE.search(line)
        if link and self.port and link.group(1).startswith(f"http://localhost:{self.port}/"):
            to = self._last_email[0] if self._last_email else ""
            entry = {"url": link.group(1), "kind": link.group(2), "to": to, "at": time.time()}
            self.links = ([entry] + self.links)[:MAX_LINKS]


# ---------------------------------------------------------------- connection tests

def _ssl_context(fallback: bool) -> ssl.SSLContext:
    if fallback:
        # python.org builds on macOS lack system CAs; certifi arrives with the dependencies.
        bundle = next(VENV_DIR.glob("**/certifi/cacert.pem"), None)
        if bundle:
            return ssl.create_default_context(cafile=str(bundle))
    return ssl.create_default_context()


def http_get_json(url: str, headers: dict[str, str]) -> tuple[int, object]:
    request = urllib.request.Request(url, headers={**headers, "User-Agent": "azimuth-setup/1.0"})
    for fallback in (False, True):
        try:
            with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_S,
                                        context=_ssl_context(fallback)) as resp:
                return resp.status, json.loads(resp.read() or b"null")
        except urllib.error.HTTPError as exc:
            return exc.code, None
        except urllib.error.URLError as exc:
            if fallback or not isinstance(exc.reason, ssl.SSLCertVerificationError):
                raise
    raise AssertionError("unreachable")


def model_ids(body: object, field: str = "data", id_key: str = "id") -> list[str]:
    items = body.get(field) if isinstance(body, dict) else None
    return [str(m.get(id_key)) for m in items or [] if isinstance(m, dict)]


def result(level: str, message: str, **extra) -> dict:
    return {"ok": level != "error", "level": level, "message": message, **extra}


def test_anthropic(key: str, model: str) -> dict:
    try:
        status, body = http_get_json(ANTHROPIC_MODELS_URL, {"x-api-key": key, "anthropic-version": "2023-06-01"})
    except (urllib.error.URLError, OSError, ValueError):
        return result("error", "Couldn't reach api.anthropic.com. Check your internet connection or proxy.")
    if status in (401, 403):
        return result("error", "Anthropic rejected this key. Copy the whole key from console.anthropic.com "
                               "and make sure it hasn't been revoked.")
    if status != 200:
        return result("error", f"Anthropic answered with HTTP {status}. Try again in a minute.")
    if model in model_ids(body):
        return result("ok", f"Key works, and {model} is available.")
    return result("warn", f"Key works, but {model} isn't in this account's model list. Pick another model.")


def genai_base_url(env: dict[str, str]) -> str:
    url = (env.get("GENAI_MIL_BASE_URL") or GENAI_DEFAULT_URL).rstrip("/")
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme != "https" or parts.username or parts.password or not (
            host == GENAI_DOMAIN or host.endswith("." + GENAI_DOMAIN)):
        raise UserError("GENAI_MIL_BASE_URL in .env must be an https:// address on genai.mil.")
    return url


def test_genai(key: str, model: str) -> dict:
    url = genai_base_url(read_env()) + "/models"
    try:
        status, body = http_get_json(url, {"Authorization": f"Bearer {key}"})
    except (urllib.error.URLError, OSError, ValueError):
        return result("error", "Couldn't reach GenAI.mil. Check your connection; some networks block it.")
    if status in (401, 403):
        return result("error", "GenAI.mil rejected this key. Check that it's current and copied in full.")
    if status != 200:
        return result("warn", f"Reached GenAI.mil, but it couldn't list models (HTTP {status}). "
                              "Save, then send a chat to confirm the key works.")
    ids = model_ids(body)
    if not ids or model in ids:
        return result("ok", "Key works." + (f" {model} is available." if ids else ""))
    sample = ", ".join(ids[:5])
    return result("warn", f"Key works, but your team can't use {model}. Try one of: {sample}.")


def test_ollama(model: str) -> dict:
    installed = bool(find_ollama())
    try:
        status, body = http_get_json(f"{OLLAMA_URL}/api/tags", {})
    except (urllib.error.URLError, OSError, ValueError):
        hint = "Start the Ollama app, then test again." if installed else \
            "Install Ollama from ollama.com/download, start it, then test again."
        return result("error", f"Ollama isn't running. {hint}", installed=installed)
    names = model_ids(body, "models", "name")
    if status == 200 and (model in names or f"{model}:latest" in names):
        return result("ok", f"Ollama is running and {model} is downloaded.", installed=installed)
    return result("warn", f"Ollama is running, but {model} isn't downloaded yet. Click Download model.",
                  installed=installed, needs_pull=True)


def run_test(payload: dict) -> dict:
    provider = payload.get("provider")
    model = str(payload.get("model") or "").strip()
    if provider == "ollama":
        return test_ollama(validate_value("OLLAMA_MODEL", model or DEFAULTS["OLLAMA_MODEL"]))
    key_name = {"anthropic": "ANTHROPIC_API_KEY", "genai": "STARK_API_KEY"}.get(provider)
    if not key_name:
        raise UserError("Unknown provider.")
    typed = str(payload.get("key") or "").strip()
    key = validate_value(key_name, typed) if typed else read_env().get(key_name, "")
    if not key:
        raise UserError(f"Paste your {LABELS[key_name]} first.")
    if provider == "anthropic":
        return test_anthropic(key, validate_value("ANTHROPIC_MODEL", model or DEFAULTS["ANTHROPIC_MODEL"]))
    return test_genai(key, validate_value("GENAI_MIL_MODEL", model or DEFAULTS["GENAI_MIL_MODEL"]))


# ---------------------------------------------------------------- wizard state and actions

VENV_HINT = ("On Debian/Ubuntu, install venv support first: sudo apt install python3-venv. "
             "Then click Try again.")
PIP_HINT = ("Read the error just above. If it mentions a connection, SSL, or proxy problem, check your "
            "internet (pip needs pypi.org); on a managed network you may need to set HTTPS_PROXY. "
            "Then click Try again.")


class Wizard:
    def __init__(self) -> None:
        self.install = Job("install", echo=True)
        self.pull = Job("pull", echo=True)
        self.server = AppServer()

    def state(self) -> dict:
        server = self.server
        return {
            "python": {"version": platform.python_version(), "executable": sys.executable},
            "os": os_name(),
            "root": str(ROOT),
            "venv": str(VENV_DIR),
            "env_file": str(ENV_FILE),
            "data_in_root": DATA_IN_ROOT,
            "problem": app_problem(),
            "deps": {"installed": deps_installed(), "job": self.install.status},
            "configured": ENV_FILE.exists(),
            "config": public_config(read_env()),
            "ollama": {"installed": bool(find_ollama()), "pull": self.pull.status},
            "server": {"state": server.state, "url": server.url, "links": server.links},
            "options": {"anthropic_models": list(ANTHROPIC_MODELS), "efforts": list(EFFORTS),
                        "defaults": DEFAULTS},
        }

    def start_install(self) -> None:
        if self.server.state in ("starting", "running"):
            raise UserError("Stop Azimuth before reinstalling.")
        if self.install.status == "running":
            return
        require_app()                         # before .venv is created in the wrong place
        DEPS_MARKER.unlink(missing_ok=True)   # half-replaced packages must not count as installed
        VENV_DIR.parent.mkdir(parents=True, exist_ok=True)
        steps = []
        if not venv_python().exists():
            create = [sys.executable, "-m", "venv", str(VENV_DIR)] + (["--clear"] if VENV_DIR.exists() else [])
            steps.append(("Creating a private Python environment in .venv", create, VENV_HINT))
        pip = [str(venv_python()), "-m", "pip", "install", "--disable-pip-version-check",
               "--progress-bar", "off", "-r", str(REQUIREMENTS)]
        steps.append(("Downloading and installing packages (a few minutes the first time)", pip, PIP_HINT))
        self.install.start(steps, on_success=lambda: DEPS_MARKER.write_text(requirements_hash()))

    def start_pull(self, payload: dict) -> None:
        exe = find_ollama()
        if not exe:
            raise UserError("Ollama isn't installed. Get it from ollama.com/download.")
        model = validate_value("OLLAMA_MODEL", str(payload.get("model") or DEFAULTS["OLLAMA_MODEL"]))
        self.pull.start([(f"Downloading {model} (several GB)", [exe, "pull", model],
                          "Make sure the Ollama app is running.")])

    def launch(self) -> None:
        if self.install.status == "running":
            raise UserError("Wait for the install to finish, then start Azimuth.")
        self.server.start()

    def shutdown(self) -> None:
        """Stop everything this wizard started. Safe to call more than once."""
        self.server.stop()
        for job in (self.install, self.pull):
            proc = job.proc
            if proc and proc.poll() is None:
                proc.terminate()

    def job(self, name: str) -> dict:
        jobs = {"install": self.install, "pull": self.pull, "server": self.server.job}
        if name not in jobs:
            raise UserError("Unknown job.")
        return jobs[name].snapshot()

    def save(self, payload: dict) -> dict:
        write_env(build_updates(payload))
        return {"ok": True, "config": public_config(read_env()), "restart": self.server.state == "running"}


# ---------------------------------------------------------------- HTTP server

class Handler(BaseHTTPRequestHandler):
    server_version = "AzimuthSetup"
    sys_version = ""

    def log_message(self, fmt, *args) -> None:   # keep the console for useful output
        pass

    @property
    def wizard(self) -> Wizard:
        return self.server.wizard

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in SECURITY_HEADERS.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, data: object) -> None:
        self._send(status, json.dumps(data).encode(), "application/json")

    def _trusted(self, api: bool) -> bool:
        """Host check blocks DNS rebinding; the token blocks other local pages and programs."""
        if self.headers.get("Host") not in self.server.allowed_hosts:
            return False
        if not api:
            return True
        origin = self.headers.get("Origin")
        if origin and urlsplit(origin).netloc not in self.server.allowed_hosts:
            return False
        sent = self.headers.get("X-Setup-Token", "").encode("utf-8", errors="replace")
        return secrets.compare_digest(sent, self.server.token.encode())

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        if not self._trusted(api=url.path.startswith("/api/")):
            return self._json(403, {"message": "Forbidden."})
        if url.path == "/":
            page = (UI_DIR / "index.html").read_text(encoding="utf-8").replace("{{TOKEN}}", self.server.token)
            return self._send(200, page.encode(), "text/html; charset=utf-8")
        if url.path in UI_FILES:
            name, ctype = UI_FILES[url.path]
            return self._send(200, (UI_DIR / name).read_bytes(), ctype)
        if url.path == "/api/state":
            return self._guard(self.wizard.state)
        if url.path == "/api/job":
            return self._guard(lambda: self.wizard.job(parse_qs(url.query).get("name", [""])[0]))
        self._json(404, {"message": "Not found."})

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        if not self._trusted(api=True):
            return self._json(403, {"message": "Forbidden. Reload the setup page."})
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._json(400, {"message": "Bad Content-Length."})
        if not 0 <= length <= MAX_BODY_BYTES:
            return self._json(413, {"message": "Request too large."})
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return self._json(400, {"message": "Invalid JSON."})
        if not isinstance(payload, dict):
            return self._json(400, {"message": "Expected a JSON object."})
        routes = {
            "/api/install": lambda: (self.wizard.start_install(), {"ok": True})[1],
            "/api/test": lambda: run_test(payload),
            "/api/save": lambda: self.wizard.save(payload),
            "/api/pull": lambda: (self.wizard.start_pull(payload), {"ok": True})[1],
            "/api/launch": lambda: (self.wizard.launch(), {"ok": True})[1],
            "/api/stop": lambda: (self.wizard.server.stop(), {"ok": True})[1],
            "/api/quit": self._quit,
        }
        if path not in routes:
            return self._json(404, {"message": "Not found."})
        self._guard(routes[path])

    def _guard(self, action) -> None:
        try:
            self._json(200, action())
        except UserError as exc:
            self._json(400, {"message": str(exc)})
        except Exception as exc:     # report, don't crash the wizard
            print(f"[setup] error: {exc!r}", file=sys.stderr, flush=True)
            self._json(500, {"message": f"Setup hit an error: {type(exc).__name__}. See the setup window."})

    def _quit(self) -> dict:
        self.wizard.shutdown()
        threading.Thread(target=self.server.shutdown, daemon=True).start()
        return {"ok": True}


_CONSOLE_HANDLER = None   # keep the ctypes callback alive for the life of the process


def install_exit_handlers(wizard: Wizard) -> None:
    """Closing the launcher window must also stop the Azimuth server it started."""
    atexit.register(wizard.shutdown)
    if IS_WINDOWS:
        global _CONSOLE_HANDLER
        import ctypes
        handler_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_uint)

        def on_console_event(_event: int) -> bool:
            wizard.shutdown()       # Windows allows a few seconds after the window's X is clicked
            return False            # let the default handler end the process

        _CONSOLE_HANDLER = handler_type(on_console_event)
        ctypes.windll.kernel32.SetConsoleCtrlHandler(_CONSOLE_HANDLER, True)
        return

    def on_signal(_signum, _frame) -> None:
        raise KeyboardInterrupt     # runs main()'s cleanup

    for name in ("SIGHUP", "SIGTERM"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), on_signal)


def make_server(port: int) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    httpd.daemon_threads = True
    httpd.token = secrets.token_urlsafe(32)
    httpd.allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    httpd.wizard = Wizard()
    return httpd


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Set up and start Azimuth on this computer.")
    parser.add_argument("--port", type=int, help="port for the setup page (default: first free from 8765)")
    parser.add_argument("--no-browser", action="store_true", help="don't open the browser automatically")
    args = parser.parse_args(argv)
    make_console_safe()

    port = args.port or free_port(WIZARD_PORTS)
    if port is None:
        print("No free port for the setup page. Close other programs and try again.", file=sys.stderr)
        return 1
    httpd = make_server(port)
    install_exit_handlers(httpd.wizard)
    url = f"http://127.0.0.1:{port}/"
    print("\n  Azimuth setup is running at", url)
    print("  Keep this window open while you use Azimuth. Press Ctrl+C to quit.\n", flush=True)
    if app_problem():
        echo(f"  WARNING: {app_problem()}\n")
    if not args.no_browser:
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping…")
    finally:
        httpd.wizard.shutdown()
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
