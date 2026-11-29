"""Thread-safe Server-Sent Events hub with bounded per-client queues."""

from __future__ import annotations

import queue
import threading
from typing import Any

from .models import stable_json


def _format_frame(seq: int, event_type: str, payload: dict[str, Any]) -> bytes:
    clean_event = str(event_type).replace("\r", "").replace("\n", "")
    return f"id: {seq}\nevent: {clean_event}\ndata: {stable_json(payload)}\n\n".encode()


class SSEHub:
    """Broadcast SSE frames to connected HTTP clients without blocking publishers."""

    def __init__(self, queue_size: int = 512) -> None:
        if queue_size < 1:
            raise ValueError("queue_size must be at least 1")
        self._queue_size = queue_size
        self._lock = threading.Lock()
        self._seq = 0
        self._next_sub_id = 0
        self._subscribers: dict[int, queue.Queue[bytes | None]] = {}
        self._closed = False

    def publish(self, event_type: str, payload: dict[str, Any]) -> int:
        with self._lock:
            self._seq += 1
            seq = self._seq
            if self._closed or not self._subscribers:
                return seq
            frame = _format_frame(seq, event_type, payload)
            sync_frame = _format_frame(
                seq, "sync.required", {"reason": "slow_consumer", "seq": seq}
            )
            for q in self._subscribers.values():
                try:
                    q.put_nowait(frame)
                except queue.Full:
                    try:
                        q.get_nowait()
                    except queue.Empty:
                        pass
                    try:
                        q.put_nowait(sync_frame)
                    except queue.Full:
                        pass
            return seq

    def subscribe(self) -> tuple[int, queue.Queue[bytes | None]]:
        q: queue.Queue[bytes | None] = queue.Queue(maxsize=self._queue_size)
        with self._lock:
            self._next_sub_id += 1
            sub_id = self._next_sub_id
            if self._closed:
                q.put_nowait(None)
                return sub_id, q
            self._subscribers[sub_id] = q
            return sub_id, q

    def unsubscribe(self, sub_id: int) -> None:
        with self._lock:
            self._subscribers.pop(sub_id, None)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            for q in self._subscribers.values():
                while True:
                    try:
                        q.put_nowait(None)
                        break
                    except queue.Full:
                        try:
                            q.get_nowait()
                        except queue.Empty:
                            break

    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)
