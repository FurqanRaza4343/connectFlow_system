# ConnectFlow "web" container for the shared Contabo server: builds ONLY the React apps (customer + admin) and serves them with an
# inner Caddy (plain HTTP) that also proxies /api to the API. Build context = project root (see docker-compose.contabo.yml).
FROM node:22-alpine AS app
WORKDIR /app
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ .
# VITE_API_BASE stays empty on purpose: the app calls /api on its own origin
RUN npm run build

FROM caddy:2-alpine
COPY infra/Caddyfile.contabo /etc/caddy/Caddyfile
COPY --from=app /app/dist /srv/app
