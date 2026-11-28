# A tool container runs serve from the package as an operator installs
# it, and serve_start logs the installed version.
FROM python:3.12-slim
# A large library that a real tool imports, so the request times include a
# real handler's start-up cost.
RUN pip install --no-cache-dir google-genai==1.38.0
# Only the package's own files, so a local .venv or build folder stays out.
COPY python/pyproject.toml /build/python/
COPY python/neurokit /build/python/neurokit
RUN pip install --no-cache-dir /build/python && rm -rf /build
COPY test/container/manifest.json test/container/handler.py /opt/tool/
ENTRYPOINT ["neurokit", "serve", "/opt/tool/manifest.json"]
