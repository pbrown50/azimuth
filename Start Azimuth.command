#!/bin/bash
# Double-click on macOS to start Azimuth setup.
cd "$(dirname "$0")" || exit 1
exec bash ./start-azimuth.sh "$@"
