# =============================================================================
# Author: Vladyslav Zaiets | https://sarmkadan.com
# CTO & Software Architect
# =============================================================================

"""sqlite-helper-py — Zero-config SQLite helper: migrations, CRUD, WAL, pooling."""

from .connection import ConnectionPool, SingletonPool
from .crud import Repository
from .db import Database
from .exceptions import (
    ConnectionPoolError,
    MigrationChecksumError,
    MigrationConflictError,
    MigrationError,
    MigrationNotFoundError,
    PoolExhaustedError,
    QueryError,
    RecordNotFoundError,
    SQLiteHelperError,
    SchemaError,
)
from .migrations import Migration, MigrationRunner, make_runner
from .query import QueryBuilder, build_delete, build_insert, build_update, build_upsert
from .schema import Column, ColumnType, ForeignKey, Index, SchemaBuilder, TableSchema
from .wal import (
    WALConfig,
    WALStatus,
    checkpoint,
    enable_wal,
    PROFILE_EMBEDDED,
    PROFILE_HIGH_CONCURRENCY,
    PROFILE_HIGH_DURABILITY,
    shm_file_size,
    wal_file_size,
)

__version__ = "1.0.0"
__author__ = "Vladyslav Zaiets"
__email__ = "rutova2@gmail.com"
__url__ = "https://sarmkadan.com"

__all__ = [
    # Core façade
    "Database",
    # Connection
    "ConnectionPool",
    "SingletonPool",
    # Schema
    "Column",
    "ColumnType",
    "ForeignKey",
    "Index",
    "SchemaBuilder",
    "TableSchema",
    # Query
    "QueryBuilder",
    "build_delete",
    "build_insert",
    "build_update",
    "build_upsert",
    # CRUD
    "Repository",
    # Migrations
    "Migration",
    "MigrationRunner",
    "make_runner",
    # WAL
    "WALConfig",
    "WALStatus",
    "checkpoint",
    "enable_wal",
    "wal_file_size",
    "shm_file_size",
    "PROFILE_EMBEDDED",
    "PROFILE_HIGH_CONCURRENCY",
    "PROFILE_HIGH_DURABILITY",
    # Exceptions
    "SQLiteHelperError",
    "ConnectionPoolError",
    "PoolExhaustedError",
    "MigrationError",
    "MigrationConflictError",
    "MigrationNotFoundError",
    "MigrationChecksumError",
    "SchemaError",
    "QueryError",
    "RecordNotFoundError",
]
