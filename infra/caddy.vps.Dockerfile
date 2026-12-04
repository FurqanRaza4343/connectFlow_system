# VPS pilot: builds ONLY the React apps (customer + admin) and serves them with Caddy next to the API (single origin).
# Build context = the project root (see docker-compose.vps.yml). The marketing website lives on Netlify, so it is not built here.
FROM node:22-alpine AS app
WORKDIR /app
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ .
# VITE_API_BASE stays empty on purpose: the app calls /api on its own origin
RUN npm run build

FROM caddy:2-alpine
COPY infra/Caddyfile.vps /etc/caddy/Caddyfile
COPY --from=app /app/dist /srv/app
