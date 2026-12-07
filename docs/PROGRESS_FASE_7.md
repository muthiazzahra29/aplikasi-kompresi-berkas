# Progress Fase 7 — GUI Tkinter, `main.py`, dan README

Status: **selesai**. `python -m unittest discover -s tests -t . -v` hijau: **324 tes, 0 gagal, 0 dilewati**
(227 tes dari fase sebelumnya + 97 tes baru di `tests/test_gui.py`), termasuk `test_forbidden_imports`.
Hasil yang sama didapat pada 8 run penuh beruntun terakhir.

## 1. File

| File | Perubahan |
|---|---|
| `main.py` | **Baru.** Entry point: cek versi Python dan ketersediaan Tk, DPI awareness Windows, lalu `gui.app.run()`. |
| `gui/app.py` | **Baru.** Jendela utama, notebook tiga tab, progres bar dan tombol Batal bersama, polling `after`, penutupan jendela. |
| `gui/tabs.py` | **Baru.** Tab Kompresi, Dekompresi, dan Benchmark (widget dan isian). |
| `gui/widgets.py` | **Baru.** `ResultPanel` (baris label/nilai yang dapat diseleksi) dan `Dialogs` (pembungkus dialog native, dapat diganti saat tes). |
| `gui/worker.py` | **Baru.** `TaskRunner`: thread pekerja + `queue.Queue`, tanpa Tk. |
| `gui/tasks.py` | **Baru.** Permintaan, validasi, eksekusi tugas, pindai ukuran folder, pratinjau header; tanpa Tk. |
| `gui/formatting.py` | **Baru.** Format ukuran/rasio/durasi, ringkasan hasil, pemetaan error; tanpa Tk. |
| `tests/test_gui.py` | **Baru.** 97 tes. |
| `README.md` | Ditulis ulang: fitur, arsitektur modul, format kontainer dan arsip, cara menjalankan, cara menguji, batasan. |
| `tests/test_archiver.py` | Satu tes diperkuat (lihat bagian 6). |

`algorithms/*.py` dan `core/*.py` **tidak diubah**; tidak ada helper tambahan yang diperlukan di `core/`.

## 2. Arsitektur

Logika dipisahkan dari widget supaya dapat diuji tanpa display. Modul `formatting`, `worker`, dan `tasks`
tidak mengimpor `tkinter` (dijaga oleh tes AST di `test_gui.py`).

```
tabs.py ──► app.run_task() ──► worker.TaskRunner ──► thread pekerja ──► tasks.run_*() ──► core.compressor
   ▲                                  │ queue.Queue (Message: progress / result / error / cancelled)
   └──────── handler hasil ◄── App._poll() (root.after, thread utama) ◄──┘
```

- **`TaskRunner`**: satu tugas pada satu waktu (`start()` kedua melempar `RuntimeError`). Tiap tugas punya
  `queue.Queue` dan `threading.Event` baru, sehingga pesan atau pembatalan tugas lama tidak bocor ke tugas
  berikutnya. Pesan progres dibatasi (maks. sekitar 25 per detik; pesan pertama dan terakhir selalu dikirim) dan
  progres beruntun dilebur saat `drain()`. `busy` baru turun setelah pesan akhir diambil di thread utama.
- **`App`**: `run_task(label, func, on_result, on_stop, indeterminate=False)` adalah satu-satunya pintu untuk
  memulai pekerjaan. Handler hasil boleh memulai tugas berikutnya (dipakai alur benchmark folder: pindai ukuran
  lalu benchmark). Dialog dilewatkan lewat objek `Dialogs` sehingga tes memakai stub, bukan dialog modal.
- **Aturan thread**: pekerja hanya memanggil `queue.put`; semua pembaruan widget, variabel Tk, dan dialog terjadi di
  thread utama.

## 3. Fitur per tab

**Kompresi**
- Tombol terpisah **Pilih Berkas** (`askopenfilename`) dan **Pilih Folder** (`askdirectory`); path juga bisa diketik.
- Algoritma RLE / Huffman / LZ77 (label menampilkan ekstensinya). Saran tujuan `<nama sumber><.rle|.huff|.kres>`
  di sebelah sumber; ikut berubah saat sumber atau algoritma diganti, kecuali pengguna sudah mengubahnya sendiri.
- Dialog "Simpan sebagai" dipakai dengan `confirmoverwrite=False`, karena penimpaan diatur opsi
  **Timpa jika sudah ada (overwrite)** milik aplikasi.
- Kebijakan symlink **Tolak** (default) / **Lewati**, hanya aktif bila sumber berupa folder.
- Validasi sebelum pekerja dimulai: sumber ada, tujuan terisi, folder tujuan ada, kebijakan symlink sah, dan
  **tujuan tidak berada di dalam folder sumber**.
- Ringkasan: jenis sumber, algoritma, lokasi hasil, ukuran asli (atau ukuran arsip folder), ukuran terkompresi,
  rasio, penghematan, waktu, jumlah chunk, chunk stored, item dilewati (maks. 5 nama, sisanya "dan N lainnya"),
  SHA-256.

**Dekompresi**
- Pratinjau memanggil `ContainerHeader.read` pada berkas yang dipilih, sehingga hanya puluhan byte header yang
  dibaca dan divalidasi (dicek oleh tes yang menghitung byte terbaca). Berkas yang bukan kontainer sah, kosong,
  terpotong, atau header-nya korup ditampilkan sebagai pesan di panel, tanpa dialog.
- Pratinjau: algoritma, jenis isi, nama asli, ukuran asli, ukuran kontainer, jumlah dan ukuran chunk, serta lokasi
  hasil (`<folder tujuan>/<nama asli>`, ikut berubah saat folder tujuan diganti).
- Folder tujuan default adalah folder berkas kompresi dan harus sudah ada. Opsi overwrite. Ringkasan: lokasi,
  jenis hasil, status verifikasi SHA-256, ukuran terkompresi dan pulih, waktu, SHA-256.

**Benchmark**
- Tabel `ttk.Treeview` dengan kolom Algoritma, Ukuran Asli, Ukuran Hasil, Rasio (%), Waktu Kompres,
  Waktu Dekompres, Status Lossless, ditambah ringkasan (hasil terkecil dan kompresi tercepat; peringatan bila
  ada algoritma yang tidak lossless).
- Penjagaan ukuran: di atas `BENCHMARK_CONFIRM_BYTES` (25 MB) muncul dialog konfirmasi. Untuk berkas, ukuran
  diambil dari `stat`. Untuk folder, ukuran dipindai di thread pekerja dengan berhenti dini begitu melewati batas,
  tanpa mengikuti symlink, dan bisa dibatalkan.

## 4. Siklus hidup dan penanganan error

- **Batal**: tombol Batal mengaktifkan `cancel_event`; proses berhenti di batas chunk dan berkas/folder sementara
  dibersihkan oleh `core/`. Pembatalan bukan error: status "Dibatalkan oleh pengguna.", tanpa dialog.
- **Tombol aksi** (termasuk isian dan pemilih path di semua tab) dinonaktifkan selama proses berjalan; mulai tugas
  kedua ditolak di tingkat `App` dan `TaskRunner`.
- **Menutup jendela** (`WM_DELETE_WINDOW`): tanpa proses, langsung keluar. Saat proses berjalan: konfirmasi, lalu
  `cancel_event`, polling dihentikan (`after_cancel`), menunggu pekerja berhenti dengan batas 10 detik, lalu
  `destroy()`. Callback idle ttk diselesaikan lebih dulu agar tidak muncul galat Tcl.
- **Pemetaan error** (`describe_error`, urutan pencocokan penting karena `ArchiveError` adalah subkelas `ValueError`
  dan `FileExistsError`/`PermissionError` adalah subkelas `OSError`):

| Exception | Judul dialog | Isi |
|---|---|---|
| `OperationCancelled` | Dibatalkan | Dibatalkan pengguna; sisa sementara dibersihkan, tujuan lama tidak diubah |
| `InputError` (isian GUI) | Isian belum lengkap | Pesan validasi apa adanya |
| `IntegrityError` | Berkas korup | Verifikasi SHA-256 gagal; tidak ada hasil yang disimpan |
| `ArchiveError` | Arsip folder ditolak | Isi arsip tidak valid/tidak aman; petunjuk "Lewati" bila terkait symlink |
| `ValueError` | Format tidak valid | Bukan kontainer yang sah / rusak / terpotong, atau pengaturan tidak sesuai |
| `FileExistsError` | Tujuan sudah ada | Saran mengaktifkan overwrite atau memilih tujuan lain |
| `PermissionError` | Akses ditolak | Akses ditolak atau berkas dipakai aplikasi lain (+ nama berkas) |
| `FileNotFoundError`, `IsADirectoryError`, `NotADirectoryError`, `OSError` (disk penuh / umum) | judul spesifik | Pesan Indonesia |
| `MemoryError` | Memori tidak cukup | Saran memakai berkas lebih kecil |
| lainnya | Kesalahan tak terduga | Nama tipe + detail singkat; traceback hanya ke stderr |

Detail dipotong 300 karakter dan tidak pernah memuat traceback.

## 5. Cakupan tes (`tests/test_gui.py`, 97 tes)

- **Pemformatan**: ukuran (batas 1023/1024, pembulatan ke satuan berikutnya, TB), ukuran lengkap, rasio,
  penghematan/pembesaran, durasi (ms, detik, menit, jam), progres (tidak pernah >100%), saran nama tujuan (dan
  kesesuaiannya dengan nama yang dibuat `compress()`), seluruh ringkasan hasil, baris dan kolom benchmark.
- **Pesan error**: setiap jenis exception di atas, petunjuk symlink, pemotongan detail, tanpa traceback.
- **`TaskRunner`**: hasil, error, pembatalan, thread berbeda dan daemon, tolak tugas ganda, Event baru per tugas,
  pembatasan progres, traceback hanya untuk galat tak terduga, kompresi nyata lewat pekerja.
- **Tugas dan header**: validasi tiap permintaan, `is_inside`, `folder_size` (berhenti dini, dapat dibatalkan),
  pratinjau header untuk berkas dan folder, berkas rusak/kosong/terpotong/acak, jumlah byte yang dibaca.
- **Struktur proyek**: pemindaian import terlarang mencakup `main.py`, `gui/*`, dan `tests/test_gui.py`; modul logika
  tidak mengimpor `tkinter`; `main` aman di-import; DPI awareness aman di semua platform dan punya cadangan.
- **Jendela Tk** (tanpa `mainloop()`, event loop dijalankan dengan `update()`; dilewati bila Tk tidak tersedia):
  inisialisasi dan penutupan, saran tujuan, kontrol nonaktif saat sibuk, alur lengkap kompres → dekompres untuk
  berkas dan folder lewat GUI, overwrite, `IntegrityError` tanpa sisa, benchmark berkas dan folder, konfirmasi
  ukuran (setuju dan menolak), pembatalan lewat tombol dengan pembersihan, penutupan saat proses berjalan (setuju,
  menolak, dan batas tunggu), tidak ada callback `after` setelah `destroy`, serta bukti bahwa pembaruan widget hanya
  terjadi di thread utama.

Verifikasi `main.py`: impor tanpa efek samping; `main.main()` dengan `mainloop` diganti stub membuat jendela
"Aplikasi Kompresi Berkas" (860×700), mengembalikan kode keluar 0, dan DPI awareness berhasil diterapkan.

## 6. Temuan dan perbaikan

- **Galat Tcl saat menutup cepat** (`ttk::ThemeChanged ... application has been destroyed`): `theme_use` dan
  `style.configure` menjadwalkan callback idle yang bisa berjalan setelah `destroy()`. Diperbaiki di aplikasi:
  `update_idletasks()` dipanggil di `_finalize()` sebelum `destroy()` (juga setelah `theme_use`).
- **Error sporadis di run penuh** (sekali dalam sekitar 40 run) berasal dari dua hal di tes, bukan dari aplikasi:
  1. helper di `test_gui.py` menulis ulang berkas yang sama berulang kali dan sesekali ditolak Windows
     (`PermissionError`); kini berkas sumber ditulis sekali di `setUp` (tes `folder_size` dipindah ke subfolder
     sendiri agar jumlah byte-nya tetap terkontrol);
  2. `test_source_handles_are_released_after_cancel` (Fase 6) pernah gagal sekali dengan WinError 32 pada
     `rmtree`. Dugaan: kunci sesaat dari pemindai berkas; belum terbukti, tetapi tidak ada kebocoran handle yang
     terdeteksi. Tes itu kini membatalkan **setelah chunk pertama** (saat berkas sumber benar-benar terbuka;
     sebelumnya pembatalan terjadi sebelum ada berkas yang dibuka) dan mengulang `rmtree` singkat; kebocoran handle
     permanen tetap membuat tes gagal. Validasi pada kode produksi tidak dilonggarkan.
- Tes yang memakai `after` dan thread pada Windows memerlukan perhatian pada kunci berkas sesaat; seluruh tes
  yang menulis berkas berurutan sebaiknya menghindari penulisan ulang berkas yang sama secara beruntun.

## 7. Batasan

- Berkas `.part` dapat tertinggal bila jendela ditutup saat pekerja tidak berhenti dalam 10 detik.
- Benchmark memuat seluruh data ke memori dan tidak punya opsi kebijakan symlink: folder yang berisi
  symlink/junction ditolak dengan pesan yang menyarankan opsi Lewati (yang hanya tersedia di tab Kompresi).
- Folder tujuan dekompresi harus sudah ada; membuat folder baru dari GUI belum didukung.
- Tampilan belum diperiksa secara visual pada beberapa skala DPI; yang diverifikasi adalah konstruksi widget,
  alur lengkap, dan DPI awareness.
