"""Stores tool state and the audit rows in kit.db.

An admin reads the audit rows with::

    sqlite3 kit.db "SELECT datetime(at, 'unixepoch'), * FROM audit"
"""

import asyncio
import json
import sqlite3
from pathlib import Path

from neurokit.answer import Fail
from neurokit.broker import StateScope

# A scope is one chat, one person or the whole install. scope_key is the
# chat's ID, the person's ID, or "install" for the whole install.
_CREATE_TOOL_STATE = """
CREATE TABLE IF NOT EXISTS tool_state (
    tool TEXT NOT NULL,
    scope TEXT NOT NULL,
    scope_key TEXT NOT NULL,
    value TEXT NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (tool, scope, scope_key)
)"""
# approval is "" when no Yes was given, as for an unmarked command.
# code is NULL on success, and write is NULL when the command reported
# no write.
_CREATE_AUDIT = """
CREATE TABLE IF NOT EXISTS audit (
    at REAL NOT NULL,
    app TEXT NOT NULL,
    person TEXT NOT NULL,
    command TEXT NOT NULL,
    approval TEXT NOT NULL,
    code TEXT,
    write TEXT
)"""


class StateStore:
    """Tool state and the audit rows, both in kit.db.

    Use it from the event loop thread only, since a sqlite3 connection
    refuses other threads.
    """

    def __init__(self, db_path: Path) -> None:
        """Opens kit.db and creates the tool_state and audit tables.

        The tables are created only when missing, so reopening kit.db keeps
        its rows.

        Args:
            db_path: The kit.db file. sqlite3 creates it when it is missing.
        """
        self._db = sqlite3.connect(db_path)
        self._scope_locks: dict[tuple[str, str, str], asyncio.Lock] = {}
        with self._db:
            self._db.execute(_CREATE_TOOL_STATE)
            self._db.execute(_CREATE_AUDIT)

    def lock_scope(
        self, tool: str, scope: StateScope, scope_key: str
    ) -> asyncio.Lock:
        """Returns the lock that calls on one scope hold from read to save.

        The same key always gets the same lock, so calls on one scope take
        turns.

        Args:
            tool: The tool's name.
            scope: The state scope: chat, user or install.
            scope_key: The chat ID, person ID or "install".

        Returns:
            The asyncio.Lock for this tool, scope and scope key.
        """
        key = (tool, scope, scope_key)
        return self._scope_locks.setdefault(key, asyncio.Lock())

    def read_state(
        self, tool: str, scope: StateScope, scope_key: str
    ) -> object | None:
        """Returns the JSON value a tool stored for one scope, or None.

        A command with max_state_bytes reads this before it runs.

        Args:
            tool: The tool's name.
            scope: The state scope: chat, user or install.
            scope_key: The chat ID, person ID or "install".

        Returns:
            The decoded value, or None when nothing is stored yet.
        """
        row = self._db.execute(
            "SELECT value FROM tool_state"
            " WHERE tool = ? AND scope = ? AND scope_key = ?",
            (tool, scope, scope_key),
        ).fetchone()
        return None if row is None else json.loads(row[0])

    def write_state(
        self,
        tool: str,
        scope: StateScope,
        scope_key: str,
        value: object,
        now: float,
    ) -> None:
        """Replaces the tool's stored value for one scope.

        A failed write rolls back, so the old value stays.

        Args:
            tool: The tool's name.
            scope: The state scope: chat, user or install.
            scope_key: The chat ID, person ID or "install".
            value: The value to store. It must be JSON-encodable.
            now: The time of the save, in seconds, kept as updated_at.
        """
        with self._db:
            self._db.execute(
                "INSERT INTO tool_state VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT (tool, scope, scope_key) DO UPDATE"
                " SET value = excluded.value,"
                " updated_at = excluded.updated_at",
                (tool, scope, scope_key, json.dumps(value), now),
            )

    def record_audit(
        self,
        app: str,
        person: str,
        command: str,
        label: str,
        code: str | None,
        write: str | None,
        now: float,
    ) -> None:
        """Adds one audit row for a call, with its approval label.

        An admin reads these rows to see what each call did.

        Args:
            app: The app that the call came from.
            person: The person who asked for the call.
            command: The tools file name of the command.
            label: The approval label, or "" when no Yes was given.
            code: The error code, or None on success.
            write: The write state, or None when the command reported none.
            now: The time of the call, in seconds.
        """
        with self._db:
            self._db.execute(
                "INSERT INTO audit VALUES (?, ?, ?, ?, ?, ?, ?)",
                (now, app, person, command, label, code, write),
            )

    def close(self) -> None:
        """Closes the connection to kit.db.

        Later calls on this store fail, since the connection is closed.
        """
        self._db.close()


class ScopedState:
    """The ToolState for one call: one tool's value in one scope, in memory.

    ``set`` only keeps the new value, so the command's worker thread never
    touches kit.db; the app's FastMCP server saves it afterwards.
    """

    def __init__(self, value: object | None, max_bytes: int | None) -> None:
        """Keeps the loaded value and the cap, None for a stateless command.

        The loaded value stays until set replaces it.

        Args:
            value: The stored value, or None when nothing is stored yet.
            max_bytes: The cap on the JSON size that set accepts, or None.
        """
        self._value = value
        self._max_bytes = max_bytes
        self._changed = False

    def get(self) -> object | None:
        """Returns the value, or None when nothing is stored yet.

        The command reads the value through this method, then may change it
        with set.

        Returns:
            The last value set, or the loaded value when set has not run.
        """
        return self._value

    def set(self, value: object) -> None:
        """Keeps the value, and raises Fail when its JSON is over max_bytes.

        The old value stays when it raises.

        Args:
            value: The new value. Set keeps a copy of its JSON form.

        Raises:
            Fail: When the command keeps no state, or when the JSON is over
                max_bytes. Its code is unexpected.
        """
        if self._max_bytes is None:
            raise Fail("unexpected", "this command keeps no tool state")
        encoded = json.dumps(value)
        size = len(encoded.encode())
        if size > self._max_bytes:
            raise Fail(
                "unexpected",
                f"the tool state would be {size} bytes, over the"
                f" command's max_state_bytes of {self._max_bytes}",
            )
        # A copy, so later edits to the caller's object cannot pass the cap.
        self._value = json.loads(encoded)
        self._changed = True

    def has_changed(self) -> bool:
        """Tells whether set ran, so the caller knows to save the value.

        A set with a value equal to the old one still counts as a change.

        Returns:
            True after a successful set, else False.
        """
        return self._changed
