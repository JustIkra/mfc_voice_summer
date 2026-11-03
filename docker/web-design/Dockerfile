# syntax=docker/dockerfile:1
ARG WEB_BASE_IMAGE
FROM ${WEB_BASE_IMAGE}

ARG WEB_STATIC_DIR
ARG SOURCE_REVISION
LABEL org.opencontainers.image.source="https://github.com/JustIkra/mfc_voice_summer" \
      org.opencontainers.image.revision="${SOURCE_REVISION}"

COPY src/call_analytics/web_static/assets/app.css ${WEB_STATIC_DIR}/assets/app.css
COPY src/call_analytics/web_static/index.html ${WEB_STATIC_DIR}/index.html
COPY src/call_analytics/web_static/assets/brand/ ${WEB_STATIC_DIR}/assets/brand/
COPY src/call_analytics/web_static/assets/app.css /app/src/call_analytics/web_static/assets/app.css
COPY src/call_analytics/web_static/index.html /app/src/call_analytics/web_static/index.html
COPY src/call_analytics/web_static/assets/brand/ /app/src/call_analytics/web_static/assets/brand/
