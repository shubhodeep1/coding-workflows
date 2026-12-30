# Fixed, trusted build context; never COPY a PR checkout into this image.
FROM node:22.16.0-bookworm-slim
ARG OPENCODE_VERSION=1.18.23
# jq: the review-side pre-push gate runs shell-script tests that call jq.
# python3-yaml, python3-jsonschema: the gate's contract tests import them at
# module level and CI installs both; without them those files failed to
# collect on both trees and were reported as inherited (issue #10249).
# python3-jinja2: the family and template tests import
# scripts/render_validation_templates.py, which needs jinja2 and otherwise
# fails with "Missing dependency 'jinja2'"; CI pip-installs it. Without it the
# review and conflict-resolver gates kept reporting those tests as failing
# (Refs #11632). GATE_IMAGE_JINJA2_ENABLED is the documented name of its off
# switch; the package is always installed and nothing reads that name.
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-pip python3-venv python3-yaml python3-jsonschema python3-jinja2 git ca-certificates gawk shellcheck jq \
    && rm -rf /var/lib/apt/lists/*
RUN npm install -g "opencode-ai@${OPENCODE_VERSION}" --no-audit --no-fund
# Pre-push affected-test gate lint (plan P4). Non-fatal: a failed install must
# never break the editor image; the gate then reports tool_unavailable.
RUN python3 -m pip install --break-system-packages --no-cache-dir ruff==0.17.2 || echo "ruff unavailable"
# Preload the OpenRouter SDK while the image has network access. The editor
# runs with --network none; only the fixed-path model relay is reachable.
RUN npm install --prefix /opt/opencode-provider @openrouter/ai-sdk-provider@3.1.0 --no-audit --no-fund
ENV NODE_PATH=/opt/opencode-provider/node_modules
# Claude engine (scripts/ai_engine.sh): installed only when `prepare claude`
# passes a version; the OpenCode image is unchanged without it.
ARG CLAUDE_CLI_VERSION=
RUN if [ -n "${CLAUDE_CLI_VERSION}" ]; then \
      npm install -g "@anthropic-ai/claude-code@${CLAUDE_CLI_VERSION}" --no-audit --no-fund; \
    fi
# ChatGPT account review slot (scripts/chatgpt_codex_relay.py, Refs #8969):
# the Codex CLI is installed only when `prepare-ephemeral chatgpt` passes a
# version; the image is unchanged without it.
ARG CODEX_CLI_VERSION=
RUN if [ -n "${CODEX_CLI_VERSION}" ]; then \
      npm install -g "@openai/codex@${CODEX_CLI_VERSION}" \
        "@openai/codex-linux-x64@npm:@openai/codex@${CODEX_CLI_VERSION#v}-linux-x64" \
        --no-audit --no-fund; \
    fi
