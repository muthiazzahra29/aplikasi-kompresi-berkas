"""Tes Fase 7: logika GUI (tanpa Tk), pekerja latar belakang, dan smoke/end-to-end jendela Tk."""
from __future__ import annotations

import contextlib
import errno
import io
import os
import random
import tempfile
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

import main as main_module
from core import archiver, compressor
from core.archiver import ArchiveError
from core.compressor import (
    Algorithm,
    BenchmarkResult,
    CompressionResult,
    DecompressionResult,
    IntegrityError,
    OperationCancelled,
)
from gui import formatting as fmt
from gui import tasks, worker
from gui.app import App
from gui.formatting import InputError
from gui.worker import TaskRunner
from tests.test_forbidden_imports import iter_project_files, ROOT


# ------------------------------------------------------------------- pemformatan
class SizeFormattingTests(unittest.TestCase):
    def test_format_size(self):
        cases = {0: "0 B", 1: "1 B", 1023: "1023 B", 1024: "1,00 KB", 1536: "1,50 KB",
                 1024 ** 2: "1,00 MB", 5 * 1024 ** 2 + 524288: "5,50 MB", 1024 ** 3: "1,00 GB",
                 1024 ** 4: "1,00 TB", 1024 ** 5: "1024,00 TB"}
        for size, expected in cases.items():
            with self.subTest(size=size):
                self.assertEqual(fmt.format_size(size), expected)

    def test_format_size_never_shows_1024_of_a_smaller_unit(self):
        self.assertEqual(fmt.format_size(1024 ** 2 - 1), "1,00 MB")
        self.assertEqual(fmt.format_size(1024 ** 3 - 1), "1,00 GB")

    def test_negative_size_rejected(self):
        with self.assertRaises(ValueError):
            fmt.format_size(-1)

    def test_format_size_full(self):
        self.assertEqual(fmt.format_size_full(0), "0 byte")
        self.assertEqual(fmt.format_size_full(512), "512 byte")
        self.assertEqual(fmt.format_size_full(1536), "1,50 KB (1.536 byte)")
        self.assertEqual(fmt.format_size_full(1234567), "1,18 MB (1.234.567 byte)")


class RatioAndTimeFormattingTests(unittest.TestCase):
    def test_ratio(self):
        self.assertEqual(fmt.format_ratio(50, 200), "25,0%")
        self.assertEqual(fmt.format_ratio(50, 200, sign=False), "25,0")
        self.assertEqual(fmt.format_ratio(300, 200), "150,0%")
        self.assertEqual(fmt.format_ratio(0, 0), fmt.DASH)
        self.assertEqual(fmt.format_ratio(32, 0), fmt.DASH)

    def test_savings(self):
        self.assertEqual(fmt.format_savings(25, 100), "Hemat 75,0%")
        self.assertEqual(fmt.format_savings(100, 100), "Hemat 0,0%")
        self.assertEqual(fmt.format_savings(110, 100), "Membesar 10,0%")
        self.assertEqual(fmt.format_savings(5, 0), fmt.DASH)

    def test_duration(self):
        cases = {-1: "0 ms", 0: "0 ms", 0.0004: "0 ms", 0.25: "250 ms", 0.9994: "999 ms", 1: "1,00 dtk",
                 12.5: "12,50 dtk", 59.0: "59,00 dtk",
                 60: "1 mnt 00 dtk", 125: "2 mnt 05 dtk", 3599: "59 mnt 59 dtk", 3600: "1 jam 00 mnt 00 dtk",
                 7384: "2 jam 03 mnt 04 dtk"}
        for seconds, expected in cases.items():
            with self.subTest(seconds=seconds):
                self.assertEqual(fmt.format_duration(seconds), expected)

    def test_progress(self):
        self.assertEqual(fmt.format_progress(0, 0), "Memproses…")
        self.assertEqual(fmt.format_progress(512, 1024), "512 B / 1,00 KB (50%)")
        self.assertEqual(fmt.format_progress(1024, 1024), "1,00 KB / 1,00 KB (100%)")
        self.assertIn("(99%)", fmt.format_progress(999, 1000))   # dibulatkan ke bawah, 100% hanya saat selesai
        self.assertIn("(100%)", fmt.format_progress(2000, 1000))  # tidak pernah lebih dari 100%


class SuggestionTests(unittest.TestCase):
    def test_suggest_output_path(self):
        base = os.path.abspath(os.path.join("data", "laporan.txt"))
        folder = os.path.dirname(base)
        self.assertEqual(fmt.suggest_output_path(base, "rle"), os.path.join(folder, "laporan.txt.rle"))
        self.assertEqual(fmt.suggest_output_path(base, Algorithm.HUFFMAN), os.path.join(folder, "laporan.txt.huff"))
        self.assertEqual(fmt.suggest_output_path(base, "lz77"), os.path.join(folder, "laporan.txt.kres"))
        proj = os.path.abspath(os.path.join("kerja", "proyek"))
        self.assertEqual(fmt.suggest_output_path(proj + os.sep, "lz77"),
                         os.path.join(os.path.dirname(proj), "proyek.kres"))
        self.assertEqual(fmt.suggest_output_path("   ", "rle"), "")
        self.assertEqual(fmt.suggest_output_path("", "rle"), "")

    def test_suggestion_matches_what_compress_would_name_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "arsip.tar.v2"
            source.write_bytes(b"x")
            expected = fmt.suggest_output_path(str(source), "huffman")
            result = compressor.compress(source, "huffman", output=tmp)
            self.assertEqual(str(result.output_path), expected)

    def test_algorithm_labels_cover_all(self):
        for algo in Algorithm:
            self.assertTrue(fmt.algorithm_label(algo))
        self.assertEqual(fmt.algorithm_label("rle"), "RLE (PackBits)")


def sample_compression(**overrides) -> CompressionResult:
    values = dict(algorithm=Algorithm.HUFFMAN, original_size=2048, compressed_size=512, sha256="ab" * 32,
                  chunk_count=3, stored_chunks=1, elapsed=0.5, output_path=Path("hasil.huff"), data=None)
    values.update(overrides)
    return CompressionResult(**values)


class SummaryTests(unittest.TestCase):
    def test_compression_summary_for_file(self):
        rows = dict(fmt.compression_summary(sample_compression()))
        self.assertEqual(rows["Jenis sumber"], "Berkas")
        self.assertEqual(rows["Algoritma"], "Huffman")
        self.assertEqual(rows["Lokasi hasil"], "hasil.huff")
        self.assertEqual(rows["Ukuran asli"], "2,00 KB (2.048 byte)")
        self.assertEqual(rows["Ukuran terkompresi"], "512 byte")
        self.assertEqual(rows["Rasio"], "25,0% dari ukuran asli")
        self.assertEqual(rows["Penghematan"], "Hemat 75,0%")
        self.assertEqual(rows["Waktu proses"], "500 ms")
        self.assertEqual(rows["Jumlah chunk"], "3")
        self.assertEqual(rows["Chunk stored (tanpa kompresi)"], "1")
        self.assertEqual(rows["SHA-256 data asli"], "ab" * 32)
        self.assertNotIn("Dilewati (symlink/junction)", rows)

    def test_compression_summary_for_folder_with_skipped_items(self):
        skipped = tuple(f"tautan{i}" for i in range(8))
        rows = dict(fmt.compression_summary(sample_compression(is_folder=True, skipped=skipped)))
        self.assertEqual(rows["Jenis sumber"], "Folder (diarsipkan)")
        self.assertIn("Ukuran arsip folder", rows)
        self.assertNotIn("Ukuran asli", rows)
        self.assertTrue(rows["Dilewati (symlink/junction)"].startswith("8 item: tautan0, tautan1"))
        self.assertTrue(rows["Dilewati (symlink/junction)"].endswith("dan 3 lainnya"))

    def test_compression_summary_for_empty_input(self):
        rows = dict(fmt.compression_summary(sample_compression(original_size=0, compressed_size=60, chunk_count=0,
                                                              stored_chunks=0)))
        self.assertEqual(rows["Rasio"], fmt.DASH)
        self.assertEqual(rows["Penghematan"], fmt.DASH)

    def test_in_memory_result_has_no_location(self):
        rows = dict(fmt.compression_summary(sample_compression(output_path=None, data=b"x")))
        self.assertEqual(rows["Lokasi hasil"], "(di memori)")

    def test_decompression_summary(self):
        result = DecompressionResult(Algorithm.LZ77, "a.txt", 4096, 1000, "cd" * 32, 2.0, Path("out/a.txt"), None)
        rows = dict(fmt.decompression_summary(result))
        self.assertEqual(rows["Lokasi hasil"], os.path.join("out", "a.txt"))
        self.assertEqual(rows["Jenis hasil"], "Berkas")
        self.assertTrue(rows["Verifikasi integritas"].startswith("LULUS"))
        self.assertEqual(rows["Ukuran pulih"], "4,00 KB (4.096 byte)")
        self.assertEqual(rows["Waktu proses"], "2,00 dtk")
        self.assertEqual(rows["SHA-256"], "cd" * 32)
        folder = DecompressionResult(Algorithm.RLE, "d", 10, 5, "00" * 32, 0.1, Path("d"), None, True)
        self.assertEqual(dict(fmt.decompression_summary(folder))["Jenis hasil"], "Folder")

    def test_benchmark_rows_and_summary(self):
        results = [
            BenchmarkResult(Algorithm.RLE, 1000, 900, 0.01, 0.02, True, 1, 0),
            BenchmarkResult(Algorithm.HUFFMAN, 1000, 600, 0.20, 0.10, True, 1, 0),
            BenchmarkResult(Algorithm.LZ77, 1000, 300, 1.50, 0.05, True, 1, 0),
        ]
        rows = fmt.benchmark_rows(results)
        self.assertEqual(len(rows), 3)
        self.assertEqual(len(rows[0]), len(fmt.BENCHMARK_COLUMNS))
        self.assertEqual(rows[0], ("RLE (PackBits)", "1000 B", "900 B", "90,0", "10 ms", "20 ms", "Lossless ✓"))
        self.assertEqual(rows[2][3], "30,0")
        self.assertEqual(rows[2][4], "1,50 dtk")
        summary = fmt.benchmark_summary(results)
        self.assertIn("LZ77 (30,0%)", summary)
        self.assertIn("RLE (PackBits) (10 ms)", summary)

    def test_benchmark_flags_non_lossless(self):
        bad = [BenchmarkResult(Algorithm.RLE, 10, 10, 0.1, 0.1, False, 1, 0)]
        self.assertIn("GAGAL", fmt.benchmark_rows(bad)[0][-1])
        self.assertIn("PERINGATAN", fmt.benchmark_summary(bad))
        self.assertEqual(fmt.benchmark_summary([]), "")

    def test_benchmark_columns_are_the_required_ones(self):
        self.assertEqual(fmt.BENCHMARK_COLUMNS, ("Algoritma", "Ukuran Asli", "Ukuran Hasil", "Rasio (%)",
                                                 "Waktu Kompres", "Waktu Dekompres", "Status Lossless"))


class ErrorMessageTests(unittest.TestCase):
    def check(self, exc, title_part, *message_parts):
        title, message = fmt.describe_error(exc)
        self.assertIn(title_part, title)
        for part in message_parts:
            self.assertIn(part, message)
        self.assertNotIn("Traceback", message)
        self.assertNotIn("File \"", message)
        return title, message

    def test_integrity_error(self):
        self.check(IntegrityError("Digest SHA-256 tidak cocok"), "korup", "SHA-256", "rusak", "Tidak ada hasil")

    def test_archive_error_is_not_reported_as_plain_value_error(self):
        self.check(ArchiveError("Path '../x' keluar dari folder tujuan"), "Arsip folder ditolak", "tidak aman",
                   "keluar dari folder tujuan")

    def test_archive_symlink_error_has_hint(self):
        self.check(ArchiveError("Symlink 'x' tidak diizinkan"), "Arsip", "Lewati")

    def test_value_error(self):
        self.check(ValueError("Magic bytes tidak valid"), "Format tidak valid", "Magic bytes tidak valid", "kontainer")

    def test_file_exists_error_suggests_overwrite(self):
        self.check(FileExistsError("Berkas tujuan sudah ada: x"), "Tujuan sudah ada", "Berkas tujuan sudah ada: x",
                   "overwrite")

    def test_permission_error(self):
        err = PermissionError(errno.EACCES, "Access is denied", "C:\\terkunci.txt")
        self.check(err, "Akses ditolak", "digunakan aplikasi lain", "terkunci.txt")
        self.check(PermissionError("x"), "Akses ditolak", "digunakan aplikasi lain")

    def test_cancelled(self):
        self.check(OperationCancelled("Operasi dibatalkan"), "Dibatalkan", "dibatalkan oleh pengguna", "dibersihkan")

    def test_input_error_is_shown_as_is(self):
        title, message = self.check(InputError("Pilih sumber dulu."), "Isian", "Pilih sumber dulu.")
        self.assertEqual(message, "Pilih sumber dulu.")

    def test_other_os_errors(self):
        self.check(FileNotFoundError(errno.ENOENT, "No such file", "hilang.txt"), "Tidak ditemukan", "hilang.txt")
        self.check(IsADirectoryError("tujuan"), "folder", "tujuan")
        self.check(NotADirectoryError("x"), "Bukan folder", "x")
        self.check(OSError(errno.ENOSPC, "No space left on device"), "Disk penuh", "Ruang penyimpanan")
        self.check(OSError(errno.EIO, "I/O error", "d.bin"), "Kesalahan berkas", "I/O error", "d.bin")
        self.check(MemoryError(), "Memori", "Memori tidak cukup")

    def test_unexpected_error_does_not_leak_traceback(self):
        self.check(KeyError("kunci"), "tak terduga", "KeyError")

    def test_long_detail_is_truncated(self):
        _, message = fmt.describe_error(ValueError("x" * 5000))
        self.assertLess(len(message), 700)
        self.assertIn("…", message)

    def test_every_message_is_indonesian_text_without_blank_parts(self):
        errors = [IntegrityError("a"), ArchiveError("b"), ValueError("c"), FileExistsError("d"), PermissionError("e"),
                  FileNotFoundError("f"), IsADirectoryError("g"), NotADirectoryError("h"), OSError("i"),
                  MemoryError(), OperationCancelled("j"), InputError("k"), RuntimeError("l")]
        for exc in errors:
            with self.subTest(exc=type(exc).__name__):
                title, message = fmt.describe_error(exc)
                self.assertTrue(title.strip() and message.strip())


# --------------------------------------------------------------------- pekerja
def collect(runner: TaskRunner, timeout: float = 10.0) -> list[worker.Message]:
    """Ambil pesan sampai pesan akhir muncul (meniru polling ``after`` di thread utama)."""
    end = time.monotonic() + timeout
    messages: list[worker.Message] = []
    while time.monotonic() < end:
        messages += runner.drain()
        if messages and messages[-1].kind in worker.TERMINAL:
            return messages
        time.sleep(0.005)
    raise AssertionError("pekerja tidak selesai tepat waktu")


class TaskRunnerTests(unittest.TestCase):
    def test_result_is_delivered_and_busy_clears_only_after_drain(self):
        runner = TaskRunner()
        self.assertFalse(runner.busy)
        runner.start(lambda progress, cancel: 42)
        self.assertTrue(runner.busy)
        runner.join(5)
        self.assertTrue(runner.busy)  # pesan akhir belum diambil
        messages = collect(runner)
        self.assertEqual(messages[-1], worker.Message(worker.RESULT, 42))
        self.assertFalse(runner.busy)

    def test_function_runs_in_a_daemon_thread_other_than_the_caller(self):
        seen: dict[str, object] = {}

        def func(progress, cancel):
            seen["thread"] = threading.current_thread()

        runner = TaskRunner()
        runner.start(func)
        collect(runner)
        self.assertIsNot(seen["thread"], threading.current_thread())
        self.assertTrue(seen["thread"].daemon)

    def test_cannot_start_two_tasks_at_once(self):
        gate = threading.Event()
        runner = TaskRunner()
        runner.start(lambda progress, cancel: gate.wait(5))
        with self.assertRaises(RuntimeError):
            runner.start(lambda progress, cancel: None)
        gate.set()
        collect(runner)
        runner.start(lambda progress, cancel: "lagi")  # sesudah selesai boleh lagi
        self.assertEqual(collect(runner)[-1].payload, "lagi")

    def test_error_is_reported_with_the_exception_object(self):
        boom = ValueError("rusak")
        runner = TaskRunner()
        buffer = io.StringIO()
        with contextlib.redirect_stderr(buffer):
            runner.start(lambda progress, cancel: (_ for _ in ()).throw(boom))
            messages = collect(runner)
        self.assertEqual(messages[-1].kind, worker.ERROR)
        self.assertIs(messages[-1].payload, boom)
        self.assertEqual(buffer.getvalue(), "")  # galat yang dikenal tidak mencetak traceback
        self.assertFalse(runner.busy)

    def test_unexpected_error_prints_traceback_to_stderr_only(self):
        runner = TaskRunner()
        buffer = io.StringIO()

        def func(progress, cancel):
            raise KeyError("tak terduga")

        with contextlib.redirect_stderr(buffer):
            runner.start(func)
            messages = collect(runner)
        self.assertEqual(messages[-1].kind, worker.ERROR)
        self.assertIn("Traceback", buffer.getvalue())

    def test_cancellation(self):
        started = threading.Event()

        def func(progress, cancel):
            started.set()
            while not cancel.is_set():
                time.sleep(0.005)
            raise OperationCancelled("dibatalkan")

        runner = TaskRunner()
        runner.start(func)
        self.assertTrue(started.wait(5))
        runner.cancel()
        self.assertEqual(collect(runner)[-1].kind, worker.CANCELLED)
        self.assertFalse(runner.busy)

    def test_cancel_event_is_fresh_for_each_task(self):
        runner = TaskRunner()
        runner.start(lambda progress, cancel: cancel.is_set())
        runner.cancel()
        collect(runner)
        runner.start(lambda progress, cancel: cancel.is_set())
        self.assertIs(collect(runner)[-1].payload, False)

    def test_progress_is_throttled_and_final_value_always_arrives(self):
        def func(progress, cancel):
            for done in range(10001):
                progress(done, 10000)

        runner = TaskRunner(progress_interval=0.05)
        runner.start(func)
        runner.join(10)
        messages = runner.drain()
        progress = [m for m in messages if m.kind == worker.PROGRESS]
        self.assertLessEqual(len(progress), 2)  # drain melebur progres beruntun
        self.assertEqual(progress[-1].payload, (10000, 10000))
        self.assertEqual(messages[-1].kind, worker.RESULT)

    def test_drain_when_nothing_started(self):
        self.assertEqual(TaskRunner().drain(), [])

    def test_real_compression_through_runner(self):
        data = bytes(random.Random(1).randrange(256) for _ in range(5000)) * 3

        def func(progress, cancel):
            return compressor.compress(data, "lz77", progress_callback=progress, cancel_event=cancel).data

        runner = TaskRunner()
        runner.start(func)
        messages = collect(runner)
        self.assertEqual(compressor.decompress(messages[-1].payload).data, data)


# ------------------------------------------------------------------------ tasks
def make_container(tmp: Path, name: str = "a.txt", content: bytes = b"isi berkas\n" * 50,
                   algorithm: str = "huffman") -> Path:
    source = tmp / name
    source.write_bytes(content)
    return compressor.compress(source, algorithm, output=tmp / (name + ".out")).output_path


class TasksTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        # ditulis sekali: menulis ulang berkas yang baru dibuat kadang ditolak sesaat di Windows
        self.source_file = self.tmp / "s.txt"
        self.source_file.write_bytes(b"abc" * 100)

    def compress_request(self, **overrides):
        values = dict(source=str(self.source_file), algorithm=Algorithm.RLE, output=str(self.tmp / "s.txt.rle"))
        values.update(overrides)
        return tasks.CompressRequest(**values)

    def test_is_inside(self):
        base = self.tmp / "a"
        base.mkdir()
        self.assertTrue(tasks.is_inside(base / "x" / "y.bin", base))
        self.assertTrue(tasks.is_inside(base, base))
        self.assertFalse(tasks.is_inside(self.tmp / "b.bin", base))
        self.assertFalse(tasks.is_inside(self.tmp / "a2" / "x", base))  # awalan nama sama bukan "di dalam"
        self.assertFalse(tasks.is_inside(base / ".." / "x", base))

    def test_validate_compress_accepts_good_request(self):
        tasks.validate_compress_request(self.compress_request())

    def test_validate_compress_rejections(self):
        folder = self.tmp / "folder"
        folder.mkdir()
        cases = {
            "sumber kosong": self.compress_request(source="  "),
            "sumber tidak ada": self.compress_request(source=str(self.tmp / "tidak-ada")),
            "tujuan kosong": self.compress_request(output=""),
            "folder tujuan tidak ada": self.compress_request(output=str(self.tmp / "nope" / "x.rle")),
            "kebijakan symlink salah": self.compress_request(symlinks="ikuti"),
            "tujuan di dalam folder sumber": self.compress_request(source=str(folder), output=str(folder / "x.kres")),
            "tujuan di subfolder sumber": self.compress_request(source=str(folder),
                                                                output=str(folder / "baru" / "x.kres")),
        }
        for label, request in cases.items():
            with self.subTest(label), self.assertRaises(InputError):
                tasks.validate_compress_request(request)

    def test_validate_compress_allows_output_next_to_folder_source(self):
        folder = self.tmp / "folder"
        folder.mkdir()
        tasks.validate_compress_request(self.compress_request(source=str(folder), output=str(self.tmp / "folder.kres")))
        # awalan nama yang sama bukan berarti di dalam
        tasks.validate_compress_request(self.compress_request(source=str(folder), output=str(self.tmp / "folder-x.kres")))

    def test_validate_decompress(self):
        container = make_container(self.tmp)
        tasks.validate_decompress_request(tasks.DecompressRequest(str(container), str(self.tmp)))
        for request in (tasks.DecompressRequest("", str(self.tmp)),
                        tasks.DecompressRequest(str(self.tmp / "tidak-ada.kres"), str(self.tmp)),
                        tasks.DecompressRequest(str(container), ""),
                        tasks.DecompressRequest(str(container), str(self.tmp / "tidak-ada")),
                        tasks.DecompressRequest(str(container), str(container))):
            with self.subTest(request=request), self.assertRaises(InputError):
                tasks.validate_decompress_request(request)

    def test_validate_benchmark(self):
        tasks.validate_benchmark_request(tasks.BenchmarkRequest(str(self.tmp)))
        for source in ("", str(self.tmp / "tidak-ada")):
            with self.subTest(source=source), self.assertRaises(InputError):
                tasks.validate_benchmark_request(tasks.BenchmarkRequest(source))

    def test_folder_size_and_early_stop(self):
        root = self.tmp / "ukur"  # folder sendiri, terpisah dari berkas bantu setUp
        (root / "a" / "b").mkdir(parents=True)
        (root / "a" / "x.bin").write_bytes(bytes(100))
        (root / "a" / "b" / "y.bin").write_bytes(bytes(250))
        (root / "z.bin").write_bytes(bytes(50))
        self.assertEqual(tasks.folder_size(root), (400, False))
        size, exceeded = tasks.folder_size(root, stop_after=120)
        self.assertTrue(exceeded)
        self.assertGreater(size, 120)
        self.assertEqual(tasks.folder_size(root, stop_after=400), (400, False))
        self.assertEqual(tasks.folder_size(self.tmp / "tidak-ada"), (0, False))

    def test_folder_size_can_be_cancelled(self):
        (self.tmp / "x.bin").write_bytes(b"1")
        event = threading.Event()
        event.set()
        with self.assertRaises(OperationCancelled):
            tasks.folder_size(self.tmp, event)

    def test_source_size_hint(self):
        big = self.tmp / "besar.bin"
        big.write_bytes(bytes(2000))
        event = threading.Event()
        self.assertEqual(tasks.source_size_hint(str(big), event, limit=1000), (2000, True))
        self.assertEqual(tasks.source_size_hint(str(big), event, limit=5000), (2000, False))
        self.assertEqual(tasks.source_size_hint(str(self.tmp), event, limit=1000)[1], True)
        with mock.patch.object(tasks, "BENCHMARK_CONFIRM_BYTES", 10):
            self.assertTrue(tasks.source_size_hint(str(big), event)[1])

    def test_header_preview_of_file_container(self):
        source = self.tmp / "laporan.final.txt"
        source.write_bytes(b"data " * 3000)
        container = compressor.compress(source, "lz77", output=self.tmp / "laporan.kres", chunk_size=4096).output_path
        preview = tasks.read_header_preview(container)
        self.assertEqual(preview.algorithm, Algorithm.LZ77)
        self.assertFalse(preview.is_folder)
        self.assertEqual(preview.name, "laporan.final.txt")
        self.assertEqual(preview.original_size, 15000)
        self.assertEqual((preview.chunk_size, preview.chunk_count), (4096, 4))
        self.assertEqual(preview.container_size, container.stat().st_size)
        self.assertEqual(preview.output_name, "laporan.final.txt")
        rows = dict(tasks.preview_rows(preview, str(self.tmp)))
        self.assertEqual(rows["Algoritma"], "LZ77")
        self.assertEqual(rows["Jenis isi"], "Berkas")
        self.assertEqual(rows["Hasil akan ditulis ke"], os.path.join(str(self.tmp), "laporan.final.txt"))
        self.assertEqual(dict(tasks.preview_rows(preview))["Hasil akan ditulis ke"], "(pilih folder tujuan)")

    def test_header_preview_of_folder_container(self):
        folder = self.tmp / "proyek"
        (folder / "sub").mkdir(parents=True)
        (folder / "sub" / "a.txt").write_bytes(b"hello")
        container = compressor.compress(folder, "rle", output=self.tmp / "p.rle").output_path
        preview = tasks.read_header_preview(container)
        self.assertTrue(preview.is_folder)
        self.assertEqual(preview.name, "proyek")
        self.assertEqual(preview.original_size, len(archiver.pack(folder)))
        rows = dict(tasks.preview_rows(preview, "X"))
        self.assertEqual(rows["Jenis isi"], "Folder (arsip)")
        self.assertIn("Ukuran arsip folder", rows)

    def test_header_preview_output_name_fallbacks(self):
        container = self.tmp / "tanpa-nama.rle"
        container.write_bytes(compressor.compress(b"data", "rle").data)
        self.assertEqual(tasks.read_header_preview(container).output_name, "output")

    def test_header_preview_rejects_bad_files_safely(self):
        garbage = self.tmp / "sampah.kres"
        garbage.write_bytes(os.urandom(300))
        empty = self.tmp / "kosong.kres"
        empty.write_bytes(b"")
        good = make_container(self.tmp)
        truncated = self.tmp / "terpotong.kres"
        truncated.write_bytes(good.read_bytes()[:10])
        flipped = bytearray(good.read_bytes())
        flipped[12] ^= 0xFF
        corrupt = self.tmp / "korup.kres"
        corrupt.write_bytes(bytes(flipped))
        for path in (garbage, empty, truncated, corrupt):
            with self.subTest(path=path.name), self.assertRaises(ValueError):
                tasks.read_header_preview(path)
        with self.assertRaises(FileNotFoundError):
            tasks.read_header_preview(self.tmp / "tidak-ada.kres")
        with self.assertRaises(FileNotFoundError):
            tasks.read_header_preview(self.tmp)

    def test_header_preview_reads_only_the_header(self):
        container = make_container(self.tmp, content=bytes(range(256)) * 400)
        bytes_read: list[int] = []
        real_open = open

        class CountingFile:
            def __init__(self, handle):
                self._handle = handle

            def read(self, size=-1):
                data = self._handle.read(size)
                bytes_read.append(len(data))
                return data

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self._handle.close()

        with mock.patch("gui.tasks.open", lambda *a, **k: CountingFile(real_open(*a, **k)), create=True):
            tasks.read_header_preview(container)
        self.assertGreater(len(bytes_read), 0)
        self.assertLess(sum(bytes_read), 200)  # hanya puluhan byte header, bukan seluruh berkas
        self.assertLess(sum(bytes_read), container.stat().st_size // 4)

    def test_run_compress_and_run_decompress(self):
        request = self.compress_request(algorithm=Algorithm.HUFFMAN, output=str(self.tmp / "hasil.huff"))
        calls: list[tuple[int, int]] = []
        result = tasks.run_compress(request, lambda d, t: calls.append((d, t)), threading.Event())
        self.assertEqual(result.output_path, self.tmp / "hasil.huff")
        self.assertEqual(calls[-1], (300, 300))
        out_dir = self.tmp / "pulih"
        out_dir.mkdir()
        back = tasks.run_decompress(tasks.DecompressRequest(str(result.output_path), str(out_dir)),
                                    lambda d, t: None, threading.Event())
        self.assertEqual(back.output_path, out_dir / "s.txt")
        self.assertEqual((out_dir / "s.txt").read_bytes(), b"abc" * 100)

    def test_run_benchmark(self):
        source = self.tmp / "uji.bin"
        source.write_bytes(b"abcabcabc" * 200)
        results = tasks.run_benchmark(tasks.BenchmarkRequest(str(source)), lambda d, t: None, threading.Event())
        self.assertEqual([r.algorithm for r in results], list(Algorithm))
        self.assertTrue(all(r.lossless for r in results))


# --------------------------------------------------------- struktur proyek / import
class ProjectStructureTests(unittest.TestCase):
    def test_forbidden_import_scan_covers_gui_and_main(self):
        scanned = {p.relative_to(ROOT).as_posix() for p in iter_project_files(ROOT)}
        for expected in ("main.py", "gui/app.py", "gui/tabs.py", "gui/worker.py", "gui/tasks.py",
                         "gui/formatting.py", "gui/widgets.py", "tests/test_gui.py"):
            self.assertIn(expected, scanned)

    def test_logic_modules_do_not_depend_on_tkinter(self):
        import ast
        for name in ("formatting", "worker", "tasks"):
            tree = ast.parse((ROOT / "gui" / f"{name}.py").read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                modules = ([a.name for a in node.names] if isinstance(node, ast.Import)
                           else [node.module or ""] if isinstance(node, ast.ImportFrom) and node.level == 0 else [])
                for module in modules:
                    with self.subTest(module=name, imported=module):
                        self.assertNotEqual(module.split(".")[0], "tkinter")

    def test_main_is_importable_without_side_effects(self):
        self.assertTrue(callable(main_module.main))
        self.assertTrue(callable(main_module.enable_dpi_awareness))

    def test_dpi_awareness_is_safe_on_any_platform(self):
        self.assertIsInstance(main_module.enable_dpi_awareness(), bool)
        with mock.patch.object(main_module.sys, "platform", "linux"):
            self.assertFalse(main_module.enable_dpi_awareness())

    def test_dpi_awareness_falls_back_when_shcore_is_missing(self):
        class FakeWindll:
            class shcore:  # noqa: N801
                @staticmethod
                def SetProcessDpiAwareness(_level):
                    raise OSError("tidak tersedia")

            class user32:  # noqa: N801
                @staticmethod
                def SetProcessDPIAware():
                    return 1

        import ctypes
        with mock.patch.object(main_module.sys, "platform", "win32"), \
                mock.patch.object(ctypes, "windll", FakeWindll, create=True):
            self.assertTrue(main_module.enable_dpi_awareness())

    def test_dpi_awareness_returns_false_when_all_apis_fail(self):
        class BrokenWindll:
            pass  # tidak punya shcore maupun user32 -> AttributeError

        import ctypes
        with mock.patch.object(main_module.sys, "platform", "win32"), \
                mock.patch.object(ctypes, "windll", BrokenWindll, create=True):
            self.assertFalse(main_module.enable_dpi_awareness())

    def test_main_rejects_old_python(self):
        buffer = io.StringIO()
        with mock.patch.object(main_module.sys, "version_info", (3, 9, 0)), contextlib.redirect_stderr(buffer):
            self.assertEqual(main_module.main(), 1)
        self.assertIn("3.10", buffer.getvalue())


# ----------------------------------------------------------------------- GUI Tk
class StubDialogs:
    """Pengganti dialog native: mencatat pesan dan mengembalikan jawaban yang sudah diatur."""

    def __init__(self) -> None:
        self.errors: list[tuple[str, str]] = []
        self.infos: list[tuple[str, str]] = []
        self.questions: list[tuple[str, str]] = []
        self.answer = True
        self.open_file = ""
        self.directory = ""
        self.save_file = ""

    def ask_open_file(self, title, filetypes=(), initialdir=None):
        return self.open_file

    def ask_directory(self, title, initialdir=None):
        return self.directory

    def ask_save_file(self, title, initialfile="", initialdir=None):
        return self.save_file

    def show_error(self, title, message):
        self.errors.append((title, message))

    def show_info(self, title, message):
        self.infos.append((title, message))

    def ask_yes_no(self, title, message):
        self.questions.append((title, message))
        return self.answer


class GuiCase(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk tidak tersedia di lingkungan ini: {exc}")
        self.root.withdraw()
        self.callback_errors: list[tuple] = []
        self.root.report_callback_exception = lambda *info: self.callback_errors.append(info)
        self.dialogs = StubDialogs()
        self.app = App(self.root, dialogs=self.dialogs)
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        if not self.app.destroyed:
            self.app.runner.cancel()
            self.app.runner.join(10)
            self.app._closing = True
            self.app._finalize()
        self._tmp.cleanup()
        self.assertEqual(self.callback_errors, [], "ada exception di callback Tk")

    def pump(self, predicate=None, timeout: float = 60.0):
        """Jalankan event loop secukupnya (tanpa ``mainloop``) sampai ``predicate`` benar."""
        predicate = predicate or (lambda: not self.app.busy)
        end = time.monotonic() + timeout
        while not predicate():
            try:
                self.root.update()
            except tk.TclError:
                if self.app.destroyed:
                    return
                raise
            if time.monotonic() > end:
                self.fail("batas waktu menunggu proses GUI habis")
            time.sleep(0.004)

    def slow_source(self, size_mb: float = 3.0) -> Path:
        path = self.tmp / "besar.txt"
        path.write_bytes(b"lorem ipsum dolor sit amet, consectetur " * int(size_mb * 26000))
        return path


class GuiSmokeTests(GuiCase):
    def test_window_builds_and_closes_without_blocking_mainloop(self):
        self.assertEqual([tab.title for tab in self.app.tabs], ["Kompresi", "Dekompresi", "Benchmark"])
        self.assertEqual(self.app.notebook.index("end"), 3)
        self.root.update()
        self.assertFalse(self.app.busy)
        self.assertEqual(str(self.app.cancel_button.cget("state")), "disabled")
        self.app.on_close()
        self.assertTrue(self.app.destroyed)
        self.assertEqual(self.dialogs.questions, [])  # tanpa proses berjalan, tidak perlu konfirmasi

    def test_close_is_idempotent(self):
        self.app.on_close()
        self.app.on_close()
        self.assertTrue(self.app.destroyed)

    def test_default_state(self):
        tab = self.app.compress_tab
        self.assertEqual(tab.algorithm, Algorithm.LZ77)
        self.assertFalse(tab.overwrite_var.get())
        self.assertEqual(tab.symlink_var.get(), "reject")
        self.assertEqual(tab.result.rows(), [])
        self.assertEqual(self.app.decompress_tab.preview, None)

    def test_window_title_and_minimum_size(self):
        self.assertEqual(self.root.title(), "Aplikasi Kompresi Berkas")
        self.assertGreaterEqual(self.root.minsize()[0], 600)


class CompressTabTests(GuiCase):
    def test_choosing_file_suggests_output_and_follows_algorithm(self):
        source = self.tmp / "catatan.txt"
        source.write_bytes(b"x")
        tab = self.app.compress_tab
        self.dialogs.open_file = str(source)
        tab.choose_file()
        self.assertEqual(tab.source_var.get(), os.path.normpath(source))
        self.assertEqual(tab.kind_var.get(), "Berkas")
        self.assertEqual(tab.output_var.get(), str(self.tmp / "catatan.txt.kres"))
        tab.algo_var.set("RLE")
        self.assertEqual(tab.output_var.get(), str(self.tmp / "catatan.txt.rle"))
        tab.algo_var.set("HUFFMAN")
        self.assertEqual(tab.output_var.get(), str(self.tmp / "catatan.txt.huff"))

    def test_manual_output_is_not_overwritten_by_suggestions(self):
        source = self.tmp / "a.txt"
        source.write_bytes(b"x")
        tab = self.app.compress_tab
        tab.set_source(str(source))
        self.dialogs.save_file = str(self.tmp / "pilihan-saya.bin")
        tab.choose_output()
        self.assertEqual(tab.output_var.get(), str(self.tmp / "pilihan-saya.bin"))
        tab.algo_var.set("RLE")
        self.assertEqual(tab.output_var.get(), str(self.tmp / "pilihan-saya.bin"))

    def test_cancelled_dialogs_change_nothing(self):
        tab = self.app.compress_tab
        for chooser in (tab.choose_file, tab.choose_folder, tab.choose_output):
            chooser()
        self.assertEqual((tab.source_var.get(), tab.output_var.get()), ("", ""))

    def test_symlink_policy_is_only_enabled_for_folders(self):
        folder = self.tmp / "dir"
        folder.mkdir()
        file = self.tmp / "f.txt"
        file.write_bytes(b"x")
        tab = self.app.compress_tab
        disabled = lambda: [b.instate(["disabled"]) for b in tab.symlink_buttons]
        self.assertEqual(disabled(), [True, True])
        tab.set_source(str(file))
        self.assertEqual(disabled(), [True, True])
        self.dialogs.directory = str(folder)
        tab.choose_folder()
        self.assertEqual(tab.kind_var.get(), "Folder")
        self.assertEqual(disabled(), [False, False])

    def test_start_without_source_shows_input_error(self):
        self.app.compress_tab.start()
        self.assertFalse(self.app.busy)
        self.assertEqual(len(self.dialogs.errors), 1)
        self.assertIn("sumber", self.dialogs.errors[0][1].lower())

    def test_compress_file_end_to_end(self):
        source = self.tmp / "teks.txt"
        data = b"kompresi berkas lewat antarmuka grafis\n" * 400
        source.write_bytes(data)
        tab = self.app.compress_tab
        tab.set_source(str(source))
        tab.algo_var.set("HUFFMAN")
        tab.start()
        self.assertTrue(self.app.busy)
        self.pump()
        self.assertEqual(self.dialogs.errors, [])
        rows = dict(tab.result.rows())
        out = self.tmp / "teks.txt.huff"
        self.assertEqual(rows["Lokasi hasil"], str(out))
        self.assertEqual(rows["Algoritma"], "Huffman")
        self.assertTrue(rows["Penghematan"].startswith("Hemat"))
        self.assertEqual(len(rows["SHA-256 data asli"]), 64)
        self.assertEqual(compressor.decompress(out).data, data)
        self.assertIn("Kompresi selesai", self.app.status_var.get())
        self.assertEqual(float(self.app.progress.cget("value")), 1.0)

    def test_existing_output_without_overwrite_is_reported_then_allowed_with_overwrite(self):
        source = self.tmp / "d.bin"
        source.write_bytes(b"abc" * 100)
        out = self.tmp / "d.bin.rle"
        out.write_bytes(b"LAMA")
        tab = self.app.compress_tab
        tab.set_source(str(source))
        tab.algo_var.set("RLE")
        tab.start()
        self.pump()
        self.assertEqual(len(self.dialogs.errors), 1)
        title, message = self.dialogs.errors[0]
        self.assertEqual(title, "Tujuan sudah ada")
        self.assertIn("overwrite", message)
        self.assertEqual(out.read_bytes(), b"LAMA")
        self.assertEqual(tab.result.rows(), [])
        self.assertIn("Gagal", self.app.status_var.get())
        self.assertEqual([p.name for p in self.tmp.iterdir() if p.name.endswith(".part")], [])

        tab.overwrite_var.set(True)
        tab.start()
        self.pump()
        self.assertEqual(len(self.dialogs.errors), 1)
        self.assertEqual(compressor.decompress(out).data, b"abc" * 100)

    def test_compress_folder_end_to_end_and_restore_through_decompress_tab(self):
        folder = self.tmp / "proyek"
        (folder / "a" / "b").mkdir(parents=True)
        (folder / "kosong").mkdir()
        (folder / "a" / "x.txt").write_bytes(b"isi x\n" * 100)
        (folder / "a" / "b" / "k.bin").write_bytes(b"")
        (folder / "bin.dat").write_bytes(bytes(range(256)) * 5)
        tab = self.app.compress_tab
        tab.set_source(str(folder))
        tab.algo_var.set("LZ77")
        tab.symlink_var.set("skip")
        tab.start()
        self.pump()
        self.assertEqual(self.dialogs.errors, [])
        rows = dict(tab.result.rows())
        self.assertEqual(rows["Jenis sumber"], "Folder (diarsipkan)")
        container = self.tmp / "proyek.kres"
        self.assertTrue(container.is_file())

        dest = self.tmp / "pulih"
        dest.mkdir()
        dec = self.app.decompress_tab
        dec.set_source(str(container))
        self.assertEqual(dec.preview.is_folder, True)
        dec.dest_var.set(str(dest))
        dec.start()
        self.pump()
        self.assertEqual(self.dialogs.errors, [])
        restored = dest / "proyek"
        self.assertEqual((restored / "a" / "x.txt").read_bytes(), b"isi x\n" * 100)
        self.assertEqual((restored / "a" / "b" / "k.bin").read_bytes(), b"")
        self.assertTrue((restored / "kosong").is_dir())
        self.assertEqual(dict(dec.result.rows())["Jenis hasil"], "Folder")

    def test_output_inside_source_folder_is_refused_before_any_work(self):
        folder = self.tmp / "dir"
        folder.mkdir()
        (folder / "a.txt").write_bytes(b"a")
        tab = self.app.compress_tab
        tab.set_source(str(folder))
        tab.output_var.set(str(folder / "dalam.kres"))
        tab.start()
        self.assertFalse(self.app.busy)
        self.assertIn("di dalam folder sumber", self.dialogs.errors[0][1])
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["a.txt"])


class DecompressTabTests(GuiCase):
    def make(self, name="isi.txt", content=b"data data data\n" * 300, algorithm="lz77") -> tuple[Path, bytes]:
        source = self.tmp / name
        source.write_bytes(content)
        container = compressor.compress(source, algorithm, output=self.tmp / (name + ".kontainer")).output_path
        return container, content

    def test_selecting_container_shows_header_preview_and_default_destination(self):
        container, content = self.make(algorithm="huffman")
        tab = self.app.decompress_tab
        self.dialogs.open_file = str(container)
        tab.choose_source()
        rows = dict(tab.info.rows())
        self.assertEqual(rows["Algoritma"], "Huffman")
        self.assertEqual(rows["Jenis isi"], "Berkas")
        self.assertEqual(rows["Nama asli"], "isi.txt")
        self.assertIn(f"{len(content):,}".replace(",", "."), rows["Ukuran asli"])
        self.assertEqual(tab.dest_var.get(), str(self.tmp))
        self.assertEqual(rows["Hasil akan ditulis ke"], str(self.tmp / "isi.txt"))
        other = self.tmp / "lain"
        other.mkdir()
        tab.dest_var.set(str(other))
        self.assertEqual(dict(tab.info.rows())["Hasil akan ditulis ke"], str(other / "isi.txt"))

    def test_invalid_file_shows_safe_message_instead_of_crashing(self):
        bad = self.tmp / "bukan-kontainer.kres"
        bad.write_bytes(os.urandom(200))
        tab = self.app.decompress_tab
        tab.set_source(str(bad))
        self.assertIsNone(tab.preview)
        self.assertEqual(tab.info.rows(), [])
        self.assertEqual(self.dialogs.errors, [])  # pratinjau tidak memunculkan dialog
        tab.start()  # tetap bisa dicoba; galat dilaporkan dengan jelas
        self.pump()
        self.assertEqual(self.dialogs.errors[-1][0], "Format tidak valid")

    def test_decompress_file_end_to_end_with_overwrite_policy(self):
        container, content = self.make()
        dest = self.tmp / "tujuan"
        dest.mkdir()
        tab = self.app.decompress_tab
        tab.set_source(str(container))
        tab.dest_var.set(str(dest))
        tab.start()
        self.pump()
        self.assertEqual(self.dialogs.errors, [])
        rows = dict(tab.result.rows())
        self.assertEqual(rows["Lokasi hasil"], str(dest / "isi.txt"))
        self.assertTrue(rows["Verifikasi integritas"].startswith("LULUS"))
        self.assertEqual((dest / "isi.txt").read_bytes(), content)
        self.assertIn("terverifikasi", self.app.status_var.get())

        (dest / "isi.txt").write_bytes(b"LAMA")
        tab.start()
        self.pump()
        self.assertEqual(self.dialogs.errors[-1][0], "Tujuan sudah ada")
        self.assertEqual((dest / "isi.txt").read_bytes(), b"LAMA")
        tab.overwrite_var.set(True)
        tab.start()
        self.pump()
        self.assertEqual((dest / "isi.txt").read_bytes(), content)

    def test_corrupt_container_reports_integrity_error_and_leaves_nothing(self):
        container, _ = self.make(algorithm="rle", content=os.urandom(3000))
        raw = bytearray(container.read_bytes())
        raw[-40] ^= 0x01  # di dalam payload / sebelum digest
        container.write_bytes(bytes(raw))
        dest = self.tmp / "tujuan"
        dest.mkdir()
        tab = self.app.decompress_tab
        tab.set_source(str(container))
        tab.dest_var.set(str(dest))
        tab.start()
        self.pump()
        self.assertEqual(self.dialogs.errors[-1][0], "Berkas korup")
        self.assertEqual(os.listdir(dest), [])
        self.assertEqual(tab.result.rows(), [])

    def test_missing_destination_is_validated(self):
        container, _ = self.make()
        tab = self.app.decompress_tab
        tab.set_source(str(container))
        tab.dest_var.set(str(self.tmp / "tidak-ada"))
        tab.start()
        self.assertFalse(self.app.busy)
        self.assertIn("Folder tujuan tidak ditemukan", self.dialogs.errors[-1][1])


class BenchmarkTabTests(GuiCase):
    def test_benchmark_file_end_to_end(self):
        source = self.tmp / "uji.txt"
        source.write_bytes(b"benchmark data uji. " * 300)
        tab = self.app.benchmark_tab
        self.dialogs.open_file = str(source)
        tab.choose_file()
        tab.start()
        self.pump()
        rows = tab.table_rows()
        self.assertEqual(len(rows), 3)
        self.assertEqual([r[0] for r in rows], ["RLE (PackBits)", "Huffman", "LZ77"])
        self.assertTrue(all(r[-1].startswith("Lossless") for r in rows))
        self.assertEqual(self.dialogs.questions, [])
        self.assertIn("Hasil terkecil", tab.summary_var.get())
        self.assertEqual(len(tab.tree["columns"]), len(fmt.BENCHMARK_COLUMNS))
        self.assertEqual([tab.tree.heading(c, "text") for c in tab.tree["columns"]], list(fmt.BENCHMARK_COLUMNS))

    def test_benchmark_folder_scans_size_in_worker_then_runs(self):
        folder = self.tmp / "uji"
        folder.mkdir()
        (folder / "a.txt").write_bytes(b"abc" * 500)
        (folder / "b.bin").write_bytes(bytes(range(256)))
        tab = self.app.benchmark_tab
        self.dialogs.directory = str(folder)
        tab.choose_folder()
        tab.start()
        self.assertTrue(self.app.busy)
        self.assertIn("ukuran folder", self.app.status_var.get())
        self.pump()
        self.assertEqual(len(tab.table_rows()), 3)
        self.assertEqual(self.dialogs.errors, [])

    def test_large_source_requires_confirmation_and_can_be_declined(self):
        source = self.tmp / "agak-besar.bin"
        source.write_bytes(os.urandom(5000))
        tab = self.app.benchmark_tab
        tab.set_source(str(source))
        with mock.patch.object(tasks, "BENCHMARK_CONFIRM_BYTES", 1000):
            self.dialogs.answer = False
            tab.start()
            self.assertFalse(self.app.busy)
            self.assertEqual(len(self.dialogs.questions), 1)
            self.assertIn("melebihi batas", self.dialogs.questions[0][1])
            self.assertEqual(tab.table_rows(), [])
            self.assertIn("dibatalkan", self.app.status_var.get())

            self.dialogs.answer = True
            tab.start()
            self.pump()
        self.assertEqual(len(self.dialogs.questions), 2)
        self.assertEqual(len(tab.table_rows()), 3)

    def test_large_folder_requires_confirmation(self):
        folder = self.tmp / "folder-besar"
        folder.mkdir()
        (folder / "x.bin").write_bytes(os.urandom(4000))
        tab = self.app.benchmark_tab
        tab.set_source(str(folder))
        with mock.patch.object(tasks, "BENCHMARK_CONFIRM_BYTES", 1000):
            self.dialogs.answer = False
            tab.start()
            self.pump()
        self.assertEqual(len(self.dialogs.questions), 1)
        self.assertIn("lebih dari", self.dialogs.questions[0][1])
        self.assertEqual(tab.table_rows(), [])
        self.assertFalse(self.app.busy)

    def test_missing_source_is_validated(self):
        self.app.benchmark_tab.start()
        self.assertFalse(self.app.busy)
        self.assertEqual(self.dialogs.errors[-1][0], "Isian belum lengkap")


class CancellationAndShutdownTests(GuiCase):
    def start_slow_compress(self):
        source = self.slow_source()
        tab = self.app.compress_tab
        tab.set_source(str(source))
        tab.algo_var.set("LZ77")
        tab.start()
        # tunggu sampai pesan progres pertama tiba (proses benar-benar berjalan)
        self.pump(lambda: ("%" in self.app.status_var.get()) or not self.app.busy)
        return source, tab

    def leftovers(self):
        return sorted(p.name for p in self.tmp.iterdir() if p.suffix in (".part", ".kres") or ".part" in p.name)

    def test_controls_are_disabled_while_busy_and_restored_after(self):
        source = self.slow_source(1.0)
        tab = self.app.compress_tab
        tab.set_source(str(source))
        tab.start()
        self.assertTrue(self.app.busy)
        for widget in (tab.start_button, tab.pick_file, tab.pick_folder, tab.source_entry, tab.output_entry,
                       self.app.decompress_tab.start_button, self.app.benchmark_tab.start_button):
            self.assertTrue(widget.instate(["disabled"]), widget)
        self.assertFalse(self.app.cancel_button.instate(["disabled"]))
        with self.assertRaises(RuntimeError):  # dua operasi tidak boleh berjalan bersamaan
            self.app.run_task("lagi", lambda p, c: None, lambda r: None)
        self.app.cancel()
        self.pump()
        self.assertFalse(tab.start_button.instate(["disabled"]))
        self.assertTrue(self.app.cancel_button.instate(["disabled"]))

    def test_cancel_button_stops_compression_and_cleans_up(self):
        source, tab = self.start_slow_compress()
        self.assertTrue(self.app.busy, "proses terlalu cepat selesai untuk menguji pembatalan")
        self.app.cancel_button.invoke()
        self.assertIn("Membatalkan", self.app.status_var.get())
        self.assertTrue(self.app.cancel_button.instate(["disabled"]))
        self.pump()
        self.assertEqual(self.app.status_var.get(), "Dibatalkan oleh pengguna.")
        self.assertEqual(self.dialogs.errors, [])  # pembatalan bukan error: tanpa dialog
        self.assertEqual(self.leftovers(), [])
        self.assertEqual(tab.result.rows(), [])
        self.assertEqual(float(self.app.progress.cget("value")), 0.0)

    def test_cancel_when_idle_does_nothing(self):
        self.app.cancel()
        self.assertFalse(self.app.busy)

    def test_closing_while_busy_asks_then_cancels_and_cleans_up(self):
        self.start_slow_compress()
        self.assertTrue(self.app.busy)
        self.dialogs.answer = True
        self.app.on_close()
        self.assertEqual(len(self.dialogs.questions), 1)
        self.assertIn("Proses masih berjalan", self.dialogs.questions[0][1])
        self.pump(lambda: self.app.destroyed)
        self.assertTrue(self.app.destroyed)
        self.app.runner.join(10)
        self.assertFalse(self.app.runner.is_alive())
        self.assertEqual(self.leftovers(), [])

    def test_declining_to_close_keeps_the_task_running(self):
        self.start_slow_compress()
        self.dialogs.answer = False
        self.app.on_close()
        self.assertFalse(self.app.destroyed)
        self.assertTrue(self.app.busy)
        self.assertFalse(self.app.runner._cancel.is_set())
        self.app.cancel()
        self.pump()
        self.assertFalse(self.app.destroyed)

    def test_closing_gives_up_waiting_after_deadline(self):
        gate = threading.Event()
        self.app.SHUTDOWN_WAIT = 0.1
        self.app.run_task("macet", lambda progress, cancel: gate.wait(30), lambda r: None)
        self.dialogs.answer = True
        self.app.on_close()
        self.pump(lambda: self.app.destroyed, timeout=5)
        self.assertTrue(self.app.destroyed)
        gate.set()  # lepaskan thread daemon

    def test_no_polling_callbacks_after_destroy(self):
        self.app.on_close()
        time.sleep(self.app.POLL_MS / 1000 * 3)
        self.assertEqual(self.callback_errors, [])

    def test_worker_only_posts_messages_and_never_touches_widgets(self):
        """Pekerja berjalan di thread lain, sementara semua pembaruan widget terjadi di thread utama."""
        main_thread = threading.current_thread()
        widget_threads: set[threading.Thread] = set()
        original = self.app.status_var.set

        def spy(value):
            widget_threads.add(threading.current_thread())
            original(value)

        self.app.status_var.set = spy
        worker_threads: list[threading.Thread] = []

        def func(progress, cancel):
            worker_threads.append(threading.current_thread())
            for i in range(0, 101):
                progress(i, 100)
                time.sleep(0.002)
            return "ok"

        got = []
        self.app.run_task("Uji…", func, got.append)
        self.pump()
        self.assertEqual(got, ["ok"])
        self.assertEqual(widget_threads, {main_thread})
        self.assertNotIn(main_thread, worker_threads)

    def test_task_that_fails_unexpectedly_is_reported_without_traceback_dialog(self):
        def func(progress, cancel):
            raise KeyError("internal")

        buffer = io.StringIO()
        with contextlib.redirect_stderr(buffer):
            self.app.run_task("Uji…", func, lambda r: None)
            self.pump()
        title, message = self.dialogs.errors[-1]
        self.assertIn("tak terduga", title)
        self.assertNotIn("Traceback", message)
        self.assertFalse(self.app.busy)

    def test_chained_tasks_from_a_result_handler(self):
        order = []

        def first_done(_):
            order.append("satu")
            self.app.run_task("kedua", lambda p, c: "b", lambda r: order.append(r))

        self.app.run_task("pertama", lambda p, c: "a", first_done)
        self.pump()
        self.assertEqual(order, ["satu", "b"])


if __name__ == "__main__":
    unittest.main()
