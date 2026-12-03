# SPCS requires linux/amd64. Build with: docker build --platform linux/amd64 .
FROM python:3.11-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Dependencies first so layer caching survives source edits.
COPY pyproject.toml README.md ./
COPY src ./src
# The advisor is a separate piece that ships in this image under its own
# command (`snow-advisor`). The distribution lists it, so it must be present
# for the install to succeed.
COPY advisor/snow_advisor ./advisor/snow_advisor
RUN pip install --no-cache-dir .

# Skills are read at runtime, not imported — keep them as plain files so they
# can be swapped by remounting a stage without rebuilding the image.
COPY skills ./skills

ENV SNOW_GENT_SKILLS_DIR=/app/skills

# Run as a non-root user; the container only needs read access to its own files
# and to /snowflake/session/token (injected read-only by SPCS).
RUN useradd --create-home --uid 10001 agent && chown -R agent:agent /app
USER agent

EXPOSE 8080

CMD ["snow-gent", "serve"]
