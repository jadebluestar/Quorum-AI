# Production build (Weekend 15) — Dockerfile.dev (Vite's own dev server,
# hot-reloading) is what docker-compose.yml uses for local development;
# this multi-stage build produces the static bundle docker-compose.prod.yml's
# `frontend` service serves instead, behind the top-level nginx reverse
# proxy (nginx/) which handles SSL/routing, not this container.
FROM node:22-slim AS build

WORKDIR /app
COPY package.json package-lock.json* ./
RUN npm install
COPY . .
RUN npm run build

FROM nginx:alpine
COPY --from=build /app/dist /usr/share/nginx/html
# Client-side routing (React Router): any path nginx doesn't have a file
# for falls back to index.html, letting the app's own router handle it.
RUN printf 'server {\n\
    listen 80;\n\
    root /usr/share/nginx/html;\n\
    location / {\n\
        try_files $uri /index.html;\n\
    }\n\
}\n' > /etc/nginx/conf.d/default.conf
