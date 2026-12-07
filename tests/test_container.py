"""Unit test format kontainer: header, chunk, stored mode, digest, input korup, anti decompression bomb."""
from __future__ import annotations

import hashlib
import io
import random
import struct
import unittest
from types import SimpleNamespace
from unittest import mock

from algorithms import huffman, lz77, rle
from core import container, compressor
from core.container import Algorithm, ContainerHeader, IntegrityError

ALL_ALGORITHMS = (Algorithm.RLE, Algorithm.HUFFMAN, Algorithm.LZ77)


def pseudo_text(size: int, seed: int = 7) -> bytes:
    rng = random.Random(seed)
    words = ["alpha", "beta", "gamma", "delta", "kompresi", "berkas", "data", "huffman", "lempel", "ziv"]
    out = bytearray()
    while len(out) < size:
        out += rng.choice(words).encode() + rng.choice([b" ", b", ", b". ", b"\n"])
    return bytes(out[:size])


def runny_text(size: int, seed: int = 8) -> bytes:
    """Teks dengan run karakter berulang: terkompresi oleh RLE, Huffman, dan LZ77 sekaligus."""
    rng = random.Random(seed)
    words = [b"alpha", b"beta", b"gamma", b"kompresi", b"berkas", b"huffman"]
    out = bytearray()
    while len(out) < size:
        out += rng.choice(words) + bytes([rng.choice(b"=-*#")]) * rng.randrange(6, 30)
    return bytes(out[:size])


def copy_once_data(size: int, seed: int = 9) -> bytes:
    """Segmen acak yang disalin tepat sekali: tiap match LZ77 hanya punya satu sumber yang sah."""
    rng = random.Random(seed)
    out = bytearray()
    while len(out) < size:
        segment = rng.randbytes(80)
        out += segment + rng.randbytes(40) + segment
    return bytes(out[:size])


def build(data: bytes, algorithm, **kwargs) -> bytes:
    return compressor.compress(data, algorithm, **kwargs).data


def raw_header(*, magic=b"KRES", version=1, algo=1, flags=0, chunk_size=64 * 1024,
               original=0, name=b"", ext=b"") -> bytes:
    """Susun header mentah (dengan cek header yang benar) untuk menguji validasi per-field."""
    body = (struct.pack(">4sBBBIQH", magic, version, algo, flags, chunk_size, original, len(name))
            + name + bytes([len(ext)]) + ext)
    return body + hashlib.sha256(body).digest()[:4]


def parse_layout(blob: bytes):
    """Kembalikan (header, akhir_header, [(mode, offset_payload, panjang_payload)], offset_digest)."""
    stream = io.BytesIO(blob)
    header = ContainerHeader.read(stream)
    header_end = pos = stream.tell()
    records = []
    for _ in range(header.chunk_count):
        mode, length = struct.unpack(">BI", blob[pos:pos + 5])
        records.append((mode, pos + 5, length))
        pos += 5 + length
    return header, header_end, records, pos


def flip(blob: bytes, byte_index: int, bit: int) -> bytes:
    tampered = bytearray(blob)
    tampered[byte_index] ^= 1 << bit
    return bytes(tampered)


class HeaderFormatTests(unittest.TestCase):
    def test_exact_bytes_of_empty_container(self):
        blob = build(b"", Algorithm.RLE, name="a.txt", chunk_size=1000)
        body = (b"KRES" + bytes([1, 1, 0]) + struct.pack(">IQH", 1000, 0, 1) + b"a"
                + bytes([4]) + b".txt")
        expected = body + hashlib.sha256(body).digest()[:4] + hashlib.sha256(b"").digest()
        self.assertEqual(blob, expected)

    def test_header_fields_for_each_algorithm(self):
        for algo, ext in zip(ALL_ALGORITHMS, (".rle", ".huff", ".kres")):
            with self.subTest(algo=algo):
                self.assertEqual(algo.extension, ext)
                blob = build(b"hello world", algo, name="laporan.final.docx", chunk_size=4)
                header, _, records, _ = parse_layout(blob)
                self.assertEqual(blob[:4], b"KRES")
                self.assertEqual(header.algorithm, algo)
                self.assertEqual(blob[5], int(algo))
                self.assertEqual(header.original_size, 11)
                self.assertEqual(header.name, "laporan.final")
                self.assertEqual(header.ext, ".docx")
                self.assertEqual(header.original_filename, "laporan.final.docx")
                self.assertEqual(header.chunk_size, 4)
                self.assertEqual(len(records), 3)  # ceil(11 / 4)

    def test_digest_is_sha256_of_original_data_at_end(self):
        data = pseudo_text(5000)
        for algo in ALL_ALGORITHMS:
            with self.subTest(algo=algo):
                blob = build(data, algo, chunk_size=1000)
                self.assertEqual(len(blob[-32:]), 32)
                self.assertEqual(blob[-32:], hashlib.sha256(data).digest())

    def test_header_check_is_truncated_sha256_of_header(self):
        blob = build(b"x" * 10, Algorithm.LZ77, name="n.bin")
        _, header_end, _, _ = parse_layout(blob)
        self.assertEqual(blob[header_end - 4:header_end], hashlib.sha256(blob[:header_end - 4]).digest()[:4])

    def test_output_is_deterministic(self):
        data = pseudo_text(20_000)
        for algo in ALL_ALGORITHMS:
            with self.subTest(algo=algo):
                self.assertEqual(build(data, algo, name="a.txt", chunk_size=4096),
                                 build(data, algo, name="a.txt", chunk_size=4096))

    def test_chunk_layout_sizes(self):
        blob = build(pseudo_text(250), Algorithm.HUFFMAN, chunk_size=100)
        header, _, records, digest_at = parse_layout(blob)
        self.assertEqual(header.chunk_count, 3)
        self.assertEqual([header.chunk_raw_size(i) for i in range(3)], [100, 100, 50])
        self.assertEqual(digest_at + 32, len(blob))
        with self.assertRaises(IndexError):
            header.chunk_raw_size(3)

    def test_unicode_name_roundtrip(self):
        blob = build(b"data", Algorithm.RLE, name="berkas ünïcode ✓.tar.gz")
        header, *_ = parse_layout(blob)
        self.assertEqual(header.name, "berkas ünïcode ✓.tar")
        self.assertEqual(header.ext, ".gz")

    def test_invalid_names_rejected_at_compress(self):
        for bad in ("a/b.txt", "a\\b.txt", "..", "x\x00y.txt", "tab\t.txt", "n" * 2000 + ".txt"):
            with self.subTest(name=bad[:12]), self.assertRaises(ValueError):
                compressor.compress(b"data", Algorithm.RLE, name=bad)

    def test_windows_illegal_and_reserved_names_rejected(self):
        bad_names = [
            "CON", "con.txt", "PRN.log", "Aux", "NUL.tar.gz", "COM1", "com9.txt", "LPT1", "lpt9.dat",
            "a:b.txt", "q?.txt", 'a"b.txt', "a<b>.txt", "a|b.txt", "star*.txt",
            "trailing.", "trailing ", "...", "ctl\x7f.txt",
        ]
        for bad in bad_names:
            with self.subTest(name=bad), self.assertRaises(ValueError):
                compressor.compress(b"data", Algorithm.RLE, name=bad)

    def test_legal_lookalike_names_accepted(self):
        for good in ("CONSOLE.txt", "com10.txt", "COM0", "lpt.txt", ".hidden", "a b.txt", "a..b", "file.con.txt",
                     "ünïcödé ✓.txt", "x" * 200 + ".txt"):
            with self.subTest(name=good[:20]):
                blob = build(b"data", Algorithm.RLE, name=good)
                self.assertEqual(parse_layout(blob)[0].original_filename, good)

    def test_archive_flag_is_accepted_and_roundtrips(self):
        header = ContainerHeader(Algorithm.LZ77, 5, name="proyek", is_archive=True)
        self.assertEqual(header.to_bytes()[6], container.FLAG_ARCHIVE)
        parsed = ContainerHeader.read(io.BytesIO(header.to_bytes()))
        self.assertTrue(parsed.is_archive)
        plain = ContainerHeader.read(io.BytesIO(ContainerHeader(Algorithm.LZ77, 5).to_bytes()))
        self.assertFalse(plain.is_archive)
        self.assertEqual(ContainerHeader(Algorithm.LZ77, 5).to_bytes()[6], 0)

    def test_algorithm_parse(self):
        self.assertIs(Algorithm.parse("RLE"), Algorithm.RLE)
        self.assertIs(Algorithm.parse(" huffman "), Algorithm.HUFFMAN)
        self.assertIs(Algorithm.parse(".huff"), Algorithm.HUFFMAN)
        self.assertIs(Algorithm.parse("kres"), Algorithm.LZ77)
        self.assertIs(Algorithm.parse(3), Algorithm.LZ77)
        for bad in ("zip", "", 0, 4):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                Algorithm.parse(bad)


class StoredModeTests(unittest.TestCase):
    def test_incompressible_data_is_stored(self):
        data = random.Random(1).randbytes(300)
        for algo in ALL_ALGORITHMS:
            with self.subTest(algo=algo):
                result = compressor.compress(data, algo, chunk_size=100)
                _, _, records, _ = parse_layout(result.data)
                self.assertEqual([r[0] for r in records], [0, 0, 0])
                self.assertEqual(result.stored_chunks, 3)
                # stored: payload persis sebesar data asli, tanpa ekspansi dari algoritma
                self.assertEqual([r[2] for r in records], [100, 100, 100])
                self.assertEqual(compressor.decompress(result.data).data, data)

    def test_compressible_data_is_not_stored(self):
        for algo in ALL_ALGORITHMS:
            with self.subTest(algo=algo):
                result = compressor.compress(bytes(300), algo, chunk_size=100)
                self.assertEqual(result.stored_chunks, 0)
                self.assertLess(result.compressed_size, 300)

    def test_mode_is_chosen_per_chunk(self):
        data = random.Random(2).randbytes(100) + bytes(100)
        for algo in ALL_ALGORITHMS:
            with self.subTest(algo=algo):
                result = compressor.compress(data, algo, chunk_size=100)
                _, _, records, _ = parse_layout(result.data)
                self.assertEqual([r[0] for r in records], [0, 1])
                self.assertEqual(compressor.decompress(result.data).data, data)

    def test_threshold_is_compressed_size_greater_or_equal_to_raw(self):
        same = SimpleNamespace(encode=lambda raw: bytes(raw), decode=lambda p: p)
        smaller = SimpleNamespace(encode=lambda raw: bytes(raw)[:-1], decode=lambda p: p)
        raw = b"0123456789"
        with mock.patch.dict(container._CODECS, {Algorithm.RLE: same}):
            self.assertEqual(container.encode_chunk(Algorithm.RLE, raw), (container.MODE_STORED, raw))
        with mock.patch.dict(container._CODECS, {Algorithm.RLE: smaller}):
            self.assertEqual(container.encode_chunk(Algorithm.RLE, raw), (container.MODE_COMPRESSED, raw[:-1]))


class StructureErrorTests(unittest.TestCase):
    """Struktur rusak -> ValueError."""

    def test_not_a_container(self):
        for blob in (b"", b"K", b"KRE", b"hello world, bukan kontainer", bytes(100), random.Random(3).randbytes(200)):
            with self.subTest(blob=blob[:8]), self.assertRaises(ValueError):
                compressor.decompress(blob)

    def test_bad_magic(self):
        blob = bytearray(build(b"data", Algorithm.RLE))
        blob[0:4] = b"PK\x03\x04"
        with self.assertRaisesRegex(ValueError, "[Mm]agic"):
            compressor.decompress(bytes(blob))

    def test_invalid_header_fields(self):
        cases = {
            "versi 2": (dict(version=2), "[Vv]ersi"),
            "versi 0": (dict(version=0), "[Vv]ersi"),
            "algoritma 0": (dict(algo=0), "algoritma"),
            "algoritma 4": (dict(algo=4), "algoritma"),
            "algoritma 255": (dict(algo=255), "algoritma"),
            "flag bit 0x02": (dict(flags=0x02), "[Ff]lag"),
            "flag bit 0x80": (dict(flags=0x80), "[Ff]lag"),
            "flag arsip + bit tak dikenal": (dict(flags=0x03), "[Ff]lag"),
            "flag semua bit": (dict(flags=0xFF), "[Ff]lag"),
            "chunk 0": (dict(chunk_size=0), "chunk"),
            "chunk terlalu besar": (dict(chunk_size=container.MAX_CHUNK_SIZE + 1), "chunk"),
            "ukuran asli melebihi batas": (dict(original=container.MAX_ORIGINAL_SIZE + 1), "ukuran asli"),
            "nama dengan /": (dict(name=b"../evil"), "tidak valid"),
            "nama dengan backslash": (dict(name=b"a\\b"), "tidak valid"),
            "nama bukan UTF-8": (dict(name=b"\xff\xfe"), "UTF-8"),
            "nama tercadang Windows": (dict(name=b"CON"), "tercadang"),
            "nama dengan karakter ilegal": (dict(name=b"a:b"), "tidak diizinkan"),
            "nama berakhir titik": (dict(name=b"abc.", ext=b""), "tidak boleh berakhir"),
            "ekstensi hanya titik": (dict(name=b"abc", ext=b"."), "[Ee]kstensi"),
            "ekstensi tanpa titik": (dict(ext=b"txt"), "[Ee]kstensi"),
            "ekstensi dua titik": (dict(ext=b".a.b"), "[Ee]kstensi"),
        }
        for label, (kwargs, pattern) in cases.items():
            with self.subTest(label):
                blob = raw_header(**kwargs) + bytes(64)
                with self.assertRaisesRegex(ValueError, pattern):
                    compressor.decompress(blob)

    def test_name_length_over_limit(self):
        body = struct.pack(">4sBBBIQH", b"KRES", 1, 1, 0, 100, 0, 5000)
        with self.assertRaises(ValueError):
            compressor.decompress(body + bytes(5100))

    def test_every_single_bit_flip_in_header_is_rejected(self):
        blob = build(b"hello", Algorithm.LZ77, name="x.txt")
        _, header_end, _, _ = parse_layout(blob)
        for bit in range(header_end * 8):
            with self.subTest(bit=bit), self.assertRaises(ValueError):
                compressor.decompress(flip(blob, bit // 8, bit % 8))

    def test_every_proper_prefix_is_rejected(self):
        samples = [
            build(b"", Algorithm.RLE, name="kosong.txt"),
            build(b"hi", Algorithm.HUFFMAN),
            build(pseudo_text(400), Algorithm.LZ77, name="t.txt", chunk_size=150),
            build(random.Random(4).randbytes(250), Algorithm.HUFFMAN, chunk_size=100),
            build(bytes(300), Algorithm.RLE, chunk_size=100),
        ]
        for blob in samples:
            for cut in range(len(blob)):
                with self.subTest(size=len(blob), cut=cut), self.assertRaises(ValueError):
                    compressor.decompress(blob[:cut])

    def test_trailing_garbage_rejected(self):
        for extra in (b"\x00", b"junk", bytes(32)):
            for algo in ALL_ALGORITHMS:
                with self.subTest(extra=extra, algo=algo), self.assertRaises(ValueError):
                    compressor.decompress(build(pseudo_text(300), algo, chunk_size=100) + extra)

    def test_invalid_chunk_mode_rejected(self):
        blob = raw_header(algo=1, chunk_size=100, original=100) + struct.pack(">BI", 2, 100) + bytes(100) + bytes(32)
        with self.assertRaisesRegex(ValueError, "mode chunk"):
            compressor.decompress(blob)

    def test_stored_chunk_with_wrong_length_rejected(self):
        blob = raw_header(algo=1, chunk_size=100, original=100) + struct.pack(">BI", 0, 99) + bytes(99) + bytes(32)
        with self.assertRaises(ValueError):
            compressor.decompress(blob)

    def test_compressed_chunk_not_smaller_than_raw_rejected(self):
        blob = raw_header(algo=1, chunk_size=100, original=100) + struct.pack(">BI", 1, 100) + bytes(100) + bytes(32)
        with self.assertRaises(ValueError):
            compressor.decompress(blob)


class IntegrityTests(unittest.TestCase):
    """Isi/digest rusak -> IntegrityError."""

    def test_integrity_error_is_not_a_value_error(self):
        self.assertTrue(issubclass(IntegrityError, Exception))
        self.assertFalse(issubclass(IntegrityError, ValueError))
        self.assertIs(compressor.IntegrityError, IntegrityError)

    def test_every_bit_flip_in_stored_payload_raises_integrity_error(self):
        data = random.Random(5).randbytes(300)
        for algo in ALL_ALGORITHMS:
            blob = build(data, algo, chunk_size=100)
            _, _, records, _ = parse_layout(blob)
            self.assertTrue(all(mode == 0 for mode, _, _ in records))
            for mode, offset, length in records:
                for index in range(offset, offset + length):
                    for bit in range(8):
                        with self.subTest(algo=algo, index=index, bit=bit), self.assertRaises(IntegrityError):
                            compressor.decompress(flip(blob, index, bit))

    def test_every_bit_flip_in_digest_raises_integrity_error(self):
        for algo in ALL_ALGORITHMS:
            blob = build(pseudo_text(500), algo, chunk_size=200)
            for bit in range(32 * 8):
                with self.subTest(algo=algo, bit=bit), self.assertRaises(IntegrityError):
                    compressor.decompress(flip(blob, len(blob) - 32 + bit // 8, bit % 8))

    def test_every_bit_flip_in_compressed_payload_raises_integrity_error(self):
        # Sampel dipilih agar tidak ada encoding redundan (lihat test berikutnya untuk LZ77 umum).
        samples = {
            Algorithm.RLE: runny_text(600),
            Algorithm.HUFFMAN: pseudo_text(600),
            Algorithm.LZ77: copy_once_data(600),
        }
        for algo, data in samples.items():
            blob = build(data, algo, chunk_size=200)
            _, _, records, _ = parse_layout(blob)
            self.assertTrue(all(mode == 1 for mode, _, _ in records), "sampel harus terkompresi")
            _, offset, length = records[0]
            for index in range(offset, offset + length):
                for bit in range(8):
                    with self.subTest(algo=algo, index=index, bit=bit), self.assertRaises(IntegrityError):
                        compressor.decompress(flip(blob, index, bit))

    def test_bit_flip_never_yields_wrong_data_even_with_redundant_encodings(self):
        # LZ77 dapat menunjuk salinan identik pada jarak lain; flip semacam itu tidak mengubah data
        # asli sehingga digest tetap cocok. Yang wajib: error, atau hasil persis sama dengan aslinya.
        data = runny_text(600)
        for algo in ALL_ALGORITHMS:
            blob = build(data, algo, chunk_size=300)
            _, _, records, _ = parse_layout(blob)
            detected = 0
            for _, offset, length in records:
                for index in range(offset, offset + length):
                    for bit in range(8):
                        try:
                            result = compressor.decompress(flip(blob, index, bit))
                        except IntegrityError:
                            detected += 1
                        else:
                            self.assertEqual(result.data, data, f"{algo.name} index={index} bit={bit}")
            total = sum(length for _, _, length in records) * 8
            self.assertGreater(detected / total, 0.9, f"{algo.name}: deteksi terlalu rendah")

    def test_corruption_anywhere_never_returns_wrong_data(self):
        data = pseudo_text(1500)
        rng = random.Random(7)
        for algo in ALL_ALGORITHMS:
            blob = build(data, algo, chunk_size=500)
            _, header_end, _, _ = parse_layout(blob)
            for _ in range(400):
                tampered = flip(blob, rng.randrange(header_end, len(blob)), rng.randrange(8))
                try:
                    result = compressor.decompress(tampered)
                except (ValueError, IntegrityError):
                    continue
                self.assertEqual(result.data, data)  # satu-satunya hasil sukses yang boleh: data asli

    def test_wrong_digest_with_valid_payload(self):
        blob = bytearray(build(pseudo_text(300), Algorithm.LZ77))
        blob[-32:] = hashlib.sha256(b"data lain").digest()
        with self.assertRaisesRegex(IntegrityError, "SHA-256"):
            compressor.decompress(bytes(blob))


class DecompressionBombTests(unittest.TestCase):
    """Ukuran/struktur divalidasi sebelum alokasi besar."""

    def test_absurd_original_size_rejected_before_allocation(self):
        blob = raw_header(algo=3, chunk_size=container.MAX_CHUNK_SIZE, original=1 << 39) + bytes(40)
        with self.assertRaises(ValueError):
            compressor.decompress(blob)

    def test_huge_payload_length_claim_rejected(self):
        for mode in (0, 1):
            with self.subTest(mode=mode):
                blob = raw_header(algo=2, chunk_size=100, original=100) + struct.pack(">BI", mode, 0xFFFFFFFF) + bytes(40)
                with self.assertRaises(ValueError):
                    compressor.decompress(blob)

    def test_payload_longer_than_remaining_file_rejected(self):
        blob = raw_header(algo=1, chunk_size=100, original=100) + struct.pack(">BI", 1, 90) + bytes(10) + bytes(32)
        with self.assertRaisesRegex(ValueError, "terpotong"):
            compressor.decompress(blob)

    def test_declared_size_checked_before_algorithm_runs(self):
        cases = {
            # Huffman simbol tunggal yang mengklaim 2^31 byte, padahal chunk hanya 100 byte
            Algorithm.HUFFMAN: (huffman, bytes([0x80, 0x80, 0x80, 0x80, 0x08, 0, 0, 65, 1])),
            Algorithm.LZ77: (lz77, bytes([0x80, 0x80, 0x80, 0x80, 0x08, 0, 65])),
            # run RLE 128 byte pada chunk berukuran 100
            Algorithm.RLE: (rle, bytes([129, 65])),
        }
        for algo, (module, payload) in cases.items():
            with self.subTest(algo=algo):
                blob = (raw_header(algo=int(algo), chunk_size=100, original=100)
                        + struct.pack(">BI", 1, len(payload)) + payload + bytes(32))
                with mock.patch.object(module, "decode", side_effect=AssertionError("tidak boleh dipanggil")):
                    with self.assertRaisesRegex(IntegrityError, "korup"):
                        compressor.decompress(blob)

    def test_corrupt_payload_that_algorithm_rejects_becomes_integrity_error(self):
        # payload LZ77 yang ukurannya cocok tetapi tokennya rusak (jarak melewati awal output)
        payload = lz77._write_varint(100) + bytes([0b01, 0x00, 0x00])
        blob = (raw_header(algo=3, chunk_size=100, original=100)
                + struct.pack(">BI", 1, len(payload)) + payload + bytes(32))
        with self.assertRaisesRegex(IntegrityError, "korup"):
            compressor.decompress(blob)

    def test_max_output_size_limit(self):
        blob = build(bytes(5000), Algorithm.RLE)
        self.assertEqual(len(compressor.decompress(blob, max_output_size=5000).data), 5000)
        with self.assertRaisesRegex(ValueError, "melebihi"):
            compressor.decompress(blob, max_output_size=4999)


if __name__ == "__main__":
    unittest.main()
