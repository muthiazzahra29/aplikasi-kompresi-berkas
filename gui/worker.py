"""Penjalan tugas di thread pekerja, tanpa ketergantungan pada Tk.

Thread pekerja hanya boleh menaruh ``Message`` ke ``queue.Queue``; thread utama (Tk) mengambilnya
secara berkala lewat ``drain()`` (dipanggil dari ``root.after``) dan satu-satunya yang menyentuh widget.
"""
from __future__ import annotations

import queue
import threading
import time
import traceback
from dataclasses import dataclass
from typing import Any, Callable

from core.compressor import OperationCancelled

from .formatting import KNOWN_ERRORS

PROGRESS = "progress"
RESULT = "result"
ERROR = "error"
CANCELLED = "cancelled"
TERMINAL = frozenset({RESULT, ERROR, CANCELLED})

ProgressFn = Callable[[int, int], None]
TaskFn = Callable[[ProgressFn, threading.Event], Any]


@dataclass(frozen=True)
class Message:
    kind: str
    payload: Any = None


class TaskRunner:
    """Menjalankan satu tugas pada satu waktu. ``busy`` aktif sampai pesan akhir diambil lewat ``drain()``."""

    def __init__(self, progress_interval: float = 0.04) -> None:
        self._interval = progress_interval
        self._queue: queue.Queue[Message] | None = None
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._busy = False

    @property
    def busy(self) -> bool:
        return self._busy

    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, func: TaskFn) -> None:
        """Jalankan ``func(progress, cancel_event)`` di thread daemon baru."""
        if self._busy:
            raise RuntimeError("Masih ada proses yang berjalan")
        messages: queue.Queue[Message] = queue.Queue()
        cancel = threading.Event()
        thread = threading.Thread(target=self._run, args=(func, messages, cancel, self._interval),
                                  name="pekerja-kompresi", daemon=True)
        self._queue, self._cancel, self._thread, self._busy = messages, cancel, thread, True
        thread.start()

    def cancel(self) -> None:
        self._cancel.set()

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def drain(self) -> list[Message]:
        """Ambil semua pesan yang tersedia (tidak memblokir). Pesan progres beruntun dilebur jadi satu."""
        if self._queue is None:
            return []
        messages: list[Message] = []
        while True:
            try:
                message = self._queue.get_nowait()
            except queue.Empty:
                break
            if message.kind == PROGRESS and messages and messages[-1].kind == PROGRESS:
                messages[-1] = message
            else:
                messages.append(message)
            if message.kind in TERMINAL:
                self._busy = False
        return messages

    @staticmethod
    def _run(func: TaskFn, out: "queue.Queue[Message]", cancel: threading.Event, interval: float) -> None:
        last = 0.0

        def progress(done: int, total: int) -> None:
            nonlocal last
            now = time.monotonic()
            if done >= total or now - last >= interval:  # pesan pertama & terakhir selalu lolos
                last = now
                out.put(Message(PROGRESS, (done, total)))

        try:
            result = func(progress, cancel)
        except OperationCancelled:
            out.put(Message(CANCELLED))
        except Exception as exc:  # noqa: BLE001 - semua galat dilaporkan ke thread utama
            if not isinstance(exc, KNOWN_ERRORS):
                traceback.print_exc()  # galat tak terduga: detail teknis hanya ke stderr, bukan ke dialog
            out.put(Message(ERROR, exc))
        else:
            out.put(Message(RESULT, result))
