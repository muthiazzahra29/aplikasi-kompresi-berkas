# Dokumentasi Progress — Fase 4: LZ77

| | |
|---|---|
| **Status** | Selesai dan terverifikasi |
| **Acuan** | `PROJECT_SPEC.md` |
| **Lingkungan** | Python 3.11.0, Tk 8.6, Windows 11 |
| **Hasil tes akhir** | 77 tes, semua lulus (2,6 detik) |

## 1. Ringkasan

Fase 4 menambahkan kompresi **LZ77 (varian LZSS)** dengan sliding window 4 KB, hash chain berbatas, dan flag-bit encoding. Algoritma bekerja di level `bytes`/`bytearray`/`memoryview` (lossless untuk teks maupun biner) dan hanya memakai Python Standard Library. Decoder bersifat ketat terhadap input korup dan punya pengaman terhadap klaim ukuran palsu (decompression bomb). Tes AST dari Fase 1 tetap lulus.

## 2. File

| File | Aksi | Keterangan |
|---|---|---|
| `algorithms/lz77.py` | dibuat | `encode()` dan `decode()` |
| `tests/test_algorithms.py` | diubah | kelas `LZ77Tests` ditambahkan (28 tes) |
| `docs/PROGRESS_FASE_3.md` | diubah | menghapus satu rujukan dokumen internal dari tabel header |
| `algorithms/rle.py`, `algorithms/huffman.py` | tidak diubah | sesuai instruksi |

## 3. Desain

### 3.1 Format aliran
```
varint(N)   jumlah byte asli (LEB128, N >= 1)
grup...     tiap grup = 1 byte flag + 1..8 token
```
Input kosong menghasilkan output kosong. Bit flag ke-k (LSB dulu) bernilai 1 bila token ke-k adalah match, 0 bila literal. Bit flag yang tidak terpakai di grup terakhir harus 0.

| Token | Ukuran | Isi |
|---|---|---|
| literal | 1 byte | byte apa adanya |
| match | 2 byte | 12 bit `jarak - 1`, lalu 4 bit `panjang - 3` |

Jarak 1..4096 dan panjang 3..18. Medan jarak menyimpan `jarak - 1`, sehingga seluruh window 4096 byte terpakai dan jarak 0 tidak dapat direpresentasikan.

### 3.2 Encoder
- **Greedy:** di tiap posisi dicari match terpanjang; bila kurang dari 3 byte, dikeluarkan literal.
- **Hash chain:** hash 3 byte (15 bit) ke tabel `head`, ditambah `prev` berupa ring buffer sebesar window (4096 entri). Memori encoder konstan, tidak bergantung pada ukuran input.
- **Batas rantai:** `max_chain` (default 32) membatasi jumlah kandidat per posisi agar tidak melambat ekstrem pada data repetitif. Pencarian juga berhenti dini saat match mencapai panjang maksimum (18).
- **Overlapping match:** perbandingan dilakukan pada data asli, sehingga match dengan `panjang > jarak` (pola periodik dan run) dikodekan dengan benar.
- **Deterministik:** input sama menghasilkan output sama.

### 3.3 Decoder
- **Overlapping match:** bila `panjang > jarak`, penyalinan dilakukan byte demi byte seperti RLE. Bila tidak tumpang tindih, dipakai slice.
- **Ketat**, semua pelanggaran melempar `ValueError`:
  - header, flag, atau token terpotong;
  - jarak lebih besar dari output yang sudah ada;
  - match yang melewati ukuran asli;
  - bit flag sisa yang tidak nol;
  - data sisa setelah ukuran asli tercapai;
  - ukuran asli 0 atau varint terlalu panjang.
- **Pengaman decompression bomb:**
  - Satu token match (2 byte) menghasilkan paling banyak 18 byte, jadi ekspansi maksimal 9× per byte aliran. Klaim ukuran di atas `9 × panjang payload` ditolak sebelum alokasi apa pun.
  - Batas absolut ukuran asli `2^32` byte.

## 4. Hasil pengukuran

Sampel dan seed sama dengan laporan Fase 3. Semua roundtrip terverifikasi. Setiap sel berisi ukuran hasil dalam byte dan rasionya terhadap ukuran asli (makin kecil makin baik).

| Sampel | Asli (B) | RLE | Huffman | LZ77 |
|---|---:|---:|---:|---:|
| `A` × 5000 (simbol tunggal) | 5.000 | 80 / 1,6% | **6 / 0,1%** | 594 / 11,9% |
| teks berulang 315 KB | 315.000 | 317.461 / 100,8% | 177.688 / 56,4% | **37.236 / 11,8%** |
| biner miring 50 KB | 50.000 | 49.870 / 99,7% | **25.360 / 50,7%** | 35.996 / 72,0% |
| acak 64 KB | 65.536 | 66.048 / 100,8% | **65.668 / 100,2%** | 73.706 / 112,5% |

Waktu (detik, encode / decode, mesin pengembangan, indikatif):

| Sampel | RLE | Huffman | LZ77 |
|---|---:|---:|---:|
| `A` × 5000 | 0,000 / 0,000 | 0,000 / 0,000 | 0,003 / 0,001 |
| teks berulang 315 KB | 0,120 / 0,002 | 0,102 / 0,082 | 0,198 / 0,012 |
| biner miring 50 KB | 0,019 / 0,001 | 0,009 / 0,014 | 0,102 / 0,013 |
| acak 64 KB | 0,030 / 0,002 | 0,017 / 0,013 | 0,104 / 0,013 |

**Pembacaan hasil:**
- LZ77 unggul jauh pada teks dan pola berulang (11,8% dibanding 56,4% untuk Huffman), karena memanfaatkan pengulangan urutan, bukan hanya frekuensi byte.
- Huffman unggul pada data yang miring tetapi tanpa urutan berulang (biner miring) dan pada simbol tunggal.
- RLE hanya berguna untuk run panjang, dan sedikit membesar pada data lain.
- Pada data acak, ketiganya sedikit membesar. LZ77 paling besar (112,5%) karena 1 byte flag per 8 token.

## 5. Pengujian

`python -m unittest discover -s tests -t . -v` menjalankan **77 tes, semuanya lulus**: 28 LZ77, 27 Huffman, 17 RLE, dan 5 pemindai import terlarang.

### 5.1 Edge case dan batas window

| Kebutuhan | Tes |
|---|---|
| Data kosong | `test_empty` |
| 1–3 byte (di bawah panjang match minimum) | `test_inputs_shorter_than_min_match` (keluaran persis semua literal) |
| `b"A" * 50000` | `test_long_single_byte_run` (semua match berjarak 1, ukuran < 6500 B) |
| `b"ABCD" * 5000` | `test_periodic_pattern_uses_overlapping_matches` |
| Overlapping match | `test_overlapping_match_handcrafted`, `test_distance_field_is_stored_minus_one` |
| Ukuran 4095 / 4096 / 4097 / 8192 | `test_sizes_around_window_boundary` (empat jenis data) |
| Salinan blok pada batas window | `test_repeated_block_at_window_limit` (blok 4095 dan 4096 menyusut di bawah 70%, blok 4097 tidak) |
| Match tepat di jarak maksimum | `test_match_exactly_at_max_distance` (jarak 4096 menghasilkan match, jarak 4097 tidak) |
| Data acak / incompressible | `test_random_incompressible` (ukuran 1 sampai 65.536, tidak melebihi ukuran semua-literal) |
| Biner penuh 0x00–0xFF | `test_all_byte_values`, `test_binary_with_nulls_and_high_bytes` |
| Fuzz struktur acak | `test_fuzz_random_structures` (200 iterasi; jarak dan panjang tiap match diperiksa) |
| Hash chain tidak melambat ekstrem | `test_no_extreme_slowdown_on_repetitive_or_adversarial_data` (satu byte, periodik, dua simbol acak, periodik + noise; batas 8 detik) |
| Parameter `max_chain` | `test_max_chain_parameter` |

Tambahan: determinisme, input `bytearray`/`memoryview`, dan teks berulang.

### 5.2 Ketahanan decoder terhadap input korup

| Kebutuhan | Tes |
|---|---|
| Stream, flag, atau token terpotong | `test_truncated_token_cases`, `test_every_proper_prefix_is_rejected` |
| Jarak di luar output | `test_distance_beyond_output_rejected` |
| Match melewati ukuran asli | `test_match_beyond_declared_size_rejected` |
| Bit flag sisa tidak valid | `test_leftover_flag_bits_rejected` (tiap bit yang tak terpakai diuji) |
| Trailing garbage | `test_trailing_garbage_rejected` |
| Header tidak valid | `test_invalid_headers_rejected` |
| Klaim ukuran palsu | `test_decompression_bomb_claims_rejected`, `test_absolute_size_cap` |
| Hanya `ValueError`, tidak pernah exception lain | `test_corruption_fuzz_only_raises_value_error` (1.200 variasi bit-flip pada 4 sampel) |

## 6. Temuan dan keputusan selama fase

1. **`distance == 0` tidak dapat direpresentasikan.** Karena medan menyimpan `jarak - 1`, kode 0 berarti jarak 1. Pelanggaran yang mungkin terjadi adalah jarak lebih besar dari output yang ada, dan itu ditolak serta diuji. Alternatifnya jarak mentah 1..4095, tetapi window menyusut menjadi 4095 byte.
2. **Batas panjang match 18 byte** membuat run panjang kurang efisien dibanding RLE (`A` × 5000: 594 B dibanding 80 B).
3. **Data acak membesar** (112,5%) karena overhead flag. Seperti kasus input kecil di Huffman, ini bisa ditutup dengan mode "stored" (tanpa kompresi) di container Fase 5.
4. **Varint diduplikasi** di `lz77.py` karena `huffman.py` tidak boleh diubah di fase ini dan impor fungsi privat antar-modul kurang rapi. Bisa dipindah ke modul bersama bila diinginkan.
5. **Kesalahan ekspektasi di tes** pada run pertama: klaim ukuran `1 << 40` ditolak oleh batas absolut lebih dulu daripada rasio ekspansi. Yang diperbaiki adalah tesnya, bukan decoder.

## 7. Tidak dikerjakan (di luar cakupan Fase 4)
- Layer `core/` (container, archiver, compressor) — Fase 5 dan 6.
- Callback progres dan pembatalan untuk LZ77. Rencananya `compressor.py` memproses per potongan (misalnya 64 KB); kerugian rasio kecil karena window hanya 4 KB.

## 8. Cara memverifikasi ulang

```
python --version
python -m unittest discover -s tests -t . -v
```

Fase berikutnya: **Fase 5 — Container, SHA-256, dan API publik** (menunggu konfirmasi).
