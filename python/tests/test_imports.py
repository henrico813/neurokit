"""Import cases shared with the Go broker's ``internal/imports_test.go``.

The broker's packages import in one direction, and every module's place
is decided on purpose.
"""

import ast
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
NEUROKIT_DIR = REPO_ROOT / "python" / "neurokit"

# Each module and the neurokit modules it may import. A module under the
# covered packages with no row fails the test, so its place is decided on
# purpose.
ALLOWED = {
    "server": (),
    "server.wire": (),
    "server.manifest_checks": ("server.wire",),
    "server.limits": (),
    "server.audit": (),
    "server.runner": ("server.audit",),
    "server.routes": (
        "server.wire",
        "server.manifest_checks",
        "server.limits",
        "server.audit",
    ),
    "client": ("server.wire", "server.manifest_checks", "answer"),
    "cli": ("server", "client", "cli"),
    # The access package imports nothing from neurokit.app, so the core
    # loads no app code.
    "access": (),
    "access.adapter": (),
    "access.rules": ("access.adapter",),
    "access.people_file": (),
    "access.register": (
        "access.adapter",
        "access.people_file",
        "access.rules",
    ),
    "access.discord": ("access.adapter",),
}

# cli.main imports these only inside its main function, so serve never
# loads the app runtime or the MCP SDK, and health never loads pydantic.
INSIDE_MAIN_ONLY = ("app", "cli.serve", "tools")


def find_covered_modules():
    """Returns every covered module as a dotted name plus its path."""
    modules = []
    for sub in ("server", "cli", "access"):
        folder = NEUROKIT_DIR / sub
        for path in sorted(folder.glob("*.py")):
            name = f"{sub}.{path.stem}" if path.stem != "__init__" else sub
            modules.append((name, path))
    modules.append(("client", NEUROKIT_DIR / "client.py"))
    return modules


def get_allowed_row(name):
    """Returns the table row for a module, or None if it has none."""
    if name in ALLOWED:
        return ALLOWED[name]
    if name.startswith("cli.") or name == "cli":
        return ALLOWED["cli"]
    return None


def imports_of(path, top_level):
    """Returns the neurokit modules the file imports.

    With top_level true only file-level imports count; otherwise only
    imports inside functions and classes do, so a rule like
    ``INSIDE_MAIN_ONLY`` can be checked both ways.
    """
    tree = ast.parse(path.read_text())
    found = set()
    nested_nodes = set()
    for outer in ast.walk(tree):
        if isinstance(
            outer, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ):
            for inner in ast.walk(outer):
                if isinstance(inner, (ast.Import, ast.ImportFrom)):
                    nested_nodes.add(id(inner))
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            inside = id(node) in nested_nodes
            if inside == top_level:
                continue
            if isinstance(node, ast.Import):
                targets = [alias.name for alias in node.names]
            elif node.module == "neurokit":
                targets = [f"neurokit.{alias.name}" for alias in node.names]
            elif node.module and node.module.startswith("neurokit."):
                targets = [node.module]
            else:
                continue
            for target in targets:
                if target.startswith("neurokit."):
                    found.add(target.removeprefix("neurokit."))
    return found


def allowed_for(name, target):
    """Tells whether the module's row permits importing target."""
    row = get_allowed_row(name)
    return any(
        target == prefix or target.startswith(prefix + ".") for prefix in row
    )


class TestImportRules:
    """Tool code never runs in the broker's process, and this guards it.

    The import direction of every broker module is decided on purpose.
    """

    @pytest.mark.parametrize(
        "name,path",
        find_covered_modules(),
        ids=[name for name, _ in find_covered_modules()],
    )
    def test_modules_import_only_allowed_modules(self, name, path):
        """Each module imports only what its row allows; none may hide.

        One accidental import of tool or app code would load its
        dependencies into the broker's process and let a tool's crash
        take the broker down.
        """
        row = get_allowed_row(name)
        assert row is not None, f"{name} has no row in the import table"
        for target in imports_of(path, top_level=True):
            assert allowed_for(name, target), (
                f"{name} imports {target} at file level"
            )
        for target in imports_of(path, top_level=False):
            if name == "cli.main" and target.startswith(INSIDE_MAIN_ONLY):
                continue
            assert allowed_for(name, target), (
                f"{name} imports {target} in a function"
            )

    def test_cli_main_imports_serve_inside_main(self):
        """cli.main pulls serve in from inside main, never at file level.

        A file-level import would load the app runtime, which this
        version needs no part of, into every broker start.
        """
        path = NEUROKIT_DIR / "cli" / "main.py"
        outside = imports_of(path, top_level=True)
        forbidden = [
            target for target in outside if target in INSIDE_MAIN_ONLY
        ]
        assert not forbidden, f"{forbidden} must be imported inside main"
        assert "cli.serve" in imports_of(path, top_level=False), (
            "cli.main no longer imports serve, so serve never runs"
        )
