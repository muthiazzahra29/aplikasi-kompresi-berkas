# Dokumentasi Progress — Fase 5: Container, SHA-256, dan API Publik

| | |
|---|---|
| **Status** | Selesai dan terverifikasi |
| **Acuan** | `PROJECT_SPEC.md` |
| **Lingkungan** | Python 3.11.0, Tk 8.6, Windows 11 |
| **Hasil tes akhir** | 157 tes, semua lulus (8,2 detik) |

## 1. Ringkasan

Fase 5 menambahkan lapisan `core/` yang membungkus ketiga algoritma menjadi format berkas yang bisa dipakai nyata:

- **Kontainer biner** (`.rle`, `.huff`, `.kres`) dengan magic bytes, metadata (nama, ekstensi, ukuran asli), ID algoritma, dan digest **SHA-256 (32 byte)** dari data asli.
- **Pemrosesan per chunk** (default 64 KB), sehingga progres dan pembatalan responsif pada berkas besar dan memori tetap kecil.
- **Mode stored** per chunk: bila hasil kompresi >= ukuran chunk asli, chunk disimpan apa adanya.
- **API publik** `compress()`, `decompress()`, `benchmark()` dengan `progress_callback`, `cancel_event` / `is_cancelled`, dan penulisan berkas atomik (berkas sementara lalu `os.replace`).
- **Validasi sebelum alokasi** (anti decompression bomb) dan pembagian error yang jelas: `ValueError` untuk struktur rusak, `IntegrityError` untuk isi atau digest rusak.

Hanya Python Standard Library yang dipakai. `algorithms/*.py` tidak diubah dan tes AST dari Fase 1 tetap lulus.

## 2. File

| File | Aksi | Keterangan |
|---|---|---|
| `core/container.py` | dibuat | format, header, chunk, `IntegrityError`, `ContainerWriter`, `ContainerReader` |
| `core/compressor.py` | dibuat | `compress()`, `decompress()`, `benchmark()`, `OperationCancelled`, tipe hasil |
| `tests/test_container.py` | dibuat | 36 tes format, struktur, integritas, anti bomb |
| `tests/test_roundtrip.py` | dibuat | 44 tes API publik, berkas, progres, pembatalan, pembersihan, benchmark |
| `algorithms/*.py` | tidak diubah | sesuai instruksi |
| `core/archiver.py`, `gui/` | belum dibuat | Fase 6 dan 7 |

## 3. Spesifikasi final format kontainer (versi 1)

Semua bilangan bulat **big-endian**. Isi berkas berurutan: HEADER, lalu CHUNK sebanyak `ceil(ukuran asli / ukuran chunk)`, lalu DIGEST.

### 3.1 Header

| Offset | Ukuran | Field | Nilai / aturan |
|---:|---:|---|---|
| 0 | 4 | magic | `b"KRES"` |
| 4 | 1 | versi | `1` |
| 5 | 1 | algoritma | `1` = RLE, `2` = Huffman, `3` = LZ77 |
| 6 | 1 | flag | `0`; bit `0x01` dipakai Fase 6 sebagai `FLAG_ARCHIVE` (lihat `PROGRESS_FASE_6.md`) |
| 7 | 4 | ukuran chunk | 1 .. 1.048.576 (1 MiB); default 65.536 |
| 11 | 8 | ukuran asli | 0 .. 2^40 byte |
| 19 | 2 | panjang nama `n` | 0 .. 1024 |
| 21 | `n` | nama | UTF-8, nama berkas **tanpa** ekstensi |
| 21+`n` | 1 | panjang ekstensi `e` | 0 .. 255 |
| 22+`n` | `e` | ekstensi | UTF-8; kosong atau berbentuk `.xyz` (satu titik di awal) |
| 22+`n`+`e` | 4 | cek header | 4 byte pertama SHA-256 dari seluruh byte header sebelumnya |

Ukuran header minimum 26 byte (nama dan ekstensi kosong). Nama dan ekstensi tidak boleh memuat `/`, `\`, karakter kontrol (kode < 32), atau berupa `.` / `..`. Nama dipisah dengan `os.path.splitext`, mis. `laporan.final.docx` disimpan sebagai nama `laporan.final` dan ekstensi `.docx`.

### 3.2 Chunk

| Ukuran | Field | Aturan |
|---:|---|---|
| 1 | mode | `0` = stored, `1` = terkompresi dengan algoritma header |
| 4 | panjang payload | stored: tepat sama dengan ukuran chunk asli; terkompresi: `1 <= panjang < ukuran chunk asli` |
| panjang | payload | data apa adanya (stored) atau keluaran algoritma |

Semua chunk berukuran sama dengan "ukuran chunk" kecuali yang terakhir (sisa). Tiap chunk dikompres sendiri-sendiri; mode dipilih per chunk (`stored` bila `len(hasil) >= len(asli)`).

### 3.3 Digest (trailer)

32 byte SHA-256 dari **seluruh data asli**, di akhir berkas. Dihitung inkremental selagi streaming, sehingga tidak perlu dua kali baca berkas. Setelah digest tidak boleh ada byte lagi.

### 3.4 Deterministik
Tidak ada cap waktu, ID acak, atau path di dalam berkas. Data, nama, algoritma, dan ukuran chunk yang sama selalu menghasilkan byte yang sama (diuji, termasuk keluaran memori dan keluaran berkas).

### 3.5 Pembagian error

| Kondisi | Exception |
|---|---|
| magic salah, versi/algoritma/flag tidak dikenal, field header di luar batas, cek header tidak cocok, mode chunk tidak dikenal, panjang payload tidak sah, berkas terpotong, data sisa setelah digest | `ValueError` |
| payload terkompresi gagal didekode, ukuran terdeklarasi atau hasil tidak sama dengan ukuran chunk, digest SHA-256 tidak cocok | `IntegrityError` |
| operasi dibatalkan | `OperationCancelled` |

`IntegrityError` (di `core.container`, juga diekspor `core.compressor`) sengaja **bukan** turunan `ValueError` agar kedua kategori tidak tertukar.

## 4. Desain

- **Digest di trailer, bukan di header.** Header ditulis lebih dulu tanpa perlu membaca seluruh sumber, jadi kompresi berkas besar cukup satu kali baca. Integritas header sendiri dilindungi oleh cek header 4 byte (tanpa ini, kerusakan pada nama atau ukuran asli tidak terdeteksi oleh digest data).
- **Stored per chunk.** Data acak hanya terkena overhead kontainer (mis. acak 64 KB menjadi 65.599 byte, 100,1%), tidak ada ekspansi dari algoritma (LZ77 sendirian: 112,5%).
- **Decoder dipasang di balik pemeriksaan struktur.** Panjang payload dibandingkan dengan sisa berkas sebelum dibaca; ukuran asli dan jumlah chunk dibandingkan dengan ukuran berkas sebelum chunk pertama dibaca.
- **Anti decompression bomb**, berlapis:
  1. Header: ukuran asli maksimum 2^40, ukuran chunk maksimum 1 MiB, dan `jumlah chunk × 6 + 32` harus muat di sisa berkas, sehingga klaim ukuran raksasa pada berkas kecil ditolak sebelum alokasi apa pun.
  2. Chunk: payload dibatasi `< ukuran chunk` (maks 1 MiB) dan harus muat di sisa berkas.
  3. Sebelum algoritma dijalankan, **ukuran keluaran yang dideklarasikan payload dibandingkan dengan ukuran chunk**: varint awal untuk Huffman dan LZ77, pemindaian header blok tanpa alokasi untuk RLE. Ini menutup kasus Huffman simbol tunggal yang bisa mengklaim 4 GiB dari beberapa byte. Ada tes yang memastikan fungsi `decode` algoritma tidak dipanggil pada klaim palsu.
  4. `decompress(max_output_size=...)` menolak kontainer yang mengklaim ukuran asli lebih besar; keluaran memori bertambah per chunk yang sudah lolos validasi, bukan dialokasikan di muka.
- **Penulisan atomik.** Keluaran berkas ditulis ke `.<nama>.<acak>.part` di folder tujuan, `flush` + `fsync`, lalu `os.replace`. Bila ada exception apa pun (termasuk pembatalan dan `KeyboardInterrupt`), berkas sementara dihapus dan berkas tujuan yang sudah ada tidak tersentuh. Dekompresi yang gagal di digest akhir juga tidak meninggalkan berkas.
- **Kebijakan timpa.** Berkas tujuan yang sudah ada ditolak (`FileExistsError`) kecuali `overwrite=True`; tujuan tidak boleh sama dengan sumber.

## 5. API publik (`core.compressor`)

```python
compress(source, algorithm, *, output=None, overwrite=False, name=None,
         chunk_size=65536, progress_callback=None, cancel_event=None,
         is_cancelled=None) -> CompressionResult

decompress(source, *, output=None, overwrite=False, max_output_size=None,
           progress_callback=None, cancel_event=None, is_cancelled=None) -> DecompressionResult

benchmark(source, algorithms=None, *, chunk_size=65536, progress_callback=None,
          cancel_event=None, is_cancelled=None) -> list[BenchmarkResult]
```

- `source`: `bytes` / `bytearray` / `memoryview` (di memori) atau path berkas (`str` / `os.PathLike`, dibaca per chunk).
- `algorithm`: `Algorithm.RLE | HUFFMAN | LZ77` atau string `"rle"`, `"huffman"` / `"huff"`, `"lz77"` / `"kres"`.
- `output`: `None` -> hasil di `result.data`; path berkas -> ditulis atomik; folder yang sudah ada -> nama dibentuk otomatis (kompresi: `<nama asli><ekstensi algoritma>`, mis. `laporan.txt.kres`; dekompresi: nama asli dari header, atau nama `output` bila nama di header kosong).
- `progress_callback(selesai, total)`: satuan byte data asli, dipanggil di thread pemanggil. Urutan: `(0, total)` lalu satu panggilan per chunk. Pada `benchmark`, total adalah `ukuran × 2 × jumlah algoritma`.
- Pembatalan: `cancel_event` (objek dengan `is_set()`, mis. `threading.Event`) dan/atau `is_cancelled` (callable). Dicek sebelum mulai dan di antara chunk; melempar `OperationCancelled`.
- Hasil:
  - `CompressionResult`: `algorithm`, `original_size`, `compressed_size`, `sha256` (hex), `chunk_count`, `stored_chunks`, `elapsed`, `output_path`, `data`, dan properti `ratio` (`None` untuk data kosong).
  - `DecompressionResult`: `algorithm`, `name`, `original_size`, `compressed_size`, `sha256`, `elapsed`, `output_path`, `data`.
  - `BenchmarkResult`: `algorithm`, `original_size`, `compressed_size`, `encode_seconds`, `decode_seconds`, `lossless`, `chunk_count`, `stored_chunks`, dan properti `ratio`.
- `benchmark()` berjalan lewat jalur kontainer penuh (kompres lalu dekompres), sehingga `compressed_size` adalah ukuran berkas sebenarnya, dan `lossless` membandingkan hasil dengan data asli serta digest. Tidak ada library kompresi sebagai pembanding.

## 6. Hasil pengukuran

Sampel dan seed sama dengan laporan Fase 3 dan 4, kini lewat kontainer penuh (chunk 64 KB, termasuk header, header chunk, dan digest). Sel berisi ukuran byte dan rasio terhadap ukuran asli.

| Sampel | Asli (B) | RLE | Huffman | LZ77 |
|---|---:|---:|---:|---:|
| `A` × 5000 (simbol tunggal) | 5.000 | 143 / 2,9% | **69 / 1,4%** | 657 / 13,1% |
| teks berulang 315 KB | 315.000 | 315.083 / 100,0% (5/5 stored) | 178.022 / 56,5% | **37.516 / 11,9%** |
| biner miring 50 KB | 50.000 | 49.933 / 99,9% | **25.423 / 50,8%** | 36.059 / 72,1% |
| acak 64 KB | 65.536 | 65.599 / 100,1% (stored) | 65.599 / 100,1% (stored) | 65.599 / 100,1% (stored) |

Selisih terhadap angka algoritma murni (Fase 4) adalah overhead kontainer: 26 byte header + 5 byte header chunk + 32 byte digest = 63 byte per berkas satu chunk (tanpa nama), ditambah 5 byte per chunk berikutnya. Pada data acak, ketiga algoritma kini tidak membesar lebih dari overhead itu (LZ77 murni sebelumnya 112,5%). RLE pada teks 315 KB menjadi stored di kelima chunk sehingga hanya bertambah 83 byte.

Waktu (detik, encode / decode, indikatif):

| Sampel | RLE | Huffman | LZ77 |
|---|---:|---:|---:|
| `A` × 5000 | 0,001 / 0,001 | 0,000 / 0,000 | 0,002 / 0,000 |
| teks berulang 315 KB | 0,102 / 0,000 | 0,053 / 0,066 | 0,186 / 0,014 |
| biner miring 50 KB | 0,019 / 0,001 | 0,011 / 0,014 | 0,094 / 0,010 |
| acak 64 KB | 0,021 / 0,000 | 0,016 / 0,000 | 0,106 / 0,000 |

Kontainer data kosong berukuran 58 byte tanpa nama (63 byte dengan nama `a.txt`).

## 7. Pengujian

`python -m unittest discover -s tests -t . -v` menjalankan **157 tes, semuanya lulus**:

| Berkas | Tes |
|---|---:|
| `tests/test_algorithms.py` (RLE 17, Huffman 27, LZ77 28) | 72 |
| `tests/test_forbidden_imports.py` | 5 |
| `tests/test_container.py` | 36 |
| `tests/test_roundtrip.py` | 44 |

### 7.1 Pemetaan kebutuhan Fase 5

| Kebutuhan | Tes |
|---|---|
| Roundtrip 3 algoritma × (kosong, 1 byte, kecil, teks, biner 0x00–0xFF, nol, acak, campuran) | `RoundtripTests.test_all_algorithms_all_datasets` |
| Batas chunk (0, 1, 99, 100, 101, 199, 200, 201, 1000 byte dengan chunk 100) | `RoundtripTests.test_chunk_boundaries` |
| Roundtrip berkas, nama dan ekstensi dipulihkan, tidak ada sisa berkas | `FileTests.test_file_roundtrip_each_algorithm`, `test_empty_file_roundtrip`, `test_file_output_is_byte_identical_to_memory_output` |
| Byte persis header, digest di akhir, cek header, deterministik | `HeaderFormatTests` (`test_exact_bytes_of_empty_container`, `test_digest_is_sha256_of_original_data_at_end`, `test_header_check_is_truncated_sha256_of_header`, `test_output_is_deterministic`) |
| Mode stored (ambang `>=`, per chunk, data acak) | `StoredModeTests` |
| 1-bit flip pada payload -> `IntegrityError` | `IntegrityTests.test_every_bit_flip_in_stored_payload_raises_integrity_error` (semua bit), `test_every_bit_flip_in_compressed_payload_raises_integrity_error` (semua bit satu chunk per algoritma), `test_every_bit_flip_in_digest_raises_integrity_error` |
| Kerusakan di mana pun tidak pernah menghasilkan data salah | `test_corruption_anywhere_never_returns_wrong_data`, `test_bit_flip_never_yields_wrong_data_even_with_redundant_encodings` |
| Magic salah, header korup, terpotong -> `ValueError` | `StructureErrorTests` (`test_bad_magic`, `test_invalid_header_fields` 14 kasus, `test_every_single_bit_flip_in_header_is_rejected` semua bit header, `test_every_proper_prefix_is_rejected` semua prefix, `test_trailing_garbage_rejected`) |
| Anti decompression bomb | `DecompressionBombTests` (ukuran asli mustahil, klaim panjang payload 4 GiB, ukuran terdeklarasi dicek sebelum algoritma jalan, `max_output_size`) |
| Pembatalan dan pembersihan | `CancellationTests` (sebelum mulai, di tengah, berkas tujuan lama tak tersentuh, saat dekompresi, dari thread lain), `FailureCleanupTests` |
| Kegagalan di tengah jalan tidak meninggalkan berkas | `FailureCleanupTests` (kontainer korup, terpotong, korup setelah chunk pertama ditulis, bukan kontainer, handle berkas dilepas), `ProgressTests.test_exception_in_callback_cleans_up` |
| Progres | `ProgressTests` |
| `benchmark()` | `BenchmarkTests` (tiga algoritma, metrik, lossless, data kosong, subset algoritma, path, multi-chunk, progres, pembatalan) |

## 8. Temuan dan keputusan selama fase

1. **Flip bit yang tidak mengubah hasil dekode (LZ77).** Pada pengujian menyeluruh, 295 dari 5.032 flip pada teks berisi run di payload LZ77 tidak memicu error. Setelah diperiksa, seluruhnya menghasilkan data yang **identik dengan aslinya**: match LZ77 bisa menunjuk salinan identik pada jarak lain (mis. jarak 1 atau 2 pada run satu karakter), jadi encoding-nya redundan. Digest dihitung atas data asli, sehingga flip semacam itu memang tidak perlu ditolak. Tidak ada satu pun flip yang menghasilkan data salah atau exception di luar `ValueError`/`IntegrityError`. RLE dan Huffman mendeteksi 100% flip. Tes ketat "setiap flip -> `IntegrityError`" dipakai pada sampel tanpa referensi ganda, dan sifat umum (error, atau hasil sama persis dengan aslinya, dengan tingkat deteksi > 90%) diuji terpisah.
2. **Kegagalan dekode di dalam payload dipetakan ke `IntegrityError`**, bukan `ValueError`. Kerusakan isi chunk dan kerusakan digest dianggap satu kategori "data rusak", sedangkan `ValueError` khusus untuk kerangka berkas yang tidak masuk akal. Jika tidak, flip bit pada payload Huffman (mis. bit padding) akan muncul sebagai `ValueError` dan melanggar kebutuhan tes.
3. **Folder sebagai `output`** diperlakukan sebagai folder tujuan (nama otomatis). Penjagaan `IsADirectoryError` hanya aktif bila nama hasil bentukan berbenturan dengan folder yang sudah ada.
4. **Rasio LZ77 pada run panjang** tetap dibatasi match 18 byte (~12%); pada data seperti itu RLE dan Huffman lebih kecil. Ini sifat algoritma Fase 4, bukan kontainer.
5. **Tes lambat.** Versi awal tes flip menyeluruh membutuhkan ±30 detik (puluhan ribu dekompresi dengan chunk 1000 byte). Ukuran sampel dan chunk dikecilkan (600 byte, chunk 200–300) sambil tetap memeriksa setiap bit pada chunk yang diuji; total suite kini 8,2 detik.
6. **Flag header = 0 dicadangkan.** Decoder saat ini menolak flag apa pun yang bukan 0. Fase 6 (folder) dapat memakai satu bit flag tanpa mengubah versi format, dengan menambah penanganannya di `ContainerHeader`.

## 9. Batasan yang diketahui
- Tidak ada callback progres di dalam satu chunk; pada chunk 64 KB, LZ77 (yang paling lambat) butuh sekitar 0,04–0,1 detik per chunk, sehingga pembatalan tetap responsif.
- Keluaran memori `decompress(output=None)` menampung seluruh data asli; untuk berkas besar gunakan `output=` berupa path (atau `max_output_size`).
- Ukuran asli maksimum 2^40 byte (1 TiB) dan ukuran chunk maksimum 1 MiB.
- `benchmark()` dengan sumber berupa path membaca seluruh berkas ke memori.

## 10. Tidak dikerjakan (di luar cakupan Fase 5)
- `core/archiver.py` (pack/unpack folder) — Fase 6.
- `gui/` dan `main.py` — Fase 7.

## 11. Cara memverifikasi ulang

```
python --version
python -m unittest discover -s tests -t . -v
```

Fase berikutnya: **Fase 6 — Archiver folder** (menunggu konfirmasi).
