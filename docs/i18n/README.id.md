<!-- Banner: uncomment when docs/img/banner.png is added (see docs/img/README.md).
<p align="center"><img src="../img/banner.png" alt="VCFG" width="800"></p>
-->

<h1 align="center">VCFG</h1>

<p align="center"><b>Frame generation untuk game PS4: dari 30 fps ke 60, sebagai plugin GoldHEN.</b></p>

<div align="center">

[English](../../README.md) ·
[简体中文](README.zh-CN.md) ·
[हिन्दी](README.hi.md) ·
[Español](README.es.md) ·
[العربية](README.ar.md) ·
[Français](README.fr.md) ·
[বাংলা](README.bn.md) ·
[Português (Brasil)](README.pt-BR.md) ·
[Русский](../../README_RU.md) ·
**Bahasa Indonesia**

</div>

<div align="center">

[![Rilis terbaru](https://img.shields.io/github/v/release/Melnikoff07/vcfg)](https://github.com/Melnikoff07/vcfg/releases/latest)
[![Lisensi: MIT](https://img.shields.io/github/license/Melnikoff07/vcfg)](../../LICENSE)
[![Discord](https://img.shields.io/badge/Discord-join-5865F2?logo=discord&logoColor=white)](https://discord.gg/ARjeXpZAk)
[![Beta](https://img.shields.io/badge/beta-on%20Discord-orange?logo=discord&logoColor=white)](https://discord.gg/ARjeXpZAk)
[![Unduhan](https://img.shields.io/github/downloads/Melnikoff07/vcfg/total)](https://github.com/Melnikoff07/vcfg/releases)

</div>

<!-- Sponsor buttons: uncomment when GitHub Sponsors and Buy Me a Coffee are set up; replace <handle>.
<p align="center">
  <a href="https://github.com/sponsors/Melnikoff07"><img src="https://img.shields.io/badge/Sponsor-GitHub-ea4aaa?logo=githubsponsors&logoColor=white" alt="Sponsor on GitHub"></a>
  <a href="https://buymeacoffee.com/<handle>"><img src="https://img.shields.io/badge/Buy%20me%20a%20coffee-FFDD00?logo=buymeacoffee&logoColor=black" alt="Buy me a coffee"></a>
</p>
-->

> [!WARNING]
> VCFG gratis. Tidak ada situs web resmi dan tidak ada versi berbayar. Jangan bayar siapa pun untuk mendapatkannya.
> VCFG masih eksperimental. Risiko ditanggung sendiri. Disarankan untuk main offline dan mode satu pemain.

<!-- FG off / FG on grid: uncomment when docs/img/compare-1..4.jpg are added (see docs/img/README.md).
<table align="center">
  <tr>
    <td align="center"><img src="../img/compare-1.jpg" width="400" alt="FG mati dan FG menyala, contoh 1"><br><sub>CUSAxxxxx — FG mati / FG menyala</sub></td>
    <td align="center"><img src="../img/compare-2.jpg" width="400" alt="FG mati dan FG menyala, contoh 2"><br><sub>CUSAxxxxx — FG mati / FG menyala</sub></td>
  </tr>
  <tr>
    <td align="center"><img src="../img/compare-3.jpg" width="400" alt="FG mati dan FG menyala, contoh 3"><br><sub>CUSAxxxxx — FG mati / FG menyala</sub></td>
    <td align="center"><img src="../img/compare-4.jpg" width="400" alt="FG mati dan FG menyala, contoh 4"><br><sub>CUSAxxxxx — FG mati / FG menyala</sub></td>
  </tr>
</table>
-->

Ini adalah terjemahan. Versi acuannya adalah [README bahasa Inggris](../../README.md). Koreksi sangat diterima.

**Rilis saat ini: [v2.37](https://github.com/Melnikoff07/vcfg/releases/tag/v2.37).** Untuk cara pasang dan pembaruan, baca catatan rilis dari versi yang kamu pasang.

## Apa fungsi VCFG

VCFG menambahkan frame buatan ke game PS4. Game 30 fps ditampilkan pada 60 Hz.

VCFG adalah plugin GoldHEN yang dilengkapi aplikasi. Aplikasi ini memasang plugin dan mengaturnya untuk setiap game.
Kamu bisa menyalakan atau mematikan frame generation (FG) untuk setiap game.

VCFG masih eksperimental. Sebagian game berjalan baik, sebagian menampilkan artefak, dan sebagian crash.

## Yang dibutuhkan

- Konsol PS4: Base (Phat), Slim, atau Pro.
- GoldHEN di konsol, dengan plugin diaktifkan (**GoldHEN → Settings → Plugins**).
- Cara memasang PKG: GoldHEN Package Installer.

## Pemasangan

1. Unduh `VCFG_vX.pkg` dari [Releases](https://github.com/Melnikoff07/vcfg/releases). Pasang dengan GoldHEN Package Installer, misalnya dari `/data/pkg`.
2. Aktifkan **GoldHEN → Settings → Plugins**.
3. Buka **VCFG** dari layar utama. Saat dibuka, aplikasi akan:
   - menyalin plugin ke `/data/GoldHEN/plugins/`;
   - mencadangkan `plugins.ini`;
   - menambahkan game yang didukung ke `plugins.ini`. Plugin kamu yang lain tetap ada.
4. Pilih game di aplikasi:
   - tombol silang menyalakan atau mematikan FG;
   - tombol segitiga membuka pengaturan game;
   - tombol kotak menjalankan game.
5. Jalankan game dan tunggu sekitar 20 detik. Lalu tahan **L3+R3 selama 3 detik** untuk membuka menu di dalam game.

Game bertanda **EXPERIMENTAL** dalam keadaan mati sampai kamu menyalakannya.

Tombol menu bisa diganti di aplikasi: tab **03 OVERLAY**, **Menu hotkey**. Perubahan berlaku saat game dijalankan berikutnya.

Untuk menghapus VCFG, lihat [Mematikan atau menghapus VCFG](#mematikan-atau-menghapus-vcfg).

### Yang ditampilkan menu

- Opsi yang tidak bisa berfungsi dengan pengaturan kamu yang lain akan disembunyikan, baik di menu maupun di aplikasi. Contohnya, **Below 30 FPS** membutuhkan Quality atau Sharp.
- Beberapa opsi menunjukkan apa yang sedang dilakukannya: **ACTIVE**, **READY**, **INERT**, atau **LIMITED**. Bagian atas menu menjelaskan alasannya untuk baris yang dipilih.
- `probe.log` mendapat baris `options effective:` saat mulai, setiap ada perubahan, dan saat suatu status berubah.

## Yang baru di v2.37

- **Dua mesin.** Mesin baru tersedia berdampingan dengan CLASSIC, mesin dari 2.36. `FG PATH` di aplikasi memilih AUTO, NEW, atau CLASSIC untuk setiap game.
- **Force FG** membuat frame generation tetap menyala di game yang aslinya 60 FPS: game berjalan di 30 dan FG menjadikannya 60.
- **Pemulihan setelah crash karena kehabisan memori.** Saat dijalankan berikutnya, game memakai mode memori yang lebih ringan.
- **Pembaruan plugin dari aplikasi.** Plugin hanya dipasang setelah kamu menyetujuinya. Versi sebelumnya bisa dikembalikan.

Untuk memperbarui, pasang **VCFG_v2.37.pkg** dari [halaman rilis](https://github.com/Melnikoff07/vcfg/releases/tag/v2.37), buka VCFG dari layar utama, lalu tutup game sepenuhnya dan jalankan lagi.
Biarkan hanya satu plugin VCFG yang aktif.

FG tetap mati untuk **CUSA10237** dan **CUSA19035**. Saat ini keduanya tidak didukung.

Daftar lengkap perubahan dan batasan ada di catatan rilis. Versi lama: [CHANGELOG.md](../../CHANGELOG.md) (dalam bahasa Inggris).

## Apakah game saya bisa?

Lihat [tabel kompatibilitas](../COMPATIBILITY_PLAYERS.md) (dalam bahasa Inggris). Di sana ada status dan FPS setiap game yang sudah diuji.
[Laporan kompatibilitas lengkap](../COMPATIBILITY.md) (dalam bahasa Inggris) berisi detail dan masalah yang sudah diketahui.

Hasilnya bergantung pada CUSA ID, versi update game, model konsol, dan mode output.

Game kamu tidak ada di daftar? Coba dan beri tahu kami di Discord atau lewat [formulir laporan game](https://github.com/Melnikoff07/vcfg/issues/new?template=game_report.yml).

## Coba versi beta

Versi beta dirilis lebih dulu di [Discord](https://discord.gg/ARjeXpZAk). Gabung untuk mendapatkan build awal dan mengobrol dengan para penguji.

Bagikan hasilmu lewat [formulir laporan game](https://github.com/Melnikoff07/vcfg/issues/new?template=game_report.yml):
nama game atau CUSA ID, konsol, FPS sebelum dan sesudah, serta masalah yang muncul.

## Bantuan dan komunitas

Ajukan pertanyaan dan bagikan hasil uji di [Discord](https://discord.gg/ARjeXpZAk).

## Melaporkan bug

1. Di aplikasi, buka tab **04 PLUGIN** dan tekan segitiga (**DEBUG LOG**) untuk menyalakan log debug.
2. Jalankan game dan buat masalahnya muncul lagi.
3. Kembali ke aplikasi dan tekan lingkaran (**REPORT**) untuk menyimpan laporan. Jika aplikasi menampilkan ID laporan (`ID: #...`), catat. Catat juga **VCFG ID** di bagian atas aplikasi.
4. Buka [formulir laporan bug](https://github.com/Melnikoff07/vcfg/issues/new?template=bug.yml) dan lampirkan `vcfg_report.txt`. File ini ada di flashdisk kamu, atau di `/data/vcfg_report.txt` lewat FTP. Jika bisa, lampirkan juga `/data/bb_probe/probe.log`.

> [!IMPORTANT]
> Jangan memposting PSN ID, nama akun, atau alamat IP di issue.

Isi laporan:

- versi aplikasi, versi firmware, dan versi game;
- `plugins.ini`, pengaturan kamu, dan daftar file plugin;
- ringkasan otomatis untuk setiap game;
- log plugin dari dua kali terakhir game dijalankan.

Ada "kotak hitam" kecil yang selalu menyala. Ia menyimpan 80 baris pertama dan terakhir log setiap kali game dijalankan di `/data/bb_probe/trace-<TITLE>.txt`.
Jadi laporan tetap menunjukkan di mana proses mulai game berhenti, meskipun log debug mati.

## Tanya jawab dan pemecahan masalah

### Game crash saat dijalankan

Matikan VCFG untuk game itu: pilih game di aplikasi dan tekan silang untuk mematikan FG. Lalu jalankan game lagi.

Jika masih crash dengan FG mati, penyebabnya mungkin plugin atau patch lain. Biarkan hanya satu plugin VCFG yang aktif.

Biarkan VCFG mati untuk **CUSA10237** dan **CUSA19035**. Saat ini keduanya tidak didukung.

### Menu di dalam game tidak terbuka

Tunggu sekitar 20 detik setelah game berjalan. Lalu tahan **L3+R3 selama 3 detik**.

Jika kamu mengganti **Menu hotkey** di aplikasi (tab **03 OVERLAY**), pakai tombol pilihanmu. Perubahan berlaku saat game dijalankan berikutnya.

### Aplikasi menampilkan "NEEDS UPDATE"

Plugin di konsol lebih lama daripada aplikasi. Aplikasi memasang dan memperbarui plugin saat dibuka.

Untuk mengulanginya, tekan silang (**INSTALL**) di **04 PLUGIN**. Lalu tutup game sepenuhnya dan jalankan lagi.

### Di mana log-nya?

- Laporan: `/data/vcfg_report.txt`, atau flashdisk kamu.
- Log plugin: `/data/bb_probe/probe.log`.
- Kotak hitam: `/data/bb_probe/trace-<TITLE>.txt`.

Log ini tetap ada di konsol saat kamu mematikan atau menghapus VCFG lewat aplikasi.

### Apakah game 30 fps akan stabil di 60?

VCFG menggandakan frame rate game. Kamu mendapat 60 yang stabil hanya jika game-nya stabil di 30.
Jika game turun ke 25, yang kamu lihat sekitar 50. VCFG tidak menambahkan jumlah frame yang berubah-ubah untuk mengejar 60.

### Apakah bisa dipakai dengan patch 60 fps?

Secara bawaan tidak: jika game sudah berjalan di 60 fps, VCFG biasanya tidak membuat frame.
Untuk tetap memakai FG, nyalakan **Force FG** di menu dalam game. Game lalu dibatasi ke 30 fps dan FG menghasilkan hingga 60. Pemeriksaan keamanan tetap bisa mematikan FG.

### Saya hanya mau penghitung FPS

Mode khusus penghitung FPS belum ada. Ini sudah masuk daftar rencana kami.

Saat kamu mematikan FG untuk suatu game di aplikasi, VCFG tidak dimuat untuk game itu, jadi overlay juga tidak muncul.
Di game yang bisa memakai VCFG, kamu bisa mematikan FG di menu dalam game (**L3+R3**) dan membiarkan overlay menyala.

Untuk penghitung FPS sederhana tanpa frame generation, pakai yang ada di GoldHEN 2.3 atau lebih baru: **Settings → ★ GoldHEN ★ → Game Overlay**. Ini berfungsi tanpa VCFG.

### Ada gambar kabur di sekitar objek yang bergerak cepat

Sedikit kabur di tepi gerakan cepat adalah batasan frame buatan yang sudah diketahui.

Coba mode lain: Quality, Fast, atau Sharp. Jika masih buruk, kirim [laporan](#melaporkan-bug) dan video pendek.

### Overlay menunjukkan FG menyala, tetapi game tidak terasa lebih mulus

Di beberapa game, frame generation berhenti setelah cutscene atau loading, misalnya saat game mengirim lebih banyak pekerjaan per frame daripada yang bisa ditangani VCFG.

Kirim `probe.log` dari sesi itu. Log tersebut menunjukkan mengapa FG berhenti.

### Aplikasi membiarkan VCFG mati untuk game saya

Beberapa game memakai seluruh memori tampilan sebelum VCFG dimuat. Akibatnya frame generation tidak bisa dimulai, dan aplikasi membiarkan VCFG mati untuk melindungi game.

Di [tabel kompatibilitas](../COMPATIBILITY_PLAYERS.md) (dalam bahasa Inggris), game seperti ini punya catatan "FG off (low memory)".

## Mematikan atau menghapus VCFG

Di aplikasi, buka tab **04 PLUGIN**. Tekan kotak (**TURN OFF**), atau tekan R2 dua kali (**WIPE ALL**).

Kedua tombol menghapus:

- file plugin VCFG;
- entri VCFG di `plugins.ini` dan cadangan file itu;
- pengaturan, data adaptasi, dan profil VCFG.

Kedua tombol mempertahankan log di `/data/bb_probe/` dan plugin kamu yang lain.

Perlu laporan untuk dibagikan? Simpan sebelum membersihkan.

Setelah mematikan atau menyalakan VCFG, tutup game sepenuhnya dan jalankan lagi. Aplikasi menampilkan spanduk merah **VCFG IS TURNED OFF** sampai kamu menekan silang (**INSTALL**) di **04 PLUGIN**.

## Untuk pengembang

Dokumen berikut hanya tersedia dalam bahasa Inggris.

- [Panduan pengembang](../DEVELOPMENT.md): cara kerja VCFG, susunan kode, build, pemasangan, dan pengujian.
- [Cara berkontribusi](../CONTRIBUTING.md) dan [rencana pengembangan](../ROADMAP.md).
- [Kebijakan keamanan](../../SECURITY.md): cara melaporkan masalah keamanan.

## Penafian

VCFG adalah proyek hobi independen. Proyek ini tidak berafiliasi dengan, tidak didukung, dan tidak disponsori oleh Sony Interactive Entertainment atau penerbit game mana pun.

"PS4" adalah merek dagang milik pemiliknya. Di sini nama itu hanya dipakai untuk menyebut perangkat keras tempat kode ini berjalan.
Semua judul game dan merek dagang adalah milik pemiliknya masing-masing. Game disebut dengan Title ID. Tidak ada kode atau aset game yang disertakan.
