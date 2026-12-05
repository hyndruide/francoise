ARG BUILD_FROM=ghcr.io/home-assistant/aarch64-base-debian:bookworm
FROM ${BUILD_FROM}

# Set shell
SHELL ["/bin/bash", "-o", "pipefail", "-c"]

# Install required tools and dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    ca-certificates \
    python3 \
    python3-pip \
    git \
    procps \
    bash \
    jq \
    && rm -rf /var/lib/apt/lists/*

# Install ttyd standalone binary for web terminal Ingress
RUN ARCH="$(uname -m)" && \
    if [ "$ARCH" = "x86_64" ] || [ "$ARCH" = "amd64" ]; then \
        curl -fsSL -o /usr/local/bin/ttyd https://github.com/tsl0922/ttyd/releases/download/1.7.7/ttyd.x86_64; \
    elif [ "$ARCH" = "aarch64" ] || [ "$ARCH" = "arm64" ]; then \
        curl -fsSL -o /usr/local/bin/ttyd https://github.com/tsl0922/ttyd/releases/download/1.7.7/ttyd.aarch64; \
    fi && \
    chmod +x /usr/local/bin/ttyd

# Install Google Antigravity CLI (agy)
RUN curl -fsSL https://antigravity.google/cli/install.sh | bash \
    && if [ -f /root/.local/bin/agy ]; then cp /root/.local/bin/agy /usr/local/bin/agy; fi \
    && if [ -f /root/bin/agy ]; then cp /root/bin/agy /usr/local/bin/agy; fi \
    && chmod +x /usr/local/bin/agy \
    && test -x /usr/local/bin/agy || { echo "ERROR: agy (default provider) failed to install" >&2; exit 1; }

# Install OpenAI Codex CLI
# Optional provider: the build continues without it, but says so explicitly.
RUN (curl -fsSL https://releases.openai.com/codex/install.sh | BIN_DIR=/usr/local/bin CODEX_HOME=/root/.codex sh \
        && chmod +x /usr/local/bin/codex) \
    || echo "WARNING: codex CLI not installed; the 'codex' provider will be unavailable" >&2

# Install RTK (Rust Token Killer) for terminal output compression and token optimization
RUN ARCH="$(uname -m)" && \
    if [ "$ARCH" = "x86_64" ] || [ "$ARCH" = "amd64" ]; then \
        curl -fsSL https://github.com/rtk-ai/rtk/releases/latest/download/rtk-x86_64-unknown-linux-musl.tar.gz | tar -xz -C /usr/local/bin rtk; \
    elif [ "$ARCH" = "aarch64" ] || [ "$ARCH" = "arm64" ]; then \
        curl -fsSL https://github.com/rtk-ai/rtk/releases/latest/download/rtk-aarch64-unknown-linux-musl.tar.gz | tar -xz -C /usr/local/bin rtk; \
    fi && \
    chmod +x /usr/local/bin/rtk \
    || echo "WARNING: rtk not installed; output compression disabled" >&2

# Install ha-mcp (Home Assistant MCP Server)
RUN pip3 install --no-cache-dir --break-system-packages ha-mcp

# Anthropic SDK for the Claude API-key provider (pinned)
RUN pip3 install --no-cache-dir --break-system-packages anthropic==2.10.0

# PDF text extraction for web_fetch (notices, manuals) with the API-key providers (pinned)
RUN pip3 install --no-cache-dir --break-system-packages pypdf==7.2.0

# Set working directory
WORKDIR /app

# Copy application files
COPY bridge/ /app/bridge/
COPY web/ /app/web/
COPY run.sh /app/run.sh
COPY onboarding.sh /app/onboarding.sh
COPY AGENTS.md /app/GEMINI.md
COPY AGENTS.md /app/AGENTS.md
COPY RTK.md /app/RTK.md
COPY .agents/ /app/.agents/

RUN chmod +x /app/run.sh /app/onboarding.sh

# Replace the ha-mcp command with a launcher that fixes its WebSocket URL behind
# the Supervisor proxy (dashboards and helpers need the WebSocket API).
# Copied to its own folder so bridge modules (api, services...) can't shadow ha-mcp's imports.
RUN install -D -m 644 /app/bridge/ha_mcp_launcher.py /usr/local/lib/ha-mcp-launcher/ha_mcp_launcher.py \
    && printf '#!/bin/sh\nexec python3 /usr/local/lib/ha-mcp-launcher/ha_mcp_launcher.py "$@"\n' > /usr/local/bin/ha-mcp \
    && chmod +x /usr/local/bin/ha-mcp

CMD [ "/app/run.sh" ]
