from __future__ import annotations

import enum
import hashlib
import os
import struct
from dataclasses import dataclass
from typing import BinaryIO, Iterator

from algorithms import huffman, lz77, rle

from .archiver import validate_component

MAGIC = b"KRES"
VERSION = 1
FLAG_ARCHIVE = 0x01  
DEFAULT_CHUNK_SIZE = 64 * 1024
MAX_CHUNK_SIZE = 1 << 20
MAX_ORIGINAL_SIZE = 1 << 40
MAX_NAME_BYTES = 1024
MAX_EXT_BYTES = 255
DIGEST_SIZE = 32
HEADER_CHECK_SIZE = 4

_FIXED = struct.Struct(">4sBBBIQH")  # magic, versi, algoritma, flag, ukuran chunk, ukuran asli, panjang nama
_CHUNK_HEADER = struct.Struct(">BI")  
_MIN_CHUNK_RECORD = _CHUNK_HEADER.size + 1  # payload minimal 1 byte


class IntegrityError(Exception):
    """Verifikasi integritas gagal: digest SHA-256 tidak cocok atau isi chunk korup."""


class Algorithm(enum.IntEnum):
    RLE = 1
    HUFFMAN = 2
    LZ77 = 3

    @property
    def extension(self) -> str:
        return _EXTENSIONS[self]

    @classmethod
    def parse(cls, value: "Algorithm | str | int") -> "Algorithm":
        """Terima ``Algorithm``, nama ("rle", "huffman", "lz77"), atau ekstensi ("huff", ".kres")."""
        if isinstance(value, cls):
            return value
        if isinstance(value, str):
            key = value.strip().lower().lstrip(".")
            alias = {"rle": cls.RLE, "huffman": cls.HUFFMAN, "huff": cls.HUFFMAN,
                     "lz77": cls.LZ77, "kres": cls.LZ77}
            if key in alias:
                return alias[key]
            raise ValueError(f"Algoritma tidak dikenal: {value!r}")
        try:
            return cls(value)
        except ValueError:
            raise ValueError(f"Algoritma tidak dikenal: {value!r}") from None


_EXTENSIONS = {Algorithm.RLE: ".rle", Algorithm.HUFFMAN: ".huff", Algorithm.LZ77: ".kres"}
_CODECS = {Algorithm.RLE: rle, Algorithm.HUFFMAN: huffman, Algorithm.LZ77: lz77}

MODE_STORED = 0
MODE_COMPRESSED = 1

def _read_exact(stream: BinaryIO, count: int, what: str) -> bytes:
    data = stream.read(count)
    if len(data) != count:
        raise ValueError(f"Berkas terpotong: {what} tidak lengkap")
    return data


def _stream_size(stream: BinaryIO) -> int:
    position = stream.tell()
    end = stream.seek(0, os.SEEK_END)
    stream.seek(position)
    return end


def _validate_text_field(value: str, field: str, limit: int) -> bytes:
    if not isinstance(value, str):
        raise ValueError(f"{field} harus berupa teks")
    if value in (".", "..") or any(ch in "/\\" or ord(ch) < 32 for ch in value):
        raise ValueError(f"{field} tidak valid: tidak boleh memuat pemisah path atau karakter kontrol")
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(f"{field} tidak valid: bukan teks UTF-8 yang sah") from None
    if len(encoded) > limit:
        raise ValueError(f"{field} terlalu panjang (maksimum {limit} byte)")
    return encoded


@dataclass(frozen=True)
class ContainerHeader:
    algorithm: Algorithm
    original_size: int
    name: str = ""
    ext: str = ""
    chunk_size: int = DEFAULT_CHUNK_SIZE
    is_archive: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "algorithm", Algorithm.parse(self.algorithm))
        if not 1 <= self.chunk_size <= MAX_CHUNK_SIZE:
            raise ValueError(f"Ukuran chunk harus 1..{MAX_CHUNK_SIZE}")
        if not 0 <= self.original_size <= MAX_ORIGINAL_SIZE:
            raise ValueError(f"Ukuran asli harus 0..{MAX_ORIGINAL_SIZE}")
        _validate_text_field(self.name, "Nama berkas", MAX_NAME_BYTES)
        _validate_text_field(self.ext, "Ekstensi", MAX_EXT_BYTES)
        if self.ext and (not self.ext.startswith(".") or "." in self.ext[1:]):
            raise ValueError("Ekstensi harus kosong atau berbentuk '.xyz'")
        if self.original_filename:
            validate_component(self.original_filename)  

    @property
    def original_filename(self) -> str:
        return self.name + self.ext

    @property
    def chunk_count(self) -> int:
        return -(-self.original_size // self.chunk_size)

    def chunk_raw_size(self, index: int) -> int:
        count = self.chunk_count
        if not 0 <= index < count:
            raise IndexError("Indeks chunk di luar jangkauan")
        if index < count - 1:
            return self.chunk_size
        return self.original_size - (count - 1) * self.chunk_size

    def to_bytes(self) -> bytes:
        name = self.name.encode("utf-8")
        ext = self.ext.encode("utf-8")
        body = (
            _FIXED.pack(MAGIC, VERSION, int(self.algorithm), FLAG_ARCHIVE if self.is_archive else 0,
                        self.chunk_size, self.original_size, len(name))
            + name
            + bytes((len(ext),))
            + ext
        )
        return body + hashlib.sha256(body).digest()[:HEADER_CHECK_SIZE]

    @classmethod
    def read(cls, stream: BinaryIO) -> "ContainerHeader":
        magic = _read_exact(stream, len(MAGIC), "magic bytes")
        if magic != MAGIC:
            raise ValueError("Magic bytes tidak valid: bukan berkas kontainer KRES")
        rest = _read_exact(stream, _FIXED.size - len(MAGIC), "header")
        fixed = magic + rest
        _, version, algorithm, flags, chunk_size, original_size, name_len = _FIXED.unpack(fixed)
        if version != VERSION:
            raise ValueError(f"Versi kontainer {version} tidak didukung (diharapkan {VERSION})")
        if algorithm not in (1, 2, 3):
            raise ValueError(f"ID algoritma {algorithm} tidak dikenal")
        if flags & ~FLAG_ARCHIVE:
            raise ValueError(f"Flag kontainer {flags:#04x} tidak dikenal")
        if not 1 <= chunk_size <= MAX_CHUNK_SIZE:
            raise ValueError("Header korup: ukuran chunk di luar batas")
        if original_size > MAX_ORIGINAL_SIZE:
            raise ValueError("Header korup: ukuran asli melebihi batas")
        if name_len > MAX_NAME_BYTES:
            raise ValueError("Header korup: panjang nama melebihi batas")
        name = _read_exact(stream, name_len, "nama berkas")
        ext_len = _read_exact(stream, 1, "panjang ekstensi")
        ext = _read_exact(stream, ext_len[0], "ekstensi")
        check = _read_exact(stream, HEADER_CHECK_SIZE, "cek header")
        body = fixed + name + ext_len + ext
        if hashlib.sha256(body).digest()[:HEADER_CHECK_SIZE] != check:
            raise ValueError("Header korup: cek header tidak cocok")
        try:
            return cls(
                algorithm=Algorithm(algorithm),
                original_size=original_size,
                name=name.decode("utf-8"),
                ext=ext.decode("utf-8"),
                chunk_size=chunk_size,
                is_archive=bool(flags & FLAG_ARCHIVE),
            )
        except UnicodeDecodeError:
            raise ValueError("Header korup: nama atau ekstensi bukan UTF-8 yang sah") from None


def encode_chunk(algorithm: Algorithm, raw: bytes) -> tuple[int, bytes]:
    """Kompres satu chunk; gunakan mode stored bila hasil tidak lebih kecil dari aslinya."""
    raw = bytes(raw)
    compressed = _CODECS[algorithm].encode(raw)
    if len(compressed) >= len(raw):
        return MODE_STORED, raw
    return MODE_COMPRESSED, compressed


def _leading_varint(payload: bytes) -> int:
    value = 0
    shift = 0
    for byte in payload:
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value
        shift += 7
        if shift > 63:
            raise ValueError("ukuran terdeklarasi terlalu panjang")
    raise ValueError("ukuran terdeklarasi terpotong")


def _rle_output_size(payload: bytes, limit: int) -> int:
    """Hitung ukuran keluaran RLE tanpa mengalokasikannya (berhenti dini bila melebihi ``limit``)."""
    i = 0
    n = len(payload)
    total = 0
    while i < n:
        header = payload[i]
        if header < 128:
            total += header + 1
            i += header + 2
        elif header == 128:
            raise ValueError("header RLE 128 tidak valid")
        else:
            total += 257 - header
            i += 2
        if total > limit:
            return total
    if i != n:
        raise ValueError("blok RLE terpotong")
    return total


def _declared_output_size(algorithm: Algorithm, payload: bytes, limit: int) -> int:
    if algorithm is Algorithm.RLE:
        return _rle_output_size(payload, limit)
    return _leading_varint(payload) 


def decode_chunk(algorithm: Algorithm, mode: int, payload: bytes, raw_len: int) -> bytes:
    """Kembalikan chunk asli. Isi yang tidak valid melempar ``IntegrityError``."""
    if mode == MODE_STORED:
        return payload
    try:
        declared = _declared_output_size(algorithm, payload, raw_len)
    except ValueError as exc:
        raise IntegrityError(f"Payload terkompresi korup: {exc}") from exc
    if declared != raw_len:
        raise IntegrityError(
            f"Payload terkompresi korup: ukuran terdeklarasi {declared} != ukuran chunk {raw_len}"
        )
    try:
        out = _CODECS[algorithm].decode(payload)
    except ValueError as exc:
        raise IntegrityError(f"Payload terkompresi korup: {exc}") from exc
    if len(out) != raw_len:
        raise IntegrityError(f"Payload terkompresi korup: hasil {len(out)} byte, seharusnya {raw_len}")
    return out


class ContainerWriter:
    """Menulis kontainer secara streaming: header, chunk satu per satu, lalu digest."""

    def __init__(self, stream: BinaryIO, header: ContainerHeader) -> None:
        self.header = header
        self.stored_chunks = 0
        self.chunks_written = 0
        self.bytes_written = 0
        self._stream = stream
        self._sha = hashlib.sha256()
        self._write(header.to_bytes())

    def _write(self, data: bytes) -> None:
        self._stream.write(data)
        self.bytes_written += len(data)

    def write_chunk(self, raw: bytes) -> None:
        if self.chunks_written >= self.header.chunk_count:
            raise ValueError("Jumlah chunk melebihi ukuran asli yang dideklarasikan")
        if len(raw) != self.header.chunk_raw_size(self.chunks_written):
            raise ValueError("Panjang chunk tidak sesuai dengan header")
        self._sha.update(raw)
        mode, payload = encode_chunk(self.header.algorithm, raw)
        if mode == MODE_STORED:
            self.stored_chunks += 1
        self._write(_CHUNK_HEADER.pack(mode, len(payload)))
        self._write(payload)
        self.chunks_written += 1

    def finish(self) -> bytes:
        """Tulis digest SHA-256 data asli dan kembalikan digest tersebut (32 byte)."""
        if self.chunks_written != self.header.chunk_count:
            raise ValueError("Jumlah chunk yang ditulis kurang dari ukuran asli yang dideklarasikan")
        digest = self._sha.digest()
        self._write(digest)
        return digest


class ContainerReader:
    """Membaca kontainer: validasi header lebih dulu, lalu chunk didekode satu per satu."""

    def __init__(self, stream: BinaryIO) -> None:
        self._stream = stream
        self._size = _stream_size(stream)
        self.header = ContainerHeader.read(stream)
        self.digest: bytes | None = None  
        self._sha = hashlib.sha256()
        needed = self.header.chunk_count * _MIN_CHUNK_RECORD + DIGEST_SIZE
        if needed > self._size - stream.tell():
            raise ValueError("Berkas terpotong atau ukuran asli tidak masuk akal untuk ukuran berkas")

    @property
    def compressed_size(self) -> int:
        return self._size

    def iter_chunks(self) -> Iterator[bytes]:
        """Hasilkan chunk asli berurutan; digest diverifikasi saat iterasi selesai."""
        header = self.header
        stream = self._stream
        for index in range(header.chunk_count):
            raw_len = header.chunk_raw_size(index)
            mode, payload_len = _CHUNK_HEADER.unpack(_read_exact(stream, _CHUNK_HEADER.size, "header chunk"))
            if mode == MODE_STORED:
                if payload_len != raw_len:
                    raise ValueError("Struktur korup: panjang chunk stored tidak sama dengan ukuran chunk")
            elif mode == MODE_COMPRESSED:
                if not 1 <= payload_len < raw_len:
                    raise ValueError("Struktur korup: panjang payload terkompresi di luar batas")
            else:
                raise ValueError(f"Struktur korup: mode chunk {mode} tidak dikenal")
            reserved = (header.chunk_count - index - 1) * _MIN_CHUNK_RECORD + DIGEST_SIZE
            if payload_len > self._size - stream.tell() - reserved:
                raise ValueError("Berkas terpotong: payload chunk melebihi sisa berkas")
            payload = _read_exact(stream, payload_len, "payload chunk")
            raw = decode_chunk(header.algorithm, mode, payload, raw_len)
            self._sha.update(raw)
            yield raw

        trailer = _read_exact(stream, DIGEST_SIZE, "digest SHA-256")
        if stream.read(1):
            raise ValueError("Struktur korup: ada data sisa setelah digest")
        if trailer != self._sha.digest():
            raise IntegrityError("Digest SHA-256 tidak cocok: data korup atau berubah")
        self.digest = trailer
