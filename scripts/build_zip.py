"""Build Azimuth-Local.zip: a download anyone can unzip and set up with "Start Azimuth".

    python scripts/build_zip.py [output.zip]      (default: dist/Azimuth-Local.zip)

Packages this repository, leaving out secrets and local data (.env, data/, caches),
and sets Unix permissions so the macOS/Linux launchers stay executable.
"""
from __future__ import annotations

import fnmatch
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "dist" / "Azimuth-Local.zip"
TOP = "Azimuth"
STAMP = (2026, 1, 1, 0, 0, 0)   # fixed timestamps: same tree, same zip

# Never ship these: secrets, personal data, caches, build output, course paperwork.
EXCLUDE_DIRS = {".git", ".venv", "venv", "__pycache__", ".pytest_cache", "node_modules", "coverage",
                ".idea", ".vscode"}
EXCLUDE_TOP_DIRS = {"data", "dist", "Claude outputs"}     # top level only
EXCLUDE_FILES = {".env", "dev-account.json", "*.db", "*.db-wal", "*.db-shm", "*.db-journal", "*.sqlite*",
                 "*.pyc", "*.pem", "*.key", "*.p12", "*.log", ".DS_Store", "Thumbs.db", "*.tmp", "*.zip"}
ALLOWED_DOTENV = {".env.example"}
# Split so this file, which ships in the zip, doesn't match its own patterns.
SECRET_MARKERS = ("sk-ant-" + "api", "GOC" + "SPX-", "re_" + "live", "BEGIN " + "PRIVATE KEY")
SECRET_ASSIGN = re.compile(r"^\s*(?:export\s+)?\w*(?:API_KEY|SECRET|TOKEN|PASSWORD)\w*\s*=\s*([^\s#]{16,})",
                           re.MULTILINE)
PLACEHOLDER = re.compile(r"x{4}|your|example|changeme|…", re.IGNORECASE)
CODE_OR_DOCS = (".example", ".md", ".yml", ".yaml", ".py", ".js", ".html", ".css", ".bat", ".sh", ".command")

EXECUTABLE = {"Start Azimuth.command", "start-azimuth.sh", "onboarding/onboard.py"}
CRLF = {"Start Azimuth.bat", "START-HERE.txt"}


def excluded(rel: Path) -> bool:
    if any(part in EXCLUDE_DIRS for part in rel.parts[:-1]):
        return True
    if len(rel.parts) > 1 and rel.parts[0] in EXCLUDE_TOP_DIRS:
        return True
    name = rel.name
    if name.startswith(".env") and name not in ALLOWED_DOTENV:
        return True
    return any(fnmatch.fnmatch(name, pat) for pat in EXCLUDE_FILES)


def files_to_ship() -> list[tuple[str, bytes]]:
    entries = []
    for path in sorted(ROOT.rglob("*")):
        rel = path.relative_to(ROOT)
        if path.is_file() and not path.is_symlink() and not excluded(rel):
            entries.append((rel.as_posix(), path.read_bytes()))
    return entries


def normalized(rel: str, data: bytes) -> bytes:
    if rel in CRLF:
        return data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    if rel.endswith((".sh", ".command")):
        return data.replace(b"\r\n", b"\n")
    return data


def check_no_secrets(rel: str, data: bytes) -> None:
    if rel.endswith((".png", ".jpg", ".ico")):
        return
    text = data.decode("utf-8", errors="ignore")
    for marker in SECRET_MARKERS:
        idx = text.find(marker)
        while idx != -1:
            following = text[idx + len(marker): idx + len(marker) + 12].lower()
            if "x" * 4 not in following and "your" not in following and "…" not in following:
                sys.exit(f"Refusing to build: {rel} looks like it contains a secret ({marker}...).")
            idx = text.find(marker, idx + 1)
    # Env-style files only: code has constants like TOKEN_URL = "...", and docs show placeholders.
    if not rel.endswith(CODE_OR_DOCS):
        for match in SECRET_ASSIGN.finditer(text):
            if not PLACEHOLDER.search(match.group(1)):
                sys.exit(f"Refusing to build: {rel} assigns what looks like a real secret.")


def add(zf: zipfile.ZipFile, rel: str, data: bytes) -> None:
    info = zipfile.ZipInfo(f"{TOP}/{rel}", date_time=STAMP)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 3   # Unix, so external_attr permissions are honored
    info.external_attr = (0o100755 if rel in EXECUTABLE else 0o100644) << 16
    zf.writestr(info, data)


def main(argv: list[str]) -> int:
    out = Path(argv[1]).resolve() if len(argv) > 1 else DEFAULT_OUT
    entries = files_to_ship()
    for rel, data in entries:
        check_no_secrets(rel, data)
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w") as zf:
        for rel, data in entries:
            add(zf, rel, normalized(rel, data))
    print(f"Wrote {out} ({out.stat().st_size // 1024} KB, {len(entries)} files)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
