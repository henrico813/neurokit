"""What ``neurokit mcp`` keeps of the broker.

``manifest_checks`` and ``wire`` hold the manifest and answer formats,
``limits`` the handler slots, ``runner`` one handler process,
``routes`` the reply for a handler run, and ``audit`` the JSON log.
NeuroKit 2.0.0 removed ``serve``, the HTTP server that joined them,
and the client that called it.

Terms used across these modules. A tool is one tool file and its
commands. Its manifest holds each command's argument shapes and
limits; ``neurokit mcp`` builds it in memory from the tool file. The
spec is the manifest version; this code knows spec 1. ``neurokit mcp``
starts one handler per call, feeding it its arguments on stdin and
reading its answer from descriptor 3. A mutating command may change
something at the tool's provider; lock write is its lock value, which
takes every handler slot so no other command runs beside it. A shared
code is an error name from server.wire that every tool may send, and a
declared code is an extra one a manifest allows one command to answer
with.

The stderr log copies the format Go's slog package wrote for the
v0.1.0 broker: one JSON object per line, with fixed key order.
"""
