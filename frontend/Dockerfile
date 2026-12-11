FROM node:24-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY index.html employee.html vite.config.js api.js ./
COPY src ./src
COPY contracts ./contracts
RUN npm run build

FROM nginx:stable-alpine
ENV API_UPSTREAM=host.docker.internal:18081
COPY nginx.conf.template /etc/nginx/templates/default.conf.template
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 80
