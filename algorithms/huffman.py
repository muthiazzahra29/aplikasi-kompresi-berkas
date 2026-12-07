from __future__ import annotations

import heapq
from collections import Counter
from typing import Mapping

MAX_ORIGINAL_SIZE = 1 << 32 
_LOOKUP_BITS = 12           
_MODE_SPARSE, _MODE_BITMAP, _MODE_DENSE = 0, 1, 2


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
            raise ValueError("Header Huffman terpotong: ukuran asli tidak lengkap")
        byte = buf[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, pos
        shift += 7
        if shift > 63:
            raise ValueError("Header Huffman korup: ukuran asli terlalu panjang")


def _build_lengths(freq: Mapping[int, int]) -> list[int]:
    """Hitung panjang kode Huffman (list 256 elemen, 0 = tidak muncul) dengan heap."""
    symbols = sorted(freq)
    lengths = [0] * 256
    if len(symbols) == 1:
        lengths[symbols[0]] = 1
        return lengths
    k = len(symbols)
    parent = [-1] * k
    heap = [(freq[s], i) for i, s in enumerate(symbols)] 
    heapq.heapify(heap)
    next_id = k
    while len(heap) > 1:
        f1, a = heapq.heappop(heap)
        f2, b = heapq.heappop(heap)
        parent.append(-1)
        parent[a] = parent[b] = next_id
        heapq.heappush(heap, (f1 + f2, next_id))
        next_id += 1
    depth = [0] * next_id  
    for i in range(next_id - 2, -1, -1):
        depth[i] = depth[parent[i]] + 1
    for i, s in enumerate(symbols):
        lengths[s] = depth[i]
    return lengths


def _canonical(lengths: list[int]):

    present = [s for s in range(256) if lengths[s]]
    if not present:
        raise ValueError("Header Huffman korup: tabel tidak memuat simbol")
    maxlen = max(lengths[s] for s in present)
    count = [0] * (maxlen + 1)
    for s in present:
        count[lengths[s]] += 1
    first_code = [0] * (maxlen + 1)
    first_index = [0] * (maxlen + 1)
    code = 0
    index = 0
    for ln in range(1, maxlen + 1):
        first_code[ln] = code
        first_index[ln] = index
        if code + count[ln] > (1 << ln):
            raise ValueError("Panjang kode melanggar pertidaksamaan Kraft (oversubscribed)")
        code = (code + count[ln]) << 1
        index += count[ln]
    if len(present) > 1 and code != (1 << (maxlen + 1)):
        raise ValueError("Panjang kode tidak lengkap (jumlah Kraft < 1)")
    syms = sorted(present, key=lambda s: (lengths[s], s))
    return syms, first_code, first_index, count, maxlen


def _write_table(lengths: list[int]) -> bytes:
    present = [s for s in range(256) if lengths[s]]
    n = len(present)
    maxlen = max(lengths[s] for s in present)

    sparse = bytearray((_MODE_SPARSE, n - 1))
    for s in present:
        sparse += bytes((s, lengths[s]))
    candidates = [bytes(sparse)]

    bitmap = bytearray(32)
    for s in present:
        bitmap[s >> 3] |= 0x80 >> (s & 7)
    candidates.append(bytes((_MODE_BITMAP,)) + bytes(bitmap) + bytes(lengths[s] for s in present))

    if maxlen <= 15:
        dense = bytearray(128)
        for s in present:
            dense[s >> 1] |= lengths[s] << (4 if s % 2 == 0 else 0)
        candidates.append(bytes((_MODE_DENSE,)) + bytes(dense))

    return min(candidates, key=len)  # seri -> mode terkecil


def _need(buf: bytes, pos: int, count: int) -> None:
    if pos + count > len(buf):
        raise ValueError("Header Huffman terpotong: tabel panjang kode tidak lengkap")


def _read_table(buf: bytes, pos: int) -> tuple[list[int], int]:
    _need(buf, pos, 1)
    mode = buf[pos]
    pos += 1
    lengths = [0] * 256
    if mode == _MODE_SPARSE:
        _need(buf, pos, 1)
        n = buf[pos] + 1
        pos += 1
        _need(buf, pos, 2 * n)
        previous = -1
        for _ in range(n):
            sym, ln = buf[pos], buf[pos + 1]
            pos += 2
            if sym <= previous:
                raise ValueError("Header Huffman korup: simbol tidak menaik/duplikat")
            if ln == 0:
                raise ValueError("Header Huffman korup: panjang kode 0 pada simbol terdaftar")
            lengths[sym] = ln
            previous = sym
    elif mode == _MODE_BITMAP:
        _need(buf, pos, 32)
        bitmap = buf[pos:pos + 32]
        pos += 32
        present = [s for s in range(256) if bitmap[s >> 3] & (0x80 >> (s & 7))]
        _need(buf, pos, len(present))
        for s in present:
            ln = buf[pos]
            pos += 1
            if ln == 0:
                raise ValueError("Header Huffman korup: panjang kode 0 pada simbol terdaftar")
            lengths[s] = ln
    elif mode == _MODE_DENSE:
        _need(buf, pos, 128)
        for s in range(256):
            byte = buf[pos + (s >> 1)]
            lengths[s] = (byte >> 4) if s % 2 == 0 else (byte & 0x0F)
        pos += 128
    else:
        raise ValueError(f"Header Huffman korup: mode tabel {mode} tidak dikenal")
    return lengths, pos


def _encode_with_lengths(data: bytes, lengths: list[int]) -> bytes:
    """Tulis header + payload untuk ``data`` memakai panjang kode yang diberikan."""
    syms, first_code, first_index, count, maxlen = _canonical(lengths)
    header = _write_varint(len(data)) + _write_table(lengths)
    if len(syms) == 1:
        return header  # satu simbol unik: tidak ada bitstream

    codes = [0] * 256
    for ln in range(1, maxlen + 1):
        base = first_index[ln]
        for k in range(count[ln]):
            codes[syms[base + k]] = first_code[ln] + k

    out = bytearray(header)
    acc = 0
    nbits = 0
    for b in data:
        ln = lengths[b]
        acc = (acc << ln) | codes[b]
        nbits += ln
        if nbits >= 64:
            nbytes = nbits >> 3
            rest = nbits & 7
            out += (acc >> rest).to_bytes(nbytes, "big")
            acc &= (1 << rest) - 1
            nbits = rest
    pad = -nbits % 8
    if nbits:
        acc <<= pad
        nbits += pad
        out += acc.to_bytes(nbits >> 3, "big")
    return bytes(out)


def encode(data: bytes | bytearray | memoryview) -> bytes:
    """Kompres ``data`` dengan canonical Huffman. Input kosong menghasilkan output kosong."""
    data = bytes(data)
    if not data:
        return b""
    return _encode_with_lengths(data, _build_lengths(Counter(data)))


def decode(data: bytes | bytearray | memoryview) -> bytes:
    """Dekompres aliran Huffman. Melempar ``ValueError`` bila input korup/terpotong."""
    buf = bytes(data)
    if not buf:
        return b""
    total, pos = _read_varint(buf, 0)
    if total == 0:
        raise ValueError("Header Huffman korup: ukuran asli 0 pada aliran tidak kosong")
    if total > MAX_ORIGINAL_SIZE:
        raise ValueError("Header Huffman korup: ukuran asli melebihi batas")
    lengths, pos = _read_table(buf, pos)
    syms, first_code, first_index, count, maxlen = _canonical(lengths)
    payload = buf[pos:]
    plen = len(payload)

    if len(syms) == 1:
        if lengths[syms[0]] != 1:
            raise ValueError("Header Huffman korup: simbol tunggal harus berpanjang kode 1")
        if plen:
            raise ValueError("Data Huffman korup: ada data sisa setelah header simbol tunggal")
        return bytes((syms[0],)) * total

    if total > 8 * plen:  # tiap simbol memakan minimal 1 bit
        raise ValueError("Data Huffman terpotong: bitstream lebih pendek dari yang dibutuhkan")

    # tabel pencarian cepat untuk kode berpanjang <= K; kode lebih panjang lewat jalur lambat
    k = min(maxlen, _LOOKUP_BITS)
    tsym = [0] * (1 << k)
    tlen = [0] * (1 << k)
    for ln in range(1, k + 1):
        for j in range(count[ln]):
            lo = (first_code[ln] + j) << (k - ln)
            hi = lo + (1 << (k - ln))
            tsym[lo:hi] = [syms[first_index[ln] + j]] * (hi - lo)
            tlen[lo:hi] = [ln] * (hi - lo)

    mask = (1 << k) - 1
    out = bytearray(total)
    acc = 0
    nbits = 0
    rpos = 0
    for i in range(total):
        if nbits < maxlen and rpos < plen:
            acc &= (1 << nbits) - 1
            while nbits < maxlen and rpos < plen:
                chunk = payload[rpos:rpos + 16]
                acc = (acc << (8 * len(chunk))) | int.from_bytes(chunk, "big")
                nbits += 8 * len(chunk)
                rpos += len(chunk)
        if nbits >= k:
            idx = (acc >> (nbits - k)) & mask
        else:
            idx = (acc << (k - nbits)) & mask
        ln = tlen[idx]
        if ln:
            if ln > nbits:
                raise ValueError("Data Huffman terpotong: bitstream habis sebelum semua simbol terbaca")
            out[i] = tsym[idx]
        else:
            if nbits <= k:
                raise ValueError("Data Huffman terpotong: bitstream habis sebelum semua simbol terbaca")
            code = idx
            for ln in range(k + 1, maxlen + 1):
                if ln > nbits:
                    raise ValueError("Data Huffman terpotong: bitstream habis sebelum semua simbol terbaca")
                code = (code << 1) | ((acc >> (nbits - ln)) & 1)
                off = code - first_code[ln]
                if 0 <= off < count[ln]:
                    out[i] = syms[first_index[ln] + off]
                    break
            else:
                raise ValueError("Data Huffman korup: kode tidak dikenal")
        nbits -= ln

    if nbits + 8 * (plen - rpos) >= 8:
        raise ValueError("Data Huffman korup: ada data sisa setelah simbol terakhir")
    if acc & ((1 << nbits) - 1):
        raise ValueError("Data Huffman korup: bit padding tidak nol")
    return bytes(out)
