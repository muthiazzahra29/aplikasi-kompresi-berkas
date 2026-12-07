"""Permintaan, validasi, dan eksekusi tugas GUI (tanpa Tk): kompres, dekompres, benchmark, pindai ukuran.

Fungsi ``run_*`` dipanggil di thread pekerja dan menerima ``progress(done, total)`` serta
``cancel_event``; validasi (``validate_*``) murah dan dipanggil di thread utama sebelum pekerja dimulai.
"""
from __future__ import annotations

import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from core import compressor
from core.compressor import Algorithm, BenchmarkResult, CompressionResult, DecompressionResult, OperationCancelled
from core.container import ContainerHeader

from .formatting import InputError, algorithm_label, format_size, format_size_full

ProgressFn = Callable[[int, int], None]

BENCHMARK_CONFIRM_BYTES = 25 * 1024 * 1024  # di atas ini, benchmark meminta konfirmasi (data dimuat ke memori)
SYMLINK_POLICIES = ("reject", "skip")


# --------------------------------------------------------------------- permintaan
@dataclass(frozen=True)
class CompressRequest:
    source: str
    algorithm: Algorithm
    output: str
    overwrite: bool = False
    symlinks: str = "reject"


@dataclass(frozen=True)
class DecompressRequest:
    source: str
    dest_dir: str
    overwrite: bool = False


@dataclass(frozen=True)
class BenchmarkRequest:
    source: str


# ---------------------------------------------------------------------- validasi
def is_inside(child: str | os.PathLike, parent: str | os.PathLike) -> bool:
    """True bila ``child`` berada di dalam (atau sama dengan) ``parent`` setelah path dinormalkan."""
    child_real = os.path.normcase(os.path.realpath(child))
    parent_real = os.path.normcase(os.path.realpath(parent))
    try:
        return os.path.commonpath([child_real, parent_real]) == parent_real
    except ValueError:  # beda drive
        return False


def validate_compress_request(request: CompressRequest) -> None:
    source = request.source.strip()
    if not source:
        raise InputError("Pilih berkas atau folder sumber terlebih dahulu.")
    if not os.path.exists(source):
        raise InputError(f"Sumber tidak ditemukan: {source}")
    if not os.path.isfile(source) and not os.path.isdir(source):
        raise InputError("Sumber harus berupa berkas biasa atau folder.")
    output = request.output.strip()
    if not output:
        raise InputError("Tentukan berkas tujuan hasil kompresi.")
    if request.symlinks not in SYMLINK_POLICIES:
        raise InputError("Kebijakan symlink tidak dikenal.")
    parent = os.path.dirname(os.path.abspath(output))
    if not os.path.isdir(output) and not os.path.isdir(parent):
        raise InputError(f"Folder tujuan tidak ditemukan: {parent}")
    if os.path.isdir(source) and is_inside(output, source):
        raise InputError("Berkas tujuan tidak boleh berada di dalam folder sumber. Pilih lokasi tujuan di luar folder tersebut.")


def validate_decompress_request(request: DecompressRequest) -> None:
    source = request.source.strip()
    if not source:
        raise InputError("Pilih berkas .rle / .huff / .kres terlebih dahulu.")
    if not os.path.isfile(source):
        raise InputError(f"Berkas kontainer tidak ditemukan: {source}")
    dest = request.dest_dir.strip()
    if not dest:
        raise InputError("Pilih folder tujuan hasil dekompresi.")
    if not os.path.isdir(dest):
        raise InputError(f"Folder tujuan tidak ditemukan: {dest}")


def validate_benchmark_request(request: BenchmarkRequest) -> None:
    source = request.source.strip()
    if not source:
        raise InputError("Pilih berkas atau folder uji terlebih dahulu.")
    if not os.path.isfile(source) and not os.path.isdir(source):
        raise InputError(f"Sumber tidak ditemukan atau bukan berkas/folder biasa: {source}")


# --------------------------------------------------------------------- eksekusi
def run_compress(request: CompressRequest, progress: ProgressFn, cancel: threading.Event) -> CompressionResult:
    return compressor.compress(
        request.source.strip(), request.algorithm, output=request.output.strip(), overwrite=request.overwrite,
        symlinks=request.symlinks, progress_callback=progress, cancel_event=cancel,
    )


def run_decompress(request: DecompressRequest, progress: ProgressFn, cancel: threading.Event) -> DecompressionResult:
    # ``output`` berupa folder yang sudah ada -> hasil ke <folder>/<nama asli> (berkas maupun folder).
    return compressor.decompress(
        request.source.strip(), output=request.dest_dir.strip(), overwrite=request.overwrite,
        progress_callback=progress, cancel_event=cancel,
    )


def run_benchmark(request: BenchmarkRequest, progress: ProgressFn, cancel: threading.Event) -> list[BenchmarkResult]:
    return compressor.benchmark(request.source.strip(), progress_callback=progress, cancel_event=cancel)


def folder_size(path: str | os.PathLike, cancel: threading.Event | None = None,
                stop_after: int | None = None) -> tuple[int, bool]:
    """Jumlah ukuran berkas di bawah ``path`` (symlink tidak diikuti), dihentikan dini bila melewati ``stop_after``.

    Mengembalikan ``(ukuran, terlampaui)``; bila ``terlampaui`` True, ukuran hanyalah batas bawah.
    """
    total = 0
    pending = [os.fspath(path)]
    while pending:
        current = pending.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    if cancel is not None and cancel.is_set():
                        raise OperationCancelled("Pemindaian dibatalkan")
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue  # entri yang hilang/terkunci tidak menggagalkan estimasi
                    if stop_after is not None and total > stop_after:
                        return total, True
        except OSError:
            continue
    return total, False


def source_size_hint(path: str, cancel: threading.Event, limit: int | None = None) -> tuple[int, bool]:
    """Ukuran sumber (berkas atau folder) untuk penjagaan benchmark; ``(ukuran, terlampaui)``.

    ``limit`` default ke ``BENCHMARK_CONFIRM_BYTES`` (dibaca saat dipanggil).
    """
    if limit is None:
        limit = BENCHMARK_CONFIRM_BYTES
    if os.path.isdir(path):
        return folder_size(path, cancel, stop_after=limit)
    size = os.path.getsize(path)
    return size, size > limit


# ---------------------------------------------------------------- pratinjau header
@dataclass(frozen=True)
class HeaderPreview:
    algorithm: Algorithm
    is_folder: bool
    name: str                 # nama asli (nama + ekstensi) dari header, bisa kosong
    original_size: int
    chunk_size: int
    chunk_count: int
    container_size: int       # ukuran berkas kontainer di disk

    @property
    def output_name(self) -> str:
        """Nama yang dipakai ``decompress`` di dalam folder tujuan."""
        return self.name or ("folder" if self.is_folder else "output")


def preview_rows(preview: HeaderPreview, dest_dir: str = "") -> list[tuple[str, str]]:
    """Baris tampilan untuk panel info kontainer; ``dest_dir`` kosong berarti tujuan belum dipilih."""
    where = os.path.join(dest_dir.strip(), preview.output_name) if dest_dir.strip() else "(pilih folder tujuan)"
    return [
        ("Algoritma", algorithm_label(preview.algorithm)),
        ("Jenis isi", "Folder (arsip)" if preview.is_folder else "Berkas"),
        ("Nama asli", preview.name or "(tidak tersimpan)"),
        ("Ukuran arsip folder" if preview.is_folder else "Ukuran asli", format_size_full(preview.original_size)),
        ("Ukuran kontainer", format_size_full(preview.container_size)),
        ("Chunk", f"{preview.chunk_count} × {format_size(preview.chunk_size)}"),
        ("Hasil akan ditulis ke", where),
    ]


def read_header_preview(path: str | os.PathLike) -> HeaderPreview:
    """Baca dan validasi HANYA header kontainer (puluhan byte); isi data tidak disentuh.

    ``ValueError`` bila bukan kontainer yang sah; ``OSError`` bila berkas tidak terbaca.
    """
    path = Path(os.fspath(path))
    if not path.is_file():
        raise FileNotFoundError(f"Berkas tidak ditemukan: {path}")
    with open(path, "rb") as handle:
        header = ContainerHeader.read(handle)
    return HeaderPreview(
        algorithm=header.algorithm,
        is_folder=header.is_archive,
        name=header.original_filename,
        original_size=header.original_size,
        chunk_size=header.chunk_size,
        chunk_count=header.chunk_count,
        container_size=path.stat().st_size,
    )
