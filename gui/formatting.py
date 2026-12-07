"""Pemformatan teks untuk GUI (ukuran, rasio, durasi, ringkasan hasil, pesan error).

Modul ini murni logika string: tidak mengimpor tkinter sehingga mudah diuji tanpa display.
Semua teks ditujukan untuk pengguna akhir dan berbahasa Indonesia.
"""
from __future__ import annotations

import errno
import math
import os
from typing import Iterable, Sequence

from core.archiver import ArchiveError
from core.compressor import (
    Algorithm,
    BenchmarkResult,
    CompressionResult,
    DecompressionResult,
    IntegrityError,
    OperationCancelled,
)

__all__ = [
    "ALGORITHM_LABELS", "BENCHMARK_COLUMNS", "InputError", "KNOWN_ERRORS", "algorithm_label",
    "benchmark_rows", "benchmark_summary", "compression_summary", "decompression_summary",
    "describe_error", "format_duration", "format_percent", "format_progress", "format_ratio",
    "format_savings", "format_size", "format_size_full", "suggest_output_path",
]

DASH = "—"
MAX_DETAIL = 300

ALGORITHM_LABELS = {
    Algorithm.RLE: "RLE (PackBits)",
    Algorithm.HUFFMAN: "Huffman",
    Algorithm.LZ77: "LZ77",
}

_UNITS = ("B", "KB", "MB", "GB", "TB")


class InputError(Exception):
    """Isian pengguna tidak lengkap/tidak valid; pesannya sudah siap ditampilkan apa adanya."""


# ------------------------------------------------------------------------- angka
def _decimal(value: float, digits: int) -> str:
    """Format dengan koma desimal (konvensi Indonesia), tanpa bergantung pada locale."""
    return f"{value:.{digits}f}".replace(".", ",")


def _thousands(value: int) -> str:
    return f"{value:,}".replace(",", ".")


def format_size(size: int) -> str:
    """``1536`` -> ``"1,50 KB"``; di bawah 1 KB ditulis dalam byte."""
    if size < 0:
        raise ValueError("ukuran tidak boleh negatif")
    if size < 1024:
        return f"{size} B"
    value = float(size)
    unit = 0
    last = len(_UNITS) - 1
    while value >= 1024 and unit < last:
        value /= 1024
        unit += 1
    if round(value, 2) >= 1024 and unit < last:  # mis. 1023,999 KB dibulatkan menjadi 1024,00
        value /= 1024
        unit += 1
    return f"{_decimal(value, 2)} {_UNITS[unit]}"


def format_size_full(size: int) -> str:
    """Ukuran ringkas + jumlah byte persis, mis. ``"1,50 KB (1.536 byte)"``."""
    if size < 1024:
        return f"{size} byte"
    return f"{format_size(size)} ({_thousands(size)} byte)"


def format_percent(value: float, digits: int = 1, *, sign: bool = True) -> str:
    return _decimal(value, digits) + ("%" if sign else "")


def format_ratio(compressed: int, original: int, *, sign: bool = True) -> str:
    """Ukuran hasil sebagai persen dari ukuran asli; ``—`` bila data asli kosong."""
    if original <= 0:
        return DASH
    return format_percent(compressed * 100 / original, sign=sign)


def format_savings(compressed: int, original: int) -> str:
    if original <= 0:
        return DASH
    saved = (original - compressed) * 100 / original
    if saved >= 0:
        return f"Hemat {format_percent(saved)}"
    return f"Membesar {format_percent(-saved)}"


def format_duration(seconds: float) -> str:
    seconds = max(0.0, seconds)
    if seconds < 1:
        return f"{seconds * 1000:.0f} ms"
    if seconds < 60:
        return f"{_decimal(seconds, 2)} dtk"
    total = int(round(seconds))
    minutes, secs = divmod(total, 60)
    if minutes < 60:
        return f"{minutes} mnt {secs:02d} dtk"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} jam {minutes:02d} mnt {secs:02d} dtk"


def format_progress(done: int, total: int) -> str:
    if total <= 0:
        return "Memproses…"
    percent = min(100, math.floor(done * 100 / total))
    return f"{format_size(done)} / {format_size(total)} ({percent}%)"


def algorithm_label(algorithm: Algorithm | str | int) -> str:
    return ALGORITHM_LABELS[Algorithm.parse(algorithm)]


def suggest_output_path(source: str, algorithm: Algorithm | str | int) -> str:
    """Saran berkas tujuan: di sebelah sumber, ``<nama sumber><.rle|.huff|.kres>``."""
    text = source.strip()
    if not text:
        return ""
    absolute = os.path.abspath(text)
    name = os.path.basename(absolute) or "output"
    return os.path.join(os.path.dirname(absolute), name + Algorithm.parse(algorithm).extension)


# --------------------------------------------------------------------- ringkasan
Rows = list[tuple[str, str]]


def _short_list(names: Sequence[str], limit: int = 5) -> str:
    shown = ", ".join(names[:limit])
    rest = len(names) - limit
    return f"{shown}, dan {rest} lainnya" if rest > 0 else shown


def compression_summary(result: CompressionResult) -> Rows:
    rows: Rows = [
        ("Jenis sumber", "Folder (diarsipkan)" if result.is_folder else "Berkas"),
        ("Algoritma", algorithm_label(result.algorithm)),
        ("Lokasi hasil", str(result.output_path) if result.output_path else "(di memori)"),
        ("Ukuran arsip folder" if result.is_folder else "Ukuran asli", format_size_full(result.original_size)),
        ("Ukuran terkompresi", format_size_full(result.compressed_size)),
        ("Rasio", format_ratio(result.compressed_size, result.original_size) + " dari ukuran asli"
         if result.original_size else DASH),
        ("Penghematan", format_savings(result.compressed_size, result.original_size)),
        ("Waktu proses", format_duration(result.elapsed)),
        ("Jumlah chunk", _thousands(result.chunk_count)),
        ("Chunk stored (tanpa kompresi)", _thousands(result.stored_chunks)),
    ]
    if result.skipped:
        rows.append(("Dilewati (symlink/junction)", f"{len(result.skipped)} item: {_short_list(result.skipped)}"))
    rows.append(("SHA-256 data asli", result.sha256))
    return rows


def decompression_summary(result: DecompressionResult) -> Rows:
    return [
        ("Lokasi hasil", str(result.output_path) if result.output_path else "(di memori)"),
        ("Jenis hasil", "Folder" if result.is_folder else "Berkas"),
        ("Algoritma", algorithm_label(result.algorithm)),
        ("Verifikasi integritas", "LULUS: SHA-256 cocok dengan data asli"),
        ("Ukuran terkompresi", format_size_full(result.compressed_size)),
        ("Ukuran pulih", format_size_full(result.original_size)),
        ("Waktu proses", format_duration(result.elapsed)),
        ("SHA-256", result.sha256),
    ]


BENCHMARK_COLUMNS = (
    "Algoritma", "Ukuran Asli", "Ukuran Hasil", "Rasio (%)", "Waktu Kompres", "Waktu Dekompres", "Status Lossless",
)


def benchmark_rows(results: Iterable[BenchmarkResult]) -> list[tuple[str, ...]]:
    return [
        (
            algorithm_label(r.algorithm),
            format_size(r.original_size),
            format_size(r.compressed_size),
            format_ratio(r.compressed_size, r.original_size, sign=False),
            format_duration(r.encode_seconds),
            format_duration(r.decode_seconds),
            "Lossless ✓" if r.lossless else "GAGAL ✗",
        )
        for r in results
    ]


def benchmark_summary(results: Sequence[BenchmarkResult]) -> str:
    if not results:
        return ""
    if not all(r.lossless for r in results):
        return "PERINGATAN: ada algoritma yang tidak lossless pada data ini."
    parts: list[str] = []
    if results[0].original_size:
        best = min(results, key=lambda r: r.compressed_size)
        parts.append(f"Hasil terkecil: {algorithm_label(best.algorithm)} "
                     f"({format_ratio(best.compressed_size, best.original_size)})")
    fastest = min(results, key=lambda r: r.encode_seconds)
    parts.append(f"Kompresi tercepat: {algorithm_label(fastest.algorithm)} ({format_duration(fastest.encode_seconds)})")
    return " · ".join(parts)


# ------------------------------------------------------------------------- error
KNOWN_ERRORS = (ValueError, OSError, IntegrityError, InputError, MemoryError, OperationCancelled)


def _detail(exc: BaseException) -> str:
    text = " ".join(str(exc).split())
    return text if len(text) <= MAX_DETAIL else text[:MAX_DETAIL] + "…"


def describe_error(exc: BaseException) -> tuple[str, str]:
    """Petakan exception ke ``(judul, pesan)`` berbahasa Indonesia, tanpa traceback."""
    if isinstance(exc, OperationCancelled):
        return ("Dibatalkan", "Proses dibatalkan oleh pengguna. Berkas atau folder sementara sudah dibersihkan "
                              "dan tujuan yang sudah ada tidak diubah.")
    if isinstance(exc, InputError):
        return ("Isian belum lengkap", _detail(exc))
    if isinstance(exc, IntegrityError):
        return ("Berkas korup",
                "Verifikasi SHA-256 gagal: isi berkas rusak atau telah diubah setelah dikompres. "
                "Tidak ada hasil yang disimpan.")
    if isinstance(exc, ArchiveError):
        hint = ""
        if "symlink" in str(exc).lower():
            hint = " Pilih kebijakan symlink “Lewati” bila folder memang berisi symlink/junction."
        return ("Arsip folder ditolak",
                f"Isi arsip folder tidak valid atau tidak aman untuk diekstrak: {_detail(exc)}.{hint}")
    if isinstance(exc, ValueError):
        return ("Format tidak valid",
                f"Berkas bukan kontainer yang valid (rusak, terpotong, atau bukan hasil aplikasi ini), "
                f"atau pengaturan tidak sesuai: {_detail(exc)}")
    if isinstance(exc, FileExistsError):
        return ("Tujuan sudah ada",
                f"{_detail(exc)}. Aktifkan opsi “Timpa jika sudah ada (overwrite)” untuk menggantinya, "
                f"atau pilih tujuan lain.")
    if isinstance(exc, PermissionError):
        target = f" ({exc.filename})" if getattr(exc, "filename", None) else ""
        return ("Akses ditolak",
                f"Akses ditolak atau berkas sedang digunakan aplikasi lain{target}. "
                f"Tutup aplikasi yang memakainya, atau periksa izin akses, lalu coba lagi.")
    if isinstance(exc, FileNotFoundError):
        target = f": {exc.filename}" if getattr(exc, "filename", None) else f": {_detail(exc)}"
        return ("Tidak ditemukan", f"Berkas atau folder tidak ditemukan{target}")
    if isinstance(exc, IsADirectoryError):
        return ("Tujuan berupa folder", f"Tujuan adalah folder, bukan berkas: {_detail(exc)}")
    if isinstance(exc, NotADirectoryError):
        return ("Bukan folder", f"Path yang dipilih bukan folder: {_detail(exc)}")
    if isinstance(exc, OSError):
        if exc.errno == errno.ENOSPC:
            return ("Disk penuh", "Ruang penyimpanan tidak cukup untuk menulis hasil. Kosongkan ruang lalu coba lagi.")
        reason = exc.strerror or _detail(exc)
        target = f" ({exc.filename})" if getattr(exc, "filename", None) else ""
        return ("Kesalahan berkas", f"Operasi berkas gagal: {reason}{target}")
    if isinstance(exc, MemoryError):
        return ("Memori tidak cukup", "Memori tidak cukup untuk memproses data ini. Coba berkas yang lebih kecil.")
    return ("Kesalahan tak terduga", f"Terjadi kesalahan tak terduga ({type(exc).__name__}): {_detail(exc)}")
