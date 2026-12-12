FROM nginx:1.27-alpine

# Vendor ECharts at build time so the dashboard works without internet access at runtime
ADD https://cdn.jsdelivr.net/npm/echarts@5.5.1/dist/echarts.min.js /usr/share/nginx/html/vendor/echarts.min.js
RUN chmod 644 /usr/share/nginx/html/vendor/echarts.min.js

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY index.html styles.css app.js /usr/share/nginx/html/

EXPOSE 80
HEALTHCHECK --interval=15s --timeout=3s CMD wget -qO- http://127.0.0.1/healthz || exit 1
