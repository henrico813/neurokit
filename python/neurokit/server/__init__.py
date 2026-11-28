"""The broker's server side: routes, runner, wire format and log.

Read ``serve_broker`` in ``cli/serve.py`` first; it builds the routes,
the handler runner and the log held in these modules.

Terms used across these modules. A tool is a program package a caller
drives through the broker. Its manifest.json declares its commands,
their argument shapes and limits, and its check and ready programs;
serve runs the check program once at start, and a ready program answers
/readyz. The spec is the manifest and wire version; this server knows
spec 1, and each request names the version it speaks in the
Neurokit-Spec header. The broker starts the manifest's program as one
handler per command request, feeding it its arguments on stdin and
reading its answer from descriptor 3. A mutating command may change
something at the tool's provider; lock write is its lock value, which
takes every handler slot so no other command runs beside it. A shared
code is a broker-wide error name from server.wire, and a declared code
is an extra one a manifest allows one command to answer with.

This server must answer and log byte for byte as the Go broker of
v0.1.0 did. The Go answers saved in ``python/tests/parity/golden/``
keep guarding spec 1 now that the Go code is gone. The stderr log
copies the format Go's slog package wrote: one JSON object per line,
with fixed key order.
"""
