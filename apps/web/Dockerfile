FROM node:22-bookworm-slim AS builder

ARG NEXT_PUBLIC_API_BASE_URL=/api
ARG NEXT_PUBLIC_AUTH_ENABLED=0
# The public site address (canonical links, sitemap, shared cards — lib/site.ts).
ARG NEXT_PUBLIC_SITE_URL=
ARG QBASAIR_API_ORIGIN=http://api:8001
ARG QBASAIR_SESSION_COOKIE_NAME=qbasair_session

ENV NEXT_TELEMETRY_DISABLED=1 \
    NEXT_STANDALONE=1 \
    NEXT_PUBLIC_API_BASE_URL=${NEXT_PUBLIC_API_BASE_URL} \
    NEXT_PUBLIC_AUTH_ENABLED=${NEXT_PUBLIC_AUTH_ENABLED} \
    NEXT_PUBLIC_SITE_URL=${NEXT_PUBLIC_SITE_URL} \
    QBASAIR_API_ORIGIN=${QBASAIR_API_ORIGIN} \
    QBASAIR_SESSION_COOKIE_NAME=${QBASAIR_SESSION_COOKIE_NAME}

WORKDIR /app

RUN corepack enable

COPY package.json pnpm-lock.yaml pnpm-workspace.yaml tsconfig.base.json ./
COPY apps/web/package.json apps/web/package.json
COPY packages/api-client/package.json packages/api-client/package.json
COPY packages/shared/package.json packages/shared/package.json
COPY packages/offline-engine/package.json packages/offline-engine/package.json

RUN pnpm install --frozen-lockfile

COPY apps/web ./apps/web
COPY packages/api-client ./packages/api-client
COPY packages/shared ./packages/shared
COPY packages/offline-engine ./packages/offline-engine

RUN pnpm --filter @q-basair/web build

FROM node:22-bookworm-slim AS runner

ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    PORT=3000 \
    HOSTNAME=0.0.0.0

WORKDIR /app

# The server runs with `node` alone: drop the base image's npm, npx and
# corepack (package tools whose bundled dependencies carry known vulnerabilities),
# and bring in Debian's security fixes published since the base image was built.
# OS_PATCH_DATE (the build day, set by the CI and release workflows) keeps the
# layer cache from serving an upgrade older than today.
ARG OS_PATCH_DATE=unset
RUN echo "OS packages patched on ${OS_PATCH_DATE}" \
    && rm -rf /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/corepack \
      /usr/local/bin/npm /usr/local/bin/npx /usr/local/bin/corepack \
    && apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

# Not root: the image's `node` user (the server writes its cache under .next).
COPY --from=builder --chown=node:node /app/apps/web/.next/standalone ./
COPY --from=builder --chown=node:node /app/apps/web/.next/static ./.next/static
COPY --from=builder --chown=node:node /app/apps/web/.next/static ./apps/web/.next/static
COPY --from=builder --chown=node:node /app/apps/web/public ./public
COPY --from=builder --chown=node:node /app/apps/web/public ./apps/web/public
USER node

EXPOSE 3000

CMD ["sh", "-c", "if [ -f server.js ]; then exec node server.js; elif [ -f apps/web/server.js ]; then exec node apps/web/server.js; else echo 'Next standalone server.js not found' >&2; exit 1; fi"]
