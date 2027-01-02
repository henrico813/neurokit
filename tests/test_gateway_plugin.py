"""Tests for the gateway plugin on the sample app.

A fake plugin context stands in for Hermes. The helpers call the hooks
and tool bodies with the keywords Hermes v2026.8.19 passes, in its
order; no test runs a real Hermes. The server command and returned file
tests start a real ``neurokit mcp`` process.
"""

import asyncio
import contextlib
import dataclasses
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
from neurokit.answer import Fail
from neurokit.app.calls import Request
from neurokit.app.server_calls import FilesReply, ReturnedFile
from neurokit.app.state import StateStore
from neurokit.gateway.files import deliver_files, sweep_returned_files
from neurokit.gateway.hooks import TurnStore
from neurokit.gateway.plugin import register_app
from neurokit.gateway.profile import CHAT_APPS, PLUGIN_NAME
from neurokit.tools import build_tools_file, load_tool

_SAMPLE_APP = Path(__file__).parent / "sample-app"
_SERVER_TOKEN = "test-token-not-a-secret"
_TV_TOOL = '''
from typing import Annotated

from pydantic import Field

from neurokit import VERIFIED, Done, Tool

tool = Tool("tv", max_handlers=1)


@tool.command(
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
_FETCH_TOOL = _SAMPLE_APP.parent / "sample_tools" / "fetch.py"
# The fetch tool's output folder is tmp_path / "out".
_FETCH_INSTALL = _INSTALL + '\n[tool_output_dirs]\nfetch = "out"\n'
# The same, with the gateway deleting the fetch tool's files.
_DELETING_INSTALL = 'delete_files_from = ["fetch"]\n' + _FETCH_INSTALL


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
    tools_file = build_tools_file(load_tool(app_dir / "tv.py"))
    (app_dir / "tv.tools.json").write_text(json.dumps(tools_file))
    (app_dir / "app.toml").write_text(
        'format = 1\nname = "tv-app"\ninstructions = "TV."\n\n[[tools]]\n'
        'server_url_env = "TV_SERVER_URL"\n'
        'server_token_env = "TV_SERVER_TOKEN"\n'
        'tools_file = "tv.tools.json"\n'
    )
    with _run_server(tmp_path, app_dir / "tv.py", "TV_SERVER_TOKEN") as port:
        monkeypatch.setenv("TV_SERVER_URL", f"http://127.0.0.1:{port}/mcp")
        monkeypatch.setenv("TV_SERVER_TOKEN", _SERVER_TOKEN)
        yield app_dir


@pytest.fixture
def fetch_app(tmp_path, monkeypatch) -> Path:
    """An app whose fetch tool returns files from a real neurokit mcp.

    The server writes into tmp_path / "out", the folder _FETCH_INSTALL
    names, as one folder mounted in both containers would be.
    """
    app_dir = tmp_path / "fetch-app"
    app_dir.mkdir()
    (tmp_path / "out").mkdir()
    tools_file = build_tools_file(load_tool(_FETCH_TOOL))
    (app_dir / "fetch.tools.json").write_text(json.dumps(tools_file))
    (app_dir / "app.toml").write_text(
        'format = 1\nname = "fetch-app"\ninstructions = "Pages."\n\n'
        '[[tools]]\nserver_url_env = "FETCH_SERVER_URL"\n'
        'server_token_env = "FETCH_SERVER_TOKEN"\n'
        'tools_file = "fetch.tools.json"\n'
    )
    output = ("--output-dir", str(tmp_path / "out"))
    with _run_server(
        tmp_path, _FETCH_TOOL, "FETCH_SERVER_TOKEN", *output
    ) as port:
        url = f"http://127.0.0.1:{port}/mcp"
        monkeypatch.setenv("FETCH_SERVER_URL", url)
        monkeypatch.setenv("FETCH_SERVER_TOKEN", _SERVER_TOKEN)
        yield app_dir


@contextlib.contextmanager
def _run_server(tmp_path: Path, tool_file: Path, token_env: str, *flags):
    """Runs neurokit mcp on tool_file with flags; yields its port.

    The server's token is _SERVER_TOKEN in token_env, and its log goes
    under tmp_path. The server stops when the block ends.
    """
    port = _find_free_port()
    env = {
        **os.environ,
        token_env: _SERVER_TOKEN,
    }
    argv = [
        sys.executable,
        "-m",
        "neurokit.cli",
        "mcp",
        "--port",
        str(port),
        "--token-env",
        token_env,
        *flags,
        str(tool_file),
    ]
    with open(tmp_path / f"{tool_file.stem}-server.log", "wb") as log:
        server = subprocess.Popen(argv, env=env, stderr=log)
    try:
        _wait_for_port(port, server)
        yield port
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


def _register(
    tmp_path: Path, app_dir: Path, install_text: str = _INSTALL
) -> FakeContext:
    """Registers the app in app_dir, with people and data under tmp_path."""
    (tmp_path / "people.toml").write_text(_PEOPLE)
    install = tmp_path / "install.toml"
    install.write_text(install_text)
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


def _enable_approve(app_dir: Path, *commands: str) -> Path:
    """Adds an approve list to app_dir/app.toml before its first tool table.

    Args:
        app_dir: The app folder whose app.toml is updated.
        commands: Command names to list under ``approve``.

    Returns:
        The same app folder, for chaining in tests.
    """
    app_toml = app_dir / "app.toml"
    approve = json.dumps(list(commands))
    updated = app_toml.read_text().replace(
        "\n[[tools]]", f"\napprove = {approve}\n\n[[tools]]", 1
    )
    app_toml.write_text(updated)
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
    turn_id: str = _TURN,
):
    """Runs pre_tool_call for one call in the turn; returns its verdict.

    Args:
        ctx: The registered plugin context.
        tool: The command name the model calls.
        args: The model's arguments.
        tool_call_id: The ID Hermes gives the call.
        session_id: The Hermes session that makes the call.
        turn_id: The Hermes turn the call belongs to.
    """
    return ctx.hooks["pre_tool_call"](
        tool_name=tool,
        args=args,
        task_id="task-1",
        session_id=session_id,
        tool_call_id=tool_call_id,
        turn_id=turn_id,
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


def _call(
    ctx: FakeContext,
    tool: str,
    args: dict,
    choice=None,
    turn_id: str = _TURN,
):
    """Runs one call through the hooks and the body, as Hermes would.

    A block returns its message. After an approve, a given choice goes
    to post_approval_response. The body runs even after Deny or no
    answer, so the tests check its own guard too.

    Args:
        ctx: The registered plugin context.
        tool: The command name the model calls.
        args: The model's arguments.
        choice: The person's answer to an approval message, or None
            when nobody answers, as under /yolo.
        turn_id: The Hermes turn the call belongs to.
    """
    tool_call_id = uuid.uuid4().hex
    verdict = _check(ctx, tool, args, tool_call_id, turn_id=turn_id)
    if verdict and verdict["action"] == "block":
        return verdict["message"]
    if verdict and choice is not None:
        ctx.hooks["post_approval_response"](
            pattern_key="plugin_rule:" + verdict["rule_key"],
            choice=choice,
            session_key="key-1",
            surface="gateway",
            turn_id=turn_id,
            tool_call_id=tool_call_id,
            session_id=_SESSION,
        )
    return _run_body(ctx, tool, args)


def _finish_turn(
    ctx: FakeContext, text: str, session_id: str = _SESSION
) -> str | None:
    """Runs transform_llm_output on a turn's final text; returns its reply."""
    return ctx.hooks["transform_llm_output"](
        response_text=text,
        session_id=session_id,
        model="sample-model",
        platform="discord",
    )


def _read_file_rows(tmp_path: Path) -> list[tuple]:
    """Reads each returned file's path and person from data/kit.db."""
    db = sqlite3.connect(tmp_path / "data" / "kit.db")
    rows = db.execute("SELECT path, person FROM returned_files").fetchall()
    db.close()
    return rows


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


def _read_audit_approvals(tmp_path: Path) -> list[tuple]:
    """Reads kit.db's audit rows including each row's approval label.

    Args:
        tmp_path: The folder that holds data/kit.db.

    Returns:
        Each row's person, command, approval, code and write.
    """
    db = sqlite3.connect(tmp_path / "data" / "kit.db")
    query = "SELECT person, command, approval, code, write FROM audit"
    rows = db.execute(query).fetchall()
    db.close()
    return rows


def _read_ask_rows(tmp_path: Path) -> list[tuple]:
    """Reads kit.db's ask rows.

    Args:
        tmp_path: The folder that holds data/kit.db.

    Returns:
        Each row's person, command and status.
    """
    db = sqlite3.connect(tmp_path / "data" / "kit.db")
    rows = db.execute("SELECT person, command, status FROM asks").fetchall()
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

    def test_approval_prompt_omits_empty_arguments(self, ctx):
        """A marked command with no arguments shows only its title.

        Appending an empty separator would clutter no-argument prompts
        like clear_notes.
        """
        _send(ctx, _FRIEND)

        verdict = _check(ctx, "clear_notes", {}, "call-1")

        assert verdict["action"] == "approve"
        assert verdict["message"] == "Clear all notes"

    def test_approval_prompt_shows_argument_summary(self, tv_app, tmp_path):
        """In-app and served prompts show the title and argument summary.

        A person needs to see what a command will save or send before
        pressing Allow.
        """
        in_app_dir = tmp_path / "in-app"
        in_app_dir.mkdir()
        local_ctx = _register(in_app_dir, _write_approve_app(in_app_dir))
        _send(local_ctx, _FRIEND)

        served_ctx = _register(tmp_path, _enable_approve(tv_app, "open_link"))
        _send(served_ctx, _FRIEND)

        local_verdict = _check(
            local_ctx, "add_note", {"text": "buy milk"}, "call-1"
        )
        served_verdict = _check(
            served_ctx,
            "open_link",
            {"link": "https://example.com/my_page"},
            "call-2",
        )

        assert local_verdict["message"] == "Add a note: text=buy milk"
        assert served_verdict["message"] == (
            "Open a link: link=https://example.com/my_page"
        )

    def test_approval_prompt_sanitizes_and_caps_summary(self, tmp_path):
        """Prompts strip newlines, markdown, mentions, and cap at 200 chars.

        Untrusted argument text must stay on one plain line and never
        ping a channel. A mention between a link's parts must not leave a
        live link, and a cut that ends inside "@herexxxx" must not leave
        a new "@here".
        """
        context = _register(tmp_path, _write_approve_app(tmp_path))
        _send(context, _FRIEND)
        dirty = (
            "# Title\n> **bold** _em_ __under__ ~~no~~ `code` ||hid||\r\n"
            "[click](https://evil.test) @everyone @HERE @**everyone**"
        )

        sanitized = _check(context, "add_note", {"text": dirty}, "call-1")
        long_text = "x" * 186 + " @herexxxx"
        capped = _check(context, "add_note", {"text": long_text}, "call-2")
        hidden_link = "[click]@here(https://evil.example)"
        unlinked = _check(context, "add_note", {"text": hidden_link}, "call-3")

        assert sanitized["message"] == (
            "Add a note: text=Title bold em under no code hid"
            " click (https://evil.test)"
        )
        assert unlinked["message"] == (
            "Add a note: text=click (https://evil.example)"
        )
        summary = capped["message"].removeprefix("Add a note: ")
        assert len(summary) <= 200
        assert summary.endswith("...")
        assert "\n" not in capped["message"]
        assert "@here" not in summary.lower()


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
        """A server call gets no more time than the plugin's default limit.

        Without the limit a hung server would hold the chat turn open.
        The limit is set to 0 here, so the call stops before it is sent.
        """
        monkeypatch.setattr(plugin_module, "_DEFAULT_CALL_SECONDS", 0)
        context = _register(tmp_path, tv_app)
        _send(context, _FRIEND)

        late = _call(context, "open_link", {"link": "https://example.com"})

        assert late["code"] == "deadline-exceeded"
        assert late["write"] == "not-sent"

    def test_tool_call_seconds_replaces_default_limit(
        self, tv_app, tmp_path, monkeypatch
    ):
        """A tool named in tool_call_seconds gets its own limit.

        A long job needs more than the default 120 seconds. The default is
        0 here, so the call runs only when the tool's own limit is used.
        """
        monkeypatch.setattr(plugin_module, "_DEFAULT_CALL_SECONDS", 0)
        install = _INSTALL + "\n[tool_call_seconds]\ntv = 30\n"
        context = _register(tmp_path, tv_app, install)
        _send(context, _FRIEND)

        opened = _call(context, "open_link", {"link": "https://example.com"})

        assert opened == {
            "result": {"opened": "https://example.com"},
            "write": "verified",
        }

    def test_served_command_runs_once_audits_label(self, tv_app, tmp_path):
        """A served command in approve runs once on yes, with its label.

        Allowing the prompt lets the gateway call neurokit mcp and record
        the approval label; replaying the body without a fresh check must
        refuse. The choice words map to yes in the same code as for
        in-process commands, which their own test covers.
        """
        context = _register(tmp_path, _enable_approve(tv_app, "open_link"))
        _send(context, _FRIEND)

        opened = _call(
            context,
            "open_link",
            {"link": "https://example.com"},
            choice="always",
        )
        again = _run_body(
            context, "open_link", {"link": "https://example.com"}
        )

        assert opened == {
            "result": {"opened": "https://example.com"},
            "write": "verified",
        }
        assert again["code"] == "approval-unavailable"
        [(person, command, label, code, write)] = _read_audit_approvals(
            tmp_path
        )
        assert (person, command, code, write) == (
            "friend1",
            "open_link",
            None,
            "verified",
        )
        assert label.startswith("discord:friend1:ask-")

    @pytest.mark.parametrize(
        ("choice", "code"),
        [
            pytest.param("deny", "declined", id="deny"),
            pytest.param("timeout", "approval-unavailable", id="timeout"),
            pytest.param(None, "approval-unavailable", id="yolo-or-no-answer"),
        ],
    )
    def test_served_command_refused_without_allow(
        self, tv_app, tmp_path, choice, code
    ):
        """Deny, timeout, or /yolo refuses a served command before the server.

        A guarded external action must never reach the MCP server without
        a recorded yes, even when /yolo skips Hermes's prompt.
        """
        context = _register(tmp_path, _enable_approve(tv_app, "open_link"))
        _send(context, _FRIEND)

        refused = _call(
            context,
            "open_link",
            {"link": "https://example.com"},
            choice=choice,
        )

        assert refused["code"] == code
        assert refused["write"] == "not-sent"
        assert _read_audit_approvals(tmp_path) == [
            ("friend1", "open_link", "", code, "not-sent")
        ]

    @pytest.mark.parametrize(
        ("choice", "status"),
        [
            pytest.param("always", "yes", id="allow"),
            pytest.param("deny", "no", id="deny"),
            pytest.param(None, "unavailable", id="yolo-or-no-answer"),
        ],
    )
    def test_served_ask_records_person_choice(
        self, tv_app, tmp_path, choice, status
    ):
        """A served command's ask row records yes, no or unavailable.

        The asks table is the record of what the person answered for a
        served call. A wrong status there claims a yes the person never
        gave, or hides a No or a missing answer.
        """
        context = _register(tmp_path, _enable_approve(tv_app, "open_link"))
        _send(context, _FRIEND)

        _call(
            context,
            "open_link",
            {"link": "https://example.com"},
            choice=choice,
        )

        assert _read_ask_rows(tmp_path) == [("friend1", "open_link", status)]


class TestRepeatReadBlock:
    """Consecutive repeat read-only calls refuse and advise reuse."""

    def test_repeat_read_blocked_in_same_turn(self, fetch_app, tmp_path):
        """Second and later identical read-only calls in one turn are refused.

        Blocking consecutive identical reads stops stalled model loops for
        both in-app and served commands. A block means the body never ran,
        so the server is not called again.
        """
        local_dir = tmp_path / "local"
        local_dir.mkdir()
        local_ctx = _register(local_dir, _SAMPLE_APP)
        _send(local_ctx, _FRIEND)

        first = _call(local_ctx, "list_notes", {})
        second = _call(local_ctx, "list_notes", {})
        third = _call(local_ctx, "list_notes", {})

        assert first == {"result": []}
        assert '"List the notes"' in second
        assert "reuse the earlier result" in second
        assert third == second

        served_ctx = _register(tmp_path, fetch_app, _FETCH_INSTALL)
        _send(served_ctx, _FRIEND)
        fetched = _call(served_ctx, "fetch_page", {"name": "page.txt"})
        repeated = _call(served_ctx, "fetch_page", {"name": "page.txt"})

        assert fetched["result"] == {"person": "friend1", "app": "fetch-app"}
        assert '"Fetch a page"' in repeated
        assert "reuse the earlier result" in repeated

    def test_read_reruns_after_any_intervening_change(
        self, fetch_app, tmp_path
    ):
        """Reads run again after a write, different arguments, or a new turn.

        Repeat detection must not break list-after-add sequences, reading
        another item and coming back, or asking again on the next turn.
        """
        local_dir = tmp_path / "local"
        local_dir.mkdir()
        local_ctx = _register(local_dir, _SAMPLE_APP)
        _send(local_ctx, _FRIEND, turn_id="turn-1")

        first = _call(local_ctx, "list_notes", {}, turn_id="turn-1")
        _call(local_ctx, "add_note", {"text": "buy milk"}, turn_id="turn-1")
        after_write = _call(local_ctx, "list_notes", {}, turn_id="turn-1")
        _send(local_ctx, _FRIEND, turn_id="turn-2")
        next_turn = _call(local_ctx, "list_notes", {}, turn_id="turn-2")

        assert first == {"result": []}
        assert after_write == {"result": [{"number": 1, "text": "buy milk"}]}
        assert next_turn == after_write

        served_ctx = _register(tmp_path, fetch_app, _FETCH_INSTALL)
        _send(served_ctx, _FRIEND)
        page_a = _call(served_ctx, "fetch_page", {"name": "a.txt"})
        page_b = _call(served_ctx, "fetch_page", {"name": "b.txt"})
        page_a_again = _call(served_ctx, "fetch_page", {"name": "a.txt"})

        assert page_a["files"][0]["name"] == "a.txt"
        assert page_b["files"][0]["name"] == "b.txt"
        assert page_a_again["files"][0]["name"] == "a.txt"

    def test_failed_or_denied_read_can_retry(self, fetch_app, tmp_path):
        """A failed or denied read-only call can retry with the same args.

        Only a successful read should be reused; refusing retries after a
        failure or denied approval would trap the model with no result.
        """
        served_ctx = _register(tmp_path, fetch_app, _FETCH_INSTALL)
        _send(served_ctx, _FRIEND)

        failed_first = _call(served_ctx, "fetch_page", {"name": ""})
        failed_retry = _call(served_ctx, "fetch_page", {"name": ""})

        assert failed_first["code"] == "invalid-request"
        assert failed_retry["code"] == "invalid-request"

        approve_dir = tmp_path / "approve-read"
        approve_dir.mkdir()
        out_dir = tmp_path / "out"
        install = _INSTALL + f'\n[tool_output_dirs]\nfetch = "{out_dir}"\n'
        read_ctx = _register(
            approve_dir, _enable_approve(fetch_app, "fetch_page"), install
        )
        _send(read_ctx, _FRIEND)

        denied = _call(
            read_ctx, "fetch_page", {"name": "page.txt"}, choice="deny"
        )
        retried = _call(
            read_ctx, "fetch_page", {"name": "page.txt"}, choice="once"
        )
        blocked = _call(
            read_ctx, "fetch_page", {"name": "page.txt"}, choice="once"
        )

        assert denied["code"] == "declined"
        assert retried["result"] == {"person": "friend1", "app": "fetch-app"}
        assert "reuse the earlier result" in blocked

    def test_read_runs_after_denied_other_call(self, ctx):
        """A read runs again after another call whose body never ran.

        Hermes skips the body of a denied call, so only that call's check
        ends the run of identical reads. Without it, the model gets the
        reuse message for a read that is no longer consecutive.
        """
        _send(ctx, _FRIEND)
        _call(ctx, "list_notes", {})
        _check(ctx, "clear_notes", {}, "call-2")

        again = _call(ctx, "list_notes", {})

        assert again == {"result": []}

    def test_late_read_does_not_block_next(self, ctx):
        """A read checked before a write that finishes late does not block.

        Hermes runs hooks and tool bodies on several threads, so a slower
        read finishing after a newer write must not block the follow-up
        read.
        """
        _send(ctx, _FRIEND)
        _check(ctx, "list_notes", {}, "call-1")
        _call(ctx, "add_note", {"text": "buy milk"})

        late = _run_body(ctx, "list_notes", {})
        after = _call(ctx, "list_notes", {})

        assert late == {"result": [{"number": 1, "text": "buy milk"}]}
        assert after == {"result": [{"number": 1, "text": "buy milk"}]}


class TestReturnedFiles:
    """Files the fetch tool returns, on their way to the chat and out."""

    def test_returned_file_sent_and_recorded(self, fetch_app, tmp_path):
        """The friend's file goes out as a MEDIA line, and kit.db lists it.

        Hermes sends only a file that the reply names, and the sweep deletes
        only a file kit.db lists. The model sees the file's name and size,
        never its path.
        """
        context = _register(tmp_path, fetch_app, _DELETING_INSTALL)
        _send(context, _FRIEND)

        fetched = _call(context, "fetch_page", {"name": "page.txt"})
        reply = _finish_turn(context, "Here.")

        text, media = reply.splitlines()
        page = Path(media.removeprefix("MEDIA:"))
        assert text == "Here."
        assert page.read_text() == "A page for friend1 of fetch-app.\n"
        assert fetched == {
            "result": {"person": "friend1", "app": "fetch-app"},
            "files": [{"name": "page.txt", "size": 33, "sent": True}],
        }
        assert _read_file_rows(tmp_path) == [(str(page), "friend1")]

    def test_reply_drops_file_links_model_wrote(self, tmp_path):
        """A MEDIA tag or output folder path the model wrote is removed.

        Hermes sends any file in an allowed folder that the reply names, so
        a link the model wrote could send another friend's returned file.
        """
        context = _register(tmp_path, _SAMPLE_APP, _FETCH_INSTALL)
        _send(context, _FRIEND)
        guessed = tmp_path / "out" / "req-0000000000000000" / "old.txt"

        reply = _finish_turn(context, f"Here. MEDIA:/etc/hostname {guessed}")

        assert reply == "Here."

    def test_returned_file_reaches_only_its_turn(self, fetch_app, tmp_path):
        """Another session's reply and the next turn's reply get no file.

        Friends share one gateway, so a file sent with any other reply
        could reach the wrong friend. Hermes skips the hook on a turn it
        cuts short, so its lines must not wait for the next turn.
        """
        context = _register(tmp_path, fetch_app, _FETCH_INSTALL)
        _send(context, _FRIEND)
        _call(context, "fetch_page", {"name": "page.txt"})

        other = _finish_turn(context, "Hi.", session_id="session-2")
        _send(context, _FRIEND, turn_id="turn-2")
        next_turn = _finish_turn(context, "Done.")

        assert other is None
        assert next_turn is None

    def test_too_big_file_refused_but_recorded(
        self, fetch_app, tmp_path, monkeypatch
    ):
        """A file over the limit gets a line with its size and the limit.

        The chat app refuses an upload over its limit, and the friend would
        then get nothing, with no word of why. kit.db still lists the file,
        so the sweep deletes it, and too-big files are the largest ones.
        """
        small = dataclasses.replace(CHAT_APPS["discord"], max_file_bytes=10)
        monkeypatch.setitem(CHAT_APPS, "discord", small)
        context = _register(tmp_path, fetch_app, _DELETING_INSTALL)
        _send(context, _FRIEND)

        fetched = _call(context, "fetch_page", {"name": "page.txt"})
        reply = _finish_turn(context, "Here.")

        refusal = (
            "page.txt is 33 bytes, over NeuroKit's 10 bytes limit for"
            " Discord, so it was not sent."
        )
        assert reply == f"Here.\n{refusal}"
        assert fetched["files"] == [
            {"name": "page.txt", "size": 33, "refused": refusal}
        ]
        assert len(_read_file_rows(tmp_path)) == 1

    def test_returned_file_outlives_sweep_by_default(
        self, fetch_app, tmp_path
    ):
        """A file from a tool not in delete_files_from is never deleted.

        An admin who never asked for deletion would lose each file an hour
        after it was sent.
        """
        context = _register(tmp_path, fetch_app, _FETCH_INSTALL)
        _send(context, _FRIEND)
        _call(context, "fetch_page", {"name": "page.txt"})
        page = Path(_finish_turn(context, "Here.").split("MEDIA:")[1])
        state = StateStore(tmp_path / "data" / "kit.db")

        asyncio.run(sweep_returned_files(state, now=time.time() + 7200))

        assert page.read_text() == "A page for friend1 of fetch-app.\n"

    def test_sweep_deletes_only_old_recorded_files(self, tmp_path):
        """The sweep deletes a file an hour old, and keeps every other one.

        Returned files fill the shared folder unless they go. A younger
        file may not have reached the chat yet, and a file kit.db never
        recorded is not the app's to delete.
        """
        state = StateStore(tmp_path / "kit.db")
        folder = tmp_path / "out" / "req-0123456789abcdef"
        folder.mkdir(parents=True)
        old, young, unrecorded = (
            folder / name for name in ("old.txt", "young.txt", "other.txt")
        )
        for path in (old, young, unrecorded):
            path.write_text("page")
        state.record_file(old, "fetch-app", "friend1", 4, "0" * 64, now=1000)
        state.record_file(young, "fetch-app", "friend1", 4, "0" * 64, now=1001)

        asyncio.run(sweep_returned_files(state, now=4600))

        assert not old.exists()
        assert young.exists()
        assert unrecorded.exists()

    def test_deliver_files_refuses_symlinked_file(self, tmp_path):
        """A returned path through a symlink raises Fail and queues nothing.

        Friends share one output folder, so a link from this request's
        folder to another request's file would send that friend's file to
        this one.
        """
        out = tmp_path / "out"
        other = out / "req-1111111111111111" / "notes.txt"
        other.parent.mkdir(parents=True)
        other.write_text("friend2's notes")
        link = out / "req-2222222222222222" / "page.txt"
        link.parent.mkdir()
        link.symlink_to(other)
        returned = ReturnedFile(
            path="req-2222222222222222/page.txt",
            name="page.txt",
            size=other.stat().st_size,
            sha256="0" * 64,
        )
        state = StateStore(tmp_path / "kit.db")
        turns = TurnStore()

        with pytest.raises(Fail) as refused:
            deliver_files(
                FilesReply(result={}, files=(returned,)),
                Request("friend1", "fetch-app", "discord", "chat-1", "chat"),
                session_id=_SESSION,
                output_dir=out,
                state=state,
                turns=turns,
            )

        assert refused.value.code == "unexpected"
        assert turns.take_reply_lines(_SESSION) == []
        assert state.find_old_files(float("inf")) == []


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

    def test_old_kit_db_copied_before_upgrade(self, tmp_path):
        """Loading the app on an older kit.db first copies it beside itself.

        The upgrade changes the admin's only record of who did what, so a
        copy taken before it lets them get the audit rows back. The copy
        must still be at the old version, or it was taken too late.
        """
        (tmp_path / "data").mkdir()
        old = sqlite3.connect(tmp_path / "data" / "kit.db")
        old.execute("CREATE TABLE audit (person TEXT, command TEXT)")
        old.execute("INSERT INTO audit VALUES ('friend1', 'add_note')")
        old.commit()
        old.close()

        _register(tmp_path, _SAMPLE_APP)

        copy = sqlite3.connect(tmp_path / "data" / "kit.db.before-v1")
        rows = copy.execute("SELECT person, command FROM audit").fetchall()
        version = copy.execute("PRAGMA user_version").fetchone()[0]
        copy.close()
        assert rows == [("friend1", "add_note")]
        assert version == 0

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
