# ClawPal Linux development container.
# Same ESP-IDF image and digest as .github/workflows/build.yml, so firmware builds match CI.
FROM espressif/idf:v5.5.2@sha256:05cbfc42ed2e987b8026722c15bf1d8523d3e4fd1b4ac04d2e4056f5e0918b99

ARG DEBIAN_FRONTEND=noninteractive
ARG USERNAME=vscode
ARG USER_UID=1000
ARG USER_GID=1000

# Host C compiler (firmware host tests), and tools for poking at the host's media/audio/sensors
# and the display's USB serial port.
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential \
        ca-certificates curl sudo less \
        dbus playerctl \
        libpulse0 pulseaudio-utils \
        lm-sensors \
        usbutils picocom \
        locales \
        nodejs npm \
    && rm -rf /var/lib/apt/lists/* \
    # The display's font converter (scripts/generate_language_fonts.py), at the version the fonts were made with.
    && npm install --global --no-audit --no-fund lv_font_conv@1.5.3 \
    # devcontainer.json mounts the host's /etc/localtime here, so the container keeps the PC's time zone.
    && rm -f /etc/localtime && touch /etc/localtime

# Ubuntu 24.04 ships an "ubuntu" user at UID 1000; replace it with ours so files in the
# bind-mounted workspace keep the host user's ownership. dialout gives serial port access.
RUN if id -u ubuntu >/dev/null 2>&1; then userdel -r ubuntu; fi \
    && groupadd --gid "${USER_GID}" "${USERNAME}" \
    && useradd --uid "${USER_UID}" --gid "${USER_GID}" -m -s /bin/bash -G dialout,plugdev "${USERNAME}" \
    && echo "${USERNAME} ALL=(root) NOPASSWD:ALL" > "/etc/sudoers.d/${USERNAME}" \
    && chmod 0440 "/etc/sudoers.d/${USERNAME}" \
    # Let the dev user pip install into ESP-IDF's Python environment (Pillow, ziglang, tzdata).
    && chown -R "${USERNAME}:${USERNAME}" /opt/esp/python_env \
    # XDG_RUNTIME_DIR for the user. The host's D-Bus/audio sockets are bind-mounted into it;
    # without this Docker creates it root-owned, and VS Code can't put its own sockets there
    # (the window then fails to connect to the container).
    && mkdir -p "/run/user/${USER_UID}" \
    && chown "${USERNAME}:${USERNAME}" "/run/user/${USER_UID}" \
    && chmod 0700 "/run/user/${USER_UID}" \
    # Pre-create cache dirs so the named volumes mounted there are owned by the dev user.
    && mkdir -p /cache/ccache \
    && chown -R "${USERNAME}:${USERNAME}" /cache \
    # The host process's config volume, so it belongs to the dev user too.
    && mkdir -p "/home/${USERNAME}/.config/clawpal" \
    && chown -R "${USERNAME}:${USERNAME}" "/home/${USERNAME}/.config" \
    # Interactive shells get the ESP-IDF environment (idf.py, toolchain, its Python).
    && echo '. /opt/esp/idf/export.sh > /dev/null 2>&1' >> "/home/${USERNAME}/.bashrc"

USER ${USERNAME}
