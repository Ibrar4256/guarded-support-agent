# agent (ADR-007, ADR-031). Build context: this directory only.
#   docker build --target production -t agent .
#   docker build --target test -t agent-test .
# The production target never contains testing/ (agent_testing); CI checks that
# (scripts/ci/production_image_check.sh agent), the same way it already does for refund_api.
# Host, port and every other setting come from the environment at runtime (ADR-025/031): the
# image itself bakes in no config, only code.

# uv pinned to the same version as [tool.uv] required-version and CI (ADR-007).
FROM ghcr.io/astral-sh/uv:0.12.23 AS uv

FROM python:3.12-slim AS base
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PYTHONUNBUFFERED=1 \
    PATH=/app/.venv/bin:$PATH
WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
# Dependencies first, so code changes don't invalidate this layer.
RUN uv sync --locked --no-dev --no-install-project

FROM base AS production
COPY src ./src
COPY kb ./kb
RUN uv sync --locked --no-dev --no-editable
COPY alembic.ini ./
COPY migrations ./migrations
RUN useradd --system --uid 10001 agent && rm /usr/local/bin/uv
USER agent
EXPOSE 8100
CMD ["python", "-m", "agent.api"]

FROM base AS test
COPY src ./src
COPY kb ./kb
RUN uv sync --locked
COPY alembic.ini ./
COPY migrations ./migrations
COPY testing ./testing
COPY scripts ./scripts
COPY tests ./tests
ENV PYTHONPATH=/app/testing
EXPOSE 8100
CMD ["python", "-m", "agent.api"]
