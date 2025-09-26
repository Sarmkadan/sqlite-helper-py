# =============================================================================
# Author: Vladyslav Zaiets | https://sarmkadan.com
# CTO & Software Architect
# =============================================================================

from __future__ import annotations

import sqlite3
from typing import Any, Generator, Iterator, Optional, Union

from .exceptions import RecordNotFoundError
from .query import QueryBuilder, build_delete, build_insert, build_update, build_upsert
from .schema import TableSchema


Row = dict[str, Any]
ConnectionLike = Union[sqlite3.Connection, Any]  # pool or raw connection


def _exec(conn: ConnectionLike, sql: str, params: list | tuple = ()) -> sqlite3.Cursor:
    if hasattr(conn, "execute"):
        return conn.execute(sql, params)
    raise TypeError(f"Cannot execute SQL on {type(conn)!r}")


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return dict(row)


class Repository:
    """Auto-generated CRUD repository bound to a :class:`~sqlite_helper_py.schema.TableSchema`.

    Pass either a raw :class:`sqlite3.Connection` or a
    :class:`~sqlite_helper_py.connection.ConnectionPool`; anything with an
    ``.execute()`` method works.

    Example
    -------
    >>> schema = SchemaBuilder("users").integer("id", primary_key=True) \\
    ...     .text("name", nullable=False).text("email", unique=True).build()
    >>> repo = Repository(schema, conn)
    >>> uid = repo.insert({"name": "Alice", "email": "alice@example.com"})
    >>> user = repo.get(uid)
    >>> repo.update(uid, {"name": "Alice Smith"})
    >>> repo.delete(uid)
    """

    def __init__(self, schema: TableSchema, conn: ConnectionLike) -> None:
        self._schema = schema
        self._conn = conn
        self._table = schema.name
        self._pk = schema.pk_name

    # ------------------------------------------------------------------
    # DDL helpers
    # ------------------------------------------------------------------

    def create_table(self, if_not_exists: bool = True) -> None:
        """Execute the CREATE TABLE statement for this repository's schema."""
        for stmt in self._schema.all_ddl():
            _exec(self._conn, stmt)

    # ------------------------------------------------------------------
    # Create
    # ------------------------------------------------------------------

    def insert(self, data: Row, *, or_replace: bool = False, or_ignore: bool = False) -> int:
        """Insert a row and return the new rowid / PK value."""
        sql, params = build_insert(
            self._table, data, or_replace=or_replace, or_ignore=or_ignore
        )
        cur = _exec(self._conn, sql, params)
        return cur.lastrowid  # type: ignore[return-value]

    def insert_many(self, rows: list[Row]) -> int:
        """Bulk-insert *rows* and return the count of inserted rows."""
        if not rows:
            return 0
        cols = list(rows[0].keys())
        placeholders = ", ".join("?" * len(cols))
        sql = (
            f"INSERT INTO {self._table} ({', '.join(cols)}) "
            f"VALUES ({placeholders})"
        )
        params_list = [list(row.values()) for row in rows]
        cur = _exec(self._conn, "BEGIN", [])
        try:
            cur = self._conn.executemany(sql, params_list)  # type: ignore[attr-defined]
            _exec(self._conn, "COMMIT", [])
        except Exception:
            _exec(self._conn, "ROLLBACK", [])
            raise
        return cur.rowcount  # type: ignore[return-value]

    def upsert(
        self,
        data: Row,
        conflict_columns: list[str],
        update_columns: Optional[list[str]] = None,
    ) -> int:
        """Insert or update (upsert) a row.  Returns lastrowid."""
        sql, params = build_upsert(
            self._table, data, conflict_columns, update_columns
        )
        cur = _exec(self._conn, sql, params)
        return cur.lastrowid  # type: ignore[return-value]

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    def get(self, pk_value: Any) -> Optional[Row]:
        """Fetch a single row by primary key, or *None* if not found."""
        row = _exec(
            self._conn,
            f"SELECT * FROM {self._table} WHERE {self._pk} = ?",
            (pk_value,),
        ).fetchone()
        return _row_to_dict(row) if row else None

    def get_or_raise(self, pk_value: Any) -> Row:
        """Like :meth:`get` but raises :class:`RecordNotFoundError` on miss."""
        row = self.get(pk_value)
        if row is None:
            raise RecordNotFoundError(self._table, {self._pk: pk_value})
        return row

    def find(self, **criteria: Any) -> list[Row]:
        """Return all rows matching *criteria* (AND-joined equality checks)."""
        qb = QueryBuilder(self._table)
        qb.where_eq(**criteria)
        sql, params = qb.build()
        rows = _exec(self._conn, sql, params).fetchall()
        return [_row_to_dict(r) for r in rows]

    def find_one(self, **criteria: Any) -> Optional[Row]:
        """Return the first row matching *criteria*, or *None*."""
        qb = QueryBuilder(self._table)
        qb.where_eq(**criteria).limit(1)
        sql, params = qb.build()
        row = _exec(self._conn, sql, params).fetchone()
        return _row_to_dict(row) if row else None

    def find_one_or_raise(self, **criteria: Any) -> Row:
        row = self.find_one(**criteria)
        if row is None:
            raise RecordNotFoundError(self._table, criteria)
        return row

    def all(
        self,
        *,
        order_by: Optional[str] = None,
        limit: Optional[int] = None,
        offset: Optional[int] = None,
    ) -> list[Row]:
        """Return all rows, optionally ordered / paginated."""
        qb = QueryBuilder(self._table)
        if order_by:
            qb.order_by(order_by)
        if limit is not None:
            qb.limit(limit)
        if offset is not None:
            qb.offset(offset)
        sql, params = qb.build()
        rows = _exec(self._conn, sql, params).fetchall()
        return [_row_to_dict(r) for r in rows]

    def count(self, **criteria: Any) -> int:
        """Return the number of rows matching *criteria* (all rows if empty)."""
        qb = QueryBuilder(self._table)
        if criteria:
            qb.where_eq(**criteria)
        sql, params = qb.count_build()
        row = _exec(self._conn, sql, params).fetchone()
        return row[0] if row else 0

    def exists(self, **criteria: Any) -> bool:
        """Return True if at least one row matches *criteria*."""
        qb = (
            QueryBuilder(self._table)
            .select("1")
            .where_eq(**criteria)
            .limit(1)
        )
        sql, params = qb.build()
        return _exec(self._conn, sql, params).fetchone() is not None

    def query(self) -> QueryBuilder:
        """Return a :class:`~sqlite_helper_py.query.QueryBuilder` pre-seeded with this table."""
        return QueryBuilder(self._table)

    def paginate(
        self,
        page: int,
        page_size: int = 20,
        *,
        order_by: Optional[str] = None,
        **criteria: Any,
    ) -> dict[str, Any]:
        """Return a paginated result set.

        Returns a dict with keys: ``items``, ``page``, ``page_size``,
        ``total``, ``total_pages``.
        """
        if page < 1:
            page = 1
        offset = (page - 1) * page_size
        total = self.count(**criteria)
        items = self.all(
            order_by=order_by,
            limit=page_size,
            offset=offset,
        ) if not criteria else self._find_paged(criteria, order_by, page_size, offset)
        return {
            "items": items,
            "page": page,
            "page_size": page_size,
            "total": total,
            "total_pages": max(1, -(-total // page_size)),  # ceiling division
        }

    def _find_paged(
        self,
        criteria: dict,
        order_by: Optional[str],
        limit: int,
        offset: int,
    ) -> list[Row]:
        qb = QueryBuilder(self._table).where_eq(**criteria).limit(limit).offset(offset)
        if order_by:
            qb.order_by(order_by)
        sql, params = qb.build()
        return [_row_to_dict(r) for r in _exec(self._conn, sql, params).fetchall()]

    def iter_all(self, *, batch_size: int = 500) -> Iterator[Row]:
        """Yield every row in *batch_size* chunks (memory-efficient for large tables)."""
        offset = 0
        while True:
            batch = self.all(limit=batch_size, offset=offset)
            if not batch:
                break
            yield from batch
            if len(batch) < batch_size:
                break
            offset += batch_size

    # ------------------------------------------------------------------
    # Update
    # ------------------------------------------------------------------

    def update(self, pk_value: Any, data: Row) -> int:
        """Update a row by PK.  Returns number of affected rows."""
        if not data:
            return 0
        sql, params = build_update(
            self._table, data, where={self._pk: pk_value}
        )
        cur = _exec(self._conn, sql, params)
        return cur.rowcount  # type: ignore[return-value]

    def update_where(self, data: Row, **criteria: Any) -> int:
        """Update all rows matching *criteria*.  Returns affected row count."""
        if not data or not criteria:
            raise ValueError("Both data and criteria must be non-empty")
        sql, params = build_update(self._table, data, where=criteria)
        cur = _exec(self._conn, sql, params)
        return cur.rowcount  # type: ignore[return-value]

    # ------------------------------------------------------------------
    # Delete
    # ------------------------------------------------------------------

    def delete(self, pk_value: Any) -> int:
        """Delete a row by PK.  Returns number of affected rows."""
        sql, params = build_delete(self._table, {self._pk: pk_value})
        cur = _exec(self._conn, sql, params)
        return cur.rowcount  # type: ignore[return-value]

    def delete_where(self, **criteria: Any) -> int:
        """Delete all rows matching *criteria*.  Returns affected row count."""
        sql, params = build_delete(self._table, criteria)
        cur = _exec(self._conn, sql, params)
        return cur.rowcount  # type: ignore[return-value]

    def truncate(self) -> int:
        """Delete every row in the table.  Returns affected row count."""
        cur = _exec(self._conn, f"DELETE FROM {self._table}")
        return cur.rowcount  # type: ignore[return-value]

    # ------------------------------------------------------------------
    # Repr
    # ------------------------------------------------------------------

    def __repr__(self) -> str:
        return f"<Repository table={self._table!r} pk={self._pk!r}>"
