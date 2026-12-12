# ---- build stage -------------------------------------------------------------------------------
FROM node:22-alpine AS build
WORKDIR /app
COPY package.json package-lock.json* ./
RUN npm ci --no-audit --no-fund || npm install --no-audit --no-fund
COPY . .
# Optional: raster tile server for the network map (blank grid is shown if unreachable)
ARG VITE_TILE_URL=""
ENV VITE_TILE_URL=${VITE_TILE_URL}
RUN npm run build

# ---- runtime stage -----------------------------------------------------------------------------
FROM nginx:1.27-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 3001
HEALTHCHECK --interval=30s --timeout=3s --retries=3 CMD wget -qO- http://127.0.0.1:3001/healthz || exit 1
CMD ["nginx", "-g", "daemon off;"]
