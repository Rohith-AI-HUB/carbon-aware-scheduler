# =============================================================================
# services/dashboard/Dockerfile
# Carbon-Aware Scheduler dashboard — Nginx static file server
#
# Build context: services/dashboard/
#   docker build -f services/dashboard/Dockerfile -t carbon-dashboard services/dashboard/
#
# Image: nginx:1.27-alpine (~45 MB)
# Runs as non-root user nginx (UID 101) for security
# =============================================================================

FROM nginx:1.27-alpine

LABEL description="Carbon-Aware Scheduler Dashboard — Nginx static server"

# Remove default config — we supply our own
RUN rm /etc/nginx/conf.d/default.conf

# Copy custom nginx config
COPY nginx.conf /etc/nginx/nginx.conf

# Copy dashboard static files (html/ contains index.html + assets)
# Installment 7 will build the Chart.js dashboard and populate this directory.
COPY html/ /usr/share/nginx/html/

# nginx:alpine's default nginx user (UID 101) needs write access to tmp dirs
# referenced in nginx.conf (client_body_temp_path /tmp/... etc.)
RUN mkdir -p /tmp/client_temp /tmp/proxy_temp /tmp/fastcgi_temp \
             /tmp/uwsgi_temp /tmp/scgi_temp \
    && chown -R nginx:nginx /tmp/client_temp /tmp/proxy_temp \
                            /tmp/fastcgi_temp /tmp/uwsgi_temp /tmp/scgi_temp \
    && chown -R nginx:nginx /usr/share/nginx/html

USER nginx

EXPOSE 80

# Nginx runs in foreground — Docker handles process lifecycle
CMD ["nginx", "-g", "daemon off;"]
