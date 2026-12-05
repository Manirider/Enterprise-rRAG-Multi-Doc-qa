# =============================================================================
# Frontend image: Node build stage -> nginx runtime serving the SPA.
#
# Build context is the *repository root* (so `src/frontend` can be copied) and
# the Dockerfile lives in src/docker/ per the project layout.
#
# Build:  docker build -f src/docker/frontend.Dockerfile \
#           --build-arg VITE_API_BASE_URL=http://localhost:8000 -t rag-frontend .
# =============================================================================

# --- stage 1: type-check + bundle ------------------------------------------
FROM node:20-alpine AS build

WORKDIR /app

# Lockfile-first install: reproducible dependency tree, layer cached on lock.
COPY src/frontend/package.json src/frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund

COPY src/frontend/ ./

# The browser must be able to reach the API. In compose the backend publishes
# port 8000 on the host, so localhost works out of the box; override for any
# other deployment (e.g. https://api.example.com).
ARG VITE_API_BASE_URL=http://localhost:8000
ENV VITE_API_BASE_URL=${VITE_API_BASE_URL}

# `tsc -b && vite build` - a type error fails the image build.
RUN npm run build

# --- stage 2: static hosting -----------------------------------------------
FROM nginx:1.27-alpine AS runtime

# SPA routing + reverse proxy for /api and /ws (see src/docker/nginx.conf).
COPY src/docker/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html

EXPOSE 80

HEALTHCHECK --interval=15s --timeout=5s --retries=3 \
    CMD wget -q -O /dev/null http://127.0.0.1/ || exit 1
