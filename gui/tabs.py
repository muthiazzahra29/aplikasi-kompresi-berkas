"""Tiga tab aplikasi: Kompresi, Dekompresi, dan Benchmark.

Tab hanya mengurus widget dan isian; pekerjaan berat dijalankan lewat ``app.run_task`` (thread
pekerja), dan hasilnya diterima kembali di thread utama.
"""
from __future__ import annotations

import os
import threading
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk
from typing import TYPE_CHECKING

from core.compressor import Algorithm, BenchmarkResult, CompressionResult, DecompressionResult

from . import tasks
from .formatting import (
    ALGORITHM_LABELS,
    BENCHMARK_COLUMNS,
    InputError,
    benchmark_rows,
    benchmark_summary,
    compression_summary,
    decompression_summary,
    describe_error,
    format_savings,
    format_size,
    suggest_output_path,
)
from .widgets import MUTED, PAD, ResultPanel, path_row

if TYPE_CHECKING:  # pragma: no cover
    from .app import App

CONTAINER_FILETYPES = (("Kontainer kompresi (.rle, .huff, .kres)", "*.rle *.huff *.kres"), ("Semua berkas", "*.*"))


def _enable(widget: ttk.Widget, enabled: bool) -> None:
    widget.state(["!disabled"] if enabled else ["disabled"])


class _Tab(ttk.Frame):
    title = ""

    def __init__(self, master: tk.Misc, app: "App") -> None:
        super().__init__(master, padding=12)
        self.app = app
        self.columnconfigure(0, weight=1)

    def refresh_state(self) -> None:  # diimplementasikan tiap tab
        raise NotImplementedError

    def _fail_input(self, exc: Exception) -> None:
        title, message = describe_error(exc)
        self.app.dialogs.show_error(title, message)

    @staticmethod
    def _kind_text(path: str) -> str:
        path = path.strip()
        if not path:
            return "Belum dipilih"
        if os.path.isdir(path):
            return "Folder"
        if os.path.isfile(path):
            return "Berkas"
        return "Tidak ditemukan"


# ------------------------------------------------------------------------ kompresi
class CompressTab(_Tab):
    title = "Kompresi"

    def __init__(self, master: tk.Misc, app: "App") -> None:
        super().__init__(master, app)
        self.source_var = tk.StringVar()
        self.output_var = tk.StringVar()
        self.algo_var = tk.StringVar(value=Algorithm.LZ77.name)
        self.overwrite_var = tk.BooleanVar(value=False)
        self.symlink_var = tk.StringVar(value="reject")
        self.kind_var = tk.StringVar(value=self._kind_text(""))
        self._last_suggestion = ""

        source = ttk.LabelFrame(self, text="1. Sumber", padding=PAD)
        source.grid(row=0, column=0, sticky="ew")
        source.columnconfigure(1, weight=1)
        self.source_entry = path_row(source, 0, "Path sumber:", self.source_var)
        self.pick_file = ttk.Button(source, text="Pilih Berkas…", command=self.choose_file)
        self.pick_file.grid(row=0, column=2, padx=(PAD, 0))
        self.pick_folder = ttk.Button(source, text="Pilih Folder…", command=self.choose_folder)
        self.pick_folder.grid(row=0, column=3, padx=(PAD, 0))
        ttk.Label(source, text="Jenis sumber:").grid(row=1, column=0, sticky="w", padx=(0, PAD))
        ttk.Label(source, textvariable=self.kind_var, foreground=MUTED).grid(row=1, column=1, sticky="w")

        options = ttk.LabelFrame(self, text="2. Pengaturan", padding=PAD)
        options.grid(row=1, column=0, sticky="ew", pady=(PAD, 0))
        options.columnconfigure(1, weight=1)
        ttk.Label(options, text="Algoritma:").grid(row=0, column=0, sticky="w", padx=(0, PAD), pady=4)
        algos = ttk.Frame(options)
        algos.grid(row=0, column=1, columnspan=3, sticky="w")
        self.algo_buttons: list[ttk.Radiobutton] = []
        for algo in Algorithm:
            button = ttk.Radiobutton(algos, text=f"{ALGORITHM_LABELS[algo]} ({algo.extension})",
                                     variable=self.algo_var, value=algo.name)
            button.pack(side="left", padx=(0, 16))
            self.algo_buttons.append(button)
        self.output_entry = path_row(options, 1, "Berkas tujuan:", self.output_var)
        self.pick_output = ttk.Button(options, text="Simpan sebagai…", command=self.choose_output)
        self.pick_output.grid(row=1, column=2, padx=(PAD, 0))
        self.overwrite_check = ttk.Checkbutton(options, text="Timpa jika sudah ada (overwrite)",
                                               variable=self.overwrite_var)
        self.overwrite_check.grid(row=2, column=1, columnspan=3, sticky="w", pady=(4, 0))
        ttk.Label(options, text="Symlink (folder):").grid(row=3, column=0, sticky="w", padx=(0, PAD), pady=4)
        links = ttk.Frame(options)
        links.grid(row=3, column=1, columnspan=3, sticky="w")
        self.symlink_buttons = [
            ttk.Radiobutton(links, text="Tolak (hentikan bila ada)", variable=self.symlink_var, value="reject"),
            ttk.Radiobutton(links, text="Lewati (abaikan dan laporkan)", variable=self.symlink_var, value="skip"),
        ]
        for button in self.symlink_buttons:
            button.pack(side="left", padx=(0, 16))

        actions = ttk.Frame(self)
        actions.grid(row=2, column=0, sticky="w", pady=PAD)
        self.start_button = ttk.Button(actions, text="Mulai Kompresi", style="Accent.TButton", command=self.start)
        self.start_button.pack(side="left")

        self.result = ResultPanel(self, "Ringkasan hasil kompresi")
        self.result.grid(row=3, column=0, sticky="nsew")
        self.rowconfigure(3, weight=1)

        self.algo_var.trace_add("write", lambda *_: self._refresh_suggestion())
        for sequence in ("<Return>", "<FocusOut>"):
            self.source_entry.bind(sequence, lambda _e: self._source_changed())
        self.refresh_state()

    @property
    def algorithm(self) -> Algorithm:
        return Algorithm[self.algo_var.get()]

    # -- sumber & tujuan
    def choose_file(self) -> None:
        path = self.app.dialogs.ask_open_file("Pilih berkas untuk dikompres")
        if path:
            self.set_source(path)

    def choose_folder(self) -> None:
        path = self.app.dialogs.ask_directory("Pilih folder untuk dikompres")
        if path:
            self.set_source(path)

    def set_source(self, path: str) -> None:
        self.source_var.set(os.path.normpath(path))
        self._source_changed()

    def _source_changed(self) -> None:
        self.kind_var.set(self._kind_text(self.source_var.get()))
        self._refresh_suggestion()
        self.refresh_state()

    def _refresh_suggestion(self) -> None:
        """Perbarui saran nama tujuan, kecuali pengguna sudah mengubahnya sendiri."""
        suggestion = suggest_output_path(self.source_var.get(), self.algorithm)
        if self.output_var.get().strip() in ("", self._last_suggestion):
            self.output_var.set(suggestion)
        self._last_suggestion = suggestion

    def choose_output(self) -> None:
        current = self.output_var.get().strip()
        path = self.app.dialogs.ask_save_file(
            "Simpan hasil kompresi sebagai", initialfile=os.path.basename(current),
            initialdir=os.path.dirname(current) or None)
        if path:
            self.output_var.set(os.path.normpath(path))

    # -- aksi
    def build_request(self) -> tasks.CompressRequest:
        return tasks.CompressRequest(
            source=self.source_var.get(), algorithm=self.algorithm, output=self.output_var.get(),
            overwrite=self.overwrite_var.get(), symlinks=self.symlink_var.get())

    def start(self) -> None:
        request = self.build_request()
        try:
            tasks.validate_compress_request(request)
        except InputError as exc:
            self._fail_input(exc)
            return
        self.result.clear("Sedang memproses…")
        self.app.run_task("Mengompresi…", lambda progress, cancel: tasks.run_compress(request, progress, cancel),
                          self._on_result, self._on_stop)

    def _on_result(self, result: CompressionResult) -> None:
        self.result.set_rows(compression_summary(result))
        self.app.set_status(f"Kompresi selesai — {format_savings(result.compressed_size, result.original_size)}.")

    def _on_stop(self, kind: str, exc: BaseException | None) -> None:
        self.result.clear("Dibatalkan." if exc is None else f"Gagal: {describe_error(exc)[0]}.", error=exc is not None)

    def refresh_state(self) -> None:
        idle = not self.app.busy
        for widget in (self.source_entry, self.pick_file, self.pick_folder, self.output_entry, self.pick_output,
                       self.overwrite_check, self.start_button, *self.algo_buttons):
            _enable(widget, idle)
        is_folder = os.path.isdir(self.source_var.get().strip())
        for button in self.symlink_buttons:
            _enable(button, idle and is_folder)


# ---------------------------------------------------------------------- dekompresi
class DecompressTab(_Tab):
    title = "Dekompresi"

    def __init__(self, master: tk.Misc, app: "App") -> None:
        super().__init__(master, app)
        self.source_var = tk.StringVar()
        self.dest_var = tk.StringVar()
        self.overwrite_var = tk.BooleanVar(value=False)
        self.preview: tasks.HeaderPreview | None = None
        self._last_default_dest = ""

        source = ttk.LabelFrame(self, text="1. Berkas kompresi", padding=PAD)
        source.grid(row=0, column=0, sticky="ew")
        source.columnconfigure(1, weight=1)
        self.source_entry = path_row(source, 0, "Berkas:", self.source_var)
        self.pick_source = ttk.Button(source, text="Pilih Berkas…", command=self.choose_source)
        self.pick_source.grid(row=0, column=2, padx=(PAD, 0))

        self.info = ResultPanel(self, "Info kontainer (dibaca dari header)", "Pilih berkas .rle / .huff / .kres.")
        self.info.grid(row=1, column=0, sticky="ew", pady=(PAD, 0))

        options = ttk.LabelFrame(self, text="2. Tujuan", padding=PAD)
        options.grid(row=2, column=0, sticky="ew", pady=(PAD, 0))
        options.columnconfigure(1, weight=1)
        self.dest_entry = path_row(options, 0, "Folder tujuan:", self.dest_var)
        self.pick_dest = ttk.Button(options, text="Pilih Folder…", command=self.choose_dest)
        self.pick_dest.grid(row=0, column=2, padx=(PAD, 0))
        self.overwrite_check = ttk.Checkbutton(options, text="Timpa jika sudah ada (overwrite)",
                                               variable=self.overwrite_var)
        self.overwrite_check.grid(row=1, column=1, columnspan=2, sticky="w", pady=(4, 0))

        actions = ttk.Frame(self)
        actions.grid(row=3, column=0, sticky="w", pady=PAD)
        self.start_button = ttk.Button(actions, text="Mulai Dekompresi", style="Accent.TButton", command=self.start)
        self.start_button.pack(side="left")

        self.result = ResultPanel(self, "Ringkasan hasil dekompresi")
        self.result.grid(row=4, column=0, sticky="nsew")
        self.rowconfigure(4, weight=1)

        self.dest_var.trace_add("write", lambda *_: self._render_preview())
        for sequence in ("<Return>", "<FocusOut>"):
            self.source_entry.bind(sequence, lambda _e: self._source_changed())
        self.refresh_state()

    def choose_source(self) -> None:
        path = self.app.dialogs.ask_open_file("Pilih berkas kompresi", CONTAINER_FILETYPES)
        if path:
            self.set_source(path)

    def choose_dest(self) -> None:
        path = self.app.dialogs.ask_directory("Pilih folder tujuan hasil dekompresi",
                                              initialdir=self.dest_var.get().strip() or None)
        if path:
            self.dest_var.set(os.path.normpath(path))

    def set_source(self, path: str) -> None:
        self.source_var.set(os.path.normpath(path))
        self._source_changed()

    def _source_changed(self) -> None:
        path = self.source_var.get().strip()
        default_dest = os.path.dirname(os.path.abspath(path)) if path else ""
        if self.dest_var.get().strip() in ("", self._last_default_dest):
            self.dest_var.set(default_dest)
        self._last_default_dest = default_dest
        self._load_preview()

    def _load_preview(self) -> None:
        path = self.source_var.get().strip()
        self.preview = None
        if not path:
            self.info.clear()
            return
        try:
            self.preview = tasks.read_header_preview(path)
        except (ValueError, OSError) as exc:
            self.info.clear(describe_error(exc)[1], error=True)
            return
        self._render_preview()

    def _render_preview(self) -> None:
        if self.preview is not None:
            self.info.set_rows(tasks.preview_rows(self.preview, self.dest_var.get()))

    def build_request(self) -> tasks.DecompressRequest:
        return tasks.DecompressRequest(source=self.source_var.get(), dest_dir=self.dest_var.get(),
                                       overwrite=self.overwrite_var.get())

    def start(self) -> None:
        request = self.build_request()
        try:
            tasks.validate_decompress_request(request)
        except InputError as exc:
            self._fail_input(exc)
            return
        self.result.clear("Sedang memproses…")
        self.app.run_task("Mendekompresi…", lambda progress, cancel: tasks.run_decompress(request, progress, cancel),
                          self._on_result, self._on_stop)

    def _on_result(self, result: DecompressionResult) -> None:
        self.result.set_rows(decompression_summary(result))
        self.app.set_status("Dekompresi selesai — integritas SHA-256 terverifikasi.")

    def _on_stop(self, kind: str, exc: BaseException | None) -> None:
        self.result.clear("Dibatalkan." if exc is None else f"Gagal: {describe_error(exc)[0]}.", error=exc is not None)

    def refresh_state(self) -> None:
        idle = not self.app.busy
        for widget in (self.source_entry, self.pick_source, self.dest_entry, self.pick_dest,
                       self.overwrite_check, self.start_button):
            _enable(widget, idle)


# ------------------------------------------------------------------------ benchmark
class BenchmarkTab(_Tab):
    title = "Benchmark"

    def __init__(self, master: tk.Misc, app: "App") -> None:
        super().__init__(master, app)
        self.source_var = tk.StringVar()
        self.kind_var = tk.StringVar(value=self._kind_text(""))
        self.summary_var = tk.StringVar()

        source = ttk.LabelFrame(self, text="1. Data uji", padding=PAD)
        source.grid(row=0, column=0, sticky="ew")
        source.columnconfigure(1, weight=1)
        self.source_entry = path_row(source, 0, "Path sumber:", self.source_var)
        self.pick_file = ttk.Button(source, text="Pilih Berkas…", command=self.choose_file)
        self.pick_file.grid(row=0, column=2, padx=(PAD, 0))
        self.pick_folder = ttk.Button(source, text="Pilih Folder…", command=self.choose_folder)
        self.pick_folder.grid(row=0, column=3, padx=(PAD, 0))
        ttk.Label(source, text="Jenis sumber:").grid(row=1, column=0, sticky="w", padx=(0, PAD))
        ttk.Label(source, textvariable=self.kind_var, foreground=MUTED).grid(row=1, column=1, sticky="w")
        ttk.Label(
            source, foreground=MUTED, wraplength=700, justify="left",
            text=(f"Benchmark memuat seluruh data ke memori dan menjalankan ketiga algoritma (kompres + dekompres). "
                  f"Sumber di atas {format_size(tasks.BENCHMARK_CONFIRM_BYTES)} memerlukan konfirmasi."),
        ).grid(row=2, column=0, columnspan=4, sticky="w", pady=(4, 0))

        actions = ttk.Frame(self)
        actions.grid(row=1, column=0, sticky="w", pady=PAD)
        self.start_button = ttk.Button(actions, text="Jalankan Benchmark", style="Accent.TButton", command=self.start)
        self.start_button.pack(side="left")

        table = ttk.LabelFrame(self, text="Perbandingan algoritma", padding=PAD)
        table.grid(row=2, column=0, sticky="nsew")
        table.columnconfigure(0, weight=1)
        self.columns = tuple(f"c{i}" for i in range(len(BENCHMARK_COLUMNS)))
        self.tree = ttk.Treeview(table, columns=self.columns, show="headings", height=4, selectmode="browse")
        widths = (130, 100, 100, 80, 110, 120, 120)
        for index, (column, heading, width) in enumerate(zip(self.columns, BENCHMARK_COLUMNS, widths)):
            self.tree.heading(column, text=heading)
            self.tree.column(column, width=width, minwidth=60, anchor="w" if index == 0 else "e", stretch=True)
        self.tree.grid(row=0, column=0, sticky="nsew")
        ttk.Label(table, textvariable=self.summary_var, foreground=MUTED, wraplength=700, justify="left").grid(
            row=1, column=0, sticky="w", pady=(PAD, 0))
        self.rowconfigure(2, weight=1)

        for sequence in ("<Return>", "<FocusOut>"):
            self.source_entry.bind(sequence, lambda _e: self._source_changed())
        self.refresh_state()

    def choose_file(self) -> None:
        path = self.app.dialogs.ask_open_file("Pilih berkas uji benchmark")
        if path:
            self.set_source(path)

    def choose_folder(self) -> None:
        path = self.app.dialogs.ask_directory("Pilih folder uji benchmark")
        if path:
            self.set_source(path)

    def set_source(self, path: str) -> None:
        self.source_var.set(os.path.normpath(path))
        self._source_changed()

    def _source_changed(self) -> None:
        self.kind_var.set(self._kind_text(self.source_var.get()))

    def table_rows(self) -> list[tuple[str, ...]]:
        """Isi tabel saat ini sebagai string (dipakai pengujian)."""
        return [tuple(str(v) for v in self.tree.item(item, "values")) for item in self.tree.get_children()]

    def start(self) -> None:
        request = tasks.BenchmarkRequest(source=self.source_var.get())
        try:
            tasks.validate_benchmark_request(request)
        except InputError as exc:
            self._fail_input(exc)
            return
        path = request.source.strip()
        self._source_changed()
        if os.path.isdir(path):  # menghitung ukuran folder bisa lama: lakukan di thread pekerja
            self.app.run_task("Memeriksa ukuran folder…",
                              lambda progress, cancel: tasks.source_size_hint(path, cancel),
                              lambda hint: self._after_size_check(request, hint, is_folder=True),
                              self._on_stop, indeterminate=True)
        else:
            self._after_size_check(request, tasks.source_size_hint(path, threading.Event()), is_folder=False)

    def _after_size_check(self, request: tasks.BenchmarkRequest, hint: tuple[int, bool], *, is_folder: bool) -> None:
        size, exceeded = hint
        if exceeded:
            limit = format_size(tasks.BENCHMARK_CONFIRM_BYTES)
            head = (f"Ukuran folder lebih dari {limit}." if is_folder
                    else f"Ukuran berkas {format_size(size)} melebihi batas {limit}.")
            confirmed = self.app.dialogs.ask_yes_no(
                "Konfirmasi benchmark",
                f"{head}\n\n"
                "Benchmark memuat seluruh data ke memori dan menjalankan tiga algoritma Python murni "
                "(kompres + dekompres), sehingga dapat memakan waktu lama dan memori besar.\n\nLanjutkan?")
            if not confirmed:
                self.app.set_status("Benchmark dibatalkan oleh pengguna.")
                return
        self.tree.delete(*self.tree.get_children())
        self.summary_var.set("Sedang memproses…")
        self.app.run_task("Menjalankan benchmark…",
                          lambda progress, cancel: tasks.run_benchmark(request, progress, cancel),
                          self._on_result, self._on_stop)

    def _on_result(self, results: list[BenchmarkResult]) -> None:
        self.tree.delete(*self.tree.get_children())
        for row in benchmark_rows(results):
            self.tree.insert("", "end", values=row)
        self.summary_var.set(benchmark_summary(results))
        self.app.set_status("Benchmark selesai.")

    def _on_stop(self, kind: str, exc: BaseException | None) -> None:
        self.summary_var.set("Dibatalkan." if exc is None else f"Gagal: {describe_error(exc)[0]}.")

    def refresh_state(self) -> None:
        idle = not self.app.busy
        for widget in (self.source_entry, self.pick_file, self.pick_folder, self.start_button):
            _enable(widget, idle)


def tree_row_height(root: tk.Misc) -> int:
    """Tinggi baris Treeview yang mengikuti ukuran font (agar tidak terpotong di layar HiDPI)."""
    return tkfont.nametofont("TkDefaultFont").metrics("linespace") + 10
