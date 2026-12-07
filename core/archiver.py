from __future__ import annotations

import contextlib
import os
import shutil
import stat
import struct
import tempfile
import time
import unicodedata
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Iterator, Sequence

ARCHIVE_MAGIC = b"KARC"
ARCHIVE_VERSION = 1
KIND_FILE = 1
KIND_DIR = 2

MAX_ENTRIES = 100_000
MAX_TOTAL_SIZE = 1 << 40
MAX_PATH_BYTES = 1024
MAX_COMPONENT_BYTES = 255
MAX_INDEX_BYTES = 32 * 1024 * 1024

_HEADER = struct.Struct(">4sBIIQ")
_ENTRY = struct.Struct(">BQH")
HEADER_SIZE = _HEADER.size

_FORBIDDEN_CHARS = frozenset('<>:"|?*\\/')
_RESERVED_NAMES = frozenset(
    ["CON", "PRN", "AUX", "NUL"]
    + [f"COM{i}" for i in "123456789¹²³"]
    + [f"LPT{i}" for i in "123456789¹²³"]
)
_REPARSE_TAGS = (
    getattr(stat, "IO_REPARSE_TAG_SYMLINK", 0xA000000C),
    getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003),
)


class ArchiveError(ValueError):
    """Arsip tidak valid atau tidak aman (struktur rusak, path berbahaya, melebihi batas)."""


# ------------------------------------------------------------------ validasi path
def validate_component(name: str) -> None:
    """Tolak nama berkas/folder tunggal yang ilegal di Windows atau berbahaya di mana pun."""
    if not isinstance(name, str):
        raise ArchiveError("Nama harus berupa teks")
    shown = name[:40]
    if name == "":
        raise ArchiveError("Komponen path kosong (path absolut, '//' atau '/' di akhir)")
    if name in (".", ".."):
        raise ArchiveError(f"Komponen path {name!r} tidak diizinkan")
    for ch in name:
        if ch in _FORBIDDEN_CHARS or ord(ch) < 32 or unicodedata.category(ch) == "Cc":
            raise ArchiveError(f"Nama {shown!r} tidak valid: karakter {ch!r} tidak diizinkan")
    if name[-1] in " .":
        raise ArchiveError(f"Nama {shown!r} tidak valid: tidak boleh berakhir dengan spasi atau titik")
    if name.split(".", 1)[0].rstrip(" ").upper() in _RESERVED_NAMES:
        raise ArchiveError(f"Nama {shown!r} tidak valid: nama tercadang Windows")
    try:
        encoded = name.encode("utf-8")
    except UnicodeEncodeError:
        raise ArchiveError(f"Nama {shown!r} tidak valid: bukan teks UTF-8 yang sah") from None
    if len(encoded) > MAX_COMPONENT_BYTES:
        raise ArchiveError(f"Nama terlalu panjang (maksimum {MAX_COMPONENT_BYTES} byte)")


def validate_relative_path(path: str) -> None:
    """Path relatif POSIX: tiap komponen harus lolos ``validate_component``."""
    if not isinstance(path, str) or not path:
        raise ArchiveError("Path entri kosong")
    try:
        encoded = path.encode("utf-8")
    except UnicodeEncodeError:
        raise ArchiveError(f"Path {path[:40]!r} bukan teks UTF-8 yang sah") from None
    if len(encoded) > MAX_PATH_BYTES:
        raise ArchiveError(f"Path terlalu panjang (maksimum {MAX_PATH_BYTES} byte)")
    for component in path.split("/"):
        validate_component(component)


def _fold(path: str) -> str:
    return unicodedata.normalize("NFC", unicodedata.normalize("NFD", path).casefold())


def validate_entries(entries: Sequence[tuple[int, str, int]]) -> None:
    """Validasi seluruh index: jenis, path, urutan kanonik, bentrokan, dan induk."""
    seen: dict[str, int] = {}
    previous: bytes | None = None
    for kind, path, size in entries:
        if kind not in (KIND_FILE, KIND_DIR):
            raise ArchiveError(f"Jenis entri {kind} tidak dikenal")
        if kind == KIND_DIR and size != 0:
            raise ArchiveError(f"Entri folder {path[:40]!r} tidak boleh berukuran > 0")
        validate_relative_path(path)
        encoded = path.encode("utf-8")
        if previous is not None and encoded <= previous:
            raise ArchiveError(f"Entri {path[:40]!r} duplikat atau tidak terurut")
        previous = encoded
        key = _fold(path)
        if key in seen:
            raise ArchiveError(f"Entri {path[:40]!r} bentrok dengan entri lain (huruf besar/kecil atau Unicode)")
        parent = path.rpartition("/")[0]
        if parent and seen.get(_fold(parent)) != KIND_DIR:
            raise ArchiveError(f"Induk dari {path[:40]!r} tidak ada atau bukan folder")
        seen[key] = kind


def _inside(root_real: str, target: str) -> bool:
    """True bila ``target`` (setelah realpath) berada strictly di dalam ``root_real``."""
    real = os.path.normcase(os.path.realpath(target))
    root = os.path.normcase(root_real)
    try:
        return real != root and os.path.commonpath([root, real]) == root
    except ValueError:  # beda drive
        return False


# ------------------------------------------------------------------- encode / parse
def encode_index(entries: Sequence[tuple[int, str, int]]) -> bytes:
    out = bytearray()
    for kind, path, size in entries:
        raw = path.encode("utf-8")
        out += _ENTRY.pack(kind, size, len(raw)) + raw
    return bytes(out)


def parse_index(buf: bytes, count: int) -> list[tuple[int, str, int]]:
    pos = 0
    entries: list[tuple[int, str, int]] = []
    for _ in range(count):
        if pos + _ENTRY.size > len(buf):
            raise ArchiveError("Index arsip terpotong")
        kind, size, path_len = _ENTRY.unpack_from(buf, pos)
        pos += _ENTRY.size
        if not 1 <= path_len <= MAX_PATH_BYTES:
            raise ArchiveError("Index arsip korup: panjang path di luar batas")
        if pos + path_len > len(buf):
            raise ArchiveError("Index arsip terpotong")
        try:
            path = buf[pos:pos + path_len].decode("utf-8")
        except UnicodeDecodeError:
            raise ArchiveError("Index arsip korup: path bukan UTF-8 yang sah") from None
        pos += path_len
        entries.append((kind, path, size))
    if pos != len(buf):
        raise ArchiveError("Index arsip korup: ada data sisa setelah entri terakhir")
    return entries


# ------------------------------------------------------------------------------ pack
@dataclass(frozen=True)
class ArchiveEntry:
    kind: int
    path: str
    size: int
    source: Path | None  # lokasi berkas sumber; None untuk folder


@dataclass(frozen=True)
class ArchivePlan:
    """Hasil pemindaian folder: siap di-stream tanpa memuat seluruh isi ke memori."""
    entries: tuple[ArchiveEntry, ...]
    skipped: tuple[str, ...]  # symlink/junction yang dilewati (hanya bila symlinks="skip")
    prefix: bytes             # header + index

    @property
    def archive_size(self) -> int:
        return len(self.prefix) + sum(e.size for e in self.entries if e.kind == KIND_FILE)

    def iter_blocks(self, block_size: int = 64 * 1024) -> Iterator[bytes]:
        """Hasilkan arsip secara berurutan; ukuran berkas yang berubah dilaporkan sebagai OSError."""
        yield self.prefix
        for entry in self.entries:
            if entry.kind != KIND_FILE or entry.size == 0:
                continue
            remaining = entry.size
            with open(entry.source, "rb") as handle:
                while remaining:
                    block = handle.read(min(block_size, remaining))
                    if not block:
                        raise OSError(f"Berkas berubah selama pengarsipan: {entry.path}")
                    remaining -= len(block)
                    yield block
                if handle.read(1):
                    raise OSError(f"Berkas berubah selama pengarsipan: {entry.path}")


def _is_link_like(st: os.stat_result) -> bool:
    """Symlink, serta junction/mount point Windows (reparse point jenis tautan)."""
    return stat.S_ISLNK(st.st_mode) or getattr(st, "st_reparse_tag", 0) in _REPARSE_TAGS


def plan_folder(folder: str | os.PathLike, *, symlinks: str = "reject",
                max_entries: int = MAX_ENTRIES) -> ArchivePlan:
    """Pindai ``folder`` tanpa mengikuti symlink dan susun rencana arsip yang deterministik.

    ``symlinks="reject"`` (default) melempar ``ArchiveError`` bila ada symlink/junction;
    ``"skip"`` melewatinya dan mencatatnya di ``ArchivePlan.skipped``. Berkas khusus selalu ditolak.
    """
    if symlinks not in ("reject", "skip"):
        raise ValueError("symlinks harus 'reject' atau 'skip'")
    root = Path(os.fspath(folder))
    root_stat = os.lstat(root)
    if _is_link_like(root_stat):
        raise ArchiveError(f"Folder sumber adalah symlink/junction: {root}")
    if not stat.S_ISDIR(root_stat.st_mode):
        raise NotADirectoryError(f"Bukan folder: {root}")

    found: list[ArchiveEntry] = []
    skipped: list[str] = []
    stack: list[tuple[Path, str]] = [(root, "")]
    while stack:
        directory, prefix = stack.pop()
        with os.scandir(directory) as scan:
            children = list(scan)
        for child in children:
            rel = prefix + child.name
            st = child.stat(follow_symlinks=False)
            if _is_link_like(st):
                if symlinks == "reject":
                    raise ArchiveError(f"Symlink/junction tidak didukung: {rel!r} (gunakan symlinks='skip' untuk melewati)")
                skipped.append(rel)
                continue
            if stat.S_ISDIR(st.st_mode):
                found.append(ArchiveEntry(KIND_DIR, rel, 0, None))
                stack.append((Path(child.path), rel + "/"))
            elif stat.S_ISREG(st.st_mode):
                found.append(ArchiveEntry(KIND_FILE, rel, st.st_size, Path(child.path)))
            else:
                raise ArchiveError(f"Jenis berkas tidak didukung (bukan berkas/folder biasa): {rel!r}")
            if len(found) > max_entries:
                raise ArchiveError(f"Jumlah entri melebihi batas ({max_entries})")

    try:
        found.sort(key=lambda e: e.path.encode("utf-8"))
    except UnicodeEncodeError:
        raise ArchiveError("Ada nama berkas yang bukan teks UTF-8 yang sah") from None
    triples = [(e.kind, e.path, e.size) for e in found]
    validate_entries(triples)
    index = encode_index(triples)
    data_size = sum(size for kind, _, size in triples if kind == KIND_FILE)
    if len(index) > MAX_INDEX_BYTES or data_size > MAX_TOTAL_SIZE:
        raise ArchiveError("Folder melebihi batas ukuran arsip")
    prefix = _HEADER.pack(ARCHIVE_MAGIC, ARCHIVE_VERSION, len(triples), len(index), data_size) + index
    return ArchivePlan(tuple(found), tuple(sorted(skipped)), prefix)


def pack(folder: str | os.PathLike, *, symlinks: str = "reject", max_entries: int = MAX_ENTRIES) -> bytes:
    """Arsipkan ``folder`` ke ``bytes`` (deterministik)."""
    plan = plan_folder(folder, symlinks=symlinks, max_entries=max_entries)
    return b"".join(plan.iter_blocks())


# ---------------------------------------------------------------------------- unpack
_HEADER_STAGE, _INDEX_STAGE, _DATA_STAGE, _DONE_STAGE = range(4)


class Unpacker:
    """Penulis arsip inkremental ke ``root`` (folder yang sudah ada dan kosong).

    ``feed()`` tidak pernah melempar ``ArchiveError``: kesalahan arsip dicatat dan penulisan
    dihentikan, sementara pemanggil boleh melanjutkan membaca sumbernya (mis. agar digest SHA-256
    kontainer tetap diperiksa lebih dulu). ``finish()`` melempar kesalahan yang tercatat.
    ``OSError`` dari disk langsung dilempar.
    """

    def __init__(self, root: str | os.PathLike, archive_size: int, *, max_entries: int = MAX_ENTRIES,
                 max_total_size: int = MAX_TOTAL_SIZE) -> None:
        self.entries: list[tuple[int, str, int]] = []
        self._root = os.fspath(root)
        self._root_real = os.path.realpath(self._root)
        self._archive_size = archive_size
        self._max_entries = max_entries
        self._max_total_size = max_total_size
        self._stage = _HEADER_STAGE
        self._buffer = bytearray()
        self._need = HEADER_SIZE
        self._count = 0
        self._data_size = 0
        self._pending: deque[tuple[int, str, int]] = deque()
        self._handle: BinaryIO | None = None
        self._remaining = 0
        self._received = 0
        self._error: ArchiveError | None = None

    # -- antarmuka publik
    def feed(self, data: bytes) -> None:
        self._received += len(data)
        if self._error is not None:
            return
        try:
            self._consume(memoryview(data))
        except ArchiveError as exc:
            self._error = exc
            self.close()

    def finish(self) -> None:
        if self._error is not None:
            raise self._error
        if self._stage != _DONE_STAGE:
            raise ArchiveError("Arsip terpotong: data kurang dari yang dideklarasikan")
        if self._received != self._archive_size:
            raise ArchiveError("Ukuran arsip tidak cocok")

    def close(self) -> None:
        if self._handle is not None:
            self._handle.close()
            self._handle = None

    # -- mesin status
    def _consume(self, data: memoryview) -> None:
        pos = 0
        size = len(data)
        while pos < size:
            if self._stage in (_HEADER_STAGE, _INDEX_STAGE):
                take = data[pos:pos + self._need - len(self._buffer)]
                self._buffer += take
                pos += len(take)
                if len(self._buffer) == self._need:
                    if self._stage == _HEADER_STAGE:
                        self._read_header()
                    else:
                        self._read_index()
            elif self._stage == _DATA_STAGE:
                take = min(self._remaining, size - pos)
                self._handle.write(data[pos:pos + take])
                pos += take
                self._remaining -= take
                if self._remaining == 0:
                    self.close()
                    self._next_file()
            else:
                raise ArchiveError("Ada data berlebih setelah akhir arsip")

    def _read_header(self) -> None:
        magic, version, count, index_size, data_size = _HEADER.unpack(bytes(self._buffer))
        if magic != ARCHIVE_MAGIC:
            raise ArchiveError("Magic arsip tidak valid")
        if version != ARCHIVE_VERSION:
            raise ArchiveError(f"Versi arsip {version} tidak didukung")
        if count > self._max_entries:
            raise ArchiveError(f"Jumlah entri {count} melebihi batas ({self._max_entries})")
        if data_size > self._max_total_size:
            raise ArchiveError(f"Ukuran total {data_size} melebihi batas ({self._max_total_size})")
        if (index_size > MAX_INDEX_BYTES or index_size < count * (_ENTRY.size + 1)
                or index_size > count * (_ENTRY.size + MAX_PATH_BYTES)):
            raise ArchiveError("Ukuran index arsip tidak masuk akal untuk jumlah entri")
        if count == 0 and data_size != 0:
            raise ArchiveError("Arsip tanpa entri tidak boleh memuat data")
        if HEADER_SIZE + index_size + data_size != self._archive_size:
            raise ArchiveError("Ukuran yang dideklarasikan tidak cocok dengan ukuran arsip")
        self._count = count
        self._data_size = data_size
        self._buffer = bytearray()
        if count == 0:
            self._stage = _DONE_STAGE
        else:
            self._stage = _INDEX_STAGE
            self._need = index_size

    def _read_index(self) -> None:
        entries = parse_index(bytes(self._buffer), self._count)
        validate_entries(entries)
        if sum(size for kind, _, size in entries if kind == KIND_FILE) != self._data_size:
            raise ArchiveError("Ukuran data pada index tidak cocok dengan header")
        self.entries = entries
        self._buffer = bytearray()
        for kind, path, _ in entries:
            if kind == KIND_DIR:
                self._make_dir(path)
        self._pending = deque(e for e in entries if e[0] == KIND_FILE)
        self._next_file()

    def _target(self, path: str) -> str:
        target = os.path.join(self._root, *path.split("/"))
        if not _inside(self._root_real, target):
            raise ArchiveError(f"Path {path[:40]!r} keluar dari folder tujuan")
        return target

    def _make_dir(self, path: str) -> None:
        try:
            os.mkdir(self._target(path))
        except FileExistsError:
            raise ArchiveError(f"Entri {path[:40]!r} sudah ada di folder tujuan") from None

    def _next_file(self) -> None:
        while self._pending:
            _, path, size = self._pending.popleft()
            try:
                handle = open(self._target(path), "xb")  # eksklusif: tidak menimpa, tidak mengikuti tautan
            except FileExistsError:
                raise ArchiveError(f"Entri {path[:40]!r} sudah ada di folder tujuan") from None
            if size == 0:
                handle.close()
                continue
            self._handle = handle
            self._remaining = size
            self._stage = _DATA_STAGE
            return
        self._stage = _DONE_STAGE


# ------------------------------------------------------------- staging dan commit
_RETRIES = 8


def _rename(src: str | os.PathLike, dst: str | os.PathLike) -> None:
    """``os.rename`` dengan percobaan ulang singkat: di Windows pemindai berkas dapat mengunci folder sesaat."""
    for attempt in range(_RETRIES):
        try:
            os.rename(src, dst)
            return
        except PermissionError:
            if attempt == _RETRIES - 1:
                raise
            time.sleep(0.05 * (attempt + 1))


def _remove_tree(path: str | os.PathLike) -> None:
    """Hapus folder sebisanya, dengan percobaan ulang untuk kunci sesaat di Windows."""
    for attempt in range(_RETRIES):
        shutil.rmtree(path, ignore_errors=True)
        if not os.path.lexists(path):
            return
        time.sleep(0.05 * (attempt + 1))


def _commit(staging: Path, dest: Path) -> None:
    if not os.path.lexists(dest):
        _rename(staging, dest)
        return
    backup_dir = Path(tempfile.mkdtemp(dir=dest.parent, prefix=f".{dest.name}.", suffix=".old"))
    previous = backup_dir / "previous"
    _rename(dest, previous)
    try:
        _rename(staging, dest)
    except BaseException:
        _rename(previous, dest)  # pulihkan tujuan lama
        _remove_tree(backup_dir)
        raise
    _remove_tree(backup_dir)


@contextlib.contextmanager
def staging_directory(dest: str | os.PathLike, overwrite: bool = False) -> Iterator[Path]:
    """Sediakan folder staging di sebelah ``dest``; di-rename ke ``dest`` hanya bila blok sukses.

    Bila ``dest`` sudah ada dan ``overwrite`` False -> ``FileExistsError``. Bila ``overwrite`` True,
    ``dest`` lama diganti seluruhnya (tidak digabung) dan dipulihkan bila penggantian gagal.
    Bila ada exception apa pun, folder staging dihapus.
    """
    dest = Path(os.fspath(dest))
    if os.path.lexists(dest) and not overwrite:
        raise FileExistsError(f"Tujuan sudah ada: {dest}")
    staging = Path(tempfile.mkdtemp(dir=dest.parent, prefix=f".{dest.name}.", suffix=".part"))
    try:
        yield staging
        _commit(staging, dest)
    except BaseException:
        _remove_tree(staging)
        raise


def unpack(data: bytes | bytearray | memoryview, destination: str | os.PathLike, *,
           overwrite: bool = False, max_entries: int = MAX_ENTRIES,
           max_total_size: int = MAX_TOTAL_SIZE) -> list[tuple[int, str, int]]:
    """Ekstrak arsip di memori ke ``destination`` (folder yang akan dibuat). Mengembalikan daftar entri."""
    blob = bytes(data)
    with staging_directory(destination, overwrite) as staging:
        unpacker = Unpacker(staging, len(blob), max_entries=max_entries, max_total_size=max_total_size)
        try:
            unpacker.feed(blob)
            unpacker.finish()
        finally:
            unpacker.close()
    return unpacker.entries
