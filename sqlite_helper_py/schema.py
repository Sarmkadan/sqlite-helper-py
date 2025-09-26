# =============================================================================
# Author: Vladyslav Zaiets | https://sarmkadan.com
# CTO & Software Architect
# =============================================================================

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional

from .exceptions import SchemaError


class ColumnType(str, Enum):
    INTEGER = "INTEGER"
    REAL = "REAL"
    TEXT = "TEXT"
    BLOB = "BLOB"
    NUMERIC = "NUMERIC"
    BOOLEAN = "INTEGER"   # SQLite stores booleans as integers


@dataclass
class ForeignKey:
    ref_table: str
    ref_column: str = "id"
    on_delete: str = "RESTRICT"
    on_update: str = "CASCADE"

    def render(self, local_col: str) -> str:
        return (
            f"FOREIGN KEY ({local_col}) REFERENCES {self.ref_table}({self.ref_column})"
            f" ON DELETE {self.on_delete} ON UPDATE {self.on_update}"
        )


@dataclass
class Column:
    """Represents a single column definition.

    Parameters
    ----------
    name:       Column name.
    col_type:   SQLite storage type.
    primary_key: Mark as INTEGER PRIMARY KEY (rowid alias).
    autoincrement: Use AUTOINCREMENT (prevents rowid reuse).
    nullable:   Allow NULL values (default True).
    unique:     Add UNIQUE constraint.
    default:    Default value expression (raw SQL fragment).
    check:      CHECK expression, e.g. ``"age > 0"``.
    foreign_key: Optional FK definition.
    """

    name: str
    col_type: ColumnType | str = ColumnType.TEXT
    primary_key: bool = False
    autoincrement: bool = False
    nullable: bool = True
    unique: bool = False
    default: Optional[Any] = None
    check: Optional[str] = None
    foreign_key: Optional[ForeignKey] = None

    def render(self) -> str:
        col_type = (
            self.col_type.value
            if isinstance(self.col_type, ColumnType)
            else self.col_type
        )
        parts = [self.name, col_type]

        if self.primary_key:
            parts.append("PRIMARY KEY")
            if self.autoincrement:
                parts.append("AUTOINCREMENT")
        else:
            if not self.nullable:
                parts.append("NOT NULL")
            if self.unique:
                parts.append("UNIQUE")

        if self.default is not None:
            if isinstance(self.default, str) and not self.default.upper().startswith(
                ("CURRENT_", "(")
            ):
                parts.append(f"DEFAULT '{self.default}'")
            else:
                parts.append(f"DEFAULT {self.default}")

        if self.check:
            parts.append(f"CHECK ({self.check})")

        return " ".join(parts)


@dataclass
class Index:
    """Represents a table index."""

    name: str
    columns: list[str]
    unique: bool = False

    def render(self, table_name: str) -> str:
        unique_kw = "UNIQUE " if self.unique else ""
        cols = ", ".join(self.columns)
        return f"CREATE {unique_kw}INDEX IF NOT EXISTS {self.name} ON {table_name} ({cols})"


@dataclass
class TableSchema:
    """Declarative table definition used both for DDL generation and CRUD.

    Example
    -------
    >>> schema = TableSchema("users", columns=[
    ...     Column("id", ColumnType.INTEGER, primary_key=True),
    ...     Column("email", ColumnType.TEXT, nullable=False, unique=True),
    ...     Column("name", ColumnType.TEXT, nullable=False),
    ...     Column("created_at", ColumnType.TEXT, default="CURRENT_TIMESTAMP"),
    ... ])
    >>> print(schema.create_statement())
    """

    name: str
    columns: list[Column] = field(default_factory=list)
    indexes: list[Index] = field(default_factory=list)
    strict: bool = False  # SQLite 3.37+ STRICT tables

    def __post_init__(self) -> None:
        _validate_identifier(self.name)
        for col in self.columns:
            _validate_identifier(col.name)

    # ------------------------------------------------------------------
    # Convenience constructors
    # ------------------------------------------------------------------

    @classmethod
    def with_id(cls, name: str, *extra_columns: Column, **kwargs) -> "TableSchema":
        """Create a schema that starts with an auto-increment INTEGER PK 'id'."""
        id_col = Column("id", ColumnType.INTEGER, primary_key=True, autoincrement=True)
        return cls(name, columns=[id_col, *extra_columns], **kwargs)

    # ------------------------------------------------------------------
    # DDL rendering
    # ------------------------------------------------------------------

    def create_statement(self, if_not_exists: bool = True) -> str:
        if not self.columns:
            raise SchemaError(f"Table '{self.name}' has no columns defined")

        guard = "IF NOT EXISTS " if if_not_exists else ""
        col_defs = [col.render() for col in self.columns]

        # Collect FK constraints
        fk_constraints = [
            col.foreign_key.render(col.name)
            for col in self.columns
            if col.foreign_key is not None
        ]

        all_defs = col_defs + fk_constraints
        body = ",\n    ".join(all_defs)
        strict_kw = " STRICT" if self.strict else ""
        return f"CREATE TABLE {guard}{self.name} (\n    {body}\n){strict_kw}"

    def drop_statement(self, if_exists: bool = True) -> str:
        guard = "IF EXISTS " if if_exists else ""
        return f"DROP TABLE {guard}{self.name}"

    def index_statements(self) -> list[str]:
        return [idx.render(self.name) for idx in self.indexes]

    def all_ddl(self) -> list[str]:
        return [self.create_statement()] + self.index_statements()

    # ------------------------------------------------------------------
    # Introspection helpers (used by CRUD layer)
    # ------------------------------------------------------------------

    @property
    def column_names(self) -> list[str]:
        return [col.name for col in self.columns]

    @property
    def pk_column(self) -> Optional[Column]:
        for col in self.columns:
            if col.primary_key:
                return col
        return None

    @property
    def pk_name(self) -> str:
        pk = self.pk_column
        return pk.name if pk else "rowid"

    @property
    def writable_columns(self) -> list[Column]:
        """Columns that callers supply on INSERT (excludes autoincrement PK)."""
        return [
            col
            for col in self.columns
            if not (col.primary_key and col.autoincrement)
        ]

    @property
    def writable_column_names(self) -> list[str]:
        return [col.name for col in self.writable_columns]

    def __repr__(self) -> str:
        return f"<TableSchema name={self.name!r} columns={self.column_names}>"


# ------------------------------------------------------------------
# Schema builder DSL
# ------------------------------------------------------------------

class SchemaBuilder:
    """Fluent builder for :class:`TableSchema`.

    Example
    -------
    >>> schema = (
    ...     SchemaBuilder("posts")
    ...     .integer("id", primary_key=True)
    ...     .text("title", nullable=False)
    ...     .text("body")
    ...     .integer("author_id", foreign_key=ForeignKey("users"))
    ...     .index("idx_posts_author", ["author_id"])
    ...     .build()
    ... )
    """

    def __init__(self, name: str) -> None:
        self._name = name
        self._columns: list[Column] = []
        self._indexes: list[Index] = []
        self._strict = False

    def _add(self, col: Column) -> "SchemaBuilder":
        self._columns.append(col)
        return self

    def integer(self, name: str, **kwargs) -> "SchemaBuilder":
        return self._add(Column(name, ColumnType.INTEGER, **kwargs))

    def text(self, name: str, **kwargs) -> "SchemaBuilder":
        return self._add(Column(name, ColumnType.TEXT, **kwargs))

    def real(self, name: str, **kwargs) -> "SchemaBuilder":
        return self._add(Column(name, ColumnType.REAL, **kwargs))

    def blob(self, name: str, **kwargs) -> "SchemaBuilder":
        return self._add(Column(name, ColumnType.BLOB, **kwargs))

    def boolean(self, name: str, default: Optional[bool] = None, **kwargs) -> "SchemaBuilder":
        raw_default = None if default is None else int(default)
        return self._add(Column(name, ColumnType.INTEGER, default=raw_default, **kwargs))

    def timestamps(self) -> "SchemaBuilder":
        """Append created_at and updated_at columns with CURRENT_TIMESTAMP defaults."""
        self._add(Column("created_at", ColumnType.TEXT, default="CURRENT_TIMESTAMP"))
        self._add(Column("updated_at", ColumnType.TEXT, default="CURRENT_TIMESTAMP"))
        return self

    def index(
        self, name: str, columns: list[str], unique: bool = False
    ) -> "SchemaBuilder":
        self._indexes.append(Index(name, columns, unique=unique))
        return self

    def strict(self) -> "SchemaBuilder":
        self._strict = True
        return self

    def build(self) -> TableSchema:
        return TableSchema(
            self._name,
            columns=list(self._columns),
            indexes=list(self._indexes),
            strict=self._strict,
        )


# ------------------------------------------------------------------
# Internal helpers
# ------------------------------------------------------------------

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _validate_identifier(name: str) -> None:
    if not _IDENT_RE.match(name):
        raise SchemaError(
            f"Invalid SQL identifier: {name!r}. "
            "Use letters, digits, and underscores only."
        )
