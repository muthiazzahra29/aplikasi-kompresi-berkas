from __future__ import annotations

MAX_BLOCK = 128  # panjang maksimum satu literal atau satu run


def _flush_literal(out: bytearray, data: bytes, start: int, end: int) -> None:
    """Tulis data[start:end] sebagai satu atau lebih blok literal (maks 128 byte per blok)."""
    while start < end:
        stop = min(start + MAX_BLOCK, end)
        out.append(stop - start - 1)
        out += data[start:stop]
        start = stop


def encode(data: bytes | bytearray | memoryview) -> bytes:
    """Kompres ``data`` dengan PackBits. Input kosong menghasilkan output kosong."""
    data = bytes(data)
    n = len(data)
    out = bytearray()
    lit_start = 0  # literal yang tertunda = data[lit_start:i]
    i = 0
    while i < n:
        b = data[i]
        limit = min(n, i + MAX_BLOCK)
        j = i + 1
        while j < limit and data[j] == b:
            j += 1
        run = j - i
        # Run 3+ selalu menguntungkan. Run 2 hanya jika tidak ada literal tertunda
        # (di tengah literal, memecahnya menjadi run 2 byte tidak menghemat apa pun).
        if run >= 3 or (run == 2 and lit_start == i):
            _flush_literal(out, data, lit_start, i)
            out.append(257 - run)
            out.append(b)
            lit_start = j
        i = j
    _flush_literal(out, data, lit_start, n)
    return bytes(out)


def decode(data: bytes | bytearray | memoryview) -> bytes:
    """Dekompres aliran PackBits. Melempar ``ValueError`` bila input korup/terpotong."""
    data = bytes(data)
    n = len(data)
    out = bytearray()
    i = 0
    while i < n:
        header = data[i]
        i += 1
        if header < 128:
            count = header + 1
            if i + count > n:
                raise ValueError("Data RLE terpotong: blok literal melebihi akhir data")
            out += data[i:i + count]
            i += count
        elif header == 128:
            raise ValueError("Data RLE korup: header 128 tidak valid")
        else:
            if i >= n:
                raise ValueError("Data RLE terpotong: blok run tanpa byte nilai")
            out += data[i:i + 1] * (257 - header)
            i += 1
    return bytes(out)
