# syntax=docker/dockerfile:1
# --- build stage: compile the SPA -------------------------------------------------------------------------------
FROM node:22-alpine AS build
WORKDIR /app
COPY package.json package-lock.json* ./
RUN npm ci --no-audit --no-fund || npm install --no-audit --no-fund
COPY . .
# Build-time UI configuration (see .env.example). The mock/ folder is dev-only and excluded by .dockerignore.
ARG VITE_API_BASE=/api/v1
ARG VITE_WS_URL=
ARG VITE_TILE_URL=https://tile.openstreetmap.org/{z}/{x}/{y}.png
ARG VITE_TILE_ATTRIBUTION="&copy; OpenStreetMap contributors"
ARG VITE_DEMO_HINTS=false
# SECURITY: ARGs are baked into the public JS bundle — never default a real/demo password here.
ARG VITE_DEMO_PASSWORD=
ENV VITE_API_BASE=$VITE_API_BASE VITE_WS_URL=$VITE_WS_URL VITE_TILE_URL=$VITE_TILE_URL \
    VITE_TILE_ATTRIBUTION=$VITE_TILE_ATTRIBUTION VITE_DEMO_HINTS=$VITE_DEMO_HINTS VITE_DEMO_PASSWORD=$VITE_DEMO_PASSWORD
RUN npm run build

# --- runtime stage: nginx serves the SPA and proxies the API / WebSocket to the backend -------------------------------
FROM nginx:1.27-alpine AS runtime
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 3000
HEALTHCHECK --interval=30s --timeout=3s --retries=3 CMD wget -qO- http://127.0.0.1:3000/healthz || exit 1
CMD ["nginx", "-g", "daemon off;"]
