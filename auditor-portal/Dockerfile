# --- Stage 1: build ---
FROM node:20-alpine AS build
WORKDIR /app

# Build-time bake of the ingester URL (the SPA reads it via import.meta.env).
ARG VITE_INGESTER_URL=""
ENV VITE_INGESTER_URL=$VITE_INGESTER_URL

# Use pnpm if a lockfile is present; otherwise fall back to npm. Keep image lean.
RUN corepack enable && corepack prepare pnpm@9.12.0 --activate

COPY package.json ./
COPY pnpm-lock.yaml* package-lock.json* ./
RUN if [ -f pnpm-lock.yaml ]; then pnpm install --frozen-lockfile; \
    elif [ -f package-lock.json ]; then npm ci; \
    else pnpm install; fi

COPY . .
RUN if [ -f pnpm-lock.yaml ]; then pnpm build; \
    elif [ -f package-lock.json ]; then npm run build; \
    else pnpm build; fi

# --- Stage 2: serve ---
FROM nginx:alpine AS runtime

# Runtime template — INGESTER_URL is substituted at container start so the
# same image can target different ingesters in dev/staging/prod.
ENV INGESTER_URL="http://ingester:8000"

COPY nginx.conf /etc/nginx/templates/default.conf.template
COPY --from=build /app/dist /usr/share/nginx/html

EXPOSE 80

# nginx:alpine runs envsubst over /etc/nginx/templates/*.template automatically
# via /docker-entrypoint.d/20-envsubst-on-templates.sh.
CMD ["nginx", "-g", "daemon off;"]
