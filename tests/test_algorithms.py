"""Unit test algoritma kompresi (RLE; Huffman dan LZ77 ditambahkan di fase berikutnya)."""
from __future__ import annotations

import random
import time
import unittest
from unittest import mock

from algorithms import huffman, lz77, rle


class RLETests(unittest.TestCase):
    def roundtrip(self, data: bytes) -> bytes:
        encoded = rle.encode(data)
        self.assertIsInstance(encoded, bytes)
        self.assertEqual(rle.decode(encoded), data)
        return encoded

    # --- edge case wajib -------------------------------------------------
    def test_empty(self):
        self.assertEqual(rle.encode(b""), b"")
        self.assertEqual(rle.decode(b""), b"")

    def test_single_byte(self):
        for value in (0, 1, 127, 128, 255):
            with self.subTest(value=value):
                self.assertEqual(self.roundtrip(bytes([value])), bytes([0, value]))

    def test_two_bytes(self):
        self.assertEqual(self.roundtrip(b"aa"), bytes([255, 97]))
        self.assertEqual(self.roundtrip(b"ab"), bytes([1, 97, 98]))

    def test_long_repetitive_over_128(self):
        for length in (127, 128, 129, 130, 255, 256, 257, 1000, 10000):
            with self.subTest(length=length):
                data = b"A" * length
                encoded = self.roundtrip(data)
                blocks = -(-length // 128)  # ceil
                self.assertLessEqual(len(encoded), 2 * blocks)

    def test_long_run_of_zero_bytes(self):
        encoded = self.roundtrip(bytes(100_000))
        self.assertLess(len(encoded), 2000)

    def test_random_non_repetitive(self):
        rng = random.Random(1234)
        for size in (1, 2, 3, 127, 128, 129, 1000, 65536):
            with self.subTest(size=size):
                data = rng.randbytes(size)
                encoded = self.roundtrip(data)
                # ekspansi terburuk: 1 byte header per 128 byte
                self.assertLessEqual(len(encoded), size + -(-size // 128))

    def test_all_distinct_bytes(self):
        data = bytes(range(256))
        encoded = self.roundtrip(data)
        self.assertEqual(len(encoded), 256 + 2)  # 2 blok literal

    # --- bentuk keluaran yang tepat --------------------------------------
    def test_exact_encoding(self):
        self.assertEqual(rle.encode(b"aaaa"), bytes([253, 97]))
        self.assertEqual(rle.encode(b"abc"), bytes([2, 97, 98, 99]))
        self.assertEqual(rle.encode(b"aaabc"), bytes([254, 97, 1, 98, 99]))
        self.assertEqual(rle.encode(b"abbbc"), bytes([0, 97, 254, 98, 0, 99]))

    def test_run_of_two_inside_literal_stays_literal(self):
        # "xaay" -> satu literal 4 byte (5 byte) lebih kecil dari 3 blok (6 byte)
        self.assertEqual(rle.encode(b"xaay"), bytes([3]) + b"xaay")

    def test_block_boundaries(self):
        self.assertEqual(len(rle.encode(bytes(range(128)))), 129)
        self.assertEqual(len(rle.encode(bytes(range(129)))), 131)
        self.assertEqual(rle.encode(b"z" * 128), bytes([129, 122]))
        self.assertEqual(rle.encode(b"z" * 129), bytes([129, 122, 0, 122]))
        self.assertEqual(rle.encode(b"z" * 130), bytes([129, 122, 255, 122]))

    def test_encoder_never_emits_header_128(self):
        rng = random.Random(7)
        data = b"".join(bytes([rng.randrange(4)]) * rng.randrange(1, 300) for _ in range(500))
        encoded = rle.encode(data)
        self.assertEqual(rle.decode(encoded), data)
        i = 0
        while i < len(encoded):
            h = encoded[i]
            self.assertNotEqual(h, 128)
            i += (h + 2) if h < 128 else 2

    # --- data campuran / fuzz --------------------------------------------
    def test_mixed_binary_and_text(self):
        data = b"Hello, world!\x00\x00\x00\x00\xff\xff\xff" + bytes(range(256)) + b"zzzzzzzzzz" * 40
        self.roundtrip(data)

    def test_fuzz_random_structures(self):
        rng = random.Random(2024)
        for _ in range(300):
            parts = []
            for _ in range(rng.randrange(0, 40)):
                if rng.random() < 0.5:
                    parts.append(bytes([rng.randrange(256)]) * rng.randrange(1, 400))
                else:
                    parts.append(rng.randbytes(rng.randrange(1, 200)))
            self.roundtrip(b"".join(parts))

    def test_accepts_bytearray_and_memoryview(self):
        data = b"aaaabbbbcd" * 30
        self.assertEqual(rle.encode(bytearray(data)), rle.encode(data))
        self.assertEqual(rle.encode(memoryview(data)), rle.encode(data))
        self.assertEqual(rle.decode(bytearray(rle.encode(data))), data)

    # --- input korup -----------------------------------------------------
    def test_decode_rejects_truncated_literal(self):
        with self.assertRaises(ValueError):
            rle.decode(bytes([3, 1, 2]))  # janji 4 byte, hanya ada 2

    def test_decode_rejects_truncated_run(self):
        with self.assertRaises(ValueError):
            rle.decode(bytes([255]))

    def test_decode_rejects_header_128(self):
        with self.assertRaises(ValueError):
            rle.decode(bytes([128, 0]))


def _varint(value: int) -> bytes:
    return huffman._write_varint(value)


def _mode_of(encoded: bytes) -> int:
    """Byte mode tabel (tepat setelah varint ukuran asli)."""
    _, pos = huffman._read_varint(encoded, 0)
    return encoded[pos]


def _fibonacci_data(symbols: int, seed: int = 99) -> bytes:
    """Simbol i muncul F(i+1) kali -> pohon Huffman sedalam (symbols - 1)."""
    fibs = [1, 1]
    while len(fibs) < symbols:
        fibs.append(fibs[-1] + fibs[-2])
    items = [i for i in range(symbols) for _ in range(fibs[i])]
    random.Random(seed).shuffle(items)
    return bytes(items)


class HuffmanTests(unittest.TestCase):
    def roundtrip(self, data: bytes) -> bytes:
        encoded = huffman.encode(data)
        self.assertIsInstance(encoded, bytes)
        self.assertEqual(huffman.decode(encoded), data)
        return encoded

    # --- edge case wajib -------------------------------------------------
    def test_empty(self):
        self.assertEqual(huffman.encode(b""), b"")
        self.assertEqual(huffman.decode(b""), b"")

    def test_single_byte(self):
        encoded = self.roundtrip(b"x")
        self.assertEqual(huffman.decode(encoded), b"x")

    def test_single_unique_symbol_repeated(self):
        encoded = self.roundtrip(b"A" * 5000)
        self.assertLess(len(encoded), 16)  # hanya header, tanpa bitstream

    def test_two_symbols(self):
        self.roundtrip(b"ab")
        self.roundtrip(b"a" * 100 + b"b")
        self.roundtrip(b"ab" * 777)

    def test_uniform_all_256_values(self):
        data = bytes(range(256)) * 4
        encoded = self.roundtrip(data)
        self.assertEqual(_mode_of(encoded), 2)  # dense (nibble) paling ringkas
        # semua kode 8 bit: header (varint 2 + mode 1 + 128) + 1024 byte payload
        self.assertEqual(len(encoded), 2 + 1 + 128 + 1024)

    def test_random_incompressible(self):
        rng = random.Random(4321)
        for size in (1, 2, 3, 255, 256, 257, 4096, 65536):
            with self.subTest(size=size):
                data = rng.randbytes(size)
                encoded = self.roundtrip(data)
                if size >= 4096:
                    # tak termampatkan, tetapi overhead terbatas pada header (<= ~160 byte)
                    self.assertLessEqual(len(encoded), size + 200)

    def test_fibonacci_skewed_deep_tree(self):
        data = _fibonacci_data(24)
        freq = {s: data.count(s) for s in set(data)}
        lengths = huffman._build_lengths(freq)
        self.assertEqual(max(lengths), 23)  # pohon "pilin" sedalam n-1
        encoded = self.roundtrip(data)
        self.assertNotEqual(_mode_of(encoded), 2)  # panjang > 15 -> tidak bisa nibble
        self.assertLess(len(encoded), len(data) * 0.5)

    def test_fibonacci_lengths_are_complete_prefix_code(self):
        fibs = [1, 1]
        while len(fibs) < 60:
            fibs.append(fibs[-1] + fibs[-2])
        lengths = huffman._build_lengths({i: f for i, f in enumerate(fibs)})
        maxlen = max(lengths)
        self.assertEqual(maxlen, 59)
        self.assertEqual(sum(1 << (maxlen - ln) for ln in lengths if ln), 1 << maxlen)

    def test_maximum_depth_255_code(self):
        # panjang 1,2,...,255,255 untuk 256 simbol: kode kanonik lengkap terdalam yang mungkin
        lengths = list(range(1, 256)) + [255]
        data = bytearray(bytes(range(256)) * 3)
        random.Random(8).shuffle(data)
        data += bytes([0, 1, 2, 3]) * 50 + bytes([254, 255]) * 20
        encoded = huffman._encode_with_lengths(bytes(data), lengths)
        self.assertEqual(_mode_of(encoded), 1)  # bitmap + panjang byte
        self.assertEqual(huffman.decode(encoded), bytes(data))

    # --- data campuran ---------------------------------------------------
    def test_repetitive_text_compresses(self):
        data = b"The quick brown fox jumps over the lazy dog. " * 500
        encoded = self.roundtrip(data)
        self.assertLess(len(encoded), len(data) * 0.65)

    def test_skewed_binary(self):
        rng = random.Random(5)
        weights = [1000 if i < 4 else (50 if i < 32 else 1) for i in range(256)]
        data = bytes(rng.choices(range(256), weights=weights, k=50_000))
        encoded = self.roundtrip(data)
        self.assertLess(len(encoded), len(data))

    def test_binary_with_nulls_and_high_bytes(self):
        data = bytes([0, 255, 128, 0, 0, 0, 255, 254]) * 100 + bytes(range(256))
        self.roundtrip(data)

    def test_header_mode_selection(self):
        self.assertEqual(_mode_of(self.roundtrip(b"aab")), 0)                  # sparse
        self.assertEqual(_mode_of(self.roundtrip(bytes(range(64)) * 10)), 1)   # bitmap
        self.assertEqual(_mode_of(self.roundtrip(bytes(range(256)) * 4)), 2)   # dense

    def test_deterministic(self):
        data = b"mississippi river " * 200
        self.assertEqual(huffman.encode(data), huffman.encode(data))

    def test_fuzz_random_structures(self):
        rng = random.Random(77)
        for _ in range(300):
            alphabet = rng.sample(range(256), rng.randrange(1, 257))
            weights = [rng.choice((1, 1, 2, 5, 50, 500)) for _ in alphabet]
            size = rng.randrange(0, 3000)
            data = bytes(rng.choices(alphabet, weights=weights, k=size)) if size else b""
            self.roundtrip(data)

    def test_accepts_bytearray_and_memoryview(self):
        data = b"abracadabra" * 40
        reference = huffman.encode(data)
        self.assertEqual(huffman.encode(bytearray(data)), reference)
        self.assertEqual(huffman.encode(memoryview(data)), reference)
        self.assertEqual(huffman.decode(bytearray(reference)), data)
        self.assertEqual(huffman.decode(memoryview(reference)), data)

    # --- input korup -----------------------------------------------------
    def test_every_proper_prefix_is_rejected(self):
        samples = [
            b"aab",
            b"hello world, hello huffman" * 5,
            bytes(range(64)) * 3,
            _fibonacci_data(14),  # pohon dalam; kecil agar uji semua-prefix (O(n^2)) tetap cepat
            b"A" * 300,  # simbol tunggal: seluruhnya header
        ]
        for data in samples:
            encoded = huffman.encode(data)
            for cut in range(1, len(encoded)):
                with self.subTest(sample=data[:8], cut=cut), self.assertRaises(ValueError):
                    huffman.decode(encoded[:cut])

    def test_truncated_header_cases(self):
        with self.assertRaises(ValueError):
            huffman.decode(bytes([0x80]))          # varint menggantung
        with self.assertRaises(ValueError):
            huffman.decode(_varint(10))            # tanpa mode
        with self.assertRaises(ValueError):
            huffman.decode(_varint(10) + bytes([0, 5, 65]))  # sparse terpotong

    def test_truncated_bitstream(self):
        encoded = huffman.encode(b"the rain in spain falls mainly" * 10)
        with self.assertRaises(ValueError):
            huffman.decode(encoded[:-1])

    def test_trailing_garbage_rejected(self):
        for data in (b"aab", b"the rain in spain" * 10, b"A" * 50):
            with self.subTest(data=data[:6]), self.assertRaises(ValueError):
                huffman.decode(huffman.encode(data) + b"\x00")

    def test_nonzero_padding_rejected(self):
        data = b"aab"  # 2 simbol berkode 1 bit -> 3 bit, padding 5 bit
        encoded = bytearray(huffman.encode(data))
        self.assertEqual(huffman.decode(bytes(encoded)), data)
        for bit in range(5):
            tampered = bytearray(encoded)
            tampered[-1] |= 1 << bit
            with self.subTest(bit=bit), self.assertRaisesRegex(ValueError, "padding"):
                huffman.decode(bytes(tampered))

    def test_oversubscribed_lengths_rejected_all_modes(self):
        # tiga simbol berkode 1 bit -> melanggar Kraft
        sparse = _varint(3) + bytes([0, 2, 0, 1, 1, 1, 2, 1]) + b"\x00"
        with self.assertRaisesRegex(ValueError, "oversubscribed"):
            huffman.decode(sparse)

        bitmap = bytearray(32)
        for s in (0, 1, 2):
            bitmap[s >> 3] |= 0x80 >> (s & 7)
        with self.assertRaisesRegex(ValueError, "oversubscribed"):
            huffman.decode(_varint(3) + bytes([1]) + bytes(bitmap) + bytes([1, 1, 1]) + b"\x00")

        dense = bytearray(128)
        dense[0] = 0x11  # simbol 0 dan 1 panjang 1
        dense[1] = 0x10  # simbol 2 panjang 1
        with self.assertRaisesRegex(ValueError, "oversubscribed"):
            huffman.decode(_varint(3) + bytes([2]) + bytes(dense) + b"\x00")

    def test_oversubscribed_at_deeper_level(self):
        # 1 kode panjang 1 + 2 kode panjang 2 -> total 1/2 + 2/4 = 1 (valid) ...
        valid = _varint(3) + bytes([0, 2, 0, 1, 1, 2, 2, 2]) + b"\x00"
        self.assertEqual(len(huffman.decode(valid)), 3)
        # ... tetapi 1 kode panjang 1 + 3 kode panjang 2 melanggar Kraft
        bad = _varint(4) + bytes([0, 3, 0, 1, 1, 2, 2, 2, 3, 2]) + b"\x00"
        with self.assertRaisesRegex(ValueError, "oversubscribed"):
            huffman.decode(bad)

    def test_incomplete_code_rejected(self):
        incomplete = _varint(2) + bytes([0, 1, 0, 1, 1, 2]) + b"\x00"  # 1/2 + 1/4 < 1
        with self.assertRaisesRegex(ValueError, "tidak lengkap"):
            huffman.decode(incomplete)

    def test_invalid_table_contents_rejected(self):
        bad_streams = {
            "mode tak dikenal": _varint(3) + bytes([9]) + bytes(40),
            "ukuran asli nol": _varint(0) + bytes([0, 0, 65, 1]),
            "simbol tak menaik": _varint(2) + bytes([0, 1, 5, 1, 3, 1]) + b"\x00",
            "simbol duplikat": _varint(2) + bytes([0, 1, 5, 1, 5, 1]) + b"\x00",
            "panjang nol terdaftar": _varint(2) + bytes([0, 1, 5, 0, 6, 1]) + b"\x00",
            "bitmap kosong": _varint(2) + bytes([1]) + bytes(32),
            "dense kosong": _varint(2) + bytes([2]) + bytes(128),
            "simbol tunggal panjang 2": _varint(5) + bytes([0, 0, 65, 2]),
            "simbol tunggal + payload": _varint(5) + bytes([0, 0, 65, 1]) + b"\x00",
            "ukuran asli melebihi batas": _varint(1 << 40) + bytes([0, 0, 65, 1]),
            "varint terlalu panjang": bytes([0xFF] * 12) + bytes([0x01]),
        }
        for name, stream in bad_streams.items():
            with self.subTest(name), self.assertRaises(ValueError):
                huffman.decode(stream)

    def test_size_claim_larger_than_payload_rejected(self):
        # klaim 1000 simbol tetapi payload hanya 1 byte (maks 8 simbol)
        with self.assertRaises(ValueError):
            huffman.decode(_varint(1000) + bytes([0, 1, 0, 1, 1, 1]) + b"\x00")

    def test_corruption_fuzz_only_raises_value_error(self):
        rng = random.Random(31337)
        samples = [
            b"the rain in spain falls mainly on the plain" * 5,
            _fibonacci_data(16),
            bytes(range(256)) * 2,
            rng.randbytes(500),
        ]
        for data in samples:
            encoded = huffman.encode(data)
            for _ in range(300):
                tampered = bytearray(encoded)
                for _ in range(rng.randrange(1, 4)):
                    tampered[rng.randrange(len(tampered))] ^= 1 << rng.randrange(8)
                try:
                    result = huffman.decode(bytes(tampered))
                except ValueError:
                    continue
                self.assertIsInstance(result, bytes)


def _lz_tokens(encoded: bytes) -> list[tuple]:
    """Parser independen untuk aliran LZ77 yang valid: ('L', byte) atau ('M', jarak, panjang)."""
    total, pos = lz77._read_varint(encoded, 0)
    tokens: list[tuple] = []
    produced = 0
    while produced < total:
        flags = encoded[pos]
        pos += 1
        for bit in range(8):
            if produced >= total:
                break
            if flags >> bit & 1:
                b0, b1 = encoded[pos], encoded[pos + 1]
                pos += 2
                dist = ((b0 << 4) | (b1 >> 4)) + 1
                length = (b1 & 0x0F) + 3
                tokens.append(("M", dist, length))
                produced += length
            else:
                tokens.append(("L", encoded[pos]))
                pos += 1
                produced += 1
    return tokens


def _lz_matches(encoded: bytes) -> list[tuple]:
    return [t for t in _lz_tokens(encoded) if t[0] == "M"]


def _literal_only_size(n: int) -> int:
    """Ukuran aliran LZ77 bila seluruh byte menjadi literal (tanpa match sama sekali)."""
    return len(lz77._write_varint(n)) + n + -(-n // 8)


def _structured_bytes(rng: random.Random) -> bytes:
    """Campuran byte acak, pengulangan jarak acak (termasuk tumpang tindih), dan run."""
    out = bytearray()
    for _ in range(rng.randrange(1, 30)):
        r = rng.random()
        if r < 0.4 or len(out) < 4:
            out += rng.randbytes(rng.randrange(1, 120))
        elif r < 0.8:
            dist = rng.randrange(1, min(len(out), 5000) + 1)
            for _ in range(rng.randrange(3, 200)):
                out.append(out[-dist])
        else:
            out += bytes([rng.randrange(256)]) * rng.randrange(1, 100)
    return bytes(out)


class LZ77Tests(unittest.TestCase):
    def roundtrip(self, data: bytes) -> bytes:
        encoded = lz77.encode(data)
        self.assertIsInstance(encoded, bytes)
        self.assertEqual(lz77.decode(encoded), data)
        return encoded

    def assert_tokens_within_limits(self, encoded: bytes) -> None:
        for _, dist, length in _lz_matches(encoded):
            self.assertTrue(1 <= dist <= 4096, f"jarak di luar jendela: {dist}")
            self.assertTrue(3 <= length <= 18, f"panjang di luar batas: {length}")

    # --- edge case wajib -------------------------------------------------
    def test_empty(self):
        self.assertEqual(lz77.encode(b""), b"")
        self.assertEqual(lz77.decode(b""), b"")

    def test_inputs_shorter_than_min_match(self):
        for data in (b"a", b"ab", b"abc", b"aaa", b"\x00\x00\x00"):
            with self.subTest(data=data):
                encoded = self.roundtrip(data)
                self.assertEqual(encoded, bytes([len(data), 0]) + data)  # semua literal

    def test_long_single_byte_run(self):
        data = b"A" * 50_000
        start = time.perf_counter()
        encoded = self.roundtrip(data)
        self.assertLess(time.perf_counter() - start, 5.0)
        self.assertLess(len(encoded), 6500)
        matches = _lz_matches(encoded)
        self.assertTrue(all(dist == 1 for _, dist, _ in matches))  # tumpang tindih: jarak 1
        self.assertEqual(sum(length for _, _, length in matches) + 1, len(data))

    def test_periodic_pattern_uses_overlapping_matches(self):
        data = b"ABCD" * 5000
        start = time.perf_counter()
        encoded = self.roundtrip(data)
        self.assertLess(time.perf_counter() - start, 5.0)
        self.assertLess(len(encoded), 3000)
        self.assertTrue(any(dist < length for _, dist, length in _lz_matches(encoded)))

    def test_overlapping_match_handcrafted(self):
        # 'a' lalu match (jarak 1, panjang 17) -> 18 x 'a'
        stream = bytes([18, 0b10, ord("a"), 0x00, 0x0E])
        self.assertEqual(lz77.decode(stream), b"a" * 18)
        # "ab" lalu match (jarak 2, panjang 6) -> "abababab"
        stream = bytes([8, 0b100, ord("a"), ord("b"), 0x00, 0x13])
        self.assertEqual(lz77.decode(stream), b"abababab")

    def test_distance_field_is_stored_minus_one(self):
        # kode 0 berarti jarak 1 (jarak 0 tidak dapat direpresentasikan)
        self.assertEqual(lz77.decode(bytes([4, 0b10, 7, 0x00, 0x00])), bytes([7, 7, 7, 7]))

    # --- batas jendela 4096 ----------------------------------------------
    def test_sizes_around_window_boundary(self):
        rng = random.Random(11)
        for size in (4095, 4096, 4097, 8192):
            kinds = {
                "acak": rng.randbytes(size),
                "run": b"z" * size,
                "periodik": (b"0123456789abcdef" * (size // 16 + 1))[:size],
                "teks": (b"lorem ipsum dolor sit amet, " * (size // 28 + 1))[:size],
            }
            for kind, data in kinds.items():
                with self.subTest(size=size, kind=kind):
                    self.assert_tokens_within_limits(self.roundtrip(data))

    def test_repeated_block_at_window_limit(self):
        rng = random.Random(12)
        for size in (4095, 4096):
            with self.subTest(size=size):
                block = rng.randbytes(size)
                data = block + block
                encoded = self.roundtrip(data)
                self.assertLess(len(encoded), len(data) * 0.7)
                self.assertEqual(max(d for _, d, _ in _lz_matches(encoded)), size)
        # blok 4097 byte: salinan kedua berada di luar jendela -> tidak ada penghematan berarti
        block = rng.randbytes(4097)
        data = block + block
        encoded = self.roundtrip(data)
        self.assertGreater(len(encoded), len(data))
        self.assert_tokens_within_limits(encoded)

    def test_match_exactly_at_max_distance(self):
        rng = random.Random(13)
        pattern = bytes([0xF0, 0xE1, 0xD2, 0xC3, 0xB4, 0xA5, 0x96])
        for gap, expect_match in ((4096, True), (4097, False)):
            with self.subTest(jarak=gap):
                data = pattern + rng.randbytes(gap - len(pattern)) + pattern
                encoded = self.roundtrip(data)
                self.assert_tokens_within_limits(encoded)
                long_matches = [m for m in _lz_matches(encoded) if m[2] >= 7]
                self.assertEqual(bool(long_matches), expect_match)
                if expect_match:
                    self.assertEqual(long_matches[-1][1], 4096)

    # --- data acak / biner -----------------------------------------------
    def test_random_incompressible(self):
        rng = random.Random(4321)
        for size in (1, 2, 3, 4, 255, 256, 257, 4096, 65536):
            with self.subTest(size=size):
                data = rng.randbytes(size)
                encoded = self.roundtrip(data)
                self.assertLessEqual(len(encoded), _literal_only_size(size))

    def test_all_byte_values(self):
        self.roundtrip(bytes(range(256)))
        encoded = self.roundtrip(bytes(range(256)) * 20)
        self.assertLess(len(encoded), 5120 * 0.25)  # periode 256 berada di dalam jendela
        self.assert_tokens_within_limits(encoded)

    def test_binary_with_nulls_and_high_bytes(self):
        data = bytes([0, 255, 128, 0, 0, 0, 255, 254]) * 100 + bytes(range(256)) + bytes(5000)
        self.assert_tokens_within_limits(self.roundtrip(data))

    def test_repetitive_text_compresses(self):
        data = b"The quick brown fox jumps over the lazy dog. " * 500
        encoded = self.roundtrip(data)
        self.assertLess(len(encoded), len(data) * 0.2)

    def test_deterministic(self):
        data = b"mississippi river " * 200
        self.assertEqual(lz77.encode(data), lz77.encode(data))

    def test_accepts_bytearray_and_memoryview(self):
        data = b"abracadabra" * 40
        reference = lz77.encode(data)
        self.assertEqual(lz77.encode(bytearray(data)), reference)
        self.assertEqual(lz77.encode(memoryview(data)), reference)
        self.assertEqual(lz77.decode(bytearray(reference)), data)
        self.assertEqual(lz77.decode(memoryview(reference)), data)

    def test_fuzz_random_structures(self):
        rng = random.Random(2025)
        for _ in range(200):
            data = _structured_bytes(rng)
            self.assert_tokens_within_limits(self.roundtrip(data))

    def test_max_chain_parameter(self):
        data = b"the rain in spain falls mainly on the plain " * 60 + bytes(range(256))
        for chain in (1, 4, 32, 256):
            with self.subTest(max_chain=chain):
                self.assertEqual(lz77.decode(lz77.encode(data, max_chain=chain)), data)
        with self.assertRaises(ValueError):
            lz77.encode(data, max_chain=0)

    # --- performa: rantai hash tidak boleh membuat encoder melambat ekstrem ---
    def test_no_extreme_slowdown_on_repetitive_or_adversarial_data(self):
        rng = random.Random(99)
        noisy = bytearray(b"abcabcabd" * 4000)  # periodik dengan "noise" -> banyak kandidat mirip
        for _ in range(200):
            noisy[rng.randrange(len(noisy))] = rng.randrange(256)
        cases = {
            "satu byte": b"A" * 50_000,
            "periodik": b"ABCD" * 12_500,
            "dua simbol acak": bytes(rng.choices(b"ab", k=30_000)),
            "periodik + noise": bytes(noisy),
        }
        for name, data in cases.items():
            with self.subTest(name):
                start = time.perf_counter()
                encoded = lz77.encode(data)
                self.assertEqual(lz77.decode(encoded), data)
                self.assertLess(time.perf_counter() - start, 8.0)

    # --- input korup -----------------------------------------------------
    def test_every_proper_prefix_is_rejected(self):
        samples = [
            b"hello world, hello lz77, hello world" * 6,
            b"ABCD" * 100,
            b"A" * 300,
            bytes(range(60)),
        ]
        for data in samples:
            encoded = lz77.encode(data)
            for cut in range(1, len(encoded)):
                with self.subTest(sample=data[:8], cut=cut), self.assertRaises(ValueError):
                    lz77.decode(encoded[:cut])

    def test_truncated_token_cases(self):
        with self.assertRaises(ValueError):
            lz77.decode(bytes([0x80]))                         # varint menggantung
        with self.assertRaises(ValueError):
            lz77.decode(bytes([5]))                            # tanpa flag
        with self.assertRaises(ValueError):
            lz77.decode(bytes([5, 0b00, 1, 2]))                # literal habis di tengah jalan
        with self.assertRaises(ValueError):
            lz77.decode(bytes([5, 0b10, 1, 0x00]))             # match hanya 1 dari 2 byte

    def test_distance_beyond_output_rejected(self):
        with self.assertRaisesRegex(ValueError, "jarak"):
            lz77.decode(bytes([5, 0b01, 0x00, 0x00]))          # match di awal output kosong
        with self.assertRaisesRegex(ValueError, "jarak"):
            lz77.decode(bytes([6, 0b10, 1, 0x00, 0x20]))       # jarak 3, baru ada 1 byte
        with self.assertRaisesRegex(ValueError, "jarak"):
            lz77.decode(bytes([8, 0b10, 1, 0xFF, 0xF0]))       # jarak maksimum 4096, baru ada 1 byte

    def test_match_beyond_declared_size_rejected(self):
        # literal 'a' + match jarak 1 panjang 18, padahal ukuran asli hanya 4
        with self.assertRaisesRegex(ValueError, "melewati ukuran asli"):
            lz77.decode(bytes([4, 0b10, 1, 0x00, 0x0F]))
        # panjang pas 3 -> valid
        self.assertEqual(lz77.decode(bytes([4, 0b10, 1, 0x00, 0x00])), bytes([1, 1, 1, 1]))

    def test_leftover_flag_bits_rejected(self):
        encoded = bytearray(lz77.encode(b"ab"))  # [2, flag=0, 'a', 'b']
        self.assertEqual(lz77.decode(bytes(encoded)), b"ab")
        for bit in range(2, 8):
            tampered = bytearray(encoded)
            tampered[1] |= 1 << bit
            with self.subTest(bit=bit), self.assertRaisesRegex(ValueError, "bit flag"):
                lz77.decode(bytes(tampered))

    def test_trailing_garbage_rejected(self):
        for data in (b"ab", b"hello hello hello hello", b"A" * 100):
            for extra in (b"\x00", b"\x01", b"\xff\xff"):
                with self.subTest(data=data[:5], extra=extra), self.assertRaises(ValueError):
                    lz77.decode(lz77.encode(data) + extra)

    def test_invalid_headers_rejected(self):
        bad = {
            "ukuran asli nol": bytes([0, 0, 65]),
            "varint terlalu panjang": bytes([0xFF] * 12) + bytes([0x01]),
            "tanpa payload": bytes([5]),
        }
        for name, stream in bad.items():
            with self.subTest(name), self.assertRaises(ValueError):
                lz77.decode(stream)

    def test_decompression_bomb_claims_rejected(self):
        # klaim ukuran jauh melebihi yang mungkin dihasilkan payload sependek itu
        with self.assertRaisesRegex(ValueError, "mustahil"):
            lz77.decode(lz77._write_varint(10**9) + bytes([0xFF, 0, 0]))
        with self.assertRaisesRegex(ValueError, "melebihi batas"):
            lz77.decode(lz77._write_varint(1 << 40) + bytes(100))     # kena batas absolut 2^32
        with self.assertRaisesRegex(ValueError, "mustahil"):
            lz77.decode(lz77._write_varint(10_000) + bytes(1000))     # 1000 byte -> maks 9000
        # batas tepat: payload 3 byte -> maksimum 27 byte output yang mungkin
        payload = bytes([0x01, 0x00, 0x00])
        with self.assertRaises(ValueError):
            lz77.decode(lz77._write_varint(28) + payload)

    def test_absolute_size_cap(self):
        encoded = lz77.encode(bytes(range(200)))
        self.assertEqual(len(lz77.decode(encoded)), 200)
        with mock.patch.object(lz77, "MAX_ORIGINAL_SIZE", 100):
            with self.assertRaisesRegex(ValueError, "melebihi batas"):
                lz77.decode(encoded)

    def test_corruption_fuzz_only_raises_value_error(self):
        rng = random.Random(31337)
        samples = [
            b"the rain in spain falls mainly on the plain" * 5,
            b"ABCD" * 120,
            rng.randbytes(400),
            _structured_bytes(rng),
        ]
        for data in samples:
            encoded = lz77.encode(data)
            for _ in range(300):
                tampered = bytearray(encoded)
                for _ in range(rng.randrange(1, 4)):
                    tampered[rng.randrange(len(tampered))] ^= 1 << rng.randrange(8)
                try:
                    result = lz77.decode(bytes(tampered))
                except ValueError:
                    continue
                self.assertIsInstance(result, bytes)


if __name__ == "__main__":
    unittest.main()
