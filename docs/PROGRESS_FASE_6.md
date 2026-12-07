# Progress Fase 6 — Arsip Folder (`core/archiver.py`)

Status: **selesai**. Seluruh suite (`python -m unittest discover -s tests -t . -v`) hijau: **227 tes, 0 gagal, 0 dilewati**, termasuk `test_forbidden_imports`.

## 1. File

| File | Perubahan |
|---|---|
| `core/archiver.py` | **Baru.** Pack/unpack folder deterministik, validasi path, `Unpacker` inkremental, staging + commit. |
| `core/container.py` | Bit flag `FLAG_ARCHIVE = 0x01`, field `ContainerHeader.is_archive`; flag lain ditolak; validasi nama berkas tunggal memakai `archiver.validate_component`. |
| `core/compressor.py` | `compress()` mendeteksi sumber folder; `decompress()` mendeteksi flag arsip dan mengekstrak lewat staging; `benchmark()` menerima folder; `CompressionResult.skipped/is_folder`, `DecompressionResult.is_folder`. |
| `tests/test_archiver.py` | **Baru.** 67 tes. |
| `tests/test_container.py` | Kasus flag diperbarui (bit lain tetap ditolak), kasus nama ilegal/tercadang ditambahkan. |
| `tests/test_roundtrip.py` | Asersi "folder sebagai sumber → `IsADirectoryError`" dihapus (folder kini didukung). |
| `docs/PROGRESS_FASE_5.md` | Catatan bahwa bit `0x01` kini dipakai. |

`algorithms/*.py` tidak diubah. `gui/` dan `main.py` belum disentuh.

## 2. Format biner arsip folder (`KARC` v1, big-endian)

```
Header (21 byte)  : magic "KARC" (4) | versi u8 = 1 | jumlah_entri u32 | ukuran_index u32 | ukuran_data u64
Index (ukuran_index byte), per entri:
                    jenis u8 (1=berkas, 2=folder) | ukuran u64 | panjang_path u16 | path UTF-8 (POSIX, relatif, tanpa "/" di awal/akhir)
Data              : isi semua berkas berurutan sesuai urutan index (folder & berkas kosong tidak memakai byte)
```

Aturan kanonik (dicek ulang saat unpack, sehingga arsip hasil rakitan tangan pun diperiksa):

- Entri diurutkan **ketat menaik menurut byte UTF-8 path**; tanpa duplikat.
- Setiap folder ditulis **eksplisit** (termasuk folder induk), dan induk setiap entri harus berupa entri folder yang sudah ada sebelumnya → folder kosong terjaga.
- Ukuran folder harus 0; jumlah ukuran berkas harus sama dengan `ukuran_data`; `21 + ukuran_index + ukuran_data` harus sama persis dengan ukuran arsip.
- Tidak ada timestamp, izin, atau pemilik → keluaran **deterministik** (tidak bergantung urutan pembuatan, mtime, atau nama folder akar).
- Tidak ada jenis symlink: jenis selain 1 dan 2 ditolak.

Di dalam kontainer KRES, arsip ini diperlakukan sebagai data biasa (di-chunk, dikompres RLE/Huffman/LZ77, dilindungi SHA-256 seluruh arsip). Header kontainer memberi tanda dengan flag `0x01`; versi format kontainer tetap 1.

## 3. Keamanan

**Validasi nama (`validate_component`)** menolak: kosong, `.`, `..`, `< > : " | ? * / \`, karakter kontrol (<32, DEL, C1), akhiran spasi/titik, nama tercadang CON/PRN/AUX/NUL/COM1–9/LPT1–9 (juga dengan ekstensi, mis. `con.txt`, dan varian superskrip), UTF-8 tidak valid (surrogate), dan nama > 255 byte. Path > 1024 byte ditolak. Path absolut, huruf drive (`C:\x`), `//server/share`, segmen kosong/`.`/`..` gugur lewat aturan yang sama.

**Tabrakan**: duplikat dan bentrokan huruf besar/kecil atau normalisasi Unicode (NFD + casefold) ditolak, jadi arsip tidak dapat saling menimpa di Windows/macOS.

**Zip Slip berlapis**: (1) seluruh index divalidasi sebelum ada satu pun penulisan; (2) ekstraksi ke folder staging baru dengan berkas dibuka mode eksklusif `"xb"` (tidak menimpa, tidak mengikuti tautan); (3) cek akhir `realpath` + `commonpath` bahwa setiap target **benar-benar di dalam** staging; (4) staging di-rename ke tujuan hanya bila semua sukses.

**Symlink / junction**: saat pack tidak pernah diikuti. Kebijakan `symlinks="reject"` (default; `ArchiveError`) atau `"skip"` (dilewati dan dilaporkan di `CompressionResult.skipped`). Terdeteksi lewat `lstat` (symlink) dan `st_reparse_tag` (symlink/mount point Windows). Akar sumber yang berupa tautan ditolak. Scan memakai `os.scandir`, bukan `os.walk`.

**Anti-bom arsip**: batas jumlah entri (default 100.000), total ukuran (2^40), ukuran index (32 MiB), panjang path; semua ukuran yang dideklarasikan divalidasi terhadap header dan ukuran arsip sebelum alokasi/penulisan. `decompress(max_entries=..., max_output_size=...)` dapat memperketatnya.

**Urutan galat**: `Unpacker.feed()` tidak melempar `ArchiveError` tetapi mencatatnya; digest SHA-256 kontainer diperiksa lebih dulu. Data korup selalu dilaporkan sebagai `IntegrityError`; `ArchiveError` (subkelas `ValueError`) hanya untuk arsip yang digestnya valid tetapi isinya berbahaya/cacat.

**Pembersihan & overwrite**: ekstraksi masuk ke `.<nama>.XXXX.part` di sebelah tujuan; bila gagal/dibatalkan (IntegrityError, ValueError, OperationCancelled, OSError) staging dihapus dan tujuan lama tidak tersentuh. Tujuan yang sudah ada → `FileExistsError` kecuali `overwrite=True`; dengan `overwrite=True` tujuan lama **diganti seluruhnya** (tidak digabung), dipindah dulu ke cadangan `.old` dan dipulihkan bila penggantian gagal.

Semantik `output` untuk folder: jika `output` adalah folder yang sudah ada, ia dianggap folder **induk** dan hasil ke `output/<nama>`; selain itu `output` adalah path tujuan persis.

## 4. Cakupan tes (`tests/test_archiver.py`)

- Validasi nama/path: nama legal & ilegal, tercadang, Unicode, aturan index.
- Format: byte arsip persis, urutan UTF-8, folder kosong, determinisme (urutan pembuatan, mtime, nama akar), `archive_size`, berkas berubah saat scan, batas entri.
- Roundtrip RLE/Huffman/LZ77: folder kosong, subfolder kosong bertingkat, berkas kosong, teks, biner, acak, nama UTF-8, banyak entri lintas chunk; progres, benchmark folder, kontainer deterministik.
- Zip Slip: `../evil.txt`, `a/../../evil.txt`, `/etc/passwd`, `C:\evil.txt`, `CON`, `a:b`, dsb., baik pada arsip mentah maupun kontainer dengan **digest valid**; tidak ada efek samping di dalam maupun di luar sandbox. Setiap prefiks arsip yang terpotong ditolak.
- Symlink: symlink berkas/folder, junction Windows, loop tautan, akar berupa tautan, jenis symlink pada arsip buatan (tes memakai tautan sungguhan; di-skip bila OS tidak mengizinkan — pada lingkungan ini seluruhnya berjalan).
- Integritas: flip bit pada arsip folder → `IntegrityError` tanpa sisa; korupsi acak pada ketiga algoritma tidak pernah menghasilkan folder yang salah; kontainer terpotong.
- Pembatalan/kegagalan di tengah kompresi maupun ekstraksi → tidak ada sisa; handle sumber terlepas (folder sumber dapat dihapus).
- `overwrite=False` vs `True`, termasuk kegagalan saat overwrite yang mempertahankan tujuan lama.

## 5. Temuan dan batasan

- Di Windows, `os.rename`/`rmtree` pada folder yang baru ditulis kadang gagal sesaat (`PermissionError`, kemungkinan pemindai berkas). Ditangani dengan percobaan ulang singkat (`_rename`, `_remove_tree`); validasi tidak diubah.
- Izin POSIX, timestamp, dan atribut tidak disimpan (demi determinisme); folder staging di POSIX berizin 0700.
- Tes awal salah mengira `output` yang sudah ada adalah tujuan; semantik "induk" sudah dari Fase 5 dan kini didokumentasikan dan diuji eksplisit.
- Bit `0x01` adalah satu-satunya flag; bit lain tetap ditolak dengan `ValueError`.
