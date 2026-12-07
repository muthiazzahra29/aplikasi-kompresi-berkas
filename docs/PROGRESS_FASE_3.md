# Dokumentasi Progress — Fase 3: Huffman Coding

| | |
|---|---|
| **Status** | Selesai dan terverifikasi |
| **Acuan** | `PROJECT_SPEC.md` |
| **Lingkungan** | Python 3.11.0, Tk 8.6, Windows 11 |
| **Hasil tes akhir** | 49 tes, semua lulus (1,5 detik) |

## 1. Ringkasan

Fase 3 menambahkan kompresi **Canonical Huffman berbasis heap** yang bekerja di level `bytes`/`bytearray`/`memoryview` (lossless untuk teks maupun biner), lengkap dengan header ringkas dan decoder yang ketat terhadap input korup. Fase ini hanya memakai Python Standard Library (`heapq`, `collections.Counter`) dan tidak mengimpor library kompresi apa pun. Tes AST dari Fase 1 tetap lulus.

## 2. File

| File | Aksi | Keterangan |
|---|---|---|
| `algorithms/huffman.py` | dibuat | `encode()` dan `decode()` |
| `tests/test_algorithms.py` | diubah | kelas `HuffmanTests` ditambahkan (27 tes), tes RLE tidak disentuh |
| `algorithms/rle.py` | tidak diubah | sesuai instruksi |

## 3. Desain

### 3.1 Pembentukan kode
1. Frekuensi byte dihitung dengan `Counter`.
2. Pohon Huffman dibangun dengan `heapq`. Seri frekuensi diputus oleh id node, sehingga hasilnya **deterministik** (input sama menghasilkan output sama).
3. Yang disimpan hanyalah **panjang kode** tiap simbol. Kode dibentuk secara kanonik, diurutkan menurut (panjang, nilai simbol), sehingga header tidak perlu menyimpan kode itu sendiri.

### 3.2 Format aliran
```
varint(N)   jumlah byte asli (LEB128, N >= 1)
mode        1 byte, cara menyimpan tabel panjang kode
tabel       sesuai mode
payload     bitstream kode kanonik (MSB dulu), dipadding 0 sampai batas byte
```
Input kosong menghasilkan output kosong.

### 3.3 Mode tabel (header ringkas)
Encoder menghitung semua kandidat yang valid dan memakai yang terpendek.

| Mode | Nama | Ukuran | Syarat |
|---:|---|---|---|
| 0 | sparse: `n-1`, lalu `n` pasang (simbol, panjang) | `1 + 2n` byte | tidak ada |
| 1 | bitmap 32 byte + `n` byte panjang | `32 + n` byte | tidak ada |
| 2 | dense: 256 nibble | 128 byte | panjang kode maksimum ≤ 15 |

### 3.4 Kasus khusus
- **Satu simbol unik:** panjang kode 1 dan payload kosong. Decoder mengulang simbol sebanyak N. Hasilnya `b"A" * 5000` menjadi 6 byte.
- **Pohon dalam:** panjang kode tidak dibatasi (tanpa length-limiting). Panjang maksimum yang mungkin untuk 256 simbol adalah 255 bit, dan itu muat dalam 1 byte panjang. Akumulator bit memakai integer Python, sehingga kode panjang tidak masalah.

### 3.5 Decoder
- **Tabel pencarian 12-bit** untuk kode berpanjang ≤ 12. Kode yang lebih panjang memakai jalur lambat berbasis `first_code`/`count` per panjang (decoding kanonik standar).
- **Reservoir bit:** bit dibaca dalam potongan 16 byte ke akumulator integer.
- **Ketat**, semua pelanggaran melempar `ValueError`:
  - header atau bitstream terpotong;
  - tabel melanggar pertidaksamaan Kraft (*oversubscribed*) atau tidak lengkap (jumlah Kraft < 1);
  - bit padding bukan nol;
  - ada data sisa setelah simbol terakhir;
  - mode tabel tidak dikenal, simbol duplikat atau tidak menaik, panjang kode 0 pada simbol terdaftar, tabel kosong;
  - ukuran asli 0, melebihi batas `2^32`, atau klaim ukuran yang mustahil bagi payload (tiap simbol minimal 1 bit).

## 4. Hasil pengukuran

Diukur dengan data seed tetap pada mesin pengembangan. Waktu hanya indikatif.

| Kasus | Asli (B) | Hasil (B) | Rasio | Mode | Encode (dtk) | Decode (dtk) |
|---|---:|---:|---:|---:|---:|---:|
| kosong | 0 | 0 | - | - | 0,000 | 0,000 |
| 1 byte (`x`) | 1 | 5 | 500% | 0 | 0,000 | 0,000 |
| `A` × 5000 (simbol tunggal) | 5000 | 6 | 0,1% | 0 | 0,001 | 0,000 |
| teks berulang 315 KB | 315.000 | 177.688 | 56,4% | 0 | 0,078 | 0,105 |
| biner miring 50 KB | 50.000 | 25.360 | 50,7% | 2 | 0,019 | 0,024 |
| acak 64 KB (incompressible) | 65.536 | 65.668 | 100,2% | 2 | 0,023 | 0,026 |
| 256 nilai merata 1 KB | 1.024 | 1.155 | 112,8% | 2 | 0,002 | 0,001 |
| Fibonacci 24 simbol (pohon sedalam 23) | 121.392 | 39.776 | 32,8% | 0 | 0,034 | 0,036 |

Throughput kira-kira 3–4 MB/s untuk decode dan encode pada teks.

## 5. Pengujian

`python -m unittest discover -s tests -t . -v` menjalankan **49 tes, semuanya lulus**: 27 Huffman, 17 RLE, dan 5 pemindai import terlarang.

### 5.1 Edge case yang diminta

| Kebutuhan | Tes |
|---|---|
| Data kosong | `test_empty` |
| Satu byte | `test_single_byte` |
| Satu simbol berulang panjang | `test_single_unique_symbol_repeated` (`b"A" * 5000`) |
| Distribusi merata 0x00–0xFF | `test_uniform_all_256_values` (mode 2, ukuran persis 1155 byte) |
| Acak / incompressible | `test_random_incompressible` (ukuran 1 sampai 65.536) |
| Distribusi miring Fibonacci, pohon dalam | `test_fibonacci_skewed_deep_tree`, `test_fibonacci_lengths_are_complete_prefix_code` (kedalaman 59, Kraft sama dengan 1), `test_maximum_depth_255_code` |
| Data biner, teks berulang | `test_binary_with_nulls_and_high_bytes`, `test_skewed_binary`, `test_repetitive_text_compresses` |
| Fuzz struktur acak | `test_fuzz_random_structures` (300 iterasi, alfabet 1–256 simbol) |

### 5.2 Ketahanan decoder terhadap input korup

| Kebutuhan | Tes |
|---|---|
| Header terpotong | `test_truncated_header_cases`, `test_every_proper_prefix_is_rejected` |
| Bitstream terpotong | `test_truncated_bitstream`, `test_every_proper_prefix_is_rejected` |
| Padding tidak valid | `test_nonzero_padding_rejected` (tiap bit padding diuji) |
| Melanggar Kraft (oversubscribed) | `test_oversubscribed_lengths_rejected_all_modes` (mode sparse, bitmap, dense), `test_oversubscribed_at_deeper_level` |
| Kode tidak lengkap | `test_incomplete_code_rejected` |
| Isi tabel tidak valid | `test_invalid_table_contents_rejected` (11 kasus) |
| Data sisa, klaim ukuran palsu | `test_trailing_garbage_rejected`, `test_size_claim_larger_than_payload_rejected` |
| Hanya `ValueError`, tidak pernah exception lain | `test_corruption_fuzz_only_raises_value_error` (1.200 variasi bit-flip pada 4 sampel) |

Tambahan: pemilihan mode header (`test_header_mode_selection`), determinisme, dan input `bytearray`/`memoryview`.

## 6. Temuan dan keputusan selama fase

1. **Tes lambat (23,7 dtk).** Profiling menunjukkan decoder bukan bottleneck (315 KB di-decode dalam sekitar 0,1 dtk). Penyebabnya adalah dua tes yang ukuran sampel Fibonacci-nya terlalu besar untuk pola uji semua-prefix dan fuzz yang bersifat O(n²). Sampel dikecilkan (20 menjadi 14 simbol, 22 menjadi 16 simbol) tanpa mengurangi kasus yang diuji. Total waktu tes turun menjadi 1,5 dtk.
2. **Input sangat kecil membesar.** `b"x"` (1 byte) menjadi 5 byte karena header, dan 256 nilai merata 1 KB menjadi 1155 byte. Ini tidak dapat dihindari di level algoritma. **Usulan untuk Fase 5:** container menyediakan mode *stored* (tanpa kompresi) bila hasil kompresi lebih besar dari aslinya.
3. **Panjang kode tidak dibatasi.** Dipilih agar encoder tetap sederhana dan benar untuk distribusi ekstrem. Biayanya header menjadi mode sparse atau bitmap bila ada kode lebih dari 15 bit.
4. **Batas ukuran asli `2^32` byte** di decoder sebagai pengaman memori terhadap header palsu.

## 7. Tidak dikerjakan (di luar cakupan Fase 3)
- `algorithms/lz77.py` (Fase 4).
- Callback progres dan pembatalan untuk Huffman. Itu akan ditangani di lapisan `core/compressor.py` pada Fase 5.

## 8. Cara memverifikasi ulang

```
python --version
python -m unittest discover -s tests -t . -v
```

Fase berikutnya: **Fase 4 — LZ77** (menunggu konfirmasi).
