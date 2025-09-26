# =============================================================================
# Author: Vladyslav Zaiets | https://sarmkadan.com
# CTO & Software Architect
# =============================================================================

from __future__ import annotations

import sqlite3
from typing import Any, Optional, Union

from .exceptions import QueryError


_SAFE_ORDER_RE = __import__("re").compile(r"^[A-Za-z_][A-Za-z0-9_.]*(\s+(ASC|DESC))?$")


class QueryBuilder:
    """Fluent SQL query builder for SELECT statements.

    Builds parameterised queries to avoid SQL injection.

    Example
    -------
    >>> qb = QueryBuilder("users")
    >>> sql, params = (
    ...     qb.select("id", "name", "email")
    ...       .where("active = ?", 1)
    ...       .where("age > ?", 18)
    ...       .order_by("name ASC")
    ...       .limit(10)
    ...       .build()
    ... )
    """

    def __init__(self, table: str) -> None:
        self._table = table
        self._columns: list[str] = []
        self._conditions: list[str] = []
        self._params: list[Any] = []
        self._order: list[str] = []
        self._limit_val: Optional[int] = None
        self._offset_val: Optional[int] = None
        self._joins: list[str] = []
        self._group_by_cols: list[str] = []
        self._having_clause: Optional[str] = None
        self._having_params: list[Any] = []
        self._distinct = False

    # ------------------------------------------------------------------
    # Clause builders
    # ------------------------------------------------------------------

    def select(self, *columns: str) -> "QueryBuilder":
        self._columns.extend(columns)
        return self

    def distinct(self) -> "QueryBuilder":
        self._distinct = True
        return self

    def where(self, condition: str, *values: Any) -> "QueryBuilder":
        """Append a WHERE condition.  *values* are bound as positional parameters."""
        self._conditions.append(condition)
        self._params.extend(values)
        return self

    def where_eq(self, **kwargs: Any) -> "QueryBuilder":
        """Convenience: ``where_eq(name="Alice", active=1)``."""
        for col, val in kwargs.items():
            if val is None:
                self._conditions.append(f"{col} IS NULL")
            else:
                self._conditions.append(f"{col} = ?")
                self._params.append(val)
        return self

    def where_in(self, column: str, values: list[Any]) -> "QueryBuilder":
        if not values:
            self._conditions.append("1 = 0")  # empty IN → always false
            return self
        placeholders = ", ".join("?" * len(values))
        self._conditions.append(f"{column} IN ({placeholders})")
        self._params.extend(values)
        return self

    def where_like(self, column: str, pattern: str) -> "QueryBuilder":
        self._conditions.append(f"{column} LIKE ?")
        self._params.append(pattern)
        return self

    def join(
        self,
        table: str,
        on: str,
        join_type: str = "INNER",
    ) -> "QueryBuilder":
        self._joins.append(f"{join_type} JOIN {table} ON {on}")
        return self

    def order_by(self, *clauses: str) -> "QueryBuilder":
        for clause in clauses:
            if not _SAFE_ORDER_RE.match(clause.strip()):
                raise QueryError(
                    f"Unsafe ORDER BY clause: {clause!r}. "
                    "Use 'column [ASC|DESC]' format."
                )
            self._order.append(clause)
        return self

    def limit(self, n: int) -> "QueryBuilder":
        self._limit_val = int(n)
        return self

    def offset(self, n: int) -> "QueryBuilder":
        self._offset_val = int(n)
        return self

    def group_by(self, *columns: str) -> "QueryBuilder":
        self._group_by_cols.extend(columns)
        return self

    def having(self, condition: str, *values: Any) -> "QueryBuilder":
        self._having_clause = condition
        self._having_params.extend(values)
        return self

    # ------------------------------------------------------------------
    # Terminal builders
    # ------------------------------------------------------------------

    def build(self) -> tuple[str, list[Any]]:
        """Return ``(sql, params)`` without executing."""
        distinct_kw = "DISTINCT " if self._distinct else ""
        cols = ", ".join(self._columns) if self._columns else "*"
        sql_parts = [f"SELECT {distinct_kw}{cols} FROM {self._table}"]

        for join_clause in self._joins:
            sql_parts.append(join_clause)

        if self._conditions:
            sql_parts.append("WHERE " + " AND ".join(self._conditions))

        if self._group_by_cols:
            sql_parts.append("GROUP BY " + ", ".join(self._group_by_cols))

        if self._having_clause:
            sql_parts.append(f"HAVING {self._having_clause}")

        if self._order:
            sql_parts.append("ORDER BY " + ", ".join(self._order))

        if self._limit_val is not None:
            sql_parts.append(f"LIMIT {self._limit_val}")

        if self._offset_val is not None:
            sql_parts.append(f"OFFSET {self._offset_val}")

        params = self._params + self._having_params
        return " ".join(sql_parts), params

    def count_build(self) -> tuple[str, list[Any]]:
        """Return a COUNT(*) variant of the current query."""
        saved_cols = self._columns
        self._columns = ["COUNT(*) AS _count"]
        sql, params = self.build()
        self._columns = saved_cols
        return sql, params

    def __repr__(self) -> str:
        sql, params = self.build()
        return f"<QueryBuilder sql={sql!r} params={params!r}>"


# ------------------------------------------------------------------
# Standalone helpers for common DML
# ------------------------------------------------------------------

def build_insert(
    table: str,
    data: dict[str, Any],
    *,
    or_replace: bool = False,
    or_ignore: bool = False,
) -> tuple[str, list[Any]]:
    """Build a parameterised INSERT statement."""
    if not data:
        raise QueryError("INSERT data dict is empty")
    cols = list(data.keys())
    placeholders = ", ".join("?" * len(cols))
    verb = "INSERT"
    if or_replace:
        verb = "INSERT OR REPLACE"
    elif or_ignore:
        verb = "INSERT OR IGNORE"
    sql = f"{verb} INTO {table} ({', '.join(cols)}) VALUES ({placeholders})"
    return sql, list(data.values())


def build_update(
    table: str,
    data: dict[str, Any],
    where: dict[str, Any],
) -> tuple[str, list[Any]]:
    """Build a parameterised UPDATE statement."""
    if not data:
        raise QueryError("UPDATE data dict is empty")
    if not where:
        raise QueryError(
            "UPDATE where dict is empty — refusing to update all rows. "
            "Pass where={'id': ...} or similar."
        )
    set_clause = ", ".join(f"{k} = ?" for k in data)
    where_clause = " AND ".join(f"{k} = ?" for k in where)
    sql = f"UPDATE {table} SET {set_clause} WHERE {where_clause}"
    params = list(data.values()) + list(where.values())
    return sql, params


def build_delete(table: str, where: dict[str, Any]) -> tuple[str, list[Any]]:
    """Build a parameterised DELETE statement."""
    if not where:
        raise QueryError(
            "DELETE where dict is empty — refusing to delete all rows."
        )
    where_clause = " AND ".join(f"{k} = ?" for k in where)
    sql = f"DELETE FROM {table} WHERE {where_clause}"
    return sql, list(where.values())


def build_upsert(
    table: str,
    data: dict[str, Any],
    conflict_columns: list[str],
    update_columns: Optional[list[str]] = None,
) -> tuple[str, list[Any]]:
    """Build an INSERT … ON CONFLICT DO UPDATE (upsert) statement.

    Parameters
    ----------
    table:
        Target table name.
    data:
        Column → value mapping for the INSERT.
    conflict_columns:
        Columns that identify a conflict (unique/pk columns).
    update_columns:
        Columns to overwrite on conflict.  If *None*, all non-conflict
        columns from *data* are updated.
    """
    if not data:
        raise QueryError("Upsert data dict is empty")
    cols = list(data.keys())
    placeholders = ", ".join("?" * len(cols))
    conflict = ", ".join(conflict_columns)

    if update_columns is None:
        update_columns = [c for c in cols if c not in conflict_columns]

    if not update_columns:
        # Nothing to update — treat as INSERT OR IGNORE
        sql = (
            f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({placeholders})"
            f" ON CONFLICT ({conflict}) DO NOTHING"
        )
    else:
        set_clause = ", ".join(f"{c} = excluded.{c}" for c in update_columns)
        sql = (
            f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({placeholders})"
            f" ON CONFLICT ({conflict}) DO UPDATE SET {set_clause}"
        )

    return sql, list(data.values())
