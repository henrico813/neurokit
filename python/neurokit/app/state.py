"""Stores tool state and the audit rows in kit.db.

An admin reads the audit rows with::

    sqlite3 kit.db "SELECT datetime(at, 'unixepoch'), * FROM audit"
"""

import asyncio
import json
import sqlite3
from contextlib import closing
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
# One row per file a tool behind an MCP server returned. deleted_at is
# NULL until the sweep deletes the file.
_CREATE_RETURNED_FILES = """
CREATE TABLE IF NOT EXISTS returned_files (
    path TEXT PRIMARY KEY,
    app TEXT NOT NULL,
    person TEXT NOT NULL,
    size INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    returned_at REAL NOT NULL,
    deleted_at REAL
)"""
# kit.db's user_version once its tables are created. Version 1 added
# returned_files.
_VERSION = 1


class StateStore:
    """Tool state, the audit rows and the returned files, all in kit.db.

    Use it from the event loop thread only, since a sqlite3 connection
    refuses other threads.
    """

    def __init__(self, db_path: Path) -> None:
        """Opens kit.db and creates its tables, after copying an older one.

        The tables are created only when missing, so reopening kit.db keeps
        its rows. A kit.db with tables and an older version is first copied
        to ``kit.db.before-v1``, so a failed upgrade loses no row.

        Args:
            db_path: The kit.db file. sqlite3 creates it when it is missing.
        """
        self._db = sqlite3.connect(db_path)
        self._scope_locks: dict[tuple[str, str, str], asyncio.Lock] = {}
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        if version >= _VERSION:
            return
        _copy_before_upgrade(self._db, db_path)
        with self._db:
            self._db.execute(_CREATE_TOOL_STATE)
            self._db.execute(_CREATE_AUDIT)
            self._db.execute(_CREATE_RETURNED_FILES)
            self._db.execute(f"PRAGMA user_version = {_VERSION}")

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

    def record_file(
        self,
        path: Path,
        app: str,
        person: str,
        size: int,
        sha256: str,
        now: float,
    ) -> None:
        """Adds one returned file, so the sweep deletes it after an hour.

        A path recorded again replaces its row, so its hour starts over.

        Args:
            path: The file's absolute path in the gateway's container.
            app: The app whose call returned the file.
            person: The person who asked for the call.
            size: The file's size in bytes.
            sha256: The file's sha256 hex digest, as the server read it.
            now: The time the file came back, in seconds.
        """
        with self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO returned_files"
                " VALUES (?, ?, ?, ?, ?, ?, NULL)",
                (str(path), app, person, size, sha256, now),
            )

    def find_old_files(self, cutoff: float) -> list[Path]:
        """Returns each file returned at or before cutoff and not deleted.

        The sweep deletes these files, oldest first.

        Args:
            cutoff: The latest return time to include, in seconds.

        Returns:
            The files' paths, oldest first.
        """
        rows = self._db.execute(
            "SELECT path FROM returned_files"
            " WHERE deleted_at IS NULL AND returned_at <= ?"
            " ORDER BY returned_at",
            (cutoff,),
        ).fetchall()
        return [Path(row[0]) for row in rows]

    def mark_file_deleted(self, path: Path, now: float) -> None:
        """Stores that the sweep deleted the file, so it is not swept again.

        The row stays, so an admin can still see who was returned which
        file.

        Args:
            path: The file's path, as record_file stored it.
            now: The time of the deletion, in seconds.
        """
        with self._db:
            self._db.execute(
                "UPDATE returned_files SET deleted_at = ? WHERE path = ?",
                (now, str(path)),
            )

    def close(self) -> None:
        """Closes the connection to kit.db.

        Later calls on this store fail, since the connection is closed.
        """
        self._db.close()


def _copy_before_upgrade(db: sqlite3.Connection, db_path: Path) -> None:
    """Copies a kit.db that has tables to kit.db.before-v1, once.

    A new kit.db has no tables, so it gets no copy. An existing copy is
    never replaced, so it keeps the oldest rows.

    Args:
        db: The open connection to kit.db.
        db_path: The kit.db file, whose folder gets the copy.
    """
    copy = db_path.with_name(f"{db_path.name}.before-v{_VERSION}")
    tables = db.execute(
        "SELECT count(*) FROM sqlite_master WHERE type = 'table'"
    ).fetchone()[0]
    if tables == 0 or copy.exists():
        return
    # The copy gets its final name only when complete, so a crash midway
    # leaves no partial copy that would stop the next try.
    partial = copy.with_name(f"{copy.name}.tmp")
    partial.unlink(missing_ok=True)
    with closing(sqlite3.connect(partial)) as target:
        db.backup(target)
    partial.replace(copy)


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
