# A tool container runs serve from the package as an operator installs
# it, and serve_start logs the installed version.
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.9.5 /uv /uvx /bin/
# uv installs into /app/.venv, whose bin folder comes first on PATH, so the
# python3 that runs handlers has the library. UV_PYTHON_DOWNLOADS=never makes
# uv use the image's Python instead of fetching one.
ENV UV_PYTHON_DOWNLOADS=never UV_NO_CACHE=1 PATH=/app/.venv/bin:$PATH
WORKDIR /app
RUN uv init --bare .
# A large library that a real tool imports, so the request times include a
# real handler's start-up cost.
RUN uv add google-genai==1.38.0
# Only the package's own files, so a local .venv or build folder stays out.
COPY python/pyproject.toml /build/python/
COPY python/neurokit /build/python/neurokit
RUN uv add /build/python && rm -rf /build
COPY test/container/manifest.json test/container/handler.py /opt/tool/
ENTRYPOINT ["neurokit", "serve", "/opt/tool/manifest.json"]
