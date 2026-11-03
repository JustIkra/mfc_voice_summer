# syntax=docker/dockerfile:1
ARG WEB_BASE_IMAGE
FROM ${WEB_BASE_IMAGE}

ARG WEB_PACKAGE_DIR
ARG SOURCE_REVISION
LABEL org.opencontainers.image.source="https://github.com/JustIkra/mfc_voice_summer" \
      org.opencontainers.image.revision="${SOURCE_REVISION}"

COPY src/call_analytics/ ${WEB_PACKAGE_DIR}/
COPY src/call_analytics/ /app/src/call_analytics/
