# syntax=docker/dockerfile:1
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LIGHTYEAR_CACHE_DIR=/cache

WORKDIR /app

# Copy the source tree; .dockerignore keeps VCS/cache/build artifacts out.
COPY . /app

RUN python -m pip install --no-cache-dir --upgrade pip \
    && python -m pip install --no-cache-dir . \
    && useradd --create-home --uid 10001 lightyear \
    && mkdir -p /cache /data \
    && chown -R lightyear:lightyear /app /cache /data

USER lightyear

ENTRYPOINT ["lightyear-moment"]
CMD ["catalog"]