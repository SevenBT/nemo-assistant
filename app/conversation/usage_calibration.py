"""Bounded in-memory calibration of context estimates from confirmed provider usage.

Records hold only small metadata fingerprints and the provider-reported input
token count; they never copy message bodies, images, or credentials.
"""
from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass


@dataclass(frozen=True)
class TrustedUsage:
    session_id: str
    request_id: str
    identity: str
    message_count: int
    prefix_digest: str
    tools_digest: str
    prompt_tokens: int


class UsageCalibrationStore:
    """Latest confirmed request record per session with LRU eviction."""

    def __init__(self, max_sessions: int = 64):
        self._max_sessions = max(1, int(max_sessions))
        self._lock = threading.Lock()
        self._records: OrderedDict[str, TrustedUsage] = OrderedDict()

    def __len__(self) -> int:
        with self._lock:
            return len(self._records)

    def take(self, session_id: str) -> TrustedUsage | None:
        """Consume the prior request record for a new request.

        Consuming on prepare makes a request that never completes without
        usable usage fall back to a full conservative estimate next time.
        """
        with self._lock:
            return self._records.pop(session_id, None)

    def set(self, record: TrustedUsage) -> None:
        with self._lock:
            self._records.pop(record.session_id, None)
            self._records[record.session_id] = record
            while len(self._records) > self._max_sessions:
                self._records.popitem(last=False)

    def forget(self, session_id: str) -> None:
        with self._lock:
            self._records.pop(session_id, None)

    def clear(self) -> None:
        with self._lock:
            self._records.clear()

    def snapshot(self) -> dict[str, TrustedUsage]:
        """Return a shallow copy for diagnostics/tests (no message bodies)."""
        with self._lock:
            return dict(self._records)
