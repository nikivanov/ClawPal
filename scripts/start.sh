#!/usr/bin/env bash
# Starts the Linux host process (linux/clawpal_linux), which feeds the display over its USB port.
# Works in the devcontainer and directly on the PC. Each keeps its own Python environment, because
# the repository folder is shared and the packages are built for one Python: linux/.venv in a
# container, linux/.venv-host on the PC. On first use, or after linux/pyproject.toml changes, it
# sets that up first. Arguments go to the host, for example:
#   scripts/start.sh                       find the display by its USB ID
#   scripts/start.sh --port /dev/ttyACM0 -v
#   scripts/start.sh location "Kraków"     set the weather's place
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [[ -f /.dockerenv || -f /run/.containerenv ]]; then
    venv="$root/linux/.venv"
else
    venv="$root/linux/.venv-host"
fi
stamp="$venv/.clawpal-installed"

# An environment whose Python no longer runs (the system's Python was upgraded) is made again.
if [[ -x "$venv/bin/python" ]] && ! "$venv/bin/python" -c "" 2>/dev/null; then
    echo "Python changed since $venv was made; setting it up again" >&2
    rm -rf "$venv"
fi
if [[ ! -x "$venv/bin/python" ]]; then
    echo "Setting up $venv" >&2
    if ! python3 -m venv "$venv"; then
        echo "Couldn't make a Python environment. On Ubuntu: sudo apt install python3-venv" >&2
        exit 1
    fi
fi
if [[ ! -f "$stamp" || "$root/linux/pyproject.toml" -nt "$stamp" ]]; then
    echo "Installing the host's Python packages" >&2
    # pip's build chatter only matters when the install fails.
    if ! log="$("$venv/bin/pip" install --quiet --upgrade pip 2>&1 && "$venv/bin/pip" install --quiet -e "$root/linux" 2>&1)"; then
        echo "$log" >&2
        exit 1
    fi
    touch "$stamp"
fi

# The display's USB port needs the dialout group (on the PC: sudo usermod -aG dialout "$USER", then log in again).
for port in /dev/ttyACM*; do
    if [[ -e "$port" && ! -w "$port" ]]; then
        echo "Note: no write access to $port; add yourself to its group ($(stat -c %G "$port")) and log in again" >&2
    fi
done

exec "$venv/bin/python" -m clawpal_linux "$@"
