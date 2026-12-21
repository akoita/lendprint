# riskdesk: the risk desk CLI. Build context is the repository root.
FROM python:3.13-slim

COPY --from=ghcr.io/astral-sh/uv:0.11.32 /uv /usr/local/bin/uv
ENV PYTHONUNBUFFERED=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /src
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-default-groups --no-install-project
COPY src/riskdesk/ src/riskdesk/
RUN uv sync --locked --no-default-groups --no-editable

RUN useradd --create-home app && mkdir /data && chown app /data
USER app
ENTRYPOINT ["riskdesk"]
CMD ["--help"]
