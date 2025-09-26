# =============================================================================
# Author: Vladyslav Zaiets | https://sarmkadan.com
# CTO & Software Architect
# =============================================================================

from __future__ import annotations

import hashlib
import logging
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional, Sequence

from .exceptions import (
    MigrationChecksumError,
    MigrationConflictError,
    MigrationError,
    MigrationNotFoundError,
)

logger = logging.getLogger(__name__)

_MIGRATIONS_TABLE = "_sqlite_helper_migrations"

_CREATE_MIGRATIONS_TABLE = f"""
CREATE TABLE IF NOT EXISTS {_MIGRATIONS_TABLE} (
    version     INTEGER PRIMARY KEY,
    name        TEXT    NOT NULL,
    sql_hash    TEXT    NOT NULL,
    applied_at  TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    duration_ms REAL    NOT NULL DEFAULT 0
)
"""


@dataclass
class Migration:
    """A single, versioned migration unit.

    Either *sql* or *up_fn* / *down_fn* must be supplied.

    Parameters
    ----------
    version:   Monotonically increasing integer (e.g. 1, 2, 3 or Unix timestamps).
    name:      Short human-readable label.
    sql:       Raw DDL/DML SQL to execute on ``migrate()``.
    up_fn:     Callable receiving a :class:`sqlite3.Connection` for complex migrations.
    down_fn:   Callable for rollback — optional but strongly recommended.
    """

    version: int
    name: str
    sql: str = ""
    up_fn: Optional[Callable[[sqlite3.Connection], None]] = None
    down_fn: Optional[Callable[[sqlite3.Connection], None]] = None
    _checksum: str = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if not self.sql and self.up_fn is None:
            raise MigrationError(
                f"Migration {self.version} ({self.name!r}) must supply "
                "either 'sql' or 'up_fn'."
            )
        self._checksum = _checksum(self.sql)

    def apply(self, conn: sqlite3.Connection) -> None:
        if self.up_fn is not None:
            self.up_fn(conn)
        if self.sql:
            # executescript implicitly commits, so execute each statement
            # individually to stay within the caller-managed transaction.
            for stmt in _split_sql(self.sql):
                conn.execute(stmt)

    def rollback(self, conn: sqlite3.Connection) -> None:
        if self.down_fn is not None:
            self.down_fn(conn)
        else:
            raise MigrationError(
                f"Migration {self.version} ({self.name!r}) has no rollback defined"
            )


class MigrationRunner:
    """Applies and tracks schema migrations against a SQLite connection.

    Usage::

        runner = MigrationRunner(conn)
        runner.register(Migration(1, "create_users", sql=CREATE_USERS_SQL))
        runner.register(Migration(2, "add_index", sql=ADD_INDEX_SQL))
        runner.migrate()          # apply all pending
        runner.migrate(target=1)  # apply up to version 1 only
        runner.rollback(1)        # roll back version 1

    Parameters
    ----------
    conn:
        An open :class:`sqlite3.Connection`.  The runner manages its own
        transactions; pass a connection opened with ``isolation_level=None``.
    strict_checksums:
        When ``True`` (default), raise :class:`MigrationChecksumError` if a
        previously-applied migration's SQL has changed.
    """

    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        strict_checksums: bool = True,
    ) -> None:
        self._conn = conn
        self._strict = strict_checksums
        self._migrations: dict[int, Migration] = {}
        self._ensure_tracking_table()

    # ------------------------------------------------------------------
    # Registration
    # ------------------------------------------------------------------

    def register(self, *migrations: Migration) -> "MigrationRunner":
        """Register one or more :class:`Migration` objects."""
        for m in migrations:
            if m.version in self._migrations:
                raise MigrationConflictError(m.version)
            self._migrations[m.version] = m
        return self

    def register_sql_directory(self, directory: str | Path) -> "MigrationRunner":
        """Scan *directory* for ``{version}_{name}.sql`` files and auto-register them.

        Files must be named like ``0001_create_users.sql`` — the numeric prefix
        becomes the version, the rest of the stem becomes the name.
        """
        for path in sorted(Path(directory).glob("*.sql")):
            stem = path.stem
            parts = stem.split("_", 1)
            if len(parts) < 2 or not parts[0].isdigit():
                logger.warning("Skipping %s — cannot parse version from filename", path)
                continue
            version = int(parts[0])
            name = parts[1]
            sql = path.read_text(encoding="utf-8")
            self.register(Migration(version, name, sql=sql))
        return self

    # ------------------------------------------------------------------
    # Core operations
    # ------------------------------------------------------------------

    def migrate(self, target: Optional[int] = None) -> list[int]:
        """Apply all pending migrations up to *target* (inclusive).

        Returns the list of version numbers that were applied.
        """
        applied_versions = self._applied_versions()
        pending = self._pending(applied_versions, target)

        if not pending:
            logger.info("No pending migrations")
            return []

        self._verify_checksums(applied_versions)
        applied: list[int] = []

        for m in pending:
            logger.info("Applying migration %d: %s", m.version, m.name)
            t0 = time.monotonic()
            self._conn.execute("BEGIN")
            try:
                m.apply(self._conn)
                duration_ms = (time.monotonic() - t0) * 1000
                self._record(m, duration_ms)
                self._conn.execute("COMMIT")
            except Exception as exc:
                self._conn.execute("ROLLBACK")
                raise MigrationError(
                    f"Migration {m.version} ({m.name!r}) failed: {exc}"
                ) from exc
            applied.append(m.version)
            logger.info(
                "Migration %d applied in %.1f ms", m.version, duration_ms
            )

        return applied

    def rollback(self, version: int) -> None:
        """Roll back the migration at *version* (must be the latest applied)."""
        applied = self._applied_versions()
        if version not in applied:
            raise MigrationError(
                f"Migration {version} is not currently applied"
            )
        if applied[-1] != version:
            raise MigrationError(
                f"Can only roll back the latest migration. "
                f"Latest: {applied[-1]}, requested: {version}"
            )
        m = self._migrations.get(version)
        if m is None:
            raise MigrationNotFoundError(version)

        logger.info("Rolling back migration %d: %s", m.version, m.name)
        self._conn.execute("BEGIN")
        try:
            m.rollback(self._conn)
            self._conn.execute(
                f"DELETE FROM {_MIGRATIONS_TABLE} WHERE version = ?", (version,)
            )
            self._conn.execute("COMMIT")
        except Exception as exc:
            self._conn.execute("ROLLBACK")
            raise MigrationError(
                f"Rollback of {version} ({m.name!r}) failed: {exc}"
            ) from exc

    def status(self) -> list[dict]:
        """Return a list of dicts describing all registered migrations and their state."""
        applied_map = {
            row["version"]: dict(row)
            for row in self._conn.execute(
                f"SELECT * FROM {_MIGRATIONS_TABLE} ORDER BY version"
            ).fetchall()
        }
        rows = []
        for version in sorted(self._migrations):
            m = self._migrations[version]
            app = applied_map.get(version)
            rows.append(
                {
                    "version": version,
                    "name": m.name,
                    "applied": app is not None,
                    "applied_at": app["applied_at"] if app else None,
                    "duration_ms": app["duration_ms"] if app else None,
                }
            )
        return rows

    def current_version(self) -> Optional[int]:
        """Return the highest applied version, or *None* if none are applied."""
        versions = self._applied_versions()
        return versions[-1] if versions else None

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _ensure_tracking_table(self) -> None:
        self._conn.executescript(_CREATE_MIGRATIONS_TABLE)

    def _applied_versions(self) -> list[int]:
        rows = self._conn.execute(
            f"SELECT version FROM {_MIGRATIONS_TABLE} ORDER BY version"
        ).fetchall()
        return [row[0] for row in rows]

    def _pending(
        self, applied: list[int], target: Optional[int]
    ) -> list[Migration]:
        applied_set = set(applied)
        all_versions = sorted(self._migrations.keys())
        pending = []
        for v in all_versions:
            if v in applied_set:
                continue
            if target is not None and v > target:
                break
            pending.append(self._migrations[v])
        return pending

    def _verify_checksums(self, applied: list[int]) -> None:
        if not self._strict:
            return
        rows = self._conn.execute(
            f"SELECT version, sql_hash FROM {_MIGRATIONS_TABLE}"
        ).fetchall()
        for row in rows:
            v, stored_hash = row[0], row[1]
            m = self._migrations.get(v)
            if m is None:
                continue
            if m._checksum != stored_hash:
                raise MigrationChecksumError(v)

    def _record(self, m: Migration, duration_ms: float) -> None:
        self._conn.execute(
            f"INSERT INTO {_MIGRATIONS_TABLE} "
            "(version, name, sql_hash, duration_ms) VALUES (?, ?, ?, ?)",
            (m.version, m.name, m._checksum, duration_ms),
        )


# ------------------------------------------------------------------
# Convenience factory
# ------------------------------------------------------------------

def make_runner(
    conn: sqlite3.Connection,
    migrations: Sequence[Migration],
    *,
    strict_checksums: bool = True,
) -> MigrationRunner:
    """Create a :class:`MigrationRunner` with *migrations* pre-registered."""
    runner = MigrationRunner(conn, strict_checksums=strict_checksums)
    runner.register(*migrations)
    return runner


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------

def _checksum(sql: str) -> str:
    return hashlib.sha256(sql.encode()).hexdigest()


def _split_sql(sql: str) -> list[str]:
    """Split a multi-statement SQL string on semicolons, skipping empty parts."""
    return [stmt.strip() for stmt in sql.split(";") if stmt.strip()]
