# Panduan singkat (Bahasa Indonesia)

## Cara paling singkat

1. Ikuti Langkah 1–5 untuk memasang TAB dan menaruh salinan buku di folder `books`. Ikuti petunjuk installer
   jika komputer meminta Python. Anda cukup menyalin perintah di panduan ini.
2. Di jendela TAB, ketik `tab auto "Nama Buku.pdf"` dengan nama berkas Anda. Di macOS atau Linux, gunakan
   `./tab auto "Nama Buku.pdf"` dari folder TAB.
3. Baca rencananya, lalu konfirmasi. Jika halaman buku berupa foto, siapkan OCR agar TAB bisa membaca
   tulisannya. [Cara memasang OCR](../INSTALL.md#optional-local-ocr-and-layout-tools)
4. Setelah pemeriksaan lulus, ketik `tab open` untuk melihat hasil. Jika ada temuan, baca dengan `tab review`,
   selesaikan yang diminta, lalu jalankan kembali perintah otomatis yang sama.

Langkah 6–8 menjelaskan cara menjalankan setiap tahap secara terpisah.

Panduan ini untuk Anda yang **belum pernah memakai terminal atau alat AI**. Ikuti langkahnya berurutan. Panduan
lengkap bergambar (bahasa Inggris): [GETTING_STARTED.md](../GETTING_STARTED.md). Gambar di bawah adalah tangkapan
layar asli.

## Yang Anda perlukan

- Komputer Windows 10/11, macOS, atau Linux, dan internet.
- Akun AI, misalnya langganan **ChatGPT Plus** atau **Claude Pro**. Tidak berlangganan? Lihat pilihan gratis di
  [AI_TOOLS.md](../AI_TOOLS.md) (OpenCode, atau Ollama yang berjalan di komputer Anda sendiri).
- File buku Anda: **PDF, EPUB, DOCX, HTML, Markdown, atau TXT**.

**Terminal** adalah jendela untuk mengetik perintah. Di Windows: tekan tombol **Windows**, ketik `PowerShell`, tekan
**Enter**. Salin perintah dari panduan ini (**Ctrl + C**), tempel di terminal (**Ctrl + V** atau klik kanan), lalu
tekan **Enter**.

## Langkah 1 — Pasang alat AI

| Anda punya… | Tempel perintah ini di PowerShell | Lalu masuk (login) dengan mengetik |
|---|---|---|
| ChatGPT Plus/Pro | `powershell -ExecutionPolicy ByPass -c "irm https://chatgpt.com/codex/install.ps1 \| iex"` | `codex` → pilih **Sign in with ChatGPT** |
| Claude Pro/Max | `irm https://claude.ai/install.ps1 \| iex` | `claude` → ikuti petunjuk di browser |

Setelah berhasil masuk, tutup alat AI-nya (ketik `/exit`). Buka terminal **baru** dan periksa, misalnya
`codex --version`. Kalau muncul nomor versi, berarti berhasil:

![Setiap alat AI menjawab dengan nomor versinya](../images/00-tool-versions.png)

## Langkah 2 — Pasang Translate Any Book

1. Pasang **Python** dari <https://www.python.org/downloads/> jika `py --version` belum menunjukkan 3.10 atau lebih
   baru (centang **"Add python.exe to PATH"** jika ada).
2. Buka <https://github.com/Halo1211/Translate-Any-Book> → tombol hijau **Code** → **Download ZIP**. Klik kanan
   file ZIP → **Extract All…**, lalu pindahkan foldernya ke tempat yang mudah dicari, misalnya `C:\Books`.
3. Di folder itu, **klik dua kali `install.bat`**. Jika muncul kotak biru "Windows protected your PC", klik
   **More info → Run anyway**.

![Pemasang menemukan Python, memasang TAB, lalu memeriksa komputer](../images/00-install.png)

## Langkah 3 — Buka jendela TAB

Di folder TAB, **klik dua kali `Open-TAB.cmd`**. Semua perintah `tab …` diketik di jendela ini:

![Jendela TAB siap menerima perintah](../images/00-open-tab.png)

Ketik `tab doctor` untuk memeriksa komputer: alat AI yang Anda pasang harus bertuliskan **found**.

## Langkah 4 — Pilih AI dan bahasa

Installer menawarkan menu setup. Jika tadi dilewati, ketik `tab setup --menu` di jendela TAB. Untuk setiap
peran, pilih nomor alat dan modelnya. Isi penerjemah dan pemeriksa terjemahan. Pemeriksa gambar dan editor
tata letak bersifat opsional. Bahasa Indonesia adalah pilihan awal. Ketik `en` untuk Inggris, `es` untuk
Spanyol, atau `ja` untuk Jepang. Atur OCR dan folder hasil dari menu yang sama, lalu pilih **Review and save**
dan konfirmasi. TAB meminta izin sebelum mengaktifkan pengiriman isi dokumen ke layanan online.

Gunakan `tab setup --easy` untuk panduan singkat satu alat, atau `tab setup` untuk pengaturan lanjutan.

Jalankan `tab plan "Buku.pdf"` untuk melihat apakah ada halaman yang perlu OCR, yaitu pembacaan teks
dari gambar. Untuk PDF scan atau campuran, pasang mesin OCR lokal beserta model dan dependensinya sesuai
panduan instalasi, kemudian pilih lewat `tab setup --ocr-engine rapidocr` atau mesin lokal yang sudah
dipasang. Jalankan `tab doctor` untuk memeriksa ketersediaannya. Saat `tab auto` dijalankan, TAB membaca
halaman scan sebelum membuat job. Jika ada halaman yang belum terbaca, perbaiki penyebab yang dilaporkan
dan ulangi perintah. PDF dengan teks yang bisa disalin dapat langsung diterjemahkan. Pemeriksaan tata
letak dan potongan gambar dilakukan saat ekspor. [Panduan OCR lokal](../INSTALL.md#optional-local-ocr-and-layout-tools)

Untuk mulai, pilih dua model. Penerjemah menulis hasilnya dan reviewer memeriksa makna, angka, serta bagian yang
terlewat. Jalankan `tab models` untuk melihat nama model yang tersedia. Jika buku banyak gambar, tambahkan
pemeriksa crop. Jika susunan catatannya rumit, tambahkan editor layout.
[Contoh lengkap dengan nama model](../MODEL_ROUTING.md#choose-models-by-role)

Setelah setup, jalankan `tab auto "Nama Buku.pdf"` untuk merencanakan, menerjemahkan, mengekspor, dan memeriksa cakupan.
Untuk PDF hasil pindai, pasang model lokal terlebih dahulu, lalu tambahkan `--ocr-engine rapidocr --doclayout`
saat menjalankan `tab setup`. OCR membaca halaman pindai sebelum terjemahan. DocLayout membantu menentukan
area potongan gambar saat ekspor. [Pemasangan model lokal](../INSTALL.md#optional-local-ocr-and-layout-tools)

Ketik `tab setup` dan jawab pertanyaannya. **Tekan Enter untuk memakai jawaban yang disarankan.** Bahasa tujuan
bawaan adalah Bahasa Indonesia. Untuk memakai AI online, TAB harus mengirim potongan buku Anda ke perusahaan AI
tersebut; TAB hanya melakukannya setelah Anda menjawab `y`.

## Langkah 5 — Letakkan buku di folder `books`

Di dalam folder TAB ada folder **`books`**. **Salin file buku Anda ke sana** (ketik `tab open books` untuk
membukanya). Lalu minta rencana kerja — gratis, tanpa AI, tidak ada yang dikirim:

```
tab plan "Buku Saya.pdf"
```

![Rencana: ukuran buku dan perkiraan jumlah permintaan ke AI](../images/03-plan.png)

## Langkah 6 — Biarkan AI ketua mempelajari buku Anda

Setiap buku berbeda. Sebelum menerjemahkan, minta AI ketua membaca contoh isi buku Anda:

```
tab analyze "Buku Saya.pdf"
```

TAB mengusulkan jenis buku, aturan gaya bahasa, istilah penting beserta terjemahan yang **selalu** dipakai, dan
nama/singkatan yang tidak diterjemahkan. **Baca dulu**; jika ada istilah yang salah, ubah di file `profile.yaml`
yang ditunjukkan TAB (buka dengan Notepad). Jika sudah cocok:

```
tab analyze "Buku Saya.pdf" --approve
```

**TAB juga belajar:** jika pemeriksa menemukan istilah yang salah dan perbaikannya lolos, istilah yang benar dipakai
untuk sisa buku. Lihat dengan `tab lessons`; konfirmasi agar dipakai juga di buku berikutnya:
`tab lessons --confirm "istilah"`.

## Langkah 7 — Coba sedikit dulu, lalu seluruh buku

```
tab start "Buku Saya.pdf" --limit 3
tab status
```

Jika hasilnya bagus, terjemahkan seluruh buku dengan `tab start "Buku Saya.pdf"`. Anda boleh berhenti kapan saja
(tutup jendela atau **Ctrl + C**); lanjutkan nanti dengan `tab resume`. Tidak ada yang hilang.

## Langkah 8 — Ambil hasilnya

```
tab export --format docx,pdf
tab open
```

`tab open` membuka folder hasil terjemahan. Letaknya di dalam folder TAB: **`workspace\output\<judul buku>`**. File
Word, PDF, dan lainnya ada di subfolder **`formats`**:

![Folder hasil: file Word, PDF, EPUB, dan HTML di folder formats](../images/12-output-folder.png)

Contoh halaman PDF hasil terjemahan (gambar tetap di samping teksnya, keterangannya ikut diterjemahkan):

![Halaman PDF hasil terjemahan](../images/10-result-pdf.png)

Terakhir, `tab coverage` memastikan tidak ada kalimat yang hilang (Extraction 100% dan Translation 100%).

## Jika ada masalah

Jika rencana menandai halaman hasil pindai, pasang model OCR lokal. TAB dapat memakai MinerU, DeepSeek-OCR-2
melalui Ollama, atau RapidOCR. Periksa angka dan halaman yang ditandai untuk ditinjau.
[Panduan pemasangan OCR](../INSTALL.md#optional-local-ocr-and-layout-tools)

Setelah ekspor, jalankan `tab audit-book` dan `tab coverage` untuk melihat laporan kelengkapan. Gunakan
`tab upgrade` untuk memperbarui ekstraksi sambil memakai ulang terjemahan yang cocok. Jalankan `tab polish`
untuk memeriksa kelancaran bahasa atau `tab corpus-run` untuk memproses satu folder buku.

- TAB berhenti dan meminta keputusan Anda → `tab review` (lihat masalahnya), lalu `tab retry` (coba lagi) atau
  setujui sendiri dengan perintah yang ditampilkan.
- Pesan yang tidak dimengerti → cari di [TROUBLESHOOTING.md](../TROUBLESHOOTING.md) (Ctrl + F).
- Setiap pengaturan bisa dijelaskan dalam Bahasa Indonesia: `tab config explain export.formats --language id`.

## Biarkan AI Anda yang mengerjakan

Buka alat AI Anda di folder TAB (di jendela TAB ketik `codex` atau `claude`), lalu tempel:

> Tolong bantu saya menerjemahkan buku dengan Translate Any Book. Baca `docs/AI_RUNBOOK.md` dulu. Buku saya ada di
> folder `books`: `Buku Saya.pdf`. Jelaskan dengan bahasa sederhana, dan tanyakan dulu sebelum mengirim isi buku
> saya ke AI online.
