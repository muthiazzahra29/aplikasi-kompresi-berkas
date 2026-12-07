# Aplikasi Kompresi Berkas

Aplikasi desktop (Python + Tkinter) untuk mengompresi dan mendekompresi **berkas maupun folder** secara
*lossless*, dengan tiga algoritma yang ditulis sendiri: **RLE (PackBits)**, **Huffman**, dan **LZ77**.
Setiap hasil dilindungi **SHA-256**, sehingga berkas yang rusak atau diubah terdeteksi saat dibuka.

* Hanya **Python Standard Library** (Python 3.10+), tanpa `pip install`.
* Tidak memakai library kompresi apa pun (`zlib`, `gzip`, `bz2`, `lzma`, `zipfile`, `tarfile`, dan sejenisnya);
  larangan ini dijaga oleh tes otomatis berbasis `ast`.
* Semua algoritma bekerja pada level `bytes`/`bytearray`, sehingga aman untuk teks maupun biner.

## Menjalankan aplikasi

```
python main.py
```

Syarat: Python 3.10 atau lebih baru dengan dukungan Tk (sudah termasuk pada installer Python resmi untuk Windows
dan macOS; pada sebagian distribusi Linux pasang paket `python3-tk`). Di Windows, `main.py` mengaktifkan DPI
awareness agar teks tidak buram pada layar 1080p/HiDPI.

## Fitur

### Tab Kompresi
* Sumber dipilih lewat dua tombol terpisah: **Pilih Berkas** dan **Pilih Folder** (dialog native Tk tidak dapat
  memilih keduanya sekaligus). Path juga boleh diketik atau ditempel.
* Algoritma: RLE (`.rle`), Huffman (`.huff`), atau LZ77 (`.kres`). Nama berkas tujuan disarankan otomatis
  (`<nama sumber>.<ekstensi>` di sebelah sumber) dan ikut berubah saat algoritma diganti, kecuali Anda sudah
  mengubahnya sendiri.
* Opsi **Timpa jika sudah ada (overwrite)**. Tanpa opsi ini, tujuan yang sudah ada tidak pernah disentuh.
* Untuk folder: kebijakan symlink/junction **Tolak** (default; proses berhenti dengan pesan jelas) atau
  **Lewati** (diabaikan dan dilaporkan). Symlink tidak pernah diikuti.
* Ringkasan hasil: ukuran asli, ukuran terkompresi, rasio dan penghematan, waktu proses, SHA-256, jumlah chunk,
  jumlah *stored chunk*, dan daftar item yang dilewati bila ada.

### Tab Dekompresi
* Pilih berkas `.rle` / `.huff` / `.kres`. Aplikasi membaca dan memvalidasi **hanya header** (puluhan byte) untuk
  menampilkan pratinjau: algoritma, jenis isi (berkas/folder), nama asli, ukuran asli, jumlah chunk, dan lokasi
  hasil. Berkas yang bukan kontainer yang sah ditampilkan sebagai pesan, tanpa membaca isinya.
* Pilih folder tujuan (default: folder yang sama dengan berkas kompresi). Hasil ditulis ke
  `<folder tujuan>/<nama asli>`, baik untuk berkas maupun folder.
* Opsi **Timpa jika sudah ada**. Folder hasil yang ditimpa diganti seluruhnya (tidak digabung), dan tujuan lama
  dipulihkan bila penggantian gagal.
* Ringkasan hasil: lokasi, status verifikasi SHA-256, ukuran pulih, waktu proses.

### Tab Benchmark
* Pilih berkas atau folder uji; ketiga algoritma dijalankan (kompres lalu dekompres) dan dibandingkan dalam tabel:
  Algoritma, Ukuran Asli, Ukuran Hasil, Rasio (%), Waktu Kompres, Waktu Dekompres, Status Lossless.
* Karena data dimuat penuh ke memori, sumber di atas **25 MB** meminta konfirmasi lebih dulu. Ukuran folder
  dipindai di thread pekerja (tidak membekukan jendela).

### Perilaku umum
* **Thread pekerja**: `compress()`, `decompress()`, dan `benchmark()` tidak pernah berjalan di thread Tk. Pekerja
  hanya menaruh pesan ke `queue.Queue`; thread utama mengambilnya lewat `root.after(...)` dan menjadi satu-satunya
  yang menyentuh widget.
* **Batal**: tombol Batal mengaktifkan `threading.Event`; proses berhenti pada batas chunk dan berkas/folder
  sementara dibersihkan. Selama proses berjalan, seluruh tombol aksi dinonaktifkan sehingga tidak ada dua operasi
  sekaligus.
* **Menutup jendela saat proses berjalan**: aplikasi meminta konfirmasi, membatalkan proses, menunggu pekerja
  berhenti (maksimum 10 detik), menghentikan polling, lalu keluar tanpa galat Tcl.
* **Pesan error berbahasa Indonesia, tanpa traceback**: `IntegrityError` (berkas korup / SHA-256 gagal),
  `ArchiveError` dan `ValueError` (format tidak valid atau tidak aman), `FileExistsError` (disarankan mengaktifkan
  overwrite), `PermissionError` (akses ditolak atau berkas sedang dipakai aplikasi lain), dan pembatalan.

## Struktur proyek

```
main.py                 Titik masuk: DPI awareness (Windows) lalu menjalankan GUI
algorithms/
  rle.py                RLE byte-level format PackBits
  huffman.py            Huffman kanonik (heap) dengan header ringkas
  lz77.py               LZ77 jendela 4 KB, hash chain, encoding flag-bit
core/
  container.py          Format kontainer KRES (.rle/.huff/.kres) + SHA-256, IntegrityError
  archiver.py           Arsip folder biner (KARC), validasi path, ekstraksi aman
  compressor.py         API publik: compress(), decompress(), benchmark()
gui/
  app.py                Jendela utama: notebook, progres, siklus hidup pekerja, penutupan
  tabs.py               Tab Kompresi, Dekompresi, dan Benchmark (widget + isian)
  widgets.py            ResultPanel dan pembungkus dialog (dapat diganti saat pengujian)
  worker.py             TaskRunner: thread pekerja + queue (tanpa Tk)
  tasks.py              Permintaan, validasi, eksekusi tugas, pratinjau header (tanpa Tk)
  formatting.py         Format ukuran/rasio/durasi, ringkasan hasil, pemetaan error (tanpa Tk)
tests/                  Tes unittest (algoritma, kontainer, arsip, roundtrip, GUI, larangan import)
docs/                   Catatan progres per fase
```

Logika GUI sengaja dipisahkan dari widget (`formatting`, `tasks`, `worker` tidak mengimpor Tk) sehingga dapat
diuji tanpa display.

## Algoritma

| Algoritma | Ekstensi | Ringkasan |
|---|---|---|
| RLE | `.rle` | PackBits: header `0..127` = literal `h+1` byte, `129..255` = run `257-h` kali; cocok untuk data berulang. Kasus terburuk hanya menambah sekitar 0,8%. |
| Huffman | `.huff` | Panjang kode dari heap, kode kanonik, header ringkas (mode sparse/bitmap/dense), padding bit akhir divalidasi. |
| LZ77 | `.kres` | Jendela 4096 byte, panjang match 3..18, hash chain dengan batas kandidat, satu byte flag per 8 token; mendukung match yang tumpang tindih. |

Setiap chunk (default 64 KiB) dikompres sendiri; bila hasilnya tidak lebih kecil, chunk disimpan apa adanya
(*stored*), jadi ekspansi data yang tidak dapat dikompres hanya sebesar header chunk.

## Format kontainer KRES (versi 1, big-endian)

```
HEADER
  magic          4 byte   "KRES"
  versi          1 byte   1
  algoritma      1 byte   1 = RLE, 2 = Huffman, 3 = LZ77
  flag           1 byte   0x01 = data asli adalah arsip folder; bit lain harus 0
  ukuran chunk   4 byte   1 .. 1 MiB
  ukuran asli    8 byte   0 .. 2^40
  panjang nama   2 byte   n (0..1024)
  nama           n byte   UTF-8, nama berkas/folder tanpa ekstensi
  panjang ekst.  1 byte   e (0..255)
  ekstensi       e byte   UTF-8, kosong atau berbentuk ".xyz"
  cek header     4 byte   4 byte pertama SHA-256 dari header di atas
CHUNK x ceil(ukuran asli / ukuran chunk)
  mode           1 byte   0 = stored, 1 = terkompresi
  panjang        4 byte   panjang payload
  payload        ...
DIGEST
  sha256         32 byte  SHA-256 dari seluruh data asli
```

* Struktur yang rusak (magic, versi, header, framing chunk, berkas terpotong, data sisa) menghasilkan `ValueError`.
* Isi yang rusak atau digest yang tidak cocok menghasilkan `IntegrityError`.
* Ukuran dan struktur divalidasi **sebelum** alokasi (perlindungan terhadap *decompression bomb*).
* Keluaran bersifat deterministik: masukan yang sama selalu menghasilkan byte yang sama.
* Berkas keluaran ditulis atomik (berkas sementara lalu `os.replace`); bila gagal atau dibatalkan, tidak ada sisa.

## Format arsip folder KARC (versi 1, big-endian)

Untuk sumber berupa folder, isinya diarsipkan lebih dulu menjadi satu aliran byte, lalu aliran itu dikompres ke
kontainer KRES dengan flag `0x01`. Tidak memakai `tar`/`zip`.

```
HEADER (21 byte)
  magic          4 byte   "KARC"
  versi          1 byte   1
  jumlah entri   4 byte
  ukuran index   4 byte
  ukuran data    8 byte   jumlah ukuran semua berkas
INDEX  (satu rekaman per entri)
  jenis          1 byte   1 = berkas, 2 = folder
  ukuran         8 byte   ukuran isi (folder harus 0)
  panjang path   2 byte   1..1024
  path           ...      UTF-8, relatif, pemisah "/"
DATA
  isi semua berkas berurutan sesuai index
```

* Entri diurutkan ketat menurut byte UTF-8 path; setiap folder (termasuk yang kosong) punya entri eksplisit.
  Waktu dan izin tidak disimpan, sehingga hasilnya deterministik.
* Keamanan saat ekstraksi (anti *Zip Slip*): path absolut, huruf drive, `.`/`..`, karakter kontrol, karakter
  ilegal Windows (`< > : " | ? *`), akhiran spasi/titik, nama tercadang (CON, PRN, AUX, NUL, COM1-9, LPT1-9),
  duplikat, dan bentrokan huruf besar/kecil atau Unicode ditolak. Seluruh index divalidasi sebelum ada yang
  ditulis; ekstraksi masuk ke folder staging dengan pembuatan berkas eksklusif, setiap target diperiksa
  `realpath` harus berada di dalam staging, dan staging baru di-rename ke tujuan bila semuanya sukses.
* Batas anti *archive bomb*: jumlah entri (100.000), ukuran total (2^40), ukuran index (32 MiB), dan
  kesesuaian ukuran yang dideklarasikan dengan ukuran sebenarnya.
* Symlink dan junction tidak pernah diikuti saat pengarsipan (ditolak atau dilewati secara eksplisit).
* Izin POSIX, waktu modifikasi, dan atribut tidak dipertahankan.

## Menggunakan API dari Python

```python
from core import compressor

hasil = compressor.compress("laporan.txt", "huffman", output="laporan.txt.huff")
print(hasil.original_size, hasil.compressed_size, hasil.sha256)

compressor.decompress("laporan.txt.huff", output="folder_tujuan")   # folder yang sudah ada
compressor.compress("folder_proyek", "lz77", output="proyek.kres", symlinks="skip")
for r in compressor.benchmark("laporan.txt"):
    print(r.algorithm.name, r.compressed_size, r.lossless)
```

## Menjalankan pengujian

```
python -m unittest discover -s tests -t . -v
```

Cakupan: algoritma (roundtrip, kasus tepi, data korup), kontainer (header, chunk, integritas, anti-bomb), arsip
folder (Zip Slip, symlink, batas, determinisme, pembersihan), API roundtrip/pembatalan, logika GUI (format,
pesan error, pratinjau header), pekerja latar belakang, serta smoke test dan alur lengkap jendela Tk tanpa
`mainloop()`. Tes GUI otomatis dilewati bila Tk tidak dapat diinisialisasi (mis. lingkungan tanpa display).
`tests/test_forbidden_imports.py` memindai seluruh `.py` proyek (termasuk `gui/`, `main.py`, dan `tests/`) dan
harus selalu lulus.

## Batasan

* Kompresi dan dekompresi ditulis dengan Python murni, sehingga lebih lambat daripada library berbasis C;
  LZ77 dan Huffman pada data puluhan megabita dapat memakan waktu beberapa menit.
* Benchmark memuat seluruh data ke memori.
* Ukuran asli maksimum yang didukung kontainer adalah 2^40 byte.
* Bila jendela ditutup saat proses berjalan dan pekerja tidak berhenti dalam 10 detik, aplikasi tetap keluar;
  berkas sementara `.part` pada tujuan dapat tertinggal dan aman dihapus.
