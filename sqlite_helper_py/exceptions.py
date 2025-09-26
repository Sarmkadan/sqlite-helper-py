# =============================================================================
# Author: Vladyslav Zaiets | https://sarmkadan.com
# CTO & Software Architect
# =============================================================================

from __future__ import annotations


class SQLiteHelperError(Exception):
    """Base exception for all sqlite-helper-py errors."""


class ConnectionPoolError(SQLiteHelperError):
    """Raised when the connection pool cannot fulfil a request."""


class PoolExhaustedError(ConnectionPoolError):
    """Raised when all pool connections are in use and the timeout expires."""

    def __init__(self, pool_size: int, timeout: float) -> None:
        super().__init__(
            f"All {pool_size} connections are busy; "
            f"no connection available after {timeout}s"
        )
        self.pool_size = pool_size
        self.timeout = timeout


class MigrationError(SQLiteHelperError):
    """Base class for migration errors."""


class MigrationConflictError(MigrationError):
    """Raised when two migrations share the same version number."""

    def __init__(self, version: int) -> None:
        super().__init__(f"Duplicate migration version: {version}")
        self.version = version


class MigrationNotFoundError(MigrationError):
    """Raised when a requested migration version does not exist."""

    def __init__(self, version: int) -> None:
        super().__init__(f"Migration version {version} not found")
        self.version = version


class MigrationChecksumError(MigrationError):
    """Raised when a previously-applied migration's SQL has changed on disk."""

    def __init__(self, version: int) -> None:
        super().__init__(
            f"Migration {version} checksum mismatch — "
            "applied SQL differs from recorded checksum"
        )
        self.version = version


class SchemaError(SQLiteHelperError):
    """Raised for invalid schema definitions."""


class QueryError(SQLiteHelperError):
    """Raised when a query cannot be built or executed."""


class RecordNotFoundError(QueryError):
    """Raised by strict fetch helpers when no row matches the criteria."""

    def __init__(self, table: str, criteria: dict) -> None:
        criteria_str = ", ".join(f"{k}={v!r}" for k, v in criteria.items())
        super().__init__(f"No record in '{table}' matching {criteria_str}")
        self.table = table
        self.criteria = criteria
