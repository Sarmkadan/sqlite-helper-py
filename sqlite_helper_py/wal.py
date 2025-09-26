# =============================================================================
# Author: Vladyslav Zaiets | https://sarmkadan.com
# CTO & Software Architect
# =============================================================================

from __future__ import annotations

import logging
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class WALConfig:
    """Configuration for SQLite WAL (Write-Ahead Logging) mode.

    Parameters
    ----------
    journal_mode:
        SQLite journal mode.  ``"WAL"`` is recommended for concurrent reads;
        ``"DELETE"`` is the classic rollback journal.
    synchronous:
        Fsync policy.  ``"NORMAL"`` is safe for WAL; ``"FULL"`` gives stronger
        durability guarantees at the cost of performance.
    wal_autocheckpoint:
        Number of WAL frames after which SQLite auto-checkpoints.  0 disables
        auto-checkpointing (manual checkpoints only).
    cache_size:
        Page-cache size in kibibytes (negative) or pages (positive).
        ``-32000`` ≈ 32 MB.
    mmap_size:
        Memory-mapped I/O size in bytes.  ``0`` disables mmap.
    page_size:
        Database page size in bytes; must be set *before* the database is
        created (ignored on existing databases).
    temp_store:
        Where to store temp tables.  ``"MEMORY"`` avoids disk I/O for
        small temp data.
    busy_timeout:
        Milliseconds to wait on a locked database before raising an error.
    """

    journal_mode: str = "WAL"
    synchronous: str = "NORMAL"
    wal_autocheckpoint: int = 1000
    cache_size: int = -32000
    mmap_size: int = 268_435_456  # 256 MB
    page_size: int = 4096
    temp_store: str = "MEMORY"
    busy_timeout: int = 5000
    foreign_keys: bool = True

    def apply(self, conn: sqlite3.Connection) -> "WALStatus":
        """Apply this configuration to *conn* and return the resulting WAL status."""
        conn.execute(f"PRAGMA page_size = {self.page_size}")
        conn.execute(f"PRAGMA journal_mode = {self.journal_mode}")
        conn.execute(f"PRAGMA synchronous = {self.synchronous}")
        conn.execute(f"PRAGMA wal_autocheckpoint = {self.wal_autocheckpoint}")
        conn.execute(f"PRAGMA cache_size = {self.cache_size}")
        conn.execute(f"PRAGMA mmap_size = {self.mmap_size}")
        conn.execute(f"PRAGMA temp_store = {self.temp_store}")
        conn.execute(f"PRAGMA busy_timeout = {self.busy_timeout}")
        conn.execute(f"PRAGMA foreign_keys = {'ON' if self.foreign_keys else 'OFF'}")
        return WALStatus.from_connection(conn)

    def to_pragma_dict(self) -> dict[str, str]:
        """Return pragma key/value pairs suitable for :class:`~sqlite_helper_py.connection.ConnectionPool`."""
        return {
            "journal_mode": self.journal_mode,
            "synchronous": self.synchronous,
            "wal_autocheckpoint": str(self.wal_autocheckpoint),
            "cache_size": str(self.cache_size),
            "mmap_size": str(self.mmap_size),
            "page_size": str(self.page_size),
            "temp_store": self.temp_store,
            "busy_timeout": str(self.busy_timeout),
            "foreign_keys": "ON" if self.foreign_keys else "OFF",
        }


@dataclass
class WALStatus:
    """Snapshot of WAL-related PRAGMA values read from a live connection."""

    journal_mode: str
    synchronous: int
    wal_autocheckpoint: int
    cache_size: int
    mmap_size: int
    page_size: int
    wal_frames: int  # wal_checkpoint returns this
    checkpointed_frames: int

    @classmethod
    def from_connection(cls, conn: sqlite3.Connection) -> "WALStatus":
        def _pragma(name: str) -> str:
            row = conn.execute(f"PRAGMA {name}").fetchone()
            return str(row[0]) if row else "0"

        journal_mode = _pragma("journal_mode")
        synchronous = int(_pragma("synchronous"))
        wal_autocheckpoint = int(_pragma("wal_autocheckpoint"))
        cache_size = int(_pragma("cache_size"))
        mmap_size = int(_pragma("mmap_size"))
        page_size = int(_pragma("page_size"))

        # wal_checkpoint(PASSIVE) returns (busy, log, checkpointed)
        wal_frames = 0
        checkpointed_frames = 0
        if journal_mode.upper() == "WAL":
            try:
                row = conn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
                if row:
                    _, wal_frames, checkpointed_frames = row[0], row[1], row[2]
            except Exception:
                pass

        return cls(
            journal_mode=journal_mode,
            synchronous=synchronous,
            wal_autocheckpoint=wal_autocheckpoint,
            cache_size=cache_size,
            mmap_size=mmap_size,
            page_size=page_size,
            wal_frames=wal_frames,
            checkpointed_frames=checkpointed_frames,
        )

    def is_wal(self) -> bool:
        return self.journal_mode.upper() == "WAL"

    def __str__(self) -> str:
        return (
            f"WALStatus("
            f"journal_mode={self.journal_mode}, "
            f"synchronous={self.synchronous}, "
            f"page_size={self.page_size}B, "
            f"cache_size={self.cache_size}kB, "
            f"wal_frames={self.wal_frames}, "
            f"checkpointed={self.checkpointed_frames}"
            f")"
        )


def enable_wal(conn: sqlite3.Connection, config: Optional[WALConfig] = None) -> WALStatus:
    """Enable WAL journal mode on *conn* with sane defaults.

    Parameters
    ----------
    conn:
        An open :class:`sqlite3.Connection`.
    config:
        A :class:`WALConfig` instance.  If *None*, a default config is used.

    Returns
    -------
    WALStatus
        The resulting status snapshotted from *conn*.
    """
    cfg = config or WALConfig()
    status = cfg.apply(conn)
    if not status.is_wal():
        logger.warning(
            "Requested WAL mode but journal_mode is %r — "
            "in-memory databases cannot use WAL",
            status.journal_mode,
        )
    else:
        logger.debug("WAL mode enabled: %s", status)
    return status


def checkpoint(
    conn: sqlite3.Connection,
    mode: str = "TRUNCATE",
) -> tuple[int, int]:
    """Run a WAL checkpoint and return ``(wal_frames, checkpointed_frames)``.

    Parameters
    ----------
    conn:
        An open connection in WAL journal mode.
    mode:
        One of ``PASSIVE``, ``FULL``, ``RESTART``, or ``TRUNCATE``.
        ``TRUNCATE`` (default) zeroes the WAL file after checkpointing,
        keeping it from growing unbounded.
    """
    row = conn.execute(f"PRAGMA wal_checkpoint({mode})").fetchone()
    if row is None:
        return 0, 0
    _busy, wal_frames, checkpointed_frames = row
    logger.debug(
        "WAL checkpoint (%s): %d frames total, %d checkpointed",
        mode,
        wal_frames,
        checkpointed_frames,
    )
    return int(wal_frames), int(checkpointed_frames)


def wal_file_size(database_path: str | Path) -> int:
    """Return the size in bytes of the WAL file, or 0 if it does not exist."""
    wal_path = Path(str(database_path) + "-wal")
    try:
        return wal_path.stat().st_size
    except FileNotFoundError:
        return 0


def shm_file_size(database_path: str | Path) -> int:
    """Return the size in bytes of the shared-memory file, or 0 if absent."""
    shm_path = Path(str(database_path) + "-shm")
    try:
        return shm_path.stat().st_size
    except FileNotFoundError:
        return 0


# Preset profiles -------------------------------------------------------

PROFILE_HIGH_CONCURRENCY = WALConfig(
    journal_mode="WAL",
    synchronous="NORMAL",
    wal_autocheckpoint=2000,
    cache_size=-65536,  # 64 MB
    mmap_size=536_870_912,  # 512 MB
    busy_timeout=10_000,
)

PROFILE_HIGH_DURABILITY = WALConfig(
    journal_mode="WAL",
    synchronous="FULL",
    wal_autocheckpoint=100,
    cache_size=-16000,
    mmap_size=0,
    busy_timeout=5000,
)

PROFILE_EMBEDDED = WALConfig(
    journal_mode="WAL",
    synchronous="NORMAL",
    wal_autocheckpoint=500,
    cache_size=-4000,  # 4 MB
    mmap_size=0,
    busy_timeout=3000,
)
