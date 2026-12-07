from __future__ import annotations

import contextlib
import io
import os
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Callable, Iterable, Iterator

from . import archiver
from .container import (
    DEFAULT_CHUNK_SIZE,
    MAX_CHUNK_SIZE,
    Algorithm,
    ContainerHeader,
    ContainerReader,
    ContainerWriter,
    IntegrityError,
)

__all__ = [
    "Algorithm", "BenchmarkResult", "CompressionResult", "DecompressionResult",
    "IntegrityError", "OperationCancelled", "benchmark", "compress", "decompress",
]

ProgressCallback = Callable[[int, int], None]
_BYTES_LIKE = (bytes, bytearray, memoryview)


class OperationCancelled(Exception):
    """Operasi dibatalkan oleh pemanggil (cancel_event / is_cancelled)."""


@dataclass(frozen=True)
class CompressionResult:
    algorithm: Algorithm
    original_size: int        # untuk folder: ukuran arsip
    compressed_size: int
    sha256: str               # hex dari digest data asli (arsip, untuk folder)
    chunk_count: int
    stored_chunks: int        # chunk yang disimpan tanpa kompresi
    elapsed: float           
    output_path: Path | None  # terisi bila ditulis ke berkas
    data: bytes | None        # terisi bila ``output`` tidak diberikan
    skipped: tuple[str, ...] = ()  # symlink/junction yang dilewati (hanya untuk folder)
    is_folder: bool = False

    @property
    def ratio(self) -> float | None:
        """compressed_size / original_size; None untuk data kosong."""
        return self.compressed_size / self.original_size if self.original_size else None


@dataclass(frozen=True)
class DecompressionResult:
    algorithm: Algorithm
    name: str                 # nama berkas/folder asli (nama + ekstensi) dari header
    original_size: int
    compressed_size: int
    sha256: str
    elapsed: float
    output_path: Path | None
    data: bytes | None
    is_folder: bool = False


@dataclass(frozen=True)
class BenchmarkResult:
    algorithm: Algorithm
    original_size: int
    compressed_size: int
    encode_seconds: float
    decode_seconds: float
    lossless: bool
    chunk_count: int
    stored_chunks: int

    @property
    def ratio(self) -> float | None:
        return self.compressed_size / self.original_size if self.original_size else None


# ------------------------------------------------------------------------ helper
def _cancel_checker(cancel_event, is_cancelled) -> Callable[[], None]:
    def check() -> None:
        if (cancel_event is not None and cancel_event.is_set()) or (
            is_cancelled is not None and is_cancelled()
        ):
            raise OperationCancelled("Operasi dibatalkan")
    return check


def _check_chunk_size(chunk_size: int) -> None:
    if not isinstance(chunk_size, int) or not 1 <= chunk_size <= MAX_CHUNK_SIZE:
        raise ValueError(f"chunk_size harus bilangan bulat 1..{MAX_CHUNK_SIZE}")


def _notify(callback: ProgressCallback | None, done: int, total: int) -> None:
    if callback is not None:
        callback(done, total)


def _resolve_output(output: str | os.PathLike, default_filename: str) -> Path:
    path = Path(os.fspath(output))
    return path / default_filename if path.is_dir() else path


def _same_file(a: Path, b: Path) -> bool:
    try:
        return a.exists() and b.exists() and os.path.samefile(a, b)
    except OSError:
        return False


@contextlib.contextmanager
def _atomic_output(dest: Path, overwrite: bool) -> Iterator[BinaryIO]:
    """Berkas sementara di folder tujuan; di-rename ke ``dest`` hanya bila blok sukses."""
    if dest.is_dir():
        raise IsADirectoryError(f"Tujuan adalah folder: {dest}")
    if dest.exists() and not overwrite:
        raise FileExistsError(f"Berkas tujuan sudah ada: {dest}")
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}.", suffix=".part")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            yield handle
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, dest)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def _iter_bytes_chunks(view: memoryview, chunk_size: int) -> Iterator[bytes]:
    for start in range(0, len(view), chunk_size):
        yield bytes(view[start:start + chunk_size])


def _iter_file_chunks(path: Path, total: int, chunk_size: int) -> Iterator[bytes]:
    with open(path, "rb") as handle:
        remaining = total
        while remaining:
            want = min(chunk_size, remaining)
            raw = handle.read(want)
            if len(raw) != want:
                raise OSError("Ukuran berkas berubah selama kompresi")
            remaining -= want
            yield raw
        if handle.read(1):
            raise OSError("Ukuran berkas berubah selama kompresi")


def _rechunk(blocks: Iterable[bytes], chunk_size: int) -> Iterator[bytes]:
    """Susun aliran blok berukuran bebas menjadi chunk berukuran tepat ``chunk_size`` (sisa di akhir)."""
    buffer = bytearray()
    for block in blocks:
        buffer += block
        while len(buffer) >= chunk_size:
            yield bytes(buffer[:chunk_size])
            del buffer[:chunk_size]
    if buffer:
        yield bytes(buffer)


def compress(
    source: bytes | bytearray | memoryview | str | os.PathLike,
    algorithm: Algorithm | str,
    *,
    output: str | os.PathLike | None = None,
    overwrite: bool = False,
    name: str | None = None,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    symlinks: str = "reject",
    progress_callback: ProgressCallback | None = None,
    cancel_event=None,
    is_cancelled: Callable[[], bool] | None = None,
) -> CompressionResult:
    """Kompres ``source`` ke kontainer.

    ``output=None`` -> hasil di ``result.data``. ``output`` berupa path berkas -> ditulis atomik;
    berupa folder yang sudah ada -> nama dibentuk dari nama asli + ekstensi algoritma.
    ``name`` menimpa nama berkas/folder asli yang disimpan di header (default: nama sumber).
    Bila ``source`` adalah folder, isinya diarsipkan secara deterministik; ``symlinks`` ("reject"
    atau "skip") menentukan perlakuan symlink/junction, yang tidak pernah diikuti.
    """
    algo = Algorithm.parse(algorithm)
    _check_chunk_size(chunk_size)
    check = _cancel_checker(cancel_event, is_cancelled)
    started = time.perf_counter()

    source_path: Path | None = None
    plan: archiver.ArchivePlan | None = None
    if isinstance(source, _BYTES_LIKE):
        view = memoryview(source)
        if view.ndim != 1 or view.format != "B":
            view = view.cast("B")
        total = len(view)
        filename = name or ""
    else:
        source_path = Path(os.fspath(source))
        if source_path.is_dir():
            plan = archiver.plan_folder(source_path, symlinks=symlinks)
            total = plan.archive_size
            filename = name if name is not None else Path(os.path.abspath(source_path)).name
        else:
            total = source_path.stat().st_size
            filename = name if name is not None else source_path.name
    stem, ext = os.path.splitext(filename)
    header = ContainerHeader(algorithm=algo, original_size=total, name=stem, ext=ext,
                             chunk_size=chunk_size, is_archive=plan is not None)

    if plan is not None:
        chunks = _rechunk(plan.iter_blocks(), chunk_size)
    elif source_path is not None:
        chunks = _iter_file_chunks(source_path, total, chunk_size)
    else:
        chunks = _iter_bytes_chunks(view, chunk_size)
    skipped = plan.skipped if plan is not None else ()

    def run(stream: BinaryIO) -> tuple[ContainerWriter, bytes]:
        writer = ContainerWriter(stream, header)
        done = 0
        _notify(progress_callback, 0, total)
        check()
        with contextlib.closing(chunks):  # tutup berkas sumber segera, juga saat dibatalkan
            for raw in chunks:
                check()
                writer.write_chunk(raw)
                done += len(raw)
                _notify(progress_callback, done, total)
        return writer, writer.finish()

    if output is None:
        buffer = io.BytesIO()
        writer, digest = run(buffer)
        data = buffer.getvalue()
        return CompressionResult(
            algo, total, len(data), digest.hex(), header.chunk_count, writer.stored_chunks,
            time.perf_counter() - started, None, data, skipped, plan is not None,
        )

    dest = _resolve_output(output, (filename or "output") + algo.extension)
    if plan is None and source_path is not None and _same_file(source_path, dest):
        raise ValueError("Berkas tujuan tidak boleh sama dengan berkas sumber")
    with _atomic_output(dest, overwrite) as handle:
        writer, digest = run(handle)
    return CompressionResult(
        algo, total, writer.bytes_written, digest.hex(), header.chunk_count, writer.stored_chunks,
        time.perf_counter() - started, dest, None, skipped, plan is not None,
    )


def _extract_folder(
    reader: ContainerReader,
    output: str | os.PathLike | None,
    overwrite: bool,
    max_entries: int,
    progress_callback: ProgressCallback | None,
    check: Callable[[], None],
    started: float,
) -> DecompressionResult:
    header = reader.header
    total = header.original_size
    if output is None:
        raise ValueError("Kontainer ini berisi folder: tentukan 'output' (folder tujuan)")
    dest = _resolve_output(output, header.original_filename or "folder")
    with archiver.staging_directory(dest, overwrite) as staging:
        unpacker = archiver.Unpacker(staging, total, max_entries=max_entries)
        try:
            done = 0
            _notify(progress_callback, 0, total)
            check()
            # Kesalahan arsip ditunda oleh feed() agar digest SHA-256 kontainer diperiksa lebih dulu:
            # data korup dilaporkan sebagai IntegrityError, bukan sebagai arsip yang "aneh".
            for raw in reader.iter_chunks():
                check()
                unpacker.feed(raw)
                done += len(raw)
                _notify(progress_callback, done, total)
            unpacker.finish()
        finally:
            unpacker.close()
    return DecompressionResult(
        header.algorithm, header.original_filename, total, reader.compressed_size,
        reader.digest.hex(), time.perf_counter() - started, dest, None, True,
    )


def decompress(
    source: bytes | bytearray | memoryview | str | os.PathLike,
    *,
    output: str | os.PathLike | None = None,
    overwrite: bool = False,
    max_output_size: int | None = None,
    max_entries: int = archiver.MAX_ENTRIES,
    progress_callback: ProgressCallback | None = None,
    cancel_event=None,
    is_cancelled: Callable[[], bool] | None = None,
) -> DecompressionResult:
    """Dekompres kontainer dan memverifikasi SHA-256.

    ``ValueError`` (termasuk ``archiver.ArchiveError``): struktur rusak/terpotong/tidak aman.
    ``IntegrityError``: isi atau digest tidak cocok. Bila gagal, tidak ada berkas/folder keluaran
    yang tertinggal. ``max_output_size`` menolak kontainer yang mengklaim ukuran asli lebih besar.

    Kontainer berisi folder (flag arsip) diekstrak ke folder: ``output`` wajib diisi; bila berupa
    folder yang sudah ada, hasil ditempatkan di ``output/<nama asli>``, selain itu ``output`` adalah
    path folder hasil. Tujuan yang sudah ada ditolak kecuali ``overwrite=True`` (diganti seluruhnya).
    """
    check = _cancel_checker(cancel_event, is_cancelled)
    started = time.perf_counter()

    with contextlib.ExitStack() as stack:
        if isinstance(source, _BYTES_LIKE):
            stream: BinaryIO = io.BytesIO(source)
        else:
            stream = stack.enter_context(open(Path(os.fspath(source)), "rb"))
        reader = ContainerReader(stream)
        header = reader.header
        total = header.original_size
        if max_output_size is not None and total > max_output_size:
            raise ValueError(f"Ukuran asli {total} melebihi batas yang diizinkan ({max_output_size})")
        if header.is_archive:
            return _extract_folder(reader, output, overwrite, max_entries, progress_callback, check, started)

        def run(out: BinaryIO) -> None:
            done = 0
            _notify(progress_callback, 0, total)
            check()
            for raw in reader.iter_chunks():
                check()
                out.write(raw)
                done += len(raw)
                _notify(progress_callback, done, total)

        if output is None:
            buffer = io.BytesIO()
            run(buffer)
            data, dest = buffer.getvalue(), None
        else:
            dest = _resolve_output(output, header.original_filename or "output")
            if not isinstance(source, _BYTES_LIKE) and _same_file(Path(os.fspath(source)), dest):
                raise ValueError("Berkas tujuan tidak boleh sama dengan berkas sumber")
            with _atomic_output(dest, overwrite) as handle:
                run(handle)
            data = None
        return DecompressionResult(
            header.algorithm, header.original_filename, total, reader.compressed_size,
            reader.digest.hex(), time.perf_counter() - started, dest, data,
        )


def benchmark(
    source: bytes | bytearray | memoryview | str | os.PathLike,
    algorithms: Iterable[Algorithm | str] | None = None,
    *,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    progress_callback: ProgressCallback | None = None,
    cancel_event=None,
    is_cancelled: Callable[[], bool] | None = None,
) -> list[BenchmarkResult]:
    """Jalankan kompresi + dekompresi untuk tiap algoritma (default: RLE, Huffman, LZ77).

    Pengukuran melewati jalur kontainer penuh, sehingga ``compressed_size`` adalah ukuran
    berkas sebenarnya (termasuk header dan digest). ``lossless`` memverifikasi hasil dekompresi
    sama dengan data asli. Sumber berupa path dibaca seluruhnya ke memori; folder diarsipkan
    lebih dulu dan arsipnya yang diukur.
    """
    if isinstance(source, _BYTES_LIKE):
        data = bytes(source)
    else:
        path = Path(os.fspath(source))
        data = archiver.pack(path) if path.is_dir() else path.read_bytes()
    algos = [Algorithm.parse(a) for a in (algorithms if algorithms is not None else tuple(Algorithm))]
    check = _cancel_checker(cancel_event, is_cancelled)
    total_work = len(data) * 2 * len(algos)

    def phase(base: int) -> ProgressCallback | None:
        if progress_callback is None:
            return None
        return lambda done, _total: progress_callback(base + done, total_work)

    results: list[BenchmarkResult] = []
    for index, algo in enumerate(algos):
        check()
        base = index * 2 * len(data)
        packed = compress(data, algo, chunk_size=chunk_size, progress_callback=phase(base),
                          cancel_event=cancel_event, is_cancelled=is_cancelled)
        unpacked = decompress(packed.data, progress_callback=phase(base + len(data)),
                              cancel_event=cancel_event, is_cancelled=is_cancelled)
        results.append(BenchmarkResult(
            algorithm=algo,
            original_size=len(data),
            compressed_size=packed.compressed_size,
            encode_seconds=packed.elapsed,
            decode_seconds=unpacked.elapsed,
            lossless=unpacked.data == data and unpacked.sha256 == packed.sha256,
            chunk_count=packed.chunk_count,
            stored_chunks=packed.stored_chunks,
        ))
    return results
