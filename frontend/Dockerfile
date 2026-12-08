# REVNEX frontend image.
# Stage 1 builds static files with Vite; stage 2 serves them with nginx,
# which also proxies /api/* to the backend so the browser talks to one origin.
# Build context: ./frontend   (see infrastructure/docker-compose.yml)

FROM node:24-alpine AS build
WORKDIR /app

COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund

COPY . .
# Empty = call the API on the same origin (nginx proxies /api to the backend).
ARG VITE_API_BASE_URL=""
ENV VITE_API_BASE_URL=${VITE_API_BASE_URL}
RUN npm run build

# Runs as a non-root user and listens on 8080.
FROM nginxinc/nginx-unprivileged:stable-alpine AS runtime
COPY nginx.conf /etc/nginx/conf.d/default.conf
# Not in conf.d/: nginx loads every conf.d/*.conf at http level by itself.
COPY security-headers.conf /etc/nginx/snippets/security-headers.conf
# Fail the build, not the running container, on a broken configuration.
# "backend" resolves only on the Compose network, so the check runs on a
# temporary copy whose proxy target is 127.0.0.1; everything else is tested
# exactly as shipped.
RUN sed 's#http://backend:8000#http://127.0.0.1:8000#g' /etc/nginx/conf.d/default.conf > /tmp/default.conf \
    && sed 's#include /etc/nginx/conf.d/\*.conf;#include /tmp/default.conf;#' /etc/nginx/nginx.conf > /tmp/nginx.conf \
    && grep -q 'include /tmp/default.conf;' /tmp/nginx.conf \
    && nginx -t -c /tmp/nginx.conf \
    && rm /tmp/default.conf /tmp/nginx.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
    CMD wget -q -O /dev/null http://127.0.0.1:8080/ || exit 1
