"""将结构化日志缓冲写入 SQLite 的可观测性适配器。

它维护写入节流与保留策略，但不理解日志关联的产品业务含义，因此归属
``platform.observability`` 而非 HTTP 路由层。
"""

import logging
import threading
import time
from datetime import datetime, timezone

from sqlalchemy import func, or_

from src.platform.persistence.database import SessionLocal
from src.platform.persistence.models import LogEntry

MAX_LOG_ENTRIES_TOTAL = 120_000
MAX_INFRA_LOG_ENTRIES = 30_000
MAX_BUFFERED_ENTRIES = 2_000
BUFFER_SIZE = 80
FLUSH_INTERVAL = 1.0  # seconds
CLEANUP_EVERY_FLUSHES = 10
CLEANUP_MIN_INTERVAL_S = 300.0
CLEANUP_BATCH_LIMIT = 500  # Bound each write transaction and its SQL bind parameters.
INFRA_LOGGER_PREFIXES = (
    "httpx",
    "httpx2",
    "httpcore",
    "httpcore2",
    "urllib3",
    "uvicorn.access",
    "sqlalchemy.engine",
    "openai",
    "apscheduler",
    "apprise",
)

_ACTIVE_HANDLER = None


def get_log_handler_stats() -> dict:
    """Get runtime health stats of DB log handler."""
    h = _ACTIVE_HANDLER
    if not h:
        return {
            "enabled": False,
            "pending_entries": 0,
            "dropped_entries": 0,
            "flush_errors": 0,
            "last_flush_error": "",
            "last_flush_at": "",
        }
    with h._lock:
        return {
            "enabled": True,
            "pending_entries": len(h._buffer),
            "dropped_entries": h._dropped_entries,
            "flush_errors": h._flush_errors,
            "last_flush_error": h._last_flush_error,
            "last_flush_at": h._last_flush_at.isoformat() if h._last_flush_at else "",
        }


class DBLogHandler(logging.Handler):
    """Buffered logging handler that writes to the log_entries table."""

    def __init__(self, level=logging.DEBUG):
        super().__init__(level)
        self._buffer: list[dict] = []
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._closed = False
        self._dropped_entries = 0
        self._flush_errors = 0
        self._last_flush_error = ""
        self._last_flush_at = None
        self._flush_count = 0
        self._last_cleanup_monotonic = 0.0
        global _ACTIVE_HANDLER
        _ACTIVE_HANDLER = self
        self._worker = threading.Thread(target=self._write_loop, name="db-log-writer", daemon=True)
        self._worker.start()

    def emit(self, record: logging.LogRecord):
        try:
            tags = getattr(record, "tags", {})
            if not isinstance(tags, dict):
                tags = {}
            entry = {
                "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc),
                "level": record.levelname,
                # Persist original module logger name; UI maps to Chinese for display
                "logger_name": getattr(record, "name", ""),
                "message": self.format(record),
                "trace_id": str(getattr(record, "trace_id", "") or "")[:64],
                "run_id": str(getattr(record, "run_id", "") or "")[:64],
                "agent_name": str(getattr(record, "agent_name", "") or "")[:64],
                "event": str(getattr(record, "event", "") or "")[:64],
                "tags": tags,
                "notify_status": str(getattr(record, "notify_status", "") or "")[:32],
                "notify_reason": str(getattr(record, "notify_reason", "") or "")[:255],
            }
            with self._lock:
                if self._closed:
                    return
                if len(self._buffer) >= MAX_BUFFERED_ENTRIES:
                    overflow = len(self._buffer) - MAX_BUFFERED_ENTRIES + 1
                    if overflow > 0:
                        del self._buffer[:overflow]
                        self._dropped_entries += overflow
                self._buffer.append(entry)
                if record.levelno >= logging.ERROR or len(self._buffer) >= BUFFER_SIZE:
                    self._wake.set()
        except Exception:
            # Avoid recursion if logging path fails
            pass

    def _write_loop(self):
        while True:
            self._wake.wait(FLUSH_INTERVAL)
            self._wake.clear()
            # Never hold the producer lock during SQLite I/O or retention work.
            with self._lock:
                entries, self._buffer = self._buffer, []
                closed = self._closed
            if entries:
                self._write_entries(entries)
            if closed:
                return

    def _write_entries(self, entries):
        persisted = False
        try:
            db = SessionLocal()
            try:
                db.bulk_insert_mappings(LogEntry, entries)
                db.commit()
                persisted = True
                with self._lock:
                    self._last_flush_at = datetime.now(timezone.utc)
                    self._flush_count += 1
                    flush_count = self._flush_count
                now_mono = time.monotonic()
                if flush_count % CLEANUP_EVERY_FLUSHES == 0 and (
                    self._last_cleanup_monotonic == 0.0
                    or now_mono - self._last_cleanup_monotonic >= CLEANUP_MIN_INTERVAL_S
                ):
                    self._last_cleanup_monotonic = now_mono
                    self._cleanup(db)
            finally:
                db.close()
        except Exception as e:
            with self._lock:
                self._flush_errors += 1
                self._last_flush_error = str(e)[:500]
                # Retain a bounded retry buffer; failed writes must not silently
                # discard a complete batch during temporary database contention.
                pending = ([] if persisted else entries) + self._buffer
                self._dropped_entries += max(0, len(pending) - MAX_BUFFERED_ENTRIES)
                self._buffer = pending[-MAX_BUFFERED_ENTRIES:]

    def _cleanup(self, db):
        """Retention policy: short bounded batches to avoid holding SQLite write locks."""
        max_id = db.query(func.max(LogEntry.id)).scalar()
        if not max_id:
            return
        min_id = db.query(func.min(LogEntry.id)).scalar() or 0
        # 1) cap infrastructure noise first (bounded batch delete)
        if max_id - min_id > MAX_INFRA_LOG_ENTRIES:
            infra_filters = [LogEntry.logger_name.startswith(p) for p in INFRA_LOGGER_PREFIXES]
            victim_ids = [
                row[0]
                for row in db.query(LogEntry.id)
                .filter(LogEntry.id <= max_id - MAX_INFRA_LOG_ENTRIES, or_(*infra_filters))
                .order_by(LogEntry.id.asc())
                .limit(CLEANUP_BATCH_LIMIT)
                .all()
            ]
            if victim_ids:
                db.query(LogEntry).filter(LogEntry.id.in_(victim_ids)).delete(
                    synchronize_session=False
                )
                db.commit()

        # 2) global hard cap via id range (O(log N) PK lookup, bounded delete)
        cutoff_id = max_id - MAX_LOG_ENTRIES_TOTAL
        if cutoff_id > 0:
            victim_ids = [
                row[0]
                for row in db.query(LogEntry.id)
                .filter(LogEntry.id <= cutoff_id)
                .order_by(LogEntry.id.asc())
                .limit(CLEANUP_BATCH_LIMIT)
                .all()
            ]
            if victim_ids:
                db.query(LogEntry).filter(LogEntry.id.in_(victim_ids)).delete(
                    synchronize_session=False
                )
                db.commit()

    def close(self):
        with self._lock:
            self._closed = True
        self._wake.set()
        if threading.current_thread() is not self._worker:
            self._worker.join(timeout=6)
        super().close()
