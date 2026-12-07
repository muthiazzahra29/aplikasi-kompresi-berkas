from __future__ import annotations

WINDOW_SIZE = 4096
MIN_MATCH = 3
MAX_MATCH = 18          # 4 bit panjang: 3..18
DEFAULT_MAX_CHAIN = 32  # batas kandidat yang diperiksa per posisi
MAX_ORIGINAL_SIZE = 1 << 32
MAX_EXPANSION = MAX_MATCH // 2

_HASH_BITS = 15
_HASH_SIZE = 1 << _HASH_BITS
_RING_MASK = WINDOW_SIZE - 1


def _write_varint(value: int) -> bytes:
    out = bytearray()
    while True:
        low = value & 0x7F
        value >>= 7
        if value:
            out.append(low | 0x80)
        else:
            out.append(low)
            return bytes(out)


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    value = 0
    shift = 0
    while True:
        if pos >= len(buf):
            raise ValueError("Header LZ77 terpotong: ukuran asli tidak lengkap")
        byte = buf[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, pos
        shift += 7
        if shift > 63:
            raise ValueError("Header LZ77 korup: ukuran asli terlalu panjang")


def encode(data: bytes | bytearray | memoryview, max_chain: int = DEFAULT_MAX_CHAIN) -> bytes:
    """Kompres ``data``. ``max_chain`` membatasi kandidat per posisi (>= 1)."""
    if max_chain < 1:
        raise ValueError("max_chain harus >= 1")
    data = bytes(data)
    n = len(data)
    if n == 0:
        return b""

    head = [-1] * _HASH_SIZE
    prev = [-1] * WINDOW_SIZE  # ring buffer: prev[pos & mask] = posisi sebelumnya dengan hash sama
    out = bytearray(_write_varint(n))
    group = bytearray()  # token milik grup yang sedang disusun
    flags = 0
    tokens = 0

    i = 0
    last_hashable = n - MIN_MATCH  # posisi terakhir yang punya 3 byte di depannya
    while i < n:
        best_len = 0
        best_dist = 0
        if i <= last_hashable:
            h = (((data[i] << 16) | (data[i + 1] << 8) | data[i + 2]) * 2654435761 >> 12) & (_HASH_SIZE - 1)
            cand = head[h]
            floor = i - WINDOW_SIZE
            max_len = MAX_MATCH if n - i > MAX_MATCH else n - i
            chain = max_chain
            while cand >= 0 and cand >= floor and chain:
                if data[cand + best_len] == data[i + best_len]:
                    length = 0
                    while length < max_len and data[cand + length] == data[i + length]:
                        length += 1
                    if length > best_len:
                        best_len = length
                        best_dist = i - cand
                        if length == max_len:
                            break
                cand = prev[cand & _RING_MASK]
                chain -= 1

        if best_len >= MIN_MATCH:
            code = best_dist - 1
            group.append(code >> 4)
            group.append(((code & 0xF) << 4) | (best_len - MIN_MATCH))
            flags |= 1 << tokens
            step = best_len
        else:
            group.append(data[i])
            step = 1
        tokens += 1
        if tokens == 8:
            out.append(flags)
            out += group
            group.clear()
            flags = 0
            tokens = 0

        end = i + step
        stop = end if end <= last_hashable + 1 else last_hashable + 1
        for p in range(i, stop):
            hp = (((data[p] << 16) | (data[p + 1] << 8) | data[p + 2]) * 2654435761 >> 12) & (_HASH_SIZE - 1)
            prev[p & _RING_MASK] = head[hp]
            head[hp] = p
        i = end

    if tokens:
        out.append(flags)
        out += group
    return bytes(out)


def decode(data: bytes | bytearray | memoryview) -> bytes:
    """Dekompres aliran LZ77. Melempar ``ValueError`` bila input korup/terpotong."""
    buf = bytes(data)
    if not buf:
        return b""
    total, pos = _read_varint(buf, 0)
    if total == 0:
        raise ValueError("Header LZ77 korup: ukuran asli 0 pada aliran tidak kosong")
    if total > MAX_ORIGINAL_SIZE:
        raise ValueError("Header LZ77 korup: ukuran asli melebihi batas")
    plen = len(buf)
    if total > MAX_EXPANSION * (plen - pos):
        raise ValueError("Header LZ77 korup: ukuran asli mustahil untuk panjang aliran")

    out = bytearray()
    while len(out) < total:
        if pos >= plen:
            raise ValueError("Data LZ77 terpotong: flag grup tidak ditemukan")
        flags = buf[pos]
        pos += 1
        for bit in range(8):
            if len(out) >= total:
                if flags >> bit:
                    raise ValueError("Data LZ77 korup: bit flag sisa tidak nol")
                break
            if flags >> bit & 1:
                if pos + 2 > plen:
                    raise ValueError("Data LZ77 terpotong: token match tidak lengkap")
                b0 = buf[pos]
                b1 = buf[pos + 1]
                pos += 2
                dist = ((b0 << 4) | (b1 >> 4)) + 1
                length = (b1 & 0x0F) + MIN_MATCH
                if dist > len(out):
                    raise ValueError("Data LZ77 korup: jarak melewati awal output")
                if len(out) + length > total:
                    raise ValueError("Data LZ77 korup: match melewati ukuran asli")
                if dist >= length:
                    start = len(out) - dist
                    out += out[start:start + length]
                else: 
                    for _ in range(length):
                        out.append(out[-dist])
            else:
                if pos >= plen:
                    raise ValueError("Data LZ77 terpotong: token literal tidak ditemukan")
                out.append(buf[pos])
                pos += 1

    if pos != plen:
        raise ValueError("Data LZ77 korup: ada data sisa setelah ukuran asli tercapai")
    return bytes(out)
