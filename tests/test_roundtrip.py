"""Unit test API publik: roundtrip, berkas atomik, progres, pembatalan + pembersihan, benchmark."""
from __future__ import annotations

import hashlib
import os
import random
import struct
import tempfile
import threading
import unittest
from pathlib import Path

from core import compressor
from core.container import MAX_CHUNK_SIZE, Algorithm, IntegrityError
from core.compressor import OperationCancelled

ALL_ALGORITHMS = (Algorithm.RLE, Algorithm.HUFFMAN, Algorithm.LZ77)


def text_data(size: int, seed: int = 21) -> bytes:
    rng = random.Random(seed)
    words = [b"kompresi", b"berkas", b"algoritma", b"huffman", b"lempel", b"ziv", b"data", b"chunk"]
    out = bytearray()
    while len(out) < size:
        out += rng.choice(words) + rng.choice([b" ", b", ", b".\n"])
    return bytes(out[:size])


def sample_datasets() -> dict[str, bytes]:
    rng = random.Random(22)
    return {
        "kosong": b"",
        "satu byte": b"x",
        "kecil": b"hello, world!",
        "teks 100 KB": text_data(100_000),
        "run nol 150 KB": bytes(150_000),
        "biner 0x00-0xFF": bytes(range(256)) * 300,
        "acak 140 KB": rng.randbytes(140_000),
        "campuran": text_data(30_000) + rng.randbytes(30_000) + bytes(30_000),
    }


class TempDirTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def listing(self, folder: Path | None = None) -> list[str]:
        return sorted(os.listdir(folder or self.dir))


class RoundtripTests(unittest.TestCase):
    def test_all_algorithms_all_datasets(self):
        for label, data in sample_datasets().items():
            for algo in ALL_ALGORITHMS:
                with self.subTest(data=label, algo=algo.name):
                    packed = compressor.compress(data, algo)
                    unpacked = compressor.decompress(packed.data)
                    self.assertEqual(unpacked.data, data)
                    self.assertEqual(unpacked.algorithm, algo)
                    self.assertEqual(packed.original_size, len(data))
                    self.assertEqual(packed.compressed_size, len(packed.data))
                    self.assertEqual(packed.sha256, hashlib.sha256(data).hexdigest())
                    self.assertEqual(unpacked.sha256, packed.sha256)
                    self.assertEqual(unpacked.original_size, len(data))
                    self.assertEqual(unpacked.compressed_size, len(packed.data))

    def test_compressible_data_shrinks_and_incompressible_is_stored(self):
        zeros = bytes(150_000)
        noise = random.Random(23).randbytes(140_000)
        # LZ77 dibatasi match 18 byte per token 2 byte (~11,9%); RLE ~1,6%; Huffman simbol tunggal ~0%
        max_ratio = {Algorithm.RLE: 0.03, Algorithm.HUFFMAN: 0.01, Algorithm.LZ77: 0.15}
        for algo in ALL_ALGORITHMS:
            with self.subTest(algo=algo.name):
                small = compressor.compress(zeros, algo)
                self.assertLess(small.compressed_size, len(zeros) * max_ratio[algo])
                self.assertEqual(small.stored_chunks, 0)
                big = compressor.compress(noise, algo)
                self.assertEqual(big.stored_chunks, big.chunk_count)
                # stored: hanya overhead header/chunk/digest, tanpa ekspansi dari algoritma
                self.assertLessEqual(big.compressed_size, len(noise) + 100)

    def test_chunk_boundaries(self):
        rng = random.Random(24)
        for size in (0, 1, 99, 100, 101, 199, 200, 201, 1000):
            data = text_data(size, seed=size) if size % 2 else rng.randbytes(size)
            for algo in ALL_ALGORITHMS:
                with self.subTest(size=size, algo=algo.name):
                    packed = compressor.compress(data, algo, chunk_size=100)
                    self.assertEqual(packed.chunk_count, -(-size // 100))
                    self.assertEqual(compressor.decompress(packed.data).data, data)

    def test_source_types_give_identical_output(self):
        data = text_data(5000)
        reference = compressor.compress(data, "lz77", name="a.txt").data
        self.assertEqual(compressor.compress(bytearray(data), "lz77", name="a.txt").data, reference)
        self.assertEqual(compressor.compress(memoryview(data), "lz77", name="a.txt").data, reference)
        self.assertEqual(compressor.decompress(bytearray(reference)).data, data)
        self.assertEqual(compressor.decompress(memoryview(reference)).data, data)

    def test_algorithm_given_as_string(self):
        for text, algo in (("rle", Algorithm.RLE), ("HUFFMAN", Algorithm.HUFFMAN), ("kres", Algorithm.LZ77)):
            self.assertEqual(compressor.compress(b"abc" * 50, text).algorithm, algo)

    def test_invalid_arguments(self):
        with self.assertRaises(ValueError):
            compressor.compress(b"x", "zip")
        for size in (0, -1, MAX_CHUNK_SIZE + 1, 1.5, "64"):
            with self.subTest(chunk_size=size), self.assertRaises(ValueError):
                compressor.compress(b"x", Algorithm.RLE, chunk_size=size)


class FileTests(TempDirTestCase):
    def test_file_roundtrip_each_algorithm(self):
        data = text_data(150_000)
        for algo in ALL_ALGORITHMS:
            with self.subTest(algo=algo.name):
                work = self.dir / algo.name
                work.mkdir()
                source = work / "laporan.txt"
                source.write_bytes(data)
                packed = compressor.compress(source, algo, output=work)
                self.assertEqual(packed.output_path, work / ("laporan.txt" + algo.extension))
                self.assertTrue(packed.output_path.is_file())
                self.assertEqual(packed.compressed_size, packed.output_path.stat().st_size)
                self.assertIsNone(packed.data)

                restored_dir = work / "hasil"
                restored_dir.mkdir()
                unpacked = compressor.decompress(packed.output_path, output=restored_dir)
                self.assertEqual(unpacked.name, "laporan.txt")
                self.assertEqual(unpacked.output_path, restored_dir / "laporan.txt")
                self.assertEqual(unpacked.output_path.read_bytes(), data)
                self.assertEqual(self.listing(work), ["hasil", "laporan.txt", "laporan.txt" + algo.extension])
                self.assertEqual(self.listing(restored_dir), ["laporan.txt"])

    def test_file_output_is_byte_identical_to_memory_output(self):
        data = text_data(70_000)
        source = self.dir / "doc.txt"
        source.write_bytes(data)
        in_memory = compressor.compress(data, "huffman", name="doc.txt").data
        on_disk = compressor.compress(source, "huffman", output=self.dir / "doc.out").output_path
        self.assertEqual(on_disk.read_bytes(), in_memory)

    def test_empty_file_roundtrip(self):
        source = self.dir / "kosong.bin"
        source.write_bytes(b"")
        packed = compressor.compress(source, "rle", output=self.dir / "kosong.rle")
        unpacked = compressor.decompress(packed.output_path, output=self.dir / "kembali.bin")
        self.assertEqual(unpacked.output_path.read_bytes(), b"")
        self.assertEqual(unpacked.original_size, 0)

    def test_explicit_output_file_path(self):
        source = self.dir / "a.txt"
        source.write_bytes(b"isi berkas " * 100)
        packed = compressor.compress(source, "lz77", output=self.dir / "terserah.nama")
        self.assertEqual(packed.output_path.name, "terserah.nama")
        restored = compressor.decompress(packed.output_path, output=self.dir / "pulih.txt")
        self.assertEqual(restored.output_path.read_bytes(), source.read_bytes())

    def test_unnamed_data_decompresses_to_default_name(self):
        packed = compressor.compress(b"data tanpa nama" * 20, "rle")
        unpacked = compressor.decompress(packed.data, output=self.dir)
        self.assertEqual(unpacked.output_path.name, "output")

    def test_overwrite_policy(self):
        source = self.dir / "a.txt"
        source.write_bytes(b"abc" * 100)
        target = self.dir / "a.out"
        target.write_bytes(b"LAMA")
        with self.assertRaises(FileExistsError):
            compressor.compress(source, "rle", output=target)
        self.assertEqual(target.read_bytes(), b"LAMA")
        self.assertEqual(self.listing(), ["a.out", "a.txt"])  # tidak ada berkas sementara
        compressor.compress(source, "rle", output=target, overwrite=True)
        self.assertNotEqual(target.read_bytes(), b"LAMA")

    def test_decompress_does_not_clobber_original_by_default(self):
        source = self.dir / "x.txt"
        source.write_bytes(b"asli " * 100)
        packed = compressor.compress(source, "rle", output=self.dir)
        with self.assertRaises(FileExistsError):
            compressor.decompress(packed.output_path, output=self.dir)
        self.assertEqual(source.read_bytes(), b"asli " * 100)

    def test_output_must_differ_from_source(self):
        source = self.dir / "a.bin"
        source.write_bytes(b"data" * 100)
        with self.assertRaises(ValueError):
            compressor.compress(source, "rle", output=source, overwrite=True)
        self.assertEqual(source.read_bytes(), b"data" * 100)
        self.assertEqual(self.listing(), ["a.bin"])

    def test_missing_source(self):
        # folder sebagai sumber kini didukung (Fase 6); lihat tests/test_archiver.py
        with self.assertRaises(FileNotFoundError):
            compressor.compress(self.dir / "tidak-ada.txt", "rle")
        with self.assertRaises(FileNotFoundError):
            compressor.decompress(self.dir / "tidak-ada.kres")

    def test_missing_output_folder(self):
        source = self.dir / "a.txt"
        source.write_bytes(b"abc")
        with self.assertRaises(FileNotFoundError):
            compressor.compress(source, "rle", output=self.dir / "tidak" / "ada.rle")
        self.assertEqual(self.listing(), ["a.txt"])

    def test_output_folder_uses_derived_name_and_rejects_name_clash_with_folder(self):
        source = self.dir / "a.txt"
        source.write_bytes(b"abc" * 10)
        out = self.dir / "keluaran"
        out.mkdir()
        # nama turunan "a.txt.rle" sudah dipakai oleh sebuah folder -> ditolak, tidak ditimpa
        (out / "a.txt.rle").mkdir()
        with self.assertRaises(IsADirectoryError):
            compressor.compress(source, "rle", output=out, overwrite=True)
        self.assertEqual(self.listing(out), ["a.txt.rle"])
        self.assertTrue((out / "a.txt.rle").is_dir())

    def test_max_output_size_for_files(self):
        packed = compressor.compress(bytes(10_000), "rle", name="n.bin")
        with self.assertRaises(ValueError):
            compressor.decompress(packed.data, output=self.dir / "n.bin", max_output_size=100)
        self.assertEqual(self.listing(), [])


class ProgressTests(TempDirTestCase):
    def test_progress_sequence_compress_and_decompress(self):
        data = text_data(1000)
        calls: list[tuple[int, int]] = []
        packed = compressor.compress(data, "huffman", chunk_size=100,
                                     progress_callback=lambda d, t: calls.append((d, t)))
        self.assertEqual(calls[0], (0, 1000))
        self.assertEqual(calls[-1], (1000, 1000))
        self.assertEqual(len(calls), 11)
        self.assertEqual([c[0] for c in calls], sorted(c[0] for c in calls))
        self.assertTrue(all(total == 1000 for _, total in calls))

        calls.clear()
        compressor.decompress(packed.data, progress_callback=lambda d, t: calls.append((d, t)))
        self.assertEqual(calls[0], (0, 1000))
        self.assertEqual(calls[-1], (1000, 1000))
        self.assertEqual(len(calls), 11)

    def test_progress_for_empty_data(self):
        calls: list[tuple[int, int]] = []
        compressor.compress(b"", "rle", progress_callback=lambda d, t: calls.append((d, t)))
        self.assertEqual(calls, [(0, 0)])

    def test_progress_for_file_source(self):
        source = self.dir / "a.bin"
        source.write_bytes(text_data(450))
        calls: list[tuple[int, int]] = []
        compressor.compress(source, "lz77", chunk_size=100, progress_callback=lambda d, t: calls.append((d, t)))
        self.assertEqual([d for d, _ in calls], [0, 100, 200, 300, 400, 450])

    def test_exception_in_callback_cleans_up(self):
        source = self.dir / "a.bin"
        source.write_bytes(text_data(500))

        def explode(done, total):
            if done >= 200:
                raise RuntimeError("callback gagal")

        with self.assertRaises(RuntimeError):
            compressor.compress(source, "rle", output=self.dir / "a.rle", chunk_size=100, progress_callback=explode)
        self.assertEqual(self.listing(), ["a.bin"])


class CancellationTests(TempDirTestCase):
    def setUp(self):
        super().setUp()
        self.source = self.dir / "besar.txt"
        self.source.write_bytes(text_data(1000))

    def test_cancel_event_set_before_start(self):
        event = threading.Event()
        event.set()
        with self.assertRaises(OperationCancelled):
            compressor.compress(b"data" * 100, "rle", cancel_event=event)
        with self.assertRaises(OperationCancelled):
            compressor.compress(self.source, "rle", output=self.dir / "x.rle", cancel_event=event)
        self.assertEqual(self.listing(), ["besar.txt"])

    def test_is_cancelled_callable(self):
        with self.assertRaises(OperationCancelled):
            compressor.compress(b"data" * 100, "huffman", is_cancelled=lambda: True)
        packed = compressor.compress(b"data" * 100, "huffman")
        with self.assertRaises(OperationCancelled):
            compressor.decompress(packed.data, is_cancelled=lambda: True)

    def test_cancel_midway_removes_partial_output(self):
        for algo in ALL_ALGORITHMS:
            with self.subTest(algo=algo.name):
                event = threading.Event()

                def cancel_after_first_chunk(done, total):
                    if done >= 100:
                        event.set()

                with self.assertRaises(OperationCancelled):
                    compressor.compress(self.source, algo, output=self.dir / "hasil.bin", chunk_size=100,
                                        progress_callback=cancel_after_first_chunk, cancel_event=event)
                self.assertEqual(self.listing(), ["besar.txt"])  # tak ada hasil parsial, tak ada .part

    def test_cancel_midway_keeps_existing_destination_untouched(self):
        target = self.dir / "sudah-ada.bin"
        target.write_bytes(b"ISI LAMA")
        event = threading.Event()
        with self.assertRaises(OperationCancelled):
            compressor.compress(self.source, "lz77", output=target, overwrite=True, chunk_size=100,
                                progress_callback=lambda d, t: event.set() if d >= 300 else None,
                                cancel_event=event)
        self.assertEqual(target.read_bytes(), b"ISI LAMA")
        self.assertEqual(self.listing(), ["besar.txt", "sudah-ada.bin"])

    def test_cancel_during_decompress_removes_partial_output(self):
        packed = compressor.compress(self.source, "huffman", output=self.dir / "besar.huff", chunk_size=100)
        before = self.listing()
        event = threading.Event()
        with self.assertRaises(OperationCancelled):
            compressor.decompress(packed.output_path, output=self.dir / "pulih.txt",
                                  progress_callback=lambda d, t: event.set() if d >= 200 else None,
                                  cancel_event=event)
        self.assertEqual(self.listing(), before)

    def test_cancel_from_another_thread(self):
        data = text_data(300_000)
        event = threading.Event()
        started = threading.Event()
        outcome: list[BaseException | None] = []

        def worker():
            try:
                compressor.compress(data, "lz77", output=self.dir / "t.kres", chunk_size=4096,
                                    progress_callback=lambda d, t: started.set(), cancel_event=event)
                outcome.append(None)
            except BaseException as exc:  # noqa: BLE001 - dicatat untuk asersi
                outcome.append(exc)

        thread = threading.Thread(target=worker)
        thread.start()
        self.assertTrue(started.wait(10))
        event.set()
        thread.join(30)
        self.assertFalse(thread.is_alive())
        # Bila pembatalan datang terlalu lambat proses bisa selesai; keduanya valid, tetapi tak ada sisa.
        if outcome[0] is None:
            self.assertEqual(self.listing(), ["besar.txt", "t.kres"])
        else:
            self.assertIsInstance(outcome[0], OperationCancelled)
            self.assertEqual(self.listing(), ["besar.txt"])


class FailureCleanupTests(TempDirTestCase):
    def make_container(self, algo="lz77") -> Path:
        source = self.dir / "doc.txt"
        source.write_bytes(text_data(1000))
        return compressor.compress(source, algo, output=self.dir / "doc.bin", chunk_size=200).output_path

    def test_corrupt_file_leaves_no_output(self):
        packed = self.make_container("rle")  # stored: error baru terdeteksi di akhir (digest)
        blob = bytearray(packed.read_bytes())
        blob[len(blob) // 2] ^= 0x01
        packed.write_bytes(bytes(blob))
        before = self.listing()
        with self.assertRaises(IntegrityError):
            compressor.decompress(packed, output=self.dir / "pulih.txt")
        self.assertEqual(self.listing(), before)

    def test_corrupt_file_keeps_existing_destination(self):
        packed = self.make_container("huffman")
        blob = bytearray(packed.read_bytes())
        blob[-1] ^= 0x80  # digest
        packed.write_bytes(bytes(blob))
        target = self.dir / "pulih.txt"
        target.write_bytes(b"JANGAN DISENTUH")
        with self.assertRaises(IntegrityError):
            compressor.decompress(packed, output=target, overwrite=True)
        self.assertEqual(target.read_bytes(), b"JANGAN DISENTUH")
        self.assertFalse([n for n in self.listing() if n.endswith(".part")])

    def test_truncated_file_leaves_no_output(self):
        packed = self.make_container("lz77")
        packed.write_bytes(packed.read_bytes()[:-40])
        before = self.listing()
        with self.assertRaises(ValueError):
            compressor.decompress(packed, output=self.dir / "pulih.txt")
        self.assertEqual(self.listing(), before)

    def test_failure_after_first_chunk_leaves_no_output(self):
        # chunk pertama valid dan sudah ditulis ke berkas sementara, chunk kedua korup
        data = random.Random(31).randbytes(400)
        packed = compressor.compress(data, "huffman", chunk_size=200)
        blob = bytearray(packed.data)
        blob[-40] ^= 0x04  # di dalam payload stored chunk kedua
        path = self.dir / "dua.bin"
        path.write_bytes(bytes(blob))
        before = self.listing()
        with self.assertRaises(IntegrityError):
            compressor.decompress(path, output=self.dir / "pulih.bin")
        self.assertEqual(self.listing(), before)

    def test_not_a_container_file(self):
        junk = self.dir / "bukan.kres"
        junk.write_bytes(b"ini bukan kontainer apa pun")
        with self.assertRaises(ValueError):
            compressor.decompress(junk, output=self.dir / "x")
        self.assertEqual(self.listing(), ["bukan.kres"])

    def test_source_file_handles_are_released(self):
        # TemporaryDirectory gagal dibersihkan di Windows bila ada handle yang masih terbuka
        source = self.dir / "a.txt"
        source.write_bytes(text_data(500))
        event = threading.Event()
        event.set()
        with self.assertRaises(OperationCancelled):
            compressor.compress(source, "rle", output=self.dir / "a.rle", cancel_event=event)
        source.unlink()  # gagal dengan PermissionError bila handle masih terbuka
        self.assertEqual(self.listing(), [])


class BenchmarkTests(unittest.TestCase):
    def test_returns_all_algorithms_with_metrics(self):
        data = text_data(60_000)
        results = compressor.benchmark(data)
        self.assertEqual([r.algorithm for r in results], list(ALL_ALGORITHMS))
        for r in results:
            with self.subTest(algo=r.algorithm.name):
                self.assertEqual(r.original_size, len(data))
                self.assertTrue(r.lossless)
                self.assertGreater(r.compressed_size, 0)
                self.assertAlmostEqual(r.ratio, r.compressed_size / len(data))
                self.assertGreaterEqual(r.encode_seconds, 0)
                self.assertGreaterEqual(r.decode_seconds, 0)
                self.assertEqual(r.chunk_count, 1)
                # ukuran sama persis dengan hasil compress() yang sebenarnya
                self.assertEqual(r.compressed_size, compressor.compress(data, r.algorithm).compressed_size)

    def test_repetitive_text_ranking(self):
        data = b"The quick brown fox jumps over the lazy dog. " * 1000
        by_algo = {r.algorithm: r for r in compressor.benchmark(data)}
        self.assertLess(by_algo[Algorithm.LZ77].ratio, by_algo[Algorithm.HUFFMAN].ratio)
        self.assertLess(by_algo[Algorithm.HUFFMAN].ratio, by_algo[Algorithm.RLE].ratio)

    def test_incompressible_data_reports_stored_chunks(self):
        data = random.Random(41).randbytes(100_000)
        for r in compressor.benchmark(data):
            with self.subTest(algo=r.algorithm.name):
                self.assertTrue(r.lossless)
                self.assertEqual(r.stored_chunks, r.chunk_count)
                self.assertLess(r.ratio, 1.001)

    def test_empty_data(self):
        for r in compressor.benchmark(b""):
            self.assertTrue(r.lossless)
            self.assertEqual(r.original_size, 0)
            self.assertIsNone(r.ratio)

    def test_subset_of_algorithms_and_string_names(self):
        results = compressor.benchmark(b"abc" * 1000, ["lz77", Algorithm.RLE])
        self.assertEqual([r.algorithm for r in results], [Algorithm.LZ77, Algorithm.RLE])

    def test_path_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "data.txt"
            path.write_bytes(text_data(20_000))
            results = compressor.benchmark(path, ["huffman"])
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0].lossless)

    def test_multi_chunk(self):
        results = compressor.benchmark(text_data(1000), chunk_size=100)
        self.assertTrue(all(r.chunk_count == 10 and r.lossless for r in results))

    def test_progress_is_monotonic_and_reaches_total(self):
        data = text_data(3000)
        calls: list[tuple[int, int]] = []
        compressor.benchmark(data, chunk_size=1000, progress_callback=lambda d, t: calls.append((d, t)))
        total = len(data) * 2 * 3
        self.assertTrue(all(t == total for _, t in calls))
        done = [d for d, _ in calls]
        self.assertEqual(done, sorted(done))
        self.assertEqual(done[-1], total)

    def test_cancellation(self):
        event = threading.Event()
        with self.assertRaises(OperationCancelled):
            compressor.benchmark(text_data(5000), chunk_size=1000,
                                 progress_callback=lambda d, t: event.set() if d >= 1000 else None,
                                 cancel_event=event)
        with self.assertRaises(OperationCancelled):
            compressor.benchmark(b"abc", is_cancelled=lambda: True)

    def test_invalid_algorithm(self):
        with self.assertRaises(ValueError):
            compressor.benchmark(b"abc", ["zip"])


if __name__ == "__main__":
    unittest.main()
