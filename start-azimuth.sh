#!/usr/bin/env bash
# Azimuth launcher for macOS and Linux: finds Python 3.11+ and opens the setup page.
cd "$(dirname "$0")" || exit 1

pause_then_exit() {
  read -r -p "Press Enter to close this window..." _
  exit "$1"
}

find_python() {
  for candidate in python3.13 python3.12 python3.11 python3 python; do
    if command -v "$candidate" >/dev/null 2>&1 &&
       "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1; then
      echo "$candidate"
      return 0
    fi
  done
  return 1
}

if ! PY="$(find_python)"; then
  echo
  echo "  Azimuth needs Python 3.11 or newer, and it isn't installed on this computer."
  echo
  if [ "$(uname)" = "Darwin" ]; then
    echo "  1. Download Python from https://www.python.org/downloads/ and run the installer."
    echo "  2. Double-click \"Start Azimuth.command\" again."
    open "https://www.python.org/downloads/" 2>/dev/null
  else
    echo "  Install it with your package manager, for example:"
    echo "    Ubuntu/Debian:  sudo apt install python3 python3-venv"
    echo "    Fedora:         sudo dnf install python3"
    echo "  Then run ./start-azimuth.sh again."
  fi
  pause_then_exit 1
fi

SETUP="onboarding/onboard.py"
[ -f "$SETUP" ] || [ ! -f "Azimuth/$SETUP" ] || SETUP="Azimuth/$SETUP"
if [ ! -f "$SETUP" ]; then
  echo
  echo "  Azimuth's files aren't next to this launcher."
  echo "  Unzip the whole Azimuth-Local.zip, then run Start Azimuth from the extracted Azimuth folder."
  pause_then_exit 1
fi

echo "Starting Azimuth setup with $PY..."
"$PY" "$SETUP" "$@"
status=$?
[ "$status" -ne 0 ] && pause_then_exit "$status"
exit "$status"
