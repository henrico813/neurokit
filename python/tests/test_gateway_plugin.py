"""Tests for the gateway plugin on the sample app.

A fake plugin context stands in for Hermes. The helpers call the hooks
and tool bodies with the keywords Hermes v2026.8.19 passes, in its
order; no test runs a real Hermes. The server command test starts a real
``neurokit mcp`` process.
"""

import importlib.util
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import types
import uuid
from pathlib import Path

import pytest

import neurokit.gateway.plugin as plugin_module
import neurokit.gateway.plugin_files as plugin_files
from neurokit.gateway.plugin import register_app
from neurokit.gateway.profile import PLUGIN_NAME
from neurokit.tools import build_tools_file, load_tool_broker

_SAMPLE_APP = Path(__file__).parent / "sample-app"
_PYTHON_DIR = Path(__file__).resolve().parents[1]
_SERVER_TOKEN = "test-token-not-a-secret"
_TV_TOOL = '''
from typing import Annotated

from pydantic import Field

from neurokit import VERIFIED, Broker, Done

broker = Broker("tv", broker_url_env="TV_URL", max_handlers=1)


@broker.command(
    title="Open a link",
    mutating=True,
    deadline_ms=5_000,
    max_body_bytes=1_000,
    max_response_bytes=1_000,
)
def open_link(link: Annotated[str, Field(max_length=200)]) -> Done:
    """Pretends to open the link on the TV."""
    return Done({"opened": link}, write=VERIFIED)
'''
_SESSION = "session-1"
_TURN = "turn-1"
_FRIEND = "222"
_PEOPLE = """format = 1

[[people]]
name = "admin"
role = "admin"
ids = ["discord:111"]

[[people]]
name = "friend1"
role = "user"
ids = ["discord:222"]
"""
_INSTALL = """format = 1
people = "people.toml"
data_dir = "data"
model = "sample-model"

[gateway.chat_apps.discord]
token_env = "SAMPLE_BOT_TOKEN"
"""


class FakeContext:
    """Hermes's plugin context, keeping each tool, hook and skill added."""

    def __init__(self) -> None:
        """Starts with nothing registered."""
        self.tools: dict[str, dict] = {}
        self.hooks: dict[str, object] = {}
        self.skills: dict[str, tuple[Path, str]] = {}

    def register_tool(self, name, toolset, schema, handler, **kwargs):
        """Keeps the tool's toolset, schema and handler by name."""
        self.tools[name] = {
            "toolset": toolset,
            "schema": schema,
            "handler": handler,
        }

    def register_hook(self, name, callback):
        """Keeps the hook's callback by hook name."""
        self.hooks[name] = callback

    def register_skill(self, name, path, description="", frontmatter=None):
        """Keeps the skill's path and description by name."""
        self.skills[name] = (path, description)


@pytest.fixture
def ctx(tmp_path) -> FakeContext:
    """The sample app, registered as Hermes loads it from the profile."""
    return _register(tmp_path, _SAMPLE_APP)


@pytest.fixture
def tv_app(tmp_path, monkeypatch) -> Path:
    """An app whose one tool runs behind a real neurokit mcp process.

    Sets the server's URL and token variables, as start does for the
    gateway, and returns the app folder. The server stops after the test.
    """
    app_dir = tmp_path / "tv-app"
    app_dir.mkdir()
    (app_dir / "tv.py").write_text(_TV_TOOL)
    tools_file = build_tools_file(load_tool_broker(app_dir / "tv.py"))
    (app_dir / "tv.tools.json").write_text(json.dumps(tools_file))
    (app_dir / "app.toml").write_text(
        'format = 1\nname = "tv-app"\ninstructions = "TV."\n\n[[tools]]\n'
        'server_url_env = "TV_SERVER_URL"\n'
        'server_token_env = "TV_SERVER_TOKEN"\n'
        'tools_file = "tv.tools.json"\n'
    )
    port = _find_free_port()
    env = {
        **os.environ,
        "PYTHONPATH": str(_PYTHON_DIR),
        "TV_SERVER_TOKEN": _SERVER_TOKEN,
    }
    argv = [
        sys.executable,
        "-m",
        "neurokit.cli",
        "mcp",
        "--port",
        str(port),
        "--token-env",
        "TV_SERVER_TOKEN",
        str(app_dir / "tv.py"),
    ]
    with open(tmp_path / "server.log", "wb") as log:
        server = subprocess.Popen(argv, env=env, stderr=log)
    try:
        _wait_for_port(port, server)
        monkeypatch.setenv("TV_SERVER_URL", f"http://127.0.0.1:{port}/mcp")
        monkeypatch.setenv("TV_SERVER_TOKEN", _SERVER_TOKEN)
        yield app_dir
    finally:
        server.terminate()
        server.wait(10)


def _find_free_port() -> int:
    """Finds a local port that no server listens on right now.

    Returns:
        The port number.
    """
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _wait_for_port(port: int, process: subprocess.Popen) -> None:
    """Returns once port takes connections; fails if the server exits.

    Args:
        port: The local port the server listens on.
        process: The server process, checked while waiting.
    """
    give_up = time.monotonic() + 15
    while time.monotonic() < give_up:
        assert process.poll() is None, "neurokit mcp exited"
        try:
            socket.create_connection(("127.0.0.1", port), 0.2).close()
            return
        except OSError:
            time.sleep(0.1)
    pytest.fail("neurokit mcp did not start listening")


def _register(tmp_path: Path, app_dir: Path) -> FakeContext:
    """Registers the app in app_dir, with people and data under tmp_path."""
    (tmp_path / "people.toml").write_text(_PEOPLE)
    install = tmp_path / "install.toml"
    install.write_text(_INSTALL)
    settings = tmp_path / "settings.json"
    settings.write_text(
        json.dumps({"app_dir": str(app_dir), "install": str(install)})
    )
    context = FakeContext()
    register_app(context, settings)
    return context


def _load_module(path: Path):
    """Imports the Python file at path as a new module, as Hermes does."""
    spec = importlib.util.spec_from_file_location("copied_plugin", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_approve_app(tmp_path: Path) -> Path:
    """Writes the sample app with add_note in approve; returns its folder."""
    tools_dir = _SAMPLE_APP.parent / "sample_tools"
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    (app_dir / "app.toml").write_text(
        'format = 1\nname = "sample-app"\ninstructions = "Notes."\n'
        'approve = ["add_note"]\n\n[[tools]]\n'
        f'path = "{tools_dir / "notes.py"}"\n'
        f'tools_file = "{tools_dir / "notes.tools.json"}"\n'
    )
    return app_dir


def _coerce_number_text(tool_name: str, args: dict) -> dict:
    """Hermes's coerce_tool_args, turning a number such as "1.0" into 1."""
    if "number" in args:
        args["number"] = int(float(args["number"]))
    return args


def _send(ctx: FakeContext, sender_id: str, turn_id: str = _TURN):
    """Runs pre_llm_call for a Discord message from sender_id."""
    return ctx.hooks["pre_llm_call"](
        session_id=_SESSION,
        task_id="task-1",
        turn_id=turn_id,
        user_message="hello",
        conversation_history=[],
        is_first_turn=True,
        model="sample-model",
        platform="discord",
        parent_session_id=None,
        sender_id=sender_id,
    )


def _check(
    ctx: FakeContext,
    tool: str,
    args: dict,
    tool_call_id: str,
    session_id: str = _SESSION,
):
    """Runs pre_tool_call for one call in the turn; returns its verdict."""
    return ctx.hooks["pre_tool_call"](
        tool_name=tool,
        args=args,
        task_id="task-1",
        session_id=session_id,
        tool_call_id=tool_call_id,
        turn_id=_TURN,
        api_request_id="request-1",
        middleware_trace=[],
    )


def _run_body(
    ctx: FakeContext, tool: str, args: dict, session_id: str = _SESSION
) -> dict:
    """Calls the tool's body as Hermes does; returns its parsed JSON."""
    handler = ctx.tools[tool]["handler"]
    text = handler(args, task_id="task-1", session_id=session_id, user_task="")
    return json.loads(text)


def _call(ctx: FakeContext, tool: str, args: dict, choice=None):
    """Runs one call through the hooks and the body, as Hermes would.

    A block returns its message. After an approve, a given choice goes
    to post_approval_response. The body runs even after Deny or no
    answer, so the tests check its own guard too.
    """
    tool_call_id = uuid.uuid4().hex
    verdict = _check(ctx, tool, args, tool_call_id)
    if verdict and verdict["action"] == "block":
        return verdict["message"]
    if verdict and choice is not None:
        ctx.hooks["post_approval_response"](
            pattern_key="plugin_rule:" + verdict["rule_key"],
            choice=choice,
            session_key="key-1",
            surface="gateway",
            turn_id=_TURN,
            tool_call_id=tool_call_id,
            session_id=_SESSION,
        )
    return _run_body(ctx, tool, args)


def _audit_rows(tmp_path: Path) -> list[tuple]:
    """Reads kit.db's audit rows.

    Args:
        tmp_path: The folder that holds data/kit.db.

    Returns:
        Each row's person, command, code and write.
    """
    db = sqlite3.connect(tmp_path / "data" / "kit.db")
    query = "SELECT person, command, code, write FROM audit"
    rows = db.execute(query).fetchall()
    db.close()
    return rows


class TestApprovalMessage:
    """clear_notes, marked for approval, runs only after an Allow press."""

    @pytest.mark.parametrize("choice", ["once", "session", "always"])
    def test_marked_command_runs_once_after_yes(self, ctx, choice):
        """Allow Once, Allow Session or Always Allow clears the notes once.

        This is the one way a marked command runs. A second body run with
        the same record must refuse, so one press runs one call.
        """
        _send(ctx, _FRIEND)
        _call(ctx, "add_note", {"text": "buy milk"})

        cleared = _call(ctx, "clear_notes", {}, choice=choice)
        again = _run_body(ctx, "clear_notes", {})

        assert cleared == {"result": {"cleared": True}, "write": "verified"}
        assert again["code"] == "approval-unavailable"
        assert _call(ctx, "list_notes", {}) == {"result": []}

    @pytest.mark.parametrize(
        ("choice", "code"),
        [
            pytest.param("deny", "declined", id="deny"),
            pytest.param("timeout", "approval-unavailable", id="timeout"),
            pytest.param(None, "approval-unavailable", id="no-answer"),
        ],
    )
    def test_marked_command_refused_without_yes(self, ctx, choice, code):
        """Deny, a timeout or no answer runs nothing, even if the body runs.

        Hermes skips the body after Deny, but a hook error or /yolo can
        still reach it; the notes must survive either way.
        """
        _send(ctx, _FRIEND)
        _call(ctx, "add_note", {"text": "buy milk"})

        refused = _call(ctx, "clear_notes", {}, choice=choice)

        assert refused["code"] == code
        assert refused["write"] == "not-sent"
        listed = _call(ctx, "list_notes", {})
        assert listed == {"result": [{"number": 1, "text": "buy milk"}]}

    def test_approve_list_marks_command_for_approval(self, tmp_path):
        """A command named in app.toml's approve list asks first.

        The tools file does not mark add_note, so only the approve list
        keeps it from running without an approval message.
        """
        context = _register(tmp_path, _write_approve_app(tmp_path))
        _send(context, _FRIEND)

        verdict = _check(context, "add_note", {"text": "buy milk"}, "call-1")

        assert verdict["action"] == "approve"

    def test_allow_approves_only_its_own_call(self, tmp_path):
        """An Allow press runs the call it was shown for, not another one.

        Two marked calls can wait in one session; an Allow for the second
        must not run the first, whose text nobody approved.
        """
        context = _register(tmp_path, _write_approve_app(tmp_path))
        _send(context, _FRIEND)
        _check(context, "add_note", {"text": "buy milk"}, "call-1")

        second = _call(context, "add_note", {"text": "buy eggs"}, "once")
        first = _run_body(context, "add_note", {"text": "buy milk"})

        assert second["write"] == "verified"
        assert first["code"] == "approval-unavailable"
        listed = _call(context, "list_notes", {})
        assert listed == {"result": [{"number": 1, "text": "buy eggs"}]}


class TestToolCalls:
    """What the hooks and bodies let through for each sender."""

    def test_unlisted_sender_tool_calls_blocked(self, ctx):
        """A sender not in people.toml can use no tool.

        Hermes's own allow list changes only on a new start, so this check
        is what stops a person removed from people.toml at their next
        message.
        """
        _send(ctx, "999")

        result = _call(ctx, "add_note", {"text": "buy milk"})

        assert result == (
            "The person who sent this message is not on the app's list."
        )

    def test_listed_sender_gets_skill_names(self, ctx):
        """A listed sender's turn starts with the skills to read.

        Hermes leaves plugin skills out of the prompt's skill index, so
        this line is how the model learns their names.
        """
        context = _send(ctx, _FRIEND)

        assert context["context"].endswith(
            "Skills to read with skill_view: neurokit_gateway:notes."
        )

    def test_only_app_tools_and_readers_pass(self, ctx):
        """Only the app's commands and the two skill readers get through.

        Hermes can offer toolsets the profile did not ask for, so this
        hook is what keeps the model to the app's tools.
        """
        _send(ctx, _FRIEND)

        terminal = _check(ctx, "terminal", {"command": "ls"}, "call-1")
        skill_edit = _check(ctx, "skill_manage", {"name": "notes"}, "call-2")
        skill_read = _check(ctx, "skills_list", {}, "call-3")

        assert terminal == {
            "action": "block",
            "message": "Only the app's tools can be used here.",
        }
        assert skill_edit == {
            "action": "block",
            "message": "The app's skills cannot be edited.",
        }
        assert skill_read is None

    def test_body_refuses_call_from_other_session(self, ctx):
        """A body in one session cannot run a call checked in another.

        Otherwise one person's body could run as another person, in the
        other person's chat, with that person's approval.
        """
        _send(ctx, _FRIEND)
        _check(ctx, "add_note", {"text": "buy milk"}, "call-1")

        refused = _run_body(
            ctx, "add_note", {"text": "buy milk"}, session_id="session-2"
        )

        assert refused["code"] == "approval-unavailable"
        assert _call(ctx, "list_notes", {}) == {"result": []}

    @pytest.mark.parametrize(
        ("sent", "model_tools"),
        [
            pytest.param("1", None, id="outside-hermes"),
            pytest.param(
                "1.0",
                types.SimpleNamespace(coerce_tool_args=_coerce_number_text),
                id="hermes-coercion",
            ),
        ],
    )
    def test_close_note_accepts_number_as_text(
        self, ctx, monkeypatch, sent, model_tools
    ):
        """A number the model sends as text still closes the note.

        Hermes coerces arguments after the hook and before the body, and
        models often send numbers as text. A None module makes the import
        of Hermes's model_tools fail, as outside Hermes.
        """
        monkeypatch.setitem(sys.modules, "model_tools", model_tools)
        _send(ctx, _FRIEND)
        _call(ctx, "add_note", {"text": "buy milk"})
        _check(ctx, "close_note", {"number": sent}, "call-1")

        closed = _run_body(ctx, "close_note", {"number": 1})

        assert closed == {"result": {"closed": 1}, "write": "verified"}
        assert _call(ctx, "list_notes", {}) == {"result": []}

    def test_command_runs_as_people_toml_name(self, ctx, tmp_path):
        """The audit row names the person from people.toml, not the chat ID.

        The admin reads kit.db's audit rows to see who did what, and a
        raw chat ID there names no one they know.
        """
        _send(ctx, _FRIEND)

        _call(ctx, "add_note", {"text": "buy milk"})

        db = sqlite3.connect(tmp_path / "data" / "kit.db")
        rows = db.execute("SELECT person, command FROM audit").fetchall()
        db.close()
        assert rows == [("friend1", "add_note")]


class TestServerCommands:
    """A command behind an MCP server, called through the hooks and body."""

    def test_server_call_runs_and_audits_person(self, tv_app, tmp_path):
        """A listed person's call runs on the server and is audited as them.

        This is how a chat user reaches a tool whose secret stays in the
        server's container, such as the TV's key. Without the row, a change
        made there would have no record of who asked for it.
        """
        context = _register(tmp_path, tv_app)
        _send(context, _FRIEND)

        opened = _call(context, "open_link", {"link": "https://example.com"})

        assert opened == {
            "result": {"opened": "https://example.com"},
            "write": "verified",
        }
        db = sqlite3.connect(tmp_path / "data" / "kit.db")
        query = "SELECT app, person, command, write FROM audit"
        rows = db.execute(query).fetchall()
        db.close()
        assert rows == [("tv-app", "friend1", "open_link", "verified")]

    def test_server_refusal_returns_reason_and_audits(self, tv_app, tmp_path):
        """The server's refusal and its reason reach the model, with a row.

        The model can only fix its call when it sees why the server said
        no, and the row records that the asked change never ran.
        """
        context = _register(tmp_path, tv_app)
        _send(context, _FRIEND)

        refused = _call(context, "open_link", {"link": "x" * 300})

        assert refused["code"] == "invalid-request"
        assert (
            "link must be text of at most 200 characters" in (refused["error"])
        )
        assert _audit_rows(tmp_path) == [
            ("friend1", "open_link", "invalid-request", "not-sent")
        ]

    def test_server_call_unreachable_reports_not_sent(
        self, tv_app, tmp_path, monkeypatch
    ):
        """A server that does not answer gives a refusal, not a crash.

        A stopped container is the likely failure in use. The row says
        nothing was sent, so no one goes looking for a change on the TV.
        """
        free_port = _find_free_port()
        monkeypatch.setenv(
            "TV_SERVER_URL", f"http://127.0.0.1:{free_port}/mcp"
        )
        context = _register(tmp_path, tv_app)
        _send(context, _FRIEND)

        lost = _call(context, "open_link", {"link": "https://example.com"})

        assert lost == {
            "error": "The tool's server could not be reached.",
            "code": "not-ready",
            "write": "not-sent",
        }
        assert _audit_rows(tmp_path) == [
            ("friend1", "open_link", "not-ready", "not-sent")
        ]

    def test_server_call_stops_at_time_limit(
        self, tv_app, tmp_path, monkeypatch
    ):
        """A server call gets no more time than the plugin's limit.

        Without the limit a hung server would hold the chat turn open.
        The limit is set to 0 here, so the call stops before it is sent.
        """
        monkeypatch.setattr(plugin_module, "_SERVER_CALL_SECONDS", 0)
        context = _register(tmp_path, tv_app)
        _send(context, _FRIEND)

        late = _call(context, "open_link", {"link": "https://example.com"})

        assert late["code"] == "deadline-exceeded"
        assert late["write"] == "not-sent"


class TestRegisterApp:
    """What register_app offers Hermes for the sample app."""

    def test_register_app_offers_commands_and_skills(self, ctx):
        """Each command is a tool in the app's toolset, beside its skill.

        The profile turns on the toolset by this name, and Hermes wants
        an OpenAI function schema; either mistake hides the app's tools.
        """
        add_note = ctx.tools["add_note"]
        toolsets = {tool["toolset"] for tool in ctx.tools.values()}

        assert sorted(ctx.tools) == [
            "add_note",
            "clear_notes",
            "close_note",
            "list_notes",
        ]
        assert toolsets == {"neurokit-sample-app"}
        assert add_note["schema"]["name"] == "add_note"
        assert "text" in add_note["schema"]["parameters"]["properties"]
        path, description = ctx.skills["notes"]
        assert path == _SAMPLE_APP / "skills" / "notes" / "SKILL.md"
        assert description.startswith("How to keep")

    def test_plugin_yaml_name_matches_plugin_name(self):
        """The name line in plugin.yaml equals PLUGIN_NAME.

        The profile enables the plugin by PLUGIN_NAME, and Hermes loads it
        by the manifest's name. A mismatch fails silently, since Hermes
        then finds no plugin to enable.
        """
        manifest = Path(plugin_files.__file__).with_name("plugin.yaml")
        lines = manifest.read_text().splitlines()

        names = [line for line in lines if line.startswith("name:")]

        assert names == [f"name: {PLUGIN_NAME}"]

    def test_failed_register_blocks_all_but_readers(self, tmp_path):
        """When the app does not load, only the skill readers pass.

        Hermes runs the gateway on after a failed load, so without this
        hook terminal and skill_manage would be open to every listed person.
        """
        shutil.copy(plugin_files.__file__, tmp_path / "__init__.py")
        settings = {"app_dir": str(tmp_path / "missing"), "install": ""}
        (tmp_path / "settings.json").write_text(json.dumps(settings))
        plugin = _load_module(tmp_path / "__init__.py")
        context = FakeContext()

        plugin.register(context)

        check = context.hooks["pre_tool_call"]
        blocked = {
            "action": "block",
            "message": "The app did not load; ask the admin.",
        }
        assert check(tool_name="terminal", args={}) == blocked
        assert check(tool_name="skill_manage", args={}) == blocked
        assert check(tool_name="skill_view", args={}) is None
