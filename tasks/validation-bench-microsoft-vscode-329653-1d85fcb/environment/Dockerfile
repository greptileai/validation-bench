FROM node:22-bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl git ripgrep procps unzip \
 && npm install -g @anthropic-ai/claude-code@2.1.330 @openai/codex@0.171.0 bun@1.3.14 \
 && rm -rf /var/lib/apt/lists/* /root/.npm
COPY snapshot.sh /usr/local/bin/validation-bench-snapshot
RUN sh /usr/local/bin/validation-bench-snapshot microsoft/vscode 329653 f4850e0faa6aaab8894a7c08f56891c6cd2ec1f6 1d85fcbab3151d0022692612025bd998529a6456 pr-commits 17
WORKDIR /app
