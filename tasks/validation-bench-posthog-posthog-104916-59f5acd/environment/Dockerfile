FROM node:22-bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl git ripgrep procps unzip \
 && npm install -g @anthropic-ai/claude-code@2.1.330 @openai/codex@0.171.0 bun@1.3.14 \
 && rm -rf /var/lib/apt/lists/* /root/.npm
COPY snapshot.sh /usr/local/bin/validation-bench-snapshot
RUN sh /usr/local/bin/validation-bench-snapshot PostHog/posthog 104916 f33f39a0a4baf0c7b2ae9d6234bf5ebc551e476a 59f5acd8a7f6b04066ae7584d35cb9f869707906 pr-commits 5
WORKDIR /app
