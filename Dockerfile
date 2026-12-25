# syntax=docker/dockerfile:1

# tini 0.19.0 (MIT, github.com/krallin/tini), the release binary for the build's architecture,
# checked against its SHA-256 (the release's .sha256sum files). As PID 1 it passes signals on to
# the service and reaps orphaned processes.
FROM python:3.13-slim AS tini
ARG TARGETARCH
ADD https://github.com/krallin/tini/releases/download/v0.19.0/tini-${TARGETARCH} /tini
RUN case "$TARGETARCH" in \
        amd64) sum=93dcc18adc78c65a028a84799ecf8ad40c936fdfc5f2a57b1acda5a8117fa82c ;; \
        arm64) sum=07952557df20bfd2a95f9bef198b445e006171969499a1d361bd9e6f8e5e0e81 ;; \
        *) echo "no tini checksum for $TARGETARCH" >&2; exit 1 ;; \
    esac \
    && echo "$sum  /tini" | sha256sum -c - \
    && chmod 0755 /tini

# A stage of its own, so that Dependabot raises it.
FROM ghcr.io/astral-sh/uv:0.13.14 AS uv

# The locked dependencies and the project in /app/.venv.
FROM python:3.13-slim AS build
COPY --from=uv /uv /uvx /bin/
ENV UV_PROJECT_ENVIRONMENT=/app/.venv \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE NOTICE ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable

# The image: only the environment, no build tools and no data. /data is the mount point of the
# volume. It belongs to the user, since a new named volume takes the owner of this folder.
FROM python:3.13-slim AS runtime
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app \
    && install -d -o 10001 -g 10001 /data
COPY --from=tini /tini /usr/bin/tini
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/data
# Shown beside the version. Last, since it is another one in every build.
ARG HARVESTER_COMMIT
ENV HARVESTER_COMMIT=$HARVESTER_COMMIT
EXPOSE 8080 9090
USER 10001
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["harvester"]
