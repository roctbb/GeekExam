ARG PREVIOUS_FRONTEND_IMAGE=nginx:alpine
FROM node:20-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
RUN npm run build && ls -1 dist/assets > /current-assets

# A tab opened before a classroom upgrade can still lazy-load its results page.
FROM ${PREVIOUS_FRONTEND_IMAGE} AS previous
RUN mkdir /previous-assets && cd /usr/share/nginx/html && \
    if [ -f /etc/geekexam-current-assets ]; then \
        while read -r asset; do cp "assets/$asset" /previous-assets/; done < /etc/geekexam-current-assets; \
    elif [ -d assets ]; then cp -R assets/. /previous-assets/; fi

FROM nginx:alpine
COPY --from=previous /previous-assets/ /usr/share/nginx/html/assets/
COPY --from=build /current-assets /etc/geekexam-current-assets
COPY --from=build /app/dist /usr/share/nginx/html
COPY nginx.conf /etc/nginx/conf.d/default.conf
