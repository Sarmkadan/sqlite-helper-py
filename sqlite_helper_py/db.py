# =============================================================================
# Author: Vladyslav Zaiets | https://sarmkadan.com
# CTO & Software Architect
# =============================================================================

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Generator, Optional, Sequence, Union

from .connection import ConnectionPool, SingletonPool, _PRAGMA_DEFAULTS
from .crud import Repository
from .migrations import Migration, MigrationRunner
from .schema import TableSchema
from .wal import WALConfig, WALStatus, enable_wal


class Database:
    """High-level façade that wires together connection pooling, WAL, migrations,
    and auto-generated CRUD repositories.

    Typical usage::

        db = Database("myapp.db")
        db.enable_wal()

        # Declare and create a table
        from sqlite_helper_py.schema import SchemaBuilder
        users_schema = SchemaBuilder("users") \\
            .integer("id", primary_key=True) \\
            .text("email", nullable=False, unique=True) \\
            .text("name", nullable=False) \\
            .timestamps() \\
            .build()

        db.create_table(users_schema)
        users = db.repository(users_schema)

        uid = users.insert({"email": "alice@example.com", "name": "Alice"})
        print(users.get(uid))

    Parameters
    ----------
    database:
        Path to the database file, or ``":memory:"`` for an in-memory database.
    pool_size:
        Number of pooled connections.  Use ``1`` (``SingletonPool``) for
        single-threaded / notebook usage.
    wal_config:
        Optional WAL configuration applied on startup.  Pass ``WALConfig()``
        for sensible defaults, or a custom :class:`WALConfig`.
    pragmas:
        Extra PRAGMA overrides merged over the defaults.
    """

    def __init__(
        self,
        database: str | Path = ":memory:",
        *,
        pool_size: int = 5,
        wal_config: Optional[WALConfig] = None,
        pragmas: Optional[dict[str, str]] = None,
    ) -> None:
        self._database = str(database)
        self._wal_config = wal_config

        extra_pragmas = wal_config.to_pragma_dict() if wal_config else {}
        merged_pragmas = {**_PRAGMA_DEFAULTS, **extra_pragmas, **(pragmas or {})}

        if pool_size == 1:
            self._pool: Union[ConnectionPool, SingletonPool] = SingletonPool(
                database, **merged_pragmas
            )
        else:
            self._pool = ConnectionPool(
                database, pool_size=pool_size, pragmas=merged_pragmas
            )

        self._migration_runner: Optional[MigrationRunner] = None
        self._repositories: dict[str, Repository] = {}

    # ------------------------------------------------------------------
    # Connection access
    # ------------------------------------------------------------------

    @contextmanager
    def connection(self) -> Generator[sqlite3.Connection, None, None]:
        """Yield a pooled connection."""
        with self._pool.connection() as conn:
            yield conn

    @contextmanager
    def transaction(self) -> Generator[sqlite3.Connection, None, None]:
        """Yield a pooled connection wrapped in a transaction."""
        with self._pool.transaction() as conn:
            yield conn

    # ------------------------------------------------------------------
    # WAL
    # ------------------------------------------------------------------

    def enable_wal(self, config: Optional[WALConfig] = None) -> WALStatus:
        """Enable WAL mode.  Returns the resulting :class:`WALStatus`."""
        cfg = config or self._wal_config or WALConfig()
        with self.connection() as conn:
            return enable_wal(conn, cfg)

    # ------------------------------------------------------------------
    # Schema management
    # ------------------------------------------------------------------

    def create_table(self, schema: TableSchema, if_not_exists: bool = True) -> None:
        """Execute CREATE TABLE (and any indexes) for *schema*."""
        with self.connection() as conn:
            for stmt in schema.all_ddl():
                conn.execute(stmt)

    def drop_table(self, schema: TableSchema, if_exists: bool = True) -> None:
        with self.connection() as conn:
            conn.execute(schema.drop_statement(if_exists=if_exists))

    def table_exists(self, name: str) -> bool:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
            ).fetchone()
            return row is not None

    def list_tables(self) -> list[str]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            ).fetchall()
            return [row[0] for row in rows]

    def table_info(self, name: str) -> list[dict[str, Any]]:
        """Return PRAGMA table_info rows for *name*."""
        with self.connection() as conn:
            rows = conn.execute(f"PRAGMA table_info({name})").fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Migrations
    # ------------------------------------------------------------------

    def migration_runner(self, strict_checksums: bool = True) -> MigrationRunner:
        """Return (or create) the bound :class:`MigrationRunner`."""
        if self._migration_runner is None:
            with self.connection() as conn:
                self._migration_runner = MigrationRunner(
                    conn, strict_checksums=strict_checksums
                )
        return self._migration_runner

    def migrate(
        self,
        migrations: Sequence[Migration],
        *,
        target: Optional[int] = None,
    ) -> list[int]:
        """Register *migrations* and apply all pending ones.

        Returns the list of version numbers applied.
        """
        with self.connection() as conn:
            runner = MigrationRunner(conn)
            runner.register(*migrations)
            return runner.migrate(target=target)

    # ------------------------------------------------------------------
    # CRUD repository
    # ------------------------------------------------------------------

    def repository(self, schema: TableSchema) -> Repository:
        """Return a cached :class:`Repository` for *schema*."""
        if schema.name not in self._repositories:
            self._repositories[schema.name] = Repository(schema, self._pool)
        return self._repositories[schema.name]

    # ------------------------------------------------------------------
    # Raw execution convenience
    # ------------------------------------------------------------------

    def execute(self, sql: str, params: tuple | list = ()) -> sqlite3.Cursor:
        return self._pool.execute(sql, params)

    def fetchall(self, sql: str, params: tuple | list = ()) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    def fetchone(self, sql: str, params: tuple | list = ()) -> Optional[dict[str, Any]]:
        with self.connection() as conn:
            row = conn.execute(sql, params).fetchone()
            return dict(row) if row else None

    def scalar(self, sql: str, params: tuple | list = ()) -> Any:
        """Fetch a single scalar value from the first column of the first row."""
        with self.connection() as conn:
            row = conn.execute(sql, params).fetchone()
            return row[0] if row else None

    # ------------------------------------------------------------------
    # Info
    # ------------------------------------------------------------------

    def integrity_check(self) -> bool:
        """Run PRAGMA integrity_check; return True if the database is intact."""
        result = self.scalar("PRAGMA integrity_check")
        return result == "ok"

    def database_size_bytes(self) -> int:
        """Return approximate database size (page_count * page_size)."""
        pages = self.scalar("PRAGMA page_count") or 0
        page_size = self.scalar("PRAGMA page_size") or 4096
        return int(pages) * int(page_size)

    def close(self) -> None:
        """Close all pooled connections."""
        self._pool.close()

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def __repr__(self) -> str:
        return f"<Database database={self._database!r}>"
