"""Unit test arsip folder: format, determinisme, keamanan path/symlink, batas arsip, integrasi kontainer."""
from __future__ import annotations

import contextlib
import hashlib
import io
import os
import random
import struct
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from core import archiver, compressor, container
from core.archiver import ArchiveError, KIND_DIR, KIND_FILE
from core.container import Algorithm, ContainerHeader, ContainerWriter, IntegrityError

ALL_ALGORITHMS = (Algorithm.RLE, Algorithm.HUFFMAN, Algorithm.LZ77)


# ------------------------------------------------------------------------ helper
def text_data(size: int, seed: int = 61) -> bytes:
    rng = random.Random(seed)
    words = [b"folder", b"arsip", b"berkas", b"kompresi", b"data", b"path"]
    out = bytearray()
    while len(out) < size:
        out += rng.choice(words) + rng.choice([b" ", b", ", b".\n"])
    return bytes(out[:size])


def sample_tree() -> dict[str, bytes | None]:
    """Kunci berakhiran '/' = folder (None); lainnya = berkas."""
    rng = random.Random(62)
    return {
        "kosong/": None,
        "bertingkat/a/b/c/": None,
        "bertingkat/a/data.txt": text_data(3000),
        "bertingkat/a/b/berkas-kosong.bin": b"",
        "biner.bin": bytes(range(256)) * 12,
        "teks.txt": text_data(5000, seed=63),
        "acak.dat": rng.randbytes(2500),
        "nol.bin": bytes(4000),
        "ünïcødé/berkas ✓ 日本語.txt": "isi unicode ✓".encode(),
    }


def make_tree(root: Path, spec: dict[str, bytes | None]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for rel, content in spec.items():
        target = root / rel.rstrip("/")
        if content is None:
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)


def snapshot(root: Path) -> dict[str, bytes | None]:
    """Peta path relatif POSIX -> isi berkas (None untuk folder)."""
    result: dict[str, bytes | None] = {}
    for dirpath, _dirnames, filenames in os.walk(root):
        rel_dir = os.path.relpath(dirpath, root).replace(os.sep, "/")
        prefix = "" if rel_dir == "." else rel_dir + "/"
        if rel_dir != ".":
            result[rel_dir] = None
        for filename in filenames:
            result[prefix + filename] = Path(dirpath, filename).read_bytes()
    return result


def expected_snapshot(spec: dict[str, bytes | None]) -> dict[str, bytes | None]:
    result: dict[str, bytes | None] = {}
    for rel, content in spec.items():
        parts = rel.rstrip("/").split("/")
        for i in range(1, len(parts)):
            result["/".join(parts[:i])] = None
        result[rel.rstrip("/")] = content
    return result


def raw_archive(entries, data: bytes = b"", *, magic=archiver.ARCHIVE_MAGIC, version=1,
                count=None, index_size=None, data_size=None) -> bytes:
    """Susun arsip mentah tanpa validasi; ``entries`` = [(jenis, path[str|bytes], ukuran)]."""
    index = bytearray()
    for kind, path, size in entries:
        raw = path if isinstance(path, bytes) else path.encode("utf-8")
        index += struct.pack(">BQH", kind, size, len(raw)) + raw
    if data_size is None:
        data_size = sum(size for kind, _, size in entries if kind == KIND_FILE)
    header = struct.pack(">4sBIIQ", magic, version,
                         len(entries) if count is None else count,
                         len(index) if index_size is None else index_size, data_size)
    return header + bytes(index) + data


def folder_container(archive: bytes, algo=Algorithm.RLE, name: str = "evil", chunk_size: int = 64) -> bytes:
    """Kontainer dengan flag arsip dan digest yang VALID untuk ``archive`` apa pun (termasuk berbahaya)."""
    stream = io.BytesIO()
    writer = ContainerWriter(stream, ContainerHeader(algo, len(archive), name=name, chunk_size=chunk_size,
                                                     is_archive=True))
    for start in range(0, len(archive), chunk_size):
        writer.write_chunk(archive[start:start + chunk_size])
    writer.finish()
    return stream.getvalue()


def try_symlink(link: Path, target: Path, is_dir: bool) -> bool:
    try:
        os.symlink(target, link, target_is_directory=is_dir)
        return True
    except (OSError, NotImplementedError):
        return False


def try_junction(link: Path, target: Path) -> bool:
    if os.name != "nt":
        return False
    try:
        done = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
    except OSError:
        return False
    return done.returncode == 0


class SandboxCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.sandbox = self.root / "sandbox"
        self.sandbox.mkdir()
        self.dest = self.sandbox / "out"

    @contextlib.contextmanager
    def no_side_effects(self):
        """Seluruh isi self.root (di dalam maupun di luar sandbox) harus sama persis sesudahnya."""
        before = snapshot(self.root)
        yield
        self.assertEqual(snapshot(self.root), before)


# ----------------------------------------------------------------- validasi nama
class PathValidationTests(unittest.TestCase):
    def test_legal_components(self):
        for name in ("readme.txt", "ünïcödé ✓.txt", "a b.txt", "CONSOLE", "com10", "COM0", "lpt", ".hidden",
                     "a..b", "file.con.txt", "x" * 255, "日本語"):
            with self.subTest(name=name[:20]):
                archiver.validate_component(name)

    def test_illegal_components(self):
        bad = [
            "", ".", "..", "a/b", "a\\b", "a:b", "ads.txt:stream", 'a"b', "a<b", "a>b", "a|b", "a?b", "a*b",
            "ctl\x01x", "nul\x00byte", "del\x7fx", "c1\x85x", "trail.", "trail ", "...", "CON", "con", "Con.txt",
            "PRN", "AUX.log", "NUL", "nul.tar.gz", "COM1", "com9.txt", "LPT1", "lpt9.dat", "COM\u00b9", "x" * 256,
            "lone\ud800surrogate",
        ]
        for name in bad:
            with self.subTest(name=name[:20]), self.assertRaises(ArchiveError):
                archiver.validate_component(name)

    def test_relative_paths(self):
        for path in ("a", "a/b/c.txt", "ünï/日本語.txt"):
            archiver.validate_relative_path(path)
        bad = [
            "", "/", "/etc/passwd", "//server/share", "../evil.txt", "a/../../evil.txt", "a/..", "./a", "a/./b",
            "a//b", "a/", "C:\\evil.txt", "C:/evil.txt", "C:", "a\\b", "x/CON", "x/y/aux.txt", "a/" * 600 + "b",
        ]
        for path in bad:
            with self.subTest(path=path[:20]), self.assertRaises(ArchiveError):
                archiver.validate_relative_path(path)

    def test_archive_error_is_a_value_error(self):
        self.assertTrue(issubclass(ArchiveError, ValueError))

    def test_validate_entries_rules(self):
        ok = [(KIND_DIR, "a", 0), (KIND_FILE, "a.txt", 3), (KIND_FILE, "a/x", 1), (KIND_DIR, "b", 0)]
        archiver.validate_entries(ok)
        bad_cases = {
            "duplikat": [(KIND_FILE, "a", 1), (KIND_FILE, "a", 1)],
            "tidak terurut": [(KIND_FILE, "b", 1), (KIND_FILE, "a", 1)],
            "beda huruf besar/kecil": [(KIND_FILE, "A.txt", 1), (KIND_FILE, "a.txt", 1)],
            "bentrok NFC/NFD": [(KIND_FILE, "\u00e9", 1), (KIND_FILE, "e\u0301", 1)],
            "induk tidak ada": [(KIND_FILE, "a/b.txt", 1)],
            "induk berkas": [(KIND_FILE, "a", 1), (KIND_FILE, "a/b", 1)],
            "folder berukuran": [(KIND_DIR, "a", 5)],
            "jenis tak dikenal (symlink)": [(3, "link", 0)],
            "jenis nol": [(0, "x", 0)],
        }
        for label, entries in bad_cases.items():
            with self.subTest(label), self.assertRaises(ArchiveError):
                archiver.validate_entries(entries)


# --------------------------------------------------------------------------- pack
class PackTests(SandboxCase):
    def test_exact_binary_format(self):
        src = self.root / "src"
        make_tree(src, {"a.txt": b"hi", "d/": None})
        blob = archiver.pack(src)
        index = struct.pack(">BQH", KIND_FILE, 2, 5) + b"a.txt" + struct.pack(">BQH", KIND_DIR, 0, 1) + b"d"
        expected = struct.pack(">4sBIIQ", b"KARC", 1, 2, len(index), 2) + index + b"hi"
        self.assertEqual(blob, expected)

    def test_entries_are_sorted_by_utf8_bytes_with_explicit_directories(self):
        src = self.root / "src"
        make_tree(src, {"b.txt": b"1", "a.txt": b"2", "C.txt": b"3", "a/x.txt": b"4", "ü/": None, "z/": None})
        blob = archiver.pack(src)
        _, _, count, index_size, _ = struct.unpack(">4sBIIQ", blob[:archiver.HEADER_SIZE])
        paths = [p for _, p, _ in archiver.parse_index(blob[archiver.HEADER_SIZE:archiver.HEADER_SIZE + index_size], count)]
        self.assertEqual(paths, ["C.txt", "a", "a.txt", "a/x.txt", "b.txt", "z", "\u00fc"])

    def test_empty_folder_is_header_only(self):
        src = self.root / "src"
        src.mkdir()
        blob = archiver.pack(src)
        self.assertEqual(blob, struct.pack(">4sBIIQ", b"KARC", 1, 0, 0, 0))
        archiver.unpack(blob, self.dest)
        self.assertEqual(os.listdir(self.dest), [])

    def test_deterministic_regardless_of_creation_order_name_and_mtime(self):
        spec = sample_tree()
        first, second = self.root / "satu", self.root / "dua-nama-lain"
        make_tree(first, spec)
        make_tree(second, dict(reversed(list(spec.items()))))
        for path in second.rglob("*"):
            if path.is_file():
                os.utime(path, (12345, 12345))
        blob = archiver.pack(first)
        self.assertEqual(blob, archiver.pack(second))
        self.assertEqual(blob, archiver.pack(first))

    def test_archive_size_matches_plan(self):
        src = self.root / "src"
        make_tree(src, sample_tree())
        plan = archiver.plan_folder(src)
        self.assertEqual(plan.archive_size, len(b"".join(plan.iter_blocks(1000))))
        self.assertEqual(plan.archive_size, len(archiver.pack(src)))

    def test_file_changed_after_scan_is_reported(self):
        src = self.root / "src"
        make_tree(src, {"a.txt": b"12345"})
        plan = archiver.plan_folder(src)
        (src / "a.txt").write_bytes(b"123456789")
        with self.assertRaises(OSError):
            b"".join(plan.iter_blocks())
        (src / "a.txt").write_bytes(b"12")
        with self.assertRaises(OSError):
            b"".join(plan.iter_blocks())

    def test_entry_limit_on_pack(self):
        src = self.root / "src"
        make_tree(src, {f"f{i}.txt": b"x" for i in range(10)})
        with self.assertRaises(ArchiveError):
            archiver.pack(src, max_entries=5)
        self.assertGreater(len(archiver.pack(src, max_entries=10)), 0)

    def test_source_errors(self):
        with self.assertRaises(FileNotFoundError):
            archiver.pack(self.root / "tidak-ada")
        plain = self.root / "berkas.txt"
        plain.write_bytes(b"x")
        with self.assertRaises(NotADirectoryError):
            archiver.pack(plain)
        with self.assertRaises(ValueError):
            archiver.pack(self.root, symlinks="ikuti")


# ---------------------------------------------------------------------- symlink
class SymlinkTests(SandboxCase):
    def setUp(self):
        super().setUp()
        self.outside = self.root / "luar"
        make_tree(self.outside, {"rahasia.txt": b"SECRET-OUTSIDE"})
        self.src = self.root / "src"
        make_tree(self.src, {"biasa.txt": b"ok", "sub/": None})

    def add_link(self, kind: str, name: str = "tautan") -> Path:
        link = self.src / name
        if kind == "symlink-dir":
            made = try_symlink(link, self.outside, True)
        elif kind == "symlink-file":
            made = try_symlink(link, self.outside / "rahasia.txt", False)
        else:
            made = try_junction(link, self.outside)
            if made:
                self.addCleanup(lambda: os.path.lexists(link) and os.rmdir(link))
        if not made:
            self.skipTest(f"OS tidak mengizinkan membuat {kind} pada tes ini")
        return link

    def test_links_are_rejected_by_default_and_never_followed(self):
        for kind in ("symlink-dir", "symlink-file", "junction"):
            with self.subTest(kind):
                try:
                    link = self.add_link(kind)
                except unittest.SkipTest:
                    continue
                with self.assertRaisesRegex(ArchiveError, "[Ss]ymlink"):
                    archiver.pack(self.src)
                if kind == "junction":
                    os.rmdir(link)
                else:
                    link.unlink()

    def test_skip_policy_omits_links_and_reports_them(self):
        tested = 0
        for kind in ("symlink-dir", "symlink-file", "junction"):
            try:
                link = self.add_link(kind)
            except unittest.SkipTest:
                continue
            tested += 1
            with self.subTest(kind):
                plan = archiver.plan_folder(self.src, symlinks="skip")
                self.assertEqual(plan.skipped, ("tautan",))
                blob = b"".join(plan.iter_blocks())
                self.assertNotIn(b"SECRET-OUTSIDE", blob)
                paths = [e.path for e in plan.entries]
                self.assertEqual(paths, ["biasa.txt", "sub"])
                result = compressor.compress(self.src, "rle", symlinks="skip")
                self.assertEqual(result.skipped, ("tautan",))
                with self.assertRaises(ArchiveError):
                    compressor.compress(self.src, "rle")
            if kind == "junction":
                os.rmdir(link)
            else:
                link.unlink()
        if not tested:
            self.skipTest("tidak ada jenis tautan yang dapat dibuat di lingkungan ini")

    def test_link_loop_is_not_followed(self):
        link = self.src / "sub" / "balik"
        if not (try_symlink(link, self.src, True) or try_junction(link, self.src)):
            self.skipTest("OS tidak mengizinkan membuat tautan")
        self.addCleanup(lambda: os.path.lexists(link) and (os.rmdir(link) if os.path.isdir(link) and not os.path.islink(link) else link.unlink()))
        plan = archiver.plan_folder(self.src, symlinks="skip")  # harus selesai, bukan berputar tanpa akhir
        self.assertEqual(plan.skipped, ("sub/balik",))
        with self.assertRaises(ArchiveError):
            archiver.plan_folder(self.src)

    def test_source_root_that_is_a_link_is_rejected(self):
        link = self.root / "akar-tautan"
        if not (try_symlink(link, self.src, True) or try_junction(link, self.src)):
            self.skipTest("OS tidak mengizinkan membuat tautan")
        self.addCleanup(lambda: os.path.lexists(link) and (os.rmdir(link) if os.path.isdir(link) and not os.path.islink(link) else link.unlink()))
        with self.assertRaises(ArchiveError):
            archiver.pack(link)
        with self.assertRaises(ArchiveError):
            compressor.compress(link, "rle")

    def test_symlink_entry_inside_a_crafted_archive_is_rejected(self):
        # arsip tidak mengenal symlink: jenis 3 ditolak sebelum apa pun ditulis
        blob = raw_archive([(3, "tautan", 0)])
        with self.no_side_effects(), self.assertRaises(ArchiveError):
            archiver.unpack(blob, self.dest)

    def test_pack_never_stores_link_target_content(self):
        link = self.src / "tautan-berkas"
        if not try_symlink(link, self.outside / "rahasia.txt", False):
            self.skipTest("OS tidak mengizinkan membuat symlink")
        plan = archiver.plan_folder(self.src, symlinks="skip")
        self.assertNotIn(b"SECRET-OUTSIDE", b"".join(plan.iter_blocks()))


# -------------------------------------------------------------------------- unpack
class UnpackSecurityTests(SandboxCase):
    EVIL_PATHS = [
        "../evil.txt", "a/../../evil.txt", "/etc/passwd", "\\evil.txt", "C:\\evil.txt", "C:/evil.txt",
        "//server/share/x", "./a.txt", "a/./b.txt", "a//b.txt", "a/", "..", ".",
        "CON", "con.txt", "a/NUL", "COM1.txt", "LPT9", "aux.", "name ", "a:b", "ads.txt:stream",
        "q?.txt", "a*b", 'a"b', "<a>", "a|b", "a\\b", "ctl\x01x", "nul\x00byte", "x" * 300, "a/" * 600 + "b",
    ]

    def test_evil_paths_are_rejected_with_no_side_effects(self):
        for path in self.EVIL_PATHS:
            with self.subTest(path=path[:25]):
                blob = raw_archive([(KIND_FILE, path, 4)], b"EVIL")
                with self.no_side_effects(), self.assertRaises(ArchiveError):
                    archiver.unpack(blob, self.dest)

    def test_evil_directory_entries_are_rejected_too(self):
        for path in ("../out2", "a/../../x", "/abs", "C:\\x", "CON", "bad:name"):
            with self.subTest(path=path):
                with self.no_side_effects(), self.assertRaises(ArchiveError):
                    archiver.unpack(raw_archive([(KIND_DIR, path, 0)]), self.dest)

    def test_invalid_utf8_path_is_rejected(self):
        blob = raw_archive([(KIND_FILE, b"\xff\xfe.txt", 1)], b"x")
        with self.no_side_effects(), self.assertRaises(ArchiveError):
            archiver.unpack(blob, self.dest)

    def test_structurally_inconsistent_indexes_are_rejected(self):
        cases = {
            "duplikat": raw_archive([(KIND_FILE, "a", 1), (KIND_FILE, "a", 1)], b"xy"),
            "bentrok huruf besar/kecil": raw_archive([(KIND_FILE, "A.txt", 1), (KIND_FILE, "a.txt", 1)], b"xy"),
            "tidak terurut": raw_archive([(KIND_FILE, "b", 1), (KIND_FILE, "a", 1)], b"xy"),
            "induk hilang": raw_archive([(KIND_FILE, "a/b.txt", 1)], b"x"),
            "induk berkas": raw_archive([(KIND_FILE, "a", 1), (KIND_FILE, "a/b", 1)], b"xy"),
            "folder berukuran": raw_archive([(KIND_DIR, "a", 3)], b"xyz", data_size=0),
            "ukuran data tidak cocok": raw_archive([(KIND_FILE, "a", 5)], b"xyz", data_size=3),
        }
        for label, blob in cases.items():
            with self.subTest(label), self.no_side_effects(), self.assertRaises(ArchiveError):
                archiver.unpack(blob, self.dest)

    def test_header_level_rejections(self):
        good = raw_archive([(KIND_FILE, "a.txt", 3)], b"abc")
        cases = {
            "magic salah": raw_archive([(KIND_FILE, "a.txt", 3)], b"abc", magic=b"XXXX"),
            "versi salah": raw_archive([(KIND_FILE, "a.txt", 3)], b"abc", version=2),
            "jumlah entri mustahil": struct.pack(">4sBIIQ", b"KARC", 1, 10**9, 10, 0),
            "ukuran index mustahil": struct.pack(">4sBIIQ", b"KARC", 1, 1, 2**31, 0),
            "ukuran total mustahil": struct.pack(">4sBIIQ", b"KARC", 1, 1, 12, 1 << 50) + bytes(12),
            "index lebih kecil dari minimum": struct.pack(">4sBIIQ", b"KARC", 1, 5, 3, 0) + bytes(3),
            "tanpa entri tetapi ada data": struct.pack(">4sBIIQ", b"KARC", 1, 0, 0, 7) + bytes(7),
            "ukuran terdeklarasi tidak cocok": good + b"x",
            "data berlebih": good + bytes(100),
            "jumlah entri tidak cocok index": raw_archive([(KIND_FILE, "a.txt", 3)], b"abc", count=2),
            "ukuran index tidak cocok": raw_archive([(KIND_FILE, "a.txt", 3)], b"abc", index_size=20),
            "kosong": b"",
        }
        for label, blob in cases.items():
            with self.subTest(label), self.no_side_effects(), self.assertRaises(ArchiveError):
                archiver.unpack(blob, self.dest)

    def test_every_proper_prefix_is_rejected(self):
        src = self.root / "src"
        make_tree(src, {"a/": None, "a/x.txt": b"isi x", "b.bin": bytes(range(40)), "k.txt": b""})
        blob = archiver.pack(src)
        for cut in range(len(blob)):
            with self.subTest(cut=cut), self.assertRaises(ArchiveError):
                archiver.unpack(blob[:cut], self.dest)
        self.assertEqual(os.listdir(self.sandbox), [])

    def test_limits_are_enforced_before_extraction(self):
        blob = raw_archive([(KIND_FILE, f"f{i}", 10) for i in range(3)], bytes(30))
        with self.no_side_effects(), self.assertRaisesRegex(ArchiveError, "entri"):
            archiver.unpack(blob, self.dest, max_entries=2)
        with self.no_side_effects(), self.assertRaisesRegex(ArchiveError, "total"):
            archiver.unpack(blob, self.dest, max_total_size=29)
        self.assertEqual(len(archiver.unpack(blob, self.dest, max_entries=3, max_total_size=30)), 3)

    def test_feed_never_raises_archive_errors_and_finish_reports_them(self):
        unpacker = archiver.Unpacker(self.sandbox, 12 + 21, max_entries=10)
        blob = raw_archive([(KIND_FILE, "../x", 0)])
        unpacker.feed(blob)       # tidak melempar
        unpacker.feed(b"lagi")    # data tambahan diabaikan setelah ada kesalahan
        with self.assertRaises(ArchiveError):
            unpacker.finish()
        unpacker.close()
        self.assertEqual(os.listdir(self.sandbox), [])

    def test_final_realpath_check_rejects_escaping_target(self):
        # pertahanan berlapis: walau validasi path lolos, target yang keluar dari root ditolak
        unpacker = archiver.Unpacker(self.sandbox, 21)
        with mock.patch.object(archiver, "_inside", return_value=False):
            with self.assertRaises(ArchiveError):
                unpacker._target("aman.txt")
        self.assertTrue(archiver._inside(os.path.realpath(self.sandbox), str(self.sandbox / "anak.txt")))
        self.assertFalse(archiver._inside(os.path.realpath(self.sandbox), str(self.root / "luar.txt")))
        self.assertFalse(archiver._inside(os.path.realpath(self.sandbox), str(self.sandbox)))
        self.assertFalse(archiver._inside(os.path.realpath(self.sandbox), str(self.sandbox / ".." / "luar.txt")))


class UnpackBehaviourTests(SandboxCase):
    def test_roundtrip_tree(self):
        spec = sample_tree()
        src = self.root / "src"
        make_tree(src, spec)
        entries = archiver.unpack(archiver.pack(src), self.dest)
        self.assertEqual(snapshot(self.dest), expected_snapshot(spec))
        self.assertEqual(snapshot(self.dest), snapshot(src))
        self.assertTrue((self.dest / "kosong").is_dir())
        self.assertTrue((self.dest / "bertingkat" / "a" / "b" / "c").is_dir())
        self.assertEqual((self.dest / "bertingkat/a/b/berkas-kosong.bin").read_bytes(), b"")
        self.assertEqual(len(entries), len(expected_snapshot(spec)))

    def test_any_feed_granularity_gives_same_result(self):
        src = self.root / "src"
        make_tree(src, {"a/": None, "a/x.txt": b"isi x" * 5, "b.bin": bytes(range(200)), "k.txt": b"", "z/": None})
        blob = archiver.pack(src)
        for step in (1, 2, 7, 64, len(blob)):
            with self.subTest(step=step):
                target = self.root / f"hasil-{step}"
                target.mkdir()
                unpacker = archiver.Unpacker(target, len(blob))
                try:
                    for start in range(0, len(blob), step):
                        unpacker.feed(blob[start:start + step])
                    unpacker.finish()
                finally:
                    unpacker.close()
                self.assertEqual(snapshot(target), snapshot(src))

    def test_overwrite_policy(self):
        src = self.root / "src"
        make_tree(src, {"baru.txt": b"BARU", "d/": None})
        blob = archiver.pack(src)
        make_tree(self.dest, {"lama.txt": b"LAMA"})
        with self.no_side_effects(), self.assertRaises(FileExistsError):
            archiver.unpack(blob, self.dest)
        self.assertEqual(snapshot(self.dest), {"lama.txt": b"LAMA"})

        archiver.unpack(blob, self.dest, overwrite=True)
        self.assertEqual(snapshot(self.dest), {"baru.txt": b"BARU", "d": None})  # diganti, tidak digabung
        self.assertEqual(os.listdir(self.sandbox), ["out"])  # tidak ada .part / .old tersisa

    def test_overwrite_replaces_a_plain_file_too(self):
        src = self.root / "src"
        make_tree(src, {"x.txt": b"1"})
        self.dest.write_bytes(b"berkas biasa")
        with self.assertRaises(FileExistsError):
            archiver.unpack(archiver.pack(src), self.dest)
        archiver.unpack(archiver.pack(src), self.dest, overwrite=True)
        self.assertEqual(snapshot(self.dest), {"x.txt": b"1"})
        self.assertEqual(os.listdir(self.sandbox), ["out"])

    def test_failed_overwrite_keeps_previous_destination(self):
        make_tree(self.dest, {"lama.txt": b"LAMA", "sub/": None})
        bad = raw_archive([(KIND_FILE, "../x", 1)], b"x")
        with self.no_side_effects(), self.assertRaises(ArchiveError):
            archiver.unpack(bad, self.dest, overwrite=True)
        self.assertEqual(snapshot(self.dest), {"lama.txt": b"LAMA", "sub": None})

    def test_failure_midway_removes_partial_extraction(self):
        src = self.root / "src"
        make_tree(src, {f"f{i}.txt": b"isi" * 10 for i in range(5)})
        blob = archiver.pack(src)
        original = archiver.Unpacker._next_file
        calls = {"n": 0}

        def flaky(self_):
            calls["n"] += 1
            if calls["n"] == 3:
                raise OSError("disk penuh (simulasi)")
            return original(self_)

        with self.no_side_effects(), mock.patch.object(archiver.Unpacker, "_next_file", flaky):
            with self.assertRaises(OSError):
                archiver.unpack(blob, self.dest)

    def test_missing_parent_of_destination(self):
        src = self.root / "src"
        make_tree(src, {"a.txt": b"1"})
        with self.assertRaises(FileNotFoundError):
            archiver.unpack(archiver.pack(src), self.root / "tidak" / "ada" / "out")

    def test_existing_entries_in_staging_are_never_overwritten(self):
        staging = self.root / "staging"
        make_tree(staging, {"a.txt": b"SUDAH ADA"})
        blob = raw_archive([(KIND_FILE, "a.txt", 3)], b"new")
        unpacker = archiver.Unpacker(staging, len(blob))
        unpacker.feed(blob)
        with self.assertRaises(ArchiveError):
            unpacker.finish()
        unpacker.close()
        self.assertEqual((staging / "a.txt").read_bytes(), b"SUDAH ADA")


# ------------------------------------------------- integrasi compress / decompress
class FolderCompressionTests(SandboxCase):
    def setUp(self):
        super().setUp()
        self.spec = sample_tree()
        self.src = self.root / "proyek"
        make_tree(self.src, self.spec)

    def test_roundtrip_each_algorithm(self):
        for algo in ALL_ALGORITHMS:
            with self.subTest(algo=algo.name):
                out_dir = self.root / f"keluaran-{algo.name}"
                out_dir.mkdir()
                packed = compressor.compress(self.src, algo, output=out_dir, chunk_size=1024)
                self.assertEqual(packed.output_path, out_dir / ("proyek" + algo.extension))
                self.assertTrue(packed.is_folder)
                self.assertEqual(packed.skipped, ())
                self.assertEqual(packed.original_size, len(archiver.pack(self.src)))

                restored = self.root / f"pulih-{algo.name}"
                restored.mkdir()
                result = compressor.decompress(packed.output_path, output=restored)
                self.assertTrue(result.is_folder)
                self.assertEqual(result.name, "proyek")
                self.assertEqual(result.output_path, restored / "proyek")
                self.assertEqual(result.sha256, packed.sha256)
                self.assertEqual(snapshot(restored / "proyek"), expected_snapshot(self.spec))
                self.assertEqual(sorted(os.listdir(restored)), ["proyek"])

    def test_header_carries_archive_flag_and_sha256_of_archive(self):
        blob = compressor.compress(self.src, "huffman").data
        header = ContainerHeader.read(io.BytesIO(blob))
        self.assertTrue(header.is_archive)
        self.assertEqual(blob[6], container.FLAG_ARCHIVE)
        self.assertEqual(blob[-32:], hashlib.sha256(archiver.pack(self.src)).digest())
        plain = compressor.compress(b"bukan folder", "huffman").data
        self.assertEqual(plain[6], 0)

    def test_in_memory_container_and_folder_requires_output(self):
        for algo in ALL_ALGORITHMS:
            with self.subTest(algo=algo.name):
                blob = compressor.compress(self.src, algo).data
                with self.assertRaisesRegex(ValueError, "output"):
                    compressor.decompress(blob)
                target = self.root / f"memori-{algo.name}"
                result = compressor.decompress(blob, output=target)
                self.assertEqual(snapshot(target), expected_snapshot(self.spec))
                self.assertEqual(result.output_path, target)

    def test_output_semantics_existing_directory_vs_exact_path(self):
        blob = compressor.compress(self.src, "rle").data
        parent = self.root / "induk"
        parent.mkdir()
        result = compressor.decompress(blob, output=parent)
        self.assertEqual(result.output_path, parent / "proyek")
        exact = self.root / "persis" / "nama-lain"
        exact.parent.mkdir()
        self.assertEqual(compressor.decompress(blob, output=exact).output_path, exact)
        self.assertEqual(snapshot(exact), expected_snapshot(self.spec))

    def test_folder_name_with_dot_is_restored(self):
        src = self.root / "my.project.v2"
        make_tree(src, {"a.txt": b"1"})
        blob = compressor.compress(src, "lz77").data
        header = ContainerHeader.read(io.BytesIO(blob))
        self.assertEqual((header.name, header.ext), ("my.project", ".v2"))
        self.assertEqual(compressor.decompress(blob, output=self.sandbox).output_path, self.sandbox / "my.project.v2")

    def test_empty_folder_and_name_override(self):
        empty = self.root / "kosong-total"
        empty.mkdir()
        packed = compressor.compress(empty, "rle", output=self.sandbox)
        restored = compressor.decompress(packed.output_path, output=self.root / "hasil")
        self.assertEqual(os.listdir(restored.output_path), [])
        named = compressor.compress(empty, "rle", name="nama-lain")
        self.assertEqual(compressor.decompress(named.data, output=self.sandbox).name, "nama-lain")

    def test_current_directory_name_is_resolved(self):
        previous = os.getcwd()
        os.chdir(self.src)
        try:
            blob = compressor.compress(".", "rle").data
        finally:
            os.chdir(previous)
        self.assertEqual(ContainerHeader.read(io.BytesIO(blob)).original_filename, "proyek")

    def test_deterministic_container_bytes(self):
        for algo in ALL_ALGORITHMS:
            with self.subTest(algo=algo.name):
                first = compressor.compress(self.src, algo, chunk_size=777).data
                for path in self.src.rglob("*"):
                    if path.is_file():
                        os.utime(path, (999, 999))
                self.assertEqual(first, compressor.compress(self.src, algo, chunk_size=777).data)
                clone = self.root / "salinan" / "proyek"
                make_tree(clone, dict(reversed(list(self.spec.items()))))
                self.assertEqual(first, compressor.compress(clone, algo, chunk_size=777).data)

    def test_many_entries_span_multiple_chunks(self):
        many = self.root / "banyak"
        spec = {f"d{i % 7}/sub{i % 3}/berkas-{i:04d}.txt": text_data(i % 90 + 1, seed=i) for i in range(300)}
        make_tree(many, spec)
        blob = compressor.compress(many, "lz77", chunk_size=512).data
        self.assertGreater(ContainerHeader.read(io.BytesIO(blob)).chunk_count, 10)
        compressor.decompress(blob, output=self.dest)
        self.assertEqual(snapshot(self.dest), expected_snapshot(spec))

    def test_progress_uses_archive_size(self):
        calls: list[tuple[int, int]] = []
        archive_size = len(archiver.pack(self.src))
        packed = compressor.compress(self.src, "rle", chunk_size=1000, progress_callback=lambda d, t: calls.append((d, t)))
        self.assertEqual(calls[0], (0, archive_size))
        self.assertEqual(calls[-1], (archive_size, archive_size))
        self.assertEqual([d for d, _ in calls], sorted(d for d, _ in calls))
        self.assertEqual(len(calls), -(-archive_size // 1000) + 1)
        calls.clear()
        compressor.decompress(packed.data, output=self.dest, progress_callback=lambda d, t: calls.append((d, t)))
        self.assertEqual(calls[-1], (archive_size, archive_size))
        self.assertEqual(len(calls), -(-archive_size // 1000) + 1)

    def test_benchmark_accepts_folder(self):
        results = compressor.benchmark(self.src)
        self.assertEqual([r.algorithm for r in results], list(ALL_ALGORITHMS))
        self.assertTrue(all(r.lossless and r.original_size == len(archiver.pack(self.src)) for r in results))

    def test_limits_through_decompress(self):
        blob = compressor.compress(self.src, "rle").data
        with self.no_side_effects(), self.assertRaisesRegex(ValueError, "melebihi"):
            compressor.decompress(blob, output=self.dest, max_output_size=100)
        with self.no_side_effects(), self.assertRaises(ArchiveError):
            compressor.decompress(blob, output=self.dest, max_entries=3)


class FolderOverwriteTests(SandboxCase):
    def setUp(self):
        super().setUp()
        self.src = self.root / "proyek"
        make_tree(self.src, {"baru.txt": b"BARU", "d/": None})
        self.blob = compressor.compress(self.src, "huffman").data

    # Catatan semantik: ``output`` berupa folder yang sudah ada dianggap folder INDUK (hasil ke
    # ``output/<nama>``); tujuan yang bentrok adalah ``output/<nama>`` atau path persis yang sudah ada.
    def test_existing_destination_is_refused_by_default(self):
        existing = self.sandbox / "proyek"
        make_tree(existing, {"lama.txt": b"LAMA"})
        with self.no_side_effects(), self.assertRaises(FileExistsError):
            compressor.decompress(self.blob, output=self.sandbox)
        self.assertEqual(snapshot(existing), {"lama.txt": b"LAMA"})

    def test_existing_dir_as_output_is_a_parent_not_a_destination(self):
        make_tree(self.dest, {"lama.txt": b"LAMA"})
        result = compressor.decompress(self.blob, output=self.dest)
        self.assertEqual(result.output_path, self.dest / "proyek")
        self.assertEqual(snapshot(self.dest / "proyek"), {"baru.txt": b"BARU", "d": None})
        self.assertEqual((self.dest / "lama.txt").read_bytes(), b"LAMA")

    def test_overwrite_replaces_whole_destination(self):
        existing = self.sandbox / "proyek"
        make_tree(existing, {"lama.txt": b"LAMA", "sub/lama.txt": b"x"})
        compressor.decompress(self.blob, output=self.sandbox, overwrite=True)
        self.assertEqual(snapshot(existing), {"baru.txt": b"BARU", "d": None})  # diganti, tidak digabung
        self.assertEqual(os.listdir(self.sandbox), ["proyek"])

    def test_overwrite_replaces_a_plain_file(self):
        self.dest.write_bytes(b"berkas biasa")
        with self.assertRaises(FileExistsError):
            compressor.decompress(self.blob, output=self.dest)
        compressor.decompress(self.blob, output=self.dest, overwrite=True)
        self.assertEqual(snapshot(self.dest), {"baru.txt": b"BARU", "d": None})

    def test_failure_with_overwrite_leaves_old_destination_intact(self):
        existing = self.sandbox / "proyek"
        make_tree(existing, {"lama.txt": b"LAMA"})
        corrupt = bytearray(self.blob)
        corrupt[-1] ^= 0x01  # digest
        with self.no_side_effects(), self.assertRaises(IntegrityError):
            compressor.decompress(bytes(corrupt), output=self.sandbox, overwrite=True)
        self.assertEqual(snapshot(existing), {"lama.txt": b"LAMA"})

    def test_missing_parent_leaves_nothing(self):
        with self.no_side_effects(), self.assertRaises(FileNotFoundError):
            compressor.decompress(self.blob, output=self.root / "tidak" / "ada")


class FolderIntegrityTests(SandboxCase):
    def setUp(self):
        super().setUp()
        rng = random.Random(71)
        self.spec = {"a/": None, "a/satu.bin": rng.randbytes(300), "dua.bin": rng.randbytes(250), "k.txt": b"",
                     "z/y/": None}
        self.src = self.root / "proyek"
        make_tree(self.src, self.spec)
        # codec "tanpa kompresi": semua chunk berstatus stored, jadi setiap flip wajib terdeteksi digest
        self.nocompress = SimpleNamespace(encode=lambda raw: bytes(raw), decode=lambda payload: payload)
        with mock.patch.dict(container._CODECS, {Algorithm.RLE: self.nocompress}):
            self.stored_blob = compressor.compress(self.src, "rle", chunk_size=128).data

    def payload_positions(self, blob):
        stream = io.BytesIO(blob)
        header = ContainerHeader.read(stream)
        pos = stream.tell()
        positions = []
        for _ in range(header.chunk_count):
            mode, length = struct.unpack(">BI", blob[pos:pos + 5])
            positions.append((mode, pos + 5, length))
            pos += 5 + length
        return positions

    def test_bit_flips_in_folder_archive_raise_integrity_error_and_leave_nothing(self):
        records = self.payload_positions(self.stored_blob)
        self.assertTrue(all(mode == 0 for mode, _, _ in records))
        rng = random.Random(72)
        spots = [(records[0][1], 0), (records[-1][1] + records[-1][2] - 1, 7)]  # awal dan akhir arsip
        spots += [(offset + rng.randrange(length), rng.randrange(8))
                  for _ in range(60) for _, offset, length in [rng.choice(records)]]
        for index, bit in spots:
            tampered = bytearray(self.stored_blob)
            tampered[index] ^= 1 << bit
            with self.subTest(index=index, bit=bit), self.no_side_effects(), self.assertRaises(IntegrityError):
                compressor.decompress(bytes(tampered), output=self.dest)

    def test_integrity_error_takes_priority_over_archive_errors(self):
        # byte pertama arsip (magic) rusak -> arsip tidak valid, tetapi digest kontainer yang dilaporkan
        start = self.payload_positions(self.stored_blob)[0][1]
        tampered = bytearray(self.stored_blob)
        tampered[start] ^= 0xFF
        with self.no_side_effects(), self.assertRaises(IntegrityError):
            compressor.decompress(bytes(tampered), output=self.dest)

    def test_corruption_with_real_algorithms_never_yields_a_wrong_folder(self):
        rng = random.Random(73)
        spec = {"a/": None, "a/teks.txt": text_data(1500), "b.txt": text_data(1200, seed=74), "n.bin": bytes(900)}
        src = self.root / "campur"
        make_tree(src, spec)
        for algo in ALL_ALGORITHMS:
            blob = compressor.compress(src, algo, chunk_size=300).data
            header_end = len(ContainerHeader.read(io.BytesIO(blob)).to_bytes())
            for _ in range(60):
                tampered = bytearray(blob)
                tampered[rng.randrange(header_end, len(blob))] ^= 1 << rng.randrange(8)
                before = snapshot(self.root)
                try:
                    compressor.decompress(bytes(tampered), output=self.dest, overwrite=True)
                except (ValueError, IntegrityError):
                    self.assertEqual(snapshot(self.root), before)
                else:  # satu-satunya hasil sukses yang sah: folder identik dengan aslinya
                    self.assertEqual(snapshot(self.dest), expected_snapshot(spec))
                    shutil_remove(self.dest)

    def test_truncated_folder_container_leaves_nothing(self):
        blob = compressor.compress(self.src, "huffman", chunk_size=128).data
        for cut in range(0, len(blob), max(1, len(blob) // 40)):
            with self.subTest(cut=cut), self.no_side_effects(), self.assertRaises(ValueError):
                compressor.decompress(blob[:cut], output=self.dest)

    def test_malicious_archive_with_valid_digest_is_rejected_without_side_effects(self):
        evil_paths = ["../evil.txt", "a/../../evil.txt", "/etc/passwd", "C:\\evil.txt", "CON", "a:b", "nul.txt"]
        for algo in ALL_ALGORITHMS:
            for path in evil_paths:
                with self.subTest(algo=algo.name, path=path):
                    blob = folder_container(raw_archive([(KIND_FILE, path, 4)], b"EVIL"), algo=algo)
                    with self.no_side_effects(), self.assertRaises(ArchiveError) as caught:
                        compressor.decompress(blob, output=self.dest)
                    self.assertNotIsInstance(caught.exception, IntegrityError)

    def test_archive_bombs_with_valid_digest_are_rejected_quickly(self):
        bombs = {
            "jutaan entri": struct.pack(">4sBIIQ", b"KARC", 1, 10**8, 10, 0) + bytes(10),
            "ukuran total raksasa": struct.pack(">4sBIIQ", b"KARC", 1, 1, 12, 1 << 50) + bytes(12),
            "index raksasa": struct.pack(">4sBIIQ", b"KARC", 1, 1, 2**31, 0) + bytes(8),
            "ukuran tidak cocok dengan kontainer": raw_archive([(KIND_FILE, "a", 1000)], b"x", data_size=1000),
        }
        for label, archive in bombs.items():
            with self.subTest(label), self.no_side_effects(), self.assertRaises(ArchiveError):
                compressor.decompress(folder_container(archive), output=self.dest)

    def test_structurally_empty_or_garbage_archive_flagged_container(self):
        for archive in (b"", b"bukan arsip sama sekali, hanya teks biasa"):
            with self.subTest(size=len(archive)), self.no_side_effects(), self.assertRaises(ArchiveError):
                compressor.decompress(folder_container(archive), output=self.dest)

    def test_valid_crafted_archive_is_accepted(self):
        archive = raw_archive([(KIND_DIR, "d", 0), (KIND_FILE, "d/f.txt", 5), (KIND_FILE, "z.txt", 0)], b"hello")
        for algo in ALL_ALGORITHMS:
            target = self.root / f"valid-{algo.name}"
            compressor.decompress(folder_container(archive, algo=algo), output=target)
            self.assertEqual(snapshot(target), {"d": None, "d/f.txt": b"hello", "z.txt": b""})


class FolderCancellationTests(SandboxCase):
    def setUp(self):
        super().setUp()
        self.spec = sample_tree()
        self.src = self.root / "proyek"
        make_tree(self.src, self.spec)

    def test_cancel_compress_midway_leaves_no_output(self):
        event = threading.Event()
        with self.no_side_effects(), self.assertRaises(compressor.OperationCancelled):
            compressor.compress(self.src, "lz77", output=self.sandbox, chunk_size=512,
                                progress_callback=lambda d, t: event.set() if d >= 512 else None, cancel_event=event)

    def test_cancel_before_start(self):
        with self.no_side_effects(), self.assertRaises(compressor.OperationCancelled):
            compressor.compress(self.src, "rle", output=self.sandbox, is_cancelled=lambda: True)

    def test_cancel_decompress_midway_removes_staging_and_keeps_old_destination(self):
        blob = compressor.compress(self.src, "huffman", chunk_size=512).data
        event = threading.Event()
        with self.no_side_effects(), self.assertRaises(compressor.OperationCancelled):
            compressor.decompress(blob, output=self.dest,
                                  progress_callback=lambda d, t: event.set() if d >= 1024 else None,
                                  cancel_event=event)
        existing = self.sandbox / "proyek"
        make_tree(existing, {"lama.txt": b"LAMA"})
        event.clear()
        with self.no_side_effects(), self.assertRaises(compressor.OperationCancelled):
            compressor.decompress(blob, output=self.sandbox, overwrite=True,
                                  progress_callback=lambda d, t: event.set() if d >= 1024 else None,
                                  cancel_event=event)
        self.assertEqual(snapshot(existing), {"lama.txt": b"LAMA"})

    def test_disk_failure_midway_leaves_nothing(self):
        blob = compressor.compress(self.src, "rle", chunk_size=512).data
        original = archiver.Unpacker._next_file
        calls = {"n": 0}

        def flaky(self_):
            calls["n"] += 1
            if calls["n"] == 4:
                raise OSError("disk penuh (simulasi)")
            return original(self_)

        with self.no_side_effects(), mock.patch.object(archiver.Unpacker, "_next_file", flaky):
            with self.assertRaises(OSError):
                compressor.decompress(blob, output=self.dest)

    def test_source_handles_are_released_after_cancel(self):
        import shutil
        import time
        event = threading.Event()
        # batalkan setelah chunk pertama, ketika generator sumber sudah membuka berkas
        with self.assertRaises(compressor.OperationCancelled):
            compressor.compress(self.src, "rle", chunk_size=256, cancel_event=event,
                                progress_callback=lambda done, total: event.set() if done > 0 else None)
        # rmtree gagal dengan PermissionError di Windows bila ada berkas sumber yang masih terbuka.
        # Percobaan ulang singkat hanya menyerap kunci sesaat dari pemindai berkas; handle yang bocor
        # tetap gagal pada semua percobaan.
        for attempt in range(8):
            try:
                shutil.rmtree(self.src)
                break
            except PermissionError:
                if attempt == 7:
                    raise
                time.sleep(0.1 * (attempt + 1))
        self.assertFalse(self.src.exists())


def shutil_remove(path: Path) -> None:
    import shutil
    shutil.rmtree(path, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
