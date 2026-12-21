"""Checks which neurokit modules each module under src/ may import.

``ALLOWED`` has one row for every module, so a new module fails until
its place is decided. The README's Layout section gives the reason for
each folder.
"""

import ast
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"

# What a tool author's code loads, with no command, app or gateway code.
CORE = ("answer", "context", "manifest", "tool")
# What a command on the operator's machine may load at file level, so
# ``neurokit --help`` needs no app runtime and no MCP SDK.
HOST = (
    "access.*",
    "app.apps_file",
    "app.config",
    "cli.commands",
    "cli.flags",
    "cli.transport",
    "gateway.profile",
)
# What runs an app's commands. It never imports cli, gateway or mcp,
# nor the ``neurokit app`` sub-commands beside it.
RUNTIME = (
    *CORE,
    "access.*",
    "app.app_tools",
    "app.approvals",
    "app.calls",
    "app.config",
    "app.mcp_server",
    "app.people",
    "app.server_calls",
    "app.state",
    "server.*",
    "tools",
)
# What the running gateway loads. Only gateway.start reads flags.
GATEWAY = (
    *RUNTIME,
    "gateway.asker",
    "gateway.files",
    "gateway.hooks",
    "gateway.profile",
)

# Each module and the neurokit modules it may import; ``pkg.*`` allows
# every module of pkg. A package's name is its ``__init__.py``, and
# ``__init__`` is src/__init__.py.
ALLOWED = {
    "__init__": ("answer", "context", "tool"),
    "__main__": (*CORE, "app.state", "tools"),
    "answer": (),
    "context": (),
    "manifest": ("context",),
    "tool": (),
    "tools": ("cli.commands", "manifest", "tool"),
    "mcp_import": ("cli.commands",),
    "server": (),
    "server.audit": (),
    "server.limits": (),
    "server.manifest_checks": ("server.wire",),
    "server.routes": ("server.manifest_checks", "server.wire"),
    "server.runner": ("server.audit",),
    "server.wire": (),
    "access": (),
    "access.adapter": (),
    "access.discord": ("access.adapter", "access.json_api"),
    "access.json_api": ("access.adapter",),
    "access.matrix": ("access.adapter", "access.json_api"),
    "access.people_file": (),
    "access.register": ("access.*",),
    "access.rules": ("access.adapter",),
    "cli": (),
    "cli.__main__": ("cli.main",),
    "cli.commands": (),
    "cli.flags": (),
    "cli.transport": (),
    "cli.reference": ("app.apps_file", "cli.commands", "cli.transport"),
    "cli.main": (
        *HOST,
        "app.add",
        "app.default",
        "app.list",
        "app.rm",
        "app.show",
        "auth.command",
        "invite",
        "logs",
        "restart",
        "status",
    ),
    "status": (*HOST, "auth.command", "restart"),
    "logs": HOST,
    "restart": HOST,
    "invite": (*HOST, "auth.command"),
    "auth": (),
    "auth.command": (*HOST, "restart"),
    "auth.place": (*HOST, "auth.command"),
    "auth.grant": (*HOST, "auth.command"),
    "auth.admin": (*HOST, "auth.command"),
    "auth.revoke": (*HOST, "auth.command"),
    "app": (),
    "app.add": HOST,
    "app.list": HOST,
    "app.show": HOST,
    "app.rm": HOST,
    "app.default": HOST,
    "app.apps_file": ("app.config", "cli.transport"),
    "init": HOST,
    "mcp": (*RUNTIME, "cli.commands", "cli.flags"),
    "app.app_tools": RUNTIME,
    "app.approvals": RUNTIME,
    "app.calls": RUNTIME,
    "app.config": ("access.*",),
    "app.mcp_server": RUNTIME,
    "app.people": RUNTIME,
    "app.server_calls": RUNTIME,
    "app.state": RUNTIME,
    "gateway": (),
    "gateway.asker": GATEWAY,
    "gateway.files": GATEWAY,
    "gateway.hooks": GATEWAY,
    "gateway.plugin": GATEWAY,
    "gateway.plugin_files": (),
    "gateway.profile": (),
    "gateway.profile_writer": ("app.config", "gateway.profile"),
    "gateway.start": (
        *HOST,
        "app.app_tools",
        "gateway.profile_writer",
    ),
}

# What a module may import only inside a function, on top of its row.
# cli.main loads init, the gateway, mcp and tools only when they run.
INSIDE_FUNCTIONS = {
    "answer": ("manifest",),
    "auth.command": (
        "auth.admin",
        "auth.grant",
        "auth.place",
        "auth.revoke",
    ),
    "cli.main": ("gateway.start", "init", "mcp", "tools", "mcp_import"),
    "gateway.plugin_files": ("gateway.plugin",),
}


def find_modules():
    """Returns every module under src/ by its name without ``neurokit.``."""
    modules = {}
    for path in sorted(SRC_DIR.rglob("*.py")):
        parts = list(path.relative_to(SRC_DIR).with_suffix("").parts)
        if parts[-1] == "__init__" and len(parts) > 1:
            parts = parts[:-1]
        modules[".".join(parts)] = path
    return modules


MODULES = find_modules()


def imports_of(path, top_level):
    """Returns the neurokit modules the file imports.

    With top_level true only file-level imports count; otherwise only
    imports inside functions and classes do. ``from neurokit.auth
    import command`` counts as auth.command, since that is a module. A
    relative import fails, since the table names modules in full.
    """
    tree = ast.parse(path.read_text())
    nested_nodes = set()
    for outer in ast.walk(tree):
        if isinstance(
            outer, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ):
            for inner in ast.walk(outer):
                if isinstance(inner, (ast.Import, ast.ImportFrom)):
                    nested_nodes.add(id(inner))
    found = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if (id(node) in nested_nodes) == top_level:
            continue
        if isinstance(node, ast.Import):
            targets = [alias.name for alias in node.names]
        else:
            assert node.level == 0, f"{path} has a relative import"
            base = node.module or ""
            targets = [
                f"{base}.{alias.name}"
                if f"{base}.{alias.name}".removeprefix("neurokit.") in MODULES
                else base
                for alias in node.names
            ]
        for target in targets:
            if target == "neurokit":
                found.add("__init__")
            elif target.startswith("neurokit."):
                found.add(target.removeprefix("neurokit."))
    return found


def is_allowed(target, row):
    """Tells whether a row's names permit importing target."""
    return any(
        target == name
        or (name.endswith(".*") and target.startswith(name[:-1]))
        for name in row
    )


class TestImportRules:
    """Every module's place in the import order is decided on purpose."""

    @pytest.mark.parametrize("name", sorted(MODULES))
    def test_modules_import_only_allowed_modules(self, name):
        """Each module imports only what its row allows; none may hide.

        One accidental import of a command or of the app runtime would
        make ``neurokit --help`` need the MCP SDK, or load command code
        into the gateway that serves people.
        """
        path = MODULES[name]
        assert name in ALLOWED, f"{name} has no row in the import table"
        row = ALLOWED[name]
        for target in imports_of(path, top_level=True):
            assert is_allowed(target, row), (
                f"{name} imports {target} at file level"
            )
        inside = (*row, *INSIDE_FUNCTIONS.get(name, ()))
        for target in imports_of(path, top_level=False):
            assert is_allowed(target, inside), (
                f"{name} imports {target} in a function"
            )

    def test_table_rows_name_real_modules(self):
        """Every row and every allowed name matches a module under src/.

        A row left behind by a renamed module would pass without
        checking anything, so the rule it held would be gone unseen.
        """
        named = {*ALLOWED, *INSIDE_FUNCTIONS}
        for row in (*ALLOWED.values(), *INSIDE_FUNCTIONS.values()):
            named.update(row)

        unknown = sorted(
            name
            for name in named
            if not any(
                module == name
                or (name.endswith(".*") and module.startswith(name[:-1]))
                for module in MODULES
            )
        )

        assert unknown == []
