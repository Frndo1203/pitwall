# The two images of the gate's sandbox. Versions and hashes come from uv.lock, the same as in the tests.
FROM python:3.12-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS base
COPY --from=ghcr.io/astral-sh/uv:0.13.1@sha256:4a1f3666816dafadd20ceb71eac9a7d56d7ef30279f7d64048519ab901ada336 /uv /bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/venv UV_PYTHON_DOWNLOADS=never UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
WORKDIR /build
COPY pyproject.toml uv.lock ./

# What the vendor's servers would run. Acme's code never shares a container with it.
FROM base AS source-api
RUN uv sync --locked --no-install-project --only-group source-api
COPY src/pitwall_lab/mock_api.py /srv/mock_api.py
WORKDIR /srv
CMD ["/opt/venv/bin/python", "-c", "import pathlib, uvicorn, mock_api; uvicorn.run(mock_api.create_app(pathlib.Path('/srv/data')), host='0.0.0.0', port=8000)"]

# Only Acme's dependencies: no code of Pitwall, and not even Acme's own, which is mounted for each run.
FROM base AS acme
RUN uv sync --locked --no-install-project --only-group acme
ENV PATH=/opt/venv/bin:/usr/bin:/bin
WORKDIR /srv
