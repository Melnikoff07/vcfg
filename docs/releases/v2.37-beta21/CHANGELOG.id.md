[English](CHANGELOG.en.md)

# VCFG 2.37-beta21

**Beta. Eksperimental.** Beta ini mengaktifkan fitur memori dan kelancaran yang baru untuk semua game sekaligus, supaya kami bisa melihat mana yang benar-benar membantu.

## Penting: jangan matikan FG kalau game crash

Kalau game crash atau macet dengan beta ini, **cukup mulai ulang game-nya. Jangan matikan FG di menu.**

- Pada peluncuran berikutnya, VCFG mematikan sendiri eksperimen beta untuk game itu, dan FG tetap bekerja seperti di 2.37.
- Log menampilkan `BETA EXPERIMENTS OFF after crash #1` di `probe.log`. Eksperimen tetap mati untuk game itu sampai versi VCFG berikutnya.
- Macet dihitung kalau game tidak menampilkan frame baru selama 10 detik sebelum kamu menutupnya. Game yang berhenti di beberapa detik pertama baru dihitung pada peluncuran kedua berturut-turut, jadi keluar sekali di layar judul tidak mematikan apa pun.
- Kalau kamu mematikan FG sendiri, kami kehilangan laporan yang memberi tahu eksperimen mana yang merusak game. Sebaiknya kirim laporan bug (tab **04 PLUGIN**, lihat README).

## Memori (terutama PS4 Pro di 1440p / 4K)
- Saat game menyisakan terlalu sedikit memori video, frame hasil generate bisa memakai ukuran lebih kecil (1080p, 900p, atau 720p), bukan FG berhenti dengan "NO DISPLAY MEM".
- Satu frame generate 1080p sebagai cadangan pada output 1440p dan 4K.
- FG bisa mengambil memori dari pool sistem saat pool milik game penuh.
- Pelepasan memori yang lebih aman saat game membutuhkan memorinya kembali.
- Beberapa saklar memori (early_first, gf_ladder, borrow, acq_probe, load_pause) tertulis "on" di log tetapi belum aktif. Semuanya hadir di beta berikutnya.

## Kelancaran dan gambar
- Lebih sedikit frame terlambat saat GPU sibuk (post_budget, late_tail).
- Lebih sedikit frame generate yang rusak saat fade dan perubahan kecerahan besar (fade_hi).
- Monitor kadens, dan petunjuk "NO GPU HEADROOM" di Advisor launcher (CUSA02299).
- Flip yang disinkronkan dengan GPU untuk CUSA06381.
- CUSA01967: perilaku lebih aman saat memori habis.

## Hanya penghitung FPS
- Opsi launcher baru "With FG off: overlay only": penghitung FPS saat FG mati, tanpa menyentuh memori tampilan game. Berguna untuk game yang crash atau gambarnya rusak dengan FG. Opsi ini membutuhkan PKG beta.

## Sudah diuji
- PS4 Pro, Beyond: Two Souls saat bermain: FG aktif sepanjang sesi, 30 sampai 60 fps di adegan ringan, 20 sampai 40 di adegan berat, tanpa crash.
- PS4 Slim biasa dan PS4 Pro: pemulihan otomatis setelah crash, macet, dan dua kali keluar dini.

## Masalah yang diketahui
- Game 4K PS4 Pro tanpa memori video bebas (CUSA14835, CUSA07823, CUSA08308, CUSA23978) masih berjalan tanpa FG.
- Crash karena kehabisan memori di beberapa game Unity, RDR2, dan Ghost of Tsushima belum diperbaiki di beta ini.
- Pakai hanya satu plugin VCFG. Jangan gabungkan dengan plugin frame-rate atau scaler lain.

## Instal
- **Pembaruan otomatis:** buka launcher VCFG dan terima "BETA PLUGIN UPDATE AVAILABLE" (CROSS). Lalu mulai ulang game sepenuhnya.
- **Kembali ke 2.37:** tab launcher **06 BETA**, CIRCLE (pulihkan versi sebelumnya).
