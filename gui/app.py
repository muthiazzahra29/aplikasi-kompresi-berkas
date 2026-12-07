"""Jendela utama Tkinter: notebook tiga tab, bilah progres bersama, dan siklus hidup pekerja.

Aturan thread: hanya thread utama yang menyentuh widget. Pekerjaan berat berjalan di thread pekerja
(``gui.worker.TaskRunner``) dan hasilnya dikirim lewat ``queue.Queue``; ``root.after`` mengambilnya
secara berkala (polling) di thread utama.
"""
from __future__ import annotations

import time
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk
from typing import Any, Callable

from . import worker
from .formatting import describe_error, format_progress
from .tabs import BenchmarkTab, CompressTab, DecompressTab, tree_row_height
from .widgets import PAD, Dialogs

APP_TITLE = "Aplikasi Kompresi Berkas"

OnResult = Callable[[Any], None]
OnStop = Callable[[str, "BaseException | None"], None]


class App:
    POLL_MS = 50
    SHUTDOWN_WAIT = 10.0  # detik menunggu pekerja berhenti setelah pembatalan saat jendela ditutup

    def __init__(self, root: tk.Tk, dialogs: Dialogs | None = None, runner: worker.TaskRunner | None = None) -> None:
        self.root = root
        self.dialogs = dialogs if dialogs is not None else Dialogs(root)
        self.runner = runner if runner is not None else worker.TaskRunner()
        self._label = ""
        self._on_result: OnResult | None = None
        self._on_stop: OnStop | None = None
        self._cancelling = False
        self._closing = False
        self._poll_id: str | None = None
        self._wait_id: str | None = None
        self._deadline = 0.0
        self.destroyed = False

        root.title(APP_TITLE)
        root.minsize(760, 640)
        root.geometry("860x700")
        self._setup_style()
        self._build()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._poll_id = root.after(self.POLL_MS, self._poll)

    # ------------------------------------------------------------------ tampilan
    def _setup_style(self) -> None:
        style = ttk.Style(self.root)
        themes = style.theme_names()
        for preferred in ("vista", "clam"):
            if preferred in themes:
                style.theme_use(preferred)
                # theme_use menjadwalkan <<ThemeChanged>> saat idle; jalankan sekarang agar tidak tertinggal
                # (dan memicu galat Tcl "application has been destroyed") bila jendela segera ditutup.
                self.root.update_idletasks()
                break
        families = set(tkfont.families(self.root))
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
            font = tkfont.nametofont(name)
            font.configure(size=10, **({"family": "Segoe UI"} if "Segoe UI" in families else {}))
        bold = tkfont.nametofont("TkDefaultFont").copy()
        bold.configure(weight="bold")
        self._bold_font = bold  # referensi disimpan agar font tidak dibuang oleh GC
        style.configure("Accent.TButton", font=bold, padding=(18, 6))
        style.configure("TNotebook.Tab", padding=(16, 6))
        style.configure("Treeview", rowheight=tree_row_height(self.root))
        style.configure("Treeview.Heading", font=bold)

    def _build(self) -> None:
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)
        self.notebook = ttk.Notebook(self.root)
        self.notebook.grid(row=0, column=0, sticky="nsew", padx=PAD, pady=(PAD, 0))
        self.compress_tab = CompressTab(self.notebook, self)
        self.decompress_tab = DecompressTab(self.notebook, self)
        self.benchmark_tab = BenchmarkTab(self.notebook, self)
        self.tabs = (self.compress_tab, self.decompress_tab, self.benchmark_tab)
        for tab in self.tabs:
            self.notebook.add(tab, text=tab.title)

        bar = ttk.Frame(self.root, padding=(PAD, PAD))
        bar.grid(row=1, column=0, sticky="ew")
        bar.columnconfigure(0, weight=1)
        self.progress = ttk.Progressbar(bar, mode="determinate", maximum=1, value=0)
        self.progress.grid(row=0, column=0, sticky="ew")
        self.cancel_button = ttk.Button(bar, text="Batal", command=self.cancel, state="disabled")
        self.cancel_button.grid(row=0, column=1, padx=(PAD, 0))
        self.status_var = tk.StringVar(value="Siap.")
        ttk.Label(bar, textvariable=self.status_var, wraplength=780, justify="left").grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(4, 0))

    # ---------------------------------------------------------------------- status
    @property
    def busy(self) -> bool:
        return self.runner.busy

    def set_status(self, text: str) -> None:
        self.status_var.set(text)

    def refresh_controls(self) -> None:
        for tab in self.tabs:
            tab.refresh_state()
        self.cancel_button.state(["!disabled"] if self.busy and not self._cancelling else ["disabled"])

    # ----------------------------------------------------------------------- tugas
    def run_task(self, label: str, func: worker.TaskFn, on_result: OnResult, on_stop: OnStop | None = None,
                 *, indeterminate: bool = False) -> None:
        """Mulai ``func(progress, cancel_event)`` di thread pekerja; hasilnya diterima di thread utama."""
        if self.busy:
            raise RuntimeError("Masih ada proses yang berjalan")
        self._label, self._on_result, self._on_stop, self._cancelling = label, on_result, on_stop, False
        self.progress.stop()
        if indeterminate:
            self.progress.configure(mode="indeterminate")
            self.progress.start(15)
        else:
            self.progress.configure(mode="determinate", maximum=1, value=0)
        self.set_status(label)
        self.runner.start(func)
        self.refresh_controls()

    def cancel(self) -> None:
        if self.busy and not self._cancelling:
            self._cancelling = True
            self.runner.cancel()
            self.set_status("Membatalkan… menunggu proses berhenti dan membersihkan berkas sementara.")
            self.refresh_controls()

    def _poll(self) -> None:
        self._poll_id = None
        try:
            for message in self.runner.drain():
                self._handle(message)
        except tk.TclError:
            if not self._closing:  # TclError wajar hanya saat jendela sedang ditutup
                raise
        finally:
            if not self._closing and not self.destroyed:
                self._poll_id = self.root.after(self.POLL_MS, self._poll)

    def _handle(self, message: worker.Message) -> None:
        if message.kind == worker.PROGRESS:
            done, total = message.payload
            self.progress.configure(maximum=max(total, 1), value=min(done, max(total, 1)))
            self.set_status(f"{self._label} {format_progress(done, total)}")
            return
        # pesan akhir: kembalikan UI ke keadaan siap SEBELUM memanggil handler (handler boleh memulai tugas baru)
        on_result, on_stop = self._on_result, self._on_stop
        self._on_result = self._on_stop = None
        self._cancelling = False
        self.progress.stop()
        self.progress.configure(mode="determinate")
        self.refresh_controls()
        if message.kind == worker.RESULT:
            self.progress.configure(maximum=1, value=1)
            self.set_status("Selesai.")
            if on_result is not None:
                on_result(message.payload)
            return
        self.progress.configure(maximum=1, value=0)
        if message.kind == worker.CANCELLED:
            self.set_status("Dibatalkan oleh pengguna.")
            if on_stop is not None:
                on_stop("cancelled", None)
            return
        exc = message.payload
        title, text = describe_error(exc)
        self.set_status(f"Gagal: {title}.")
        if on_stop is not None:
            on_stop("error", exc)
        self.dialogs.show_error(title, text)

    # ------------------------------------------------------------------- penutupan
    def on_close(self) -> None:
        """Tangani penutupan jendela: bila proses berjalan, minta konfirmasi lalu batalkan dengan bersih."""
        if self._closing or self.destroyed:
            return
        if not self.busy:
            self._closing = True
            self._finalize()
            return
        if not self.dialogs.ask_yes_no(
                "Keluar dari aplikasi",
                "Proses masih berjalan. Batalkan proses dan keluar?\n\nBerkas sementara akan dibersihkan."):
            return
        self._closing = True
        self._cancel_poll()
        self.runner.cancel()
        self.set_status("Menutup… menunggu proses berhenti.")
        self._deadline = time.monotonic() + self.SHUTDOWN_WAIT
        self._wait_shutdown()

    def _wait_shutdown(self) -> None:
        self._wait_id = None
        if not self.runner.is_alive() or time.monotonic() >= self._deadline:
            self._finalize()
            return
        self._wait_id = self.root.after(30, self._wait_shutdown)

    def _cancel_poll(self) -> None:
        for attr in ("_poll_id", "_wait_id"):
            after_id = getattr(self, attr)
            if after_id is not None:
                try:
                    self.root.after_cancel(after_id)
                except tk.TclError:
                    pass
                setattr(self, attr, None)

    def _finalize(self) -> None:
        self._cancel_poll()
        self.destroyed = True
        try:
            self.root.update_idletasks()  # selesaikan callback idle ttk agar tidak error setelah destroy
            self.root.destroy()
        except tk.TclError:
            pass


def run() -> int:
    """Buat jendela dan jalankan ``mainloop``; mengembalikan kode keluar."""
    root = tk.Tk()
    App(root)
    root.mainloop()
    return 0
