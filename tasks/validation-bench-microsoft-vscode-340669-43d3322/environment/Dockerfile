FROM node:22-bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl git ripgrep procps unzip \
 && npm install -g @anthropic-ai/claude-code@2.1.330 @openai/codex@0.171.0 bun@1.3.14 \
 && rm -rf /var/lib/apt/lists/* /root/.npm
COPY snapshot.sh /usr/local/bin/validation-bench-snapshot
RUN sh /usr/local/bin/validation-bench-snapshot microsoft/vscode 340669 57c2e57c91cafd555378f4ce201de525ae4c3630 43d33221d0745eb3533762c2450ff0027063d8c9 head-only 51
WORKDIR /app
