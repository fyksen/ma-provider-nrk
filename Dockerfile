# Music Assistant server with the NRK Radio provider baked in.
#
# Music Assistant only loads providers from inside its own package directory, so a
# bind mount is impossible under the Home Assistant add-on (the Supervisor owns the
# container definition). Shipping an image solves that for anyone running the server
# themselves: swap the image and the provider is simply there, and it survives
# restarts and recreation.
#
# Declared before FROM so it can be used in the base tag.
ARG MA_VERSION=latest
FROM ghcr.io/music-assistant/server:${MA_VERSION}

LABEL org.opencontainers.image.source="https://github.com/fyksen/ma-provider-nrk-radio" \
      org.opencontainers.image.description="Music Assistant server with the NRK Radio podcast provider pre-installed. Unofficial community build, not affiliated with NRK or Music Assistant." \
      org.opencontainers.image.licenses="Apache-2.0"

COPY nrk_radio/ /tmp/nrk_radio/

# The site-packages path carries the interpreter version (python3.14 at time of
# writing), and that moves between server releases - resolve it at build time rather
# than hardcoding a path that would silently stop being scanned after an upgrade.
RUN set -eu; \
    pyver=""; \
    for d in /app/venv/lib/python3.*/; do \
        [ -d "$d" ] || continue; \
        pyver=$(basename "$d"); \
        break; \
    done; \
    if [ -z "$pyver" ]; then \
        echo "could not find a python3.* directory under /app/venv/lib" >&2; \
        exit 1; \
    fi; \
    dst="/app/venv/lib/$pyver/site-packages/music_assistant/providers/nrk_radio"; \
    rm -rf "$dst"; \
    mv /tmp/nrk_radio "$dst"; \
    echo "installed nrk_radio into $dst"
