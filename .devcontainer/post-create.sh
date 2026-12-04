#!/usr/bin/env bash
# One-time setup after the container is created, run from the workspace root.
set -euo pipefail

# ESP-IDF's environment provides the Python that CI uses for every script.
. /opt/esp/idf/export.sh > /dev/null 2>&1

# Simulator compiler (zig), pinned by hash like CI; Pillow for the asset generators.
python -m pip install --require-hashes -r tests/simulator/requirements.txt
python -m pip install pillow

# The PC's locale (LANG and LC_TIME, passed in by devcontainer.json), so the Linux host process can
# read its 12/24-hour time format. C and POSIX need nothing.
for name in "${LANG:-}" "${LC_TIME:-}"; do
    case "$name" in ""|C|C.*|POSIX) ;; *) sudo locale-gen "$name" > /dev/null ;; esac
done

# The Linux host process (linux/) in its own virtual environment, on the system Python.
/usr/bin/python3 -m venv linux/.venv
linux/.venv/bin/pip install --quiet --upgrade pip
linux/.venv/bin/pip install --quiet -e linux

# Restore the cross-platform protocol tests (net8.0) so the C# tooling is ready.
dotnet restore companion/tests/ClawPal.Protocol.Tests.csproj

echo
echo "ClawPal dev container ready: dotnet $(dotnet --version), $(idf.py --version 2>/dev/null)"
