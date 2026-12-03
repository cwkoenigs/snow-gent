# The console image, for deployment as an ordinary SPCS service (sql/07).
#
# Build from the REPO ROOT, not from console/ — the console imports snow_gent,
# so the agent's source has to be in the build context:
#
#   docker build --platform linux/amd64 -f console/Dockerfile -t snow-gent-console .
#   (or just: make console-image)
#
# One image, one service, one port: the React bundle is compiled in the first
# stage and served as static files by the same FastAPI process that answers
# /api. That is why console/api and console/web are two source trees but only
# ever one deployable.

FROM node:22-slim AS web

WORKDIR /web

# Manifests first so the dependency layer survives edits to the app source.
COPY console/web/package.json console/web/package-lock.json ./
RUN npm ci

COPY console/web/ ./
RUN npm run build


FROM python:3.11-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# The agent package supplies Config and the Snowflake connection helpers,
# including the SPCS OAuth path this container authenticates with. Installed,
# not vendored, so the console cannot drift from the agent's idea of what a
# setting means.
COPY pyproject.toml README.md ./
COPY src ./src
# The advisor is a separate piece that ships in this image under its own
# command (`snow-advisor`). The distribution lists it, so it must be present
# for the install to succeed.
COPY advisor/snow_advisor ./advisor/snow_advisor
RUN pip install --no-cache-dir .

# The console's own dependencies. Installed with --no-deps because its
# pyproject declares snow-gent through a uv path source that pip cannot
# resolve — and snow-gent is already installed above.
COPY console/api/pyproject.toml ./console/api/pyproject.toml
COPY console/api/snow_gent_console ./console/api/snow_gent_console
RUN pip install --no-cache-dir "fastapi>=0.115" "uvicorn[standard]>=0.30" \
 && pip install --no-cache-dir --no-deps ./console/api

COPY --from=web /web/dist ./console/web/dist

# The package ends up in site-packages, so the path it would infer relative to
# its own __file__ misses this entirely. State it outright. sql/07 sets the
# same value so the spec is readable without opening this file.
ENV SNOW_GENT_CONSOLE_WEB_DIST=/app/console/web/dist

# Settings arrive from the service spec's env block, so unlike the App Runtime
# path there is no agent.env to ship. Nothing to load at startup.

RUN useradd --create-home --uid 10001 console && chown -R console:console /app
USER console

# Keep in step with console.app_port in deployment.yml.
EXPOSE 3000

CMD ["snow-gent-console", "--host", "0.0.0.0", "--port", "3000"]
