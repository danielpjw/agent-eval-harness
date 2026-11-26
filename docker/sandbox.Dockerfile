# Image for both the agent sandbox and the grading container.
# Build:  docker build -f docker/sandbox.Dockerfile -t eval-harness-sandbox:latest docker/
# See docs/sandbox.md for why each line is here.
FROM python:3.12-slim

# pytest must be installed at build time: containers run with no network.
# Pinned so every run uses the same test runner.
RUN pip install --no-cache-dir pytest==8.3.3 \
 && useradd --create-home --uid 1000 agent \
 && mkdir /workspace \
 && chown agent:agent /workspace

USER agent
WORKDIR /workspace
