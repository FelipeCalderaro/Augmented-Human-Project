# The agent's development sandbox (src/ah/agent/capabilities.py): Claude Code builds a new capability here, and the
# finished capability runs here too, as an MCP server over stdio. A container sees only its project folder
# (mounted at /work), never the user's files. Built once, on the first approved project (~1 GB download).
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends nodejs npm git ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && npm install -g @anthropic-ai/claude-code \
    && pip install --no-cache-dir "mcp>=1.2" pytest
# Claude Code won't skip its permission prompts as root; the container is the boundary instead.
RUN useradd -m builder
USER builder
WORKDIR /work
