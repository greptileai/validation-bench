FROM node:22-bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl git ripgrep procps unzip \
 && npm install -g @anthropic-ai/claude-code@2.1.330 @openai/codex@0.171.0 bun@1.3.14 \
 && rm -rf /var/lib/apt/lists/* /root/.npm
COPY snapshot.sh /usr/local/bin/validation-bench-snapshot
RUN sh /usr/local/bin/validation-bench-snapshot microsoft/vscode 339074 3105ef6d4409c52eeb18800eea5b5d40ac2c539a 1a6b69ee5552a91d6fff9ac8e9ec1e56527afe43 head-only 86
WORKDIR /app
