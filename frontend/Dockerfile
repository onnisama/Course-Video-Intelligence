FROM node:24-bookworm-slim AS build

WORKDIR /app/frontend
COPY frontend/package.json frontend/pnpm-lock.yaml ./
RUN npm install --global pnpm@11.1.1 && pnpm install --frozen-lockfile

COPY frontend/index.html frontend/tsconfig.json frontend/vite.config.ts ./
COPY frontend/src ./src
RUN pnpm run build

FROM nginx:1.30.8-alpine

ENV VIDEO_MAX_UPLOAD_BYTES=1073741824 \
    NGINX_ENVSUBST_FILTER="^VIDEO_(MAX_UPLOAD_BYTES|MAX_REQUEST_BYTES)$"

COPY --chmod=0755 deploy/video-upload-limits.envsh /docker-entrypoint.d/15-video-upload-limits.envsh
COPY deploy/nginx.conf /etc/nginx/templates/default.conf.template
COPY --from=build /app/frontend/dist /usr/share/nginx/html
