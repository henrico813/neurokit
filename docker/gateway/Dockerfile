# A gateway-only image: the hermes-agent image the admin picks, plus
# neurokit, to run one app with neurokit gateway start. Build it from
# the repository root, as docs/how-to/run-an-app-with-compose.md shows.
ARG HERMES_IMAGE=nousresearch/hermes-agent:v2026.8.19
FROM ${HERMES_IMAGE}
# The plugin needs fastmcp 4.1.1 or later, below 5. hermes-agent
# v2026.8.19 pins mcp 2.0.0, and 4.1.1 is the newest fastmcp that works
# with it.
ARG FASTMCP_VERSION=4.1.1
# Only the package's own files, so a local .venv or build folder stays out.
COPY python/pyproject.toml /tmp/neurokit/
COPY python/neurokit /tmp/neurokit/neurokit
# Without its dependencies, so Hermes keeps its own pydantic and mcp.
RUN uv pip install --python /opt/hermes/.venv/bin/python --no-deps \
        /tmp/neurokit \
    && uv pip install --python /opt/hermes/.venv/bin/python \
        "fastmcp==${FASTMCP_VERSION}" \
    && rm -r /tmp/neurokit
# start runs as the image's hermes user, 10000, since the image's hermes
# command drops root and could then not read a profile root wrote. A new
# volume at /data takes this folder's owner.
RUN install -d -o hermes -g hermes /data
# neurokit auth, status, logs and invite do the work here instead of
# forwarding, and find the app at the path compose mounts it.
ENV NEUROKIT_IN_IMAGE=1 \
    NEUROKIT_APP=/opt/app \
    NEUROKIT_INSTALL=/opt/app/install.toml
# The base image's entrypoint starts s6-overlay and Hermes's own setup,
# which start replaces, so it is cleared and each service gives a command.
ENTRYPOINT []
CMD ["neurokit", "gateway", "start", "--help"]
