#!/usr/bin/env bash
# Starts the Linux host process (linux/clawpal_linux), which feeds the display over its USB port.
# Works in the devcontainer and directly on the PC. On first use, or after linux/pyproject.toml
# changes, it sets up linux/.venv first. Arguments go to the host, for example:
#   scripts/start.sh                       find the display by its USB ID
#   scripts/start.sh --port /dev/ttyACM0 -v
#   scripts/start.sh location "Kraków"     set the weather's place
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
venv="$root/linux/.venv"
stamp="$venv/.clawpal-installed"

if [[ ! -x "$venv/bin/python" ]]; then
    echo "Setting up $venv" >&2
    /usr/bin/env python3 -m venv "$venv"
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

exec "$venv/bin/python" -m clawpal_linux "$@"
