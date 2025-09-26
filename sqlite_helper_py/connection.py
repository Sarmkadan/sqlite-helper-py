# =============================================================================
# Author: Vladyslav Zaiets | https://sarmkadan.com
# CTO & Software Architect
# =============================================================================

from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Generator, Optional

from .exceptions import ConnectionPoolError, PoolExhaustedError

_PRAGMA_DEFAULTS = {
    "journal_mode": "WAL",
    "synchronous": "NORMAL",
    "foreign_keys": "ON",
    "temp_store": "MEMORY",
    "mmap_size": "268435456",  # 256 MB
    "cache_size": "-32000",    # 32 MB
}


def _configure_connection(conn: sqlite3.Connection, pragmas: dict[str, str]) -> None:
    conn.row_factory = sqlite3.Row
    for pragma, value in pragmas.items():
        conn.execute(f"PRAGMA {pragma} = {value}")


class ConnectionPool:
    """Thread-safe SQLite connection pool.

    Each logical slot owns one persistent :class:`sqlite3.Connection`.
    Connections are never closed until :meth:`close` is called — SQLite is
    lightweight enough that re-opening is the slower path.

    Parameters
    ----------
    database:
        Path to the SQLite database file, or ``":memory:"`` for an in-memory db.
    pool_size:
        Number of connections to maintain.
    timeout:
        Seconds to wait for a free connection before raising
        :class:`~sqlite_helper_py.exceptions.PoolExhaustedError`.
    pragmas:
        PRAGMA key/value pairs applied to every new connection.
        Merged over the built-in defaults; pass an empty dict to skip defaults.
    check_same_thread:
        Passed through to :func:`sqlite3.connect`.  Set to ``False`` (default)
        so the pool can hand connections across threads.
    """

    def __init__(
        self,
        database: str | Path,
        *,
        pool_size: int = 5,
        timeout: float = 30.0,
        pragmas: Optional[dict[str, str]] = None,
        check_same_thread: bool = False,
    ) -> None:
        self._database = str(database)
        self._pool_size = pool_size
        self._timeout = timeout
        self._pragmas = {**_PRAGMA_DEFAULTS, **(pragmas or {})}
        self._check_same_thread = check_same_thread

        self._lock = threading.Lock()
        self._not_empty = threading.Condition(self._lock)
        self._pool: list[sqlite3.Connection] = []
        self._in_use: set[int] = set()
        self._closed = False

        for _ in range(pool_size):
            conn = self._make_connection()
            self._pool.append(conn)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _make_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            self._database,
            check_same_thread=self._check_same_thread,
            isolation_level=None,  # autocommit — we manage transactions ourselves
        )
        _configure_connection(conn, self._pragmas)
        return conn

    def _acquire(self) -> sqlite3.Connection:
        deadline = time.monotonic() + self._timeout
        with self._not_empty:
            while not self._pool:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise PoolExhaustedError(self._pool_size, self._timeout)
                self._not_empty.wait(timeout=remaining)
            conn = self._pool.pop()
            self._in_use.add(id(conn))
            return conn

    def _release(self, conn: sqlite3.Connection) -> None:
        with self._not_empty:
            self._in_use.discard(id(conn))
            self._pool.append(conn)
            self._not_empty.notify()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @contextmanager
    def connection(self) -> Generator[sqlite3.Connection, None, None]:
        """Context manager that yields a pooled connection.

        The connection is returned to the pool on exit — even on exceptions.
        """
        if self._closed:
            raise ConnectionPoolError("Pool is closed")
        conn = self._acquire()
        try:
            yield conn
        finally:
            self._release(conn)

    @contextmanager
    def transaction(self) -> Generator[sqlite3.Connection, None, None]:
        """Context manager that wraps the pooled connection in a transaction.

        Commits on clean exit, rolls back on exception.
        """
        with self.connection() as conn:
            conn.execute("BEGIN")
            try:
                yield conn
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def execute(
        self,
        sql: str,
        parameters: tuple | list = (),
    ) -> sqlite3.Cursor:
        """Execute *sql* with *parameters* and return the cursor."""
        with self.connection() as conn:
            return conn.execute(sql, parameters)

    def executemany(
        self,
        sql: str,
        parameters: list[tuple],
    ) -> sqlite3.Cursor:
        """Execute *sql* for each row in *parameters*."""
        with self.connection() as conn:
            return conn.executemany(sql, parameters)

    def fetchall(self, sql: str, parameters: tuple | list = ()) -> list[sqlite3.Row]:
        """Return all rows from *sql* as :class:`sqlite3.Row` objects."""
        with self.connection() as conn:
            return conn.execute(sql, parameters).fetchall()

    def fetchone(
        self, sql: str, parameters: tuple | list = ()
    ) -> Optional[sqlite3.Row]:
        """Return the first row or *None*."""
        with self.connection() as conn:
            return conn.execute(sql, parameters).fetchone()

    @property
    def size(self) -> int:
        """Total number of connections managed by this pool."""
        return self._pool_size

    @property
    def available(self) -> int:
        """Number of connections currently idle."""
        with self._lock:
            return len(self._pool)

    @property
    def in_use(self) -> int:
        """Number of connections currently checked out."""
        with self._lock:
            return len(self._in_use)

    def close(self) -> None:
        """Close all idle connections.  In-use connections are closed when returned."""
        with self._not_empty:
            self._closed = True
            for conn in self._pool:
                try:
                    conn.close()
                except Exception:
                    pass
            self._pool.clear()

    def __repr__(self) -> str:
        return (
            f"<ConnectionPool database={self._database!r} "
            f"size={self._pool_size} available={self.available}>"
        )


class SingletonPool:
    """A minimal single-connection wrapper for scripts and notebooks.

    Not thread-safe by design — use :class:`ConnectionPool` in multi-threaded
    applications.
    """

    def __init__(self, database: str | Path, **pragmas: str) -> None:
        merged = {**_PRAGMA_DEFAULTS, **pragmas}
        self._conn = sqlite3.connect(str(database), isolation_level=None)
        _configure_connection(self._conn, merged)

    @contextmanager
    def connection(self) -> Generator[sqlite3.Connection, None, None]:
        yield self._conn

    @contextmanager
    def transaction(self) -> Generator[sqlite3.Connection, None, None]:
        self._conn.execute("BEGIN")
        try:
            yield self._conn
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def execute(self, sql: str, parameters: tuple | list = ()) -> sqlite3.Cursor:
        return self._conn.execute(sql, parameters)

    def fetchall(self, sql: str, parameters: tuple | list = ()) -> list[sqlite3.Row]:
        return self._conn.execute(sql, parameters).fetchall()

    def fetchone(self, sql: str, parameters: tuple | list = ()) -> Optional[sqlite3.Row]:
        return self._conn.execute(sql, parameters).fetchone()

    def close(self) -> None:
        self._conn.close()
