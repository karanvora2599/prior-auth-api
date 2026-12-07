FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.12 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_NO_DEV=1 PATH="/app/.venv/bin:$PATH"

WORKDIR /app
# Dependencies first, so code changes don't reinstall them.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project
COPY . .
RUN uv sync --frozen

RUN useradd --system --uid 10001 app
USER app

EXPOSE 8000
# Our own middleware writes the access log (with correlation IDs), so uvicorn's is off.
CMD ["uvicorn", "prior_auth.main:app_from_environment", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
