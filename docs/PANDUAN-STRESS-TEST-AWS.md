# Panduan Stress Test di AWS: langkah CloudShell untuk Pison dan Ridlo

Rancangan dan definisi ada di [`STRESS-TEST.md`](STRESS-TEST.md). Dokumen ini hanya berisi perintah yang disalin ke CloudShell, berurutan.
Semua perintah memakai cabang **`ridlo/stress-test`**. Status: alat sudah diuji di laptop (gateway mode uji, `stres_banding.py` di Python 3.14 Windows
dan Python 3.9 Linux, dua penembak serentak, `gabung`). **Perintah AWS di bawah belum pernah dijalankan**; setiap langkah punya cara memastikan dan langkah bila gagal.

```
akun Pison: server Single + ALB Single + penembak (1 sampai 3)        akun Ridlo: 9 server Scalable + ALB Scalable
penembak --HTTP--> ALB Single                                          penembak --HTTP (antar akun, satu region)--> ALB Scalable
```

Aturan: alamat ALB, IP, dan nomor akun hanya dikirim lewat chat pribadi, tidak pernah ditulis ke repositori. Setelah selesai, hapus semua (bagian 5).

**Dari mana menjalankan.** Skrip ini skrip bash Linux. Tempat yang sudah terbukti: **AWS CloudShell** (`1server.sh` dan `9server.sh` dijalankan di sana 28 Nov).
Dari laptop juga bisa, tetapi lewat **WSL (Ubuntu)** dengan AWS CLI v2, `python3`, dan plugin Session Manager terpasang, plus kredensial lab di `~/.aws/credentials`.
**Jangan lewat Git Bash Windows:** skrip menulis berkas sementara di `/tmp` lalu memberikannya ke AWS CLI sebagai `file:///tmp/...`, dan `aws.exe` Windows
tidak bisa membaca path itu; `python3` juga sering tidak ada di Windows. Perintah di bawah sama persis di CloudShell maupun WSL.

**Timer lab.** Menurut README lab (info Pison, 29 Nov): klik **Start Lab** lagi sebelum timer 0:00 memperpanjang sesi tanpa menghapus sumber daya.
Bila timer sampai 0:00, anggap semuanya hilang dan deploy ulang dari nol.

## 1. Ridlo: siapkan Scalable (akun Ridlo)

| # | Perintah | Waktu | Berhasil bila | Bila gagal |
|---|---|---|---|---|
| R1 | `cd ~/puisi9/kode && git fetch -q origin ridlo/stress-test && git checkout -q -B ridlo/stress-test FETCH_HEAD && cp deploy/aws/*.sh ~/ && cd ~ && git -C ~/puisi9/kode log -1 --oneline` | 10 detik | commit terbaru cabang `ridlo/stress-test` tercetak | `~/puisi9/kode` tidak ada: 9 server memang belum ada, ikuti `PANDUAN-DEPLOY-AWS.md` dari langkah 1 dengan `-b ridlo/stress-test` (sekitar 35 menit), lalu kembali ke R2 |
| R2 | `bash ~/9server.sh hitung` | 20 detik | `44 layanan penuh, 0 belum` dan 9 node `Ready` | server tidak ada (lab sudah dihapus): deploy ulang seperti R1. Ada yang belum penuh: `PANDUAN-DEPLOY-AWS.md` bagian 9 |
| R3 | `bash ~/9server.sh mode uji && bash ~/9server.sh redis` | 3 sampai 5 menit | `cek lewat ALB: 6 dari 6 jawaban membawa X-Upstream`, `MODE GATEWAY: uji`, lalu `REDIS OK ... tilt 0` (membangun image di s1 pernah membuat Sentinel s1 masuk TILT, 28 Nov) | `mengambil berkas mode uji` gagal: cabang belum di GitHub atau R1 belum dijalankan. Kurang dari 6: tunggu 1 menit, jalankan `bash ~/9server.sh mode uji` lagi (aman diulang) |
| R4 | `bash ~/9server.sh pantau1menit; bash ~/9server.sh meta > ~/puisi9/meta-scalable.txt; tail -5 ~/puisi9/meta-scalable.txt` | 30 detik | daftar instance `enabled` atau `pending` (detailed monitoring), dan berkas meta berisi commit serta replika | `UnauthorizedOperation`: sandbox menolak metrik 1 menit. Catat saja (masuk keterbatasan), lanjutkan |
| R5 | `cat ~/puisi9/alb-dns` | | satu alamat `...elb.amazonaws.com` | kirim alamat ini ke Pison lewat chat pribadi |

Selama uji berjalan (buka tab CloudShell kedua): `bash ~/9server.sh catat 900 | tee ~/puisi9/memori-uji.txt` (memori kesembilan server dengan jam UTC).

## 2. Pison: siapkan Single, ALB, dan penembak (akun Pison)

Mulai lab, buka console, lalu CloudShell (region `us-east-1`). Langkah S dan P boleh berjalan bersamaan di dua tab CloudShell.

| # | Perintah | Waktu | Berhasil bila | Bila gagal |
|---|---|---|---|---|
| 0 | `git clone -q -b ridlo/stress-test https://github.com/ridlofw/puisi-monolithic-app.git ~/puisi1/kode && git clone -q -b ridlo/stress-test https://github.com/ridlofw/puisi-monolithic-app.git ~/penembak/kode && cp ~/puisi1/kode/deploy/aws/1server.sh ~/penembak/kode/deploy/aws/penembak.sh ~/` | 20 detik | tidak ada pesan galat; `ls ~/*.sh` menampilkan `1server.sh` dan `penembak.sh` | folder sudah ada dari sesi lama: `mv ~/puisi1 ~/puisi1-lama; mv ~/penembak ~/penembak-lama`, ulangi |
| S1 | `bash ~/1server.sh luncurkan && bash ~/1server.sh tunggu` | 3 sampai 5 menit | `puisi-single t3.small us-east-1a running`, `kredit CPU: unlimited`, lalu `RAM total 1909 MB`, `swap 4095 MB` | `UnauthorizedOperation`: tipe selain t3.small; jangan ubah `TIPE`. SSM belum terlihat: tunggu 2 menit, ulangi `tunggu` |
| S2 | `bash ~/1server.sh kode && bash ~/1server.sh bangun` | 1 menit, lalu 10 sampai 20 menit di latar belakang | `commit di server` sama dengan commit cabang; `mulai` | `bash ~/1server.sh status` sampai muncul `KELUAR=0` dan `SELESAI`. `KELUAR` bukan 0: kirim 8 baris terakhir `status` ke Ridlo |
| S3 | `bash ~/1server.sh naik && bash ~/1server.sh verifikasi` | 3 sampai 5 menit | semua container `Up`; e2e `10 dari 10` | `dependency failed to start`: tunggu 1 menit, ulangi `naik` (swap membuat start lambat, `PANDUAN-DEPLOY-AWS-1-SERVER.md` bagian pemecahan masalah) |
| S4 | `bash ~/1server.sh alb buat` lalu sekitar 2 menit kemudian `bash ~/1server.sh alb status` | 3 menit | target `healthy`, `status ALB: active` | `unhealthy`: gateway belum jalan (S3). Bila S3 lulus tetapi tetap unhealthy 5 menit: kirim keluaran `alb status` |
| S5 | `bash ~/1server.sh mode uji` | 1 sampai 2 menit | `healthz=200`, `jawaban dengan X-Upstream (uji 1, produksi 0): 1`, `MODE GATEWAY: uji` | `docker build` gagal: kirim keluarannya. Healthz bukan 200: `bash ~/1server.sh mode produksi` untuk kembali, lalu kabari |
| S6 | `bash ~/1server.sh pantau1menit; bash ~/1server.sh meta > ~/puisi1/meta-single.txt` | 30 detik | seperti R4 | seperti R4 |
| P1 | `bash ~/penembak.sh luncurkan 1 && bash ~/penembak.sh tunggu && bash ~/penembak.sh kode` | 4 sampai 6 menit | `puisi-penembak-1 t3.small running`; `p1: Python 3.9...`, `active`, `vCPU 2`; `p1: commit ...` sama dengan cabang | SSM belum terlihat: ulangi `tunggu`. Tidak ada `python3`: kirim `bash ~/penembak.sh cek` |
| P2 | `bash ~/penembak.sh target single=http://$(cat ~/puisi1/alb-uji-dns) scalable=http://ALAMAT-ALB-RIDLO` | 20 detik | `p1: single healthz=200 ...` dan `p1: scalable healthz=200 ...` | `healthz=000`: alamat salah ketik, atau ALB belum `active`. Single 000 padahal `alb status` healthy: tunggu 1 menit (DNS ALB baru) |

Selama uji berjalan (tab CloudShell kedua): `bash ~/1server.sh catat 600 | tee ~/puisi1/vmstat-uji.txt` (vmstat dan memori Single dengan jam UTC).

## 3. Uji coba pertama (checkpoint Minggu 29 Nov pukul 21.00 WIB)

Dijalankan Pison di akun Pison, setelah R3 dan S5 lulus. Kedua versi harus sudah mode uji.

| # | Perintah | Waktu | Berhasil bila | Bila gagal |
|---|---|---|---|---|
| U1 | `bash ~/penembak.sh jalankan '--skenario 2 --jumlah 100'` lalu ulangi `bash ~/penembak.sh log` | 3 sampai 10 menit | baris `tag 100/100 genre 100/100` untuk SINGLE dan SCALABLE, lalu `bukti:` | `login gagal`: auth-service belum siap, jalankan `verifikasi` versi itu. `diterima` kurang dari 100: kirim log |
| U2 | Ridlo: `bash ~/9server.sh antrean 120`; Pison: `bash ~/1server.sh antrean 120` | 2 menit | kolom `tag genre emosi tts` semuanya 0 di baris terakhir | belum 0 (terutama `tts`): tunggu dan ulangi; skenario 1 baru dimulai setelah semua antrean kosong |
| U3 | `bash ~/penembak.sh jalankan '--skenario 1 --tahap 10,40,80,160,320'` lalu ulangi `bash ~/penembak.sh log` | sekitar 5 menit | tabel per tahap untuk kedua versi, tabel akhir `HASIL SKENARIO 1`, baris `bukti:` | banyak `LANGGAR` sejak tahap 10 dengan galat 100: target tidak terjangkau, ulangi P2. Semua tahap `(dibatasi klien)`: penembak jenuh, catat dan lanjutkan |
| U4 | `bash ~/penembak.sh ambil` | 1 menit | `diunggah ...`, link presigned laporan, folder `~/penembak/bukti/bukti-stres/` | `AccessDenied` saat unggah: peran lab penembak tidak boleh S3. Salin teks tabel dari `log` saja, dan kabari Ridlo |

**Bila Scalable belum menyala** (lab Ridlo menyusul): jalankan P2 dengan target Single saja (`bash ~/penembak.sh target single=http://$(cat ~/puisi1/alb-uji-dns)`),
lalu U1 dan U3 seperti biasa; alat menerima satu target. Hasil ini sudah sah sebagai bukti Single (ada `meta.json` dan CSV mentah) dan sekaligus menguji alat di AWS.
Begitu R3 lulus, ulangi P2 dengan kedua target, lalu U1 (cukup `--jumlah 50` bila galeri Single sudah terisi) dan U3, supaya perbandingan diambil dalam satu jalan
dengan kondisi yang sama. Urutan **laporan** tetap skenario 1, 2, 3, 4; skenario 2 dijalankan lebih dulu hanya karena galeri harus terisi sebelum skenario 1.

**Kirim ke Ridlo:** teks tabel dari `log` (salin dari terminal), link laporan, dan `bukti.zip` (perintah zip dicetak `ambil`), `~/puisi1/meta-single.txt`,
`~/puisi1/vmstat-uji.txt`. Ridlo menyimpan `~/puisi9/meta-scalable.txt` dan `~/puisi9/memori-uji.txt`. Angka uji coba ini **bukan run resmi**; dipakai untuk
memeriksa apakah alat dan jalurnya benar dan apakah satu penembak cukup. Bila angka Scalable bertanda `*` (penembak jenuh), langsung
`bash ~/penembak.sh luncurkan 3 && bash ~/penembak.sh tunggu && bash ~/penembak.sh kode`, ulangi P2 dan U3, lalu `gabung` (bagian 4).

## 4. Demo live (hari H) dan perintah lain

- Sebelum demo: kedua versi harus **mode uji** (`demo` menolak berjalan bila tidak). Bila sebelumnya menjalankan skenario 3, kembalikan dulu: `bash ~/9server.sh mode uji` dan `bash ~/1server.sh mode uji`.
- Demo: `bash ~/penembak.sh masuk`, lalu di dalam sesi `sudo -i` dan `demo` (sama dengan `stres_banding.py --cepat`, di bawah 2 menit). Bila `masuk` gagal
  (plugin sesi tidak ada di CloudShell): EC2, pilih `puisi-penembak-1`, **Connect**, tab **Session Manager**, **Connect**, lalu `sudo -i` dan `demo`.
- Lebih dari satu penembak: `bash ~/penembak.sh luncurkan 3 && bash ~/penembak.sh tunggu && bash ~/penembak.sh kode`, ulangi P2, lalu `jalankan` seperti biasa
  (semua mulai serentak pada jam yang sama). Sesudah `ambil`, satukan di CloudShell:
  `cd ~/penembak/kode && python3 scripts/stres_banding.py gabung ~/penembak/bukti/bukti-stres/<folder-p1> ~/penembak/bukti/bukti-stres/<folder-p2> ...`
- Skenario 3 (produksi): `bash ~/9server.sh mode produksi` dan `bash ~/1server.sh mode produksi`, lalu `bash ~/penembak.sh jalankan '--skenario 3'`.
- Skenario 4 (hanya Scalable; alat melewati Single bila target scalable ada): `bash ~/penembak.sh jalankan '--skenario 4 --pengguna N --detik 600'`, lalu Ridlo memicu kejadian sesuai `STRESS-TEST.md` bagian 4
  (`ujiredis`, `PANTAU=420 bash ~/9server.sh matikan <no>`, `henti`). Catat jam UTC tiap kejadian.
- Kredit CPU sesudah uji: `bash ~/9server.sh kredit 180` dan `bash ~/1server.sh kredit 180`.

## 5. Sesudah selesai

| Siapa | Perintah | Berhasil bila |
|---|---|---|
| Ridlo | `bash ~/9server.sh bersihkan`, lalu `YA=1 bash ~/9server.sh bersihkan` | `sisa puisi uji: 0`, `sisa akun uji: 0` |
| Ridlo | `bash ~/9server.sh mode produksi` | `cek lewat ALB: 0 dari 6`, `MODE GATEWAY: produksi` |
| Pison | `YA=1 bash ~/penembak.sh hapus` | `penembak terminated`, Security Group dan bucket dihapus |
| Pison | `YA=1 bash ~/1server.sh alb hapus`, lalu `YA=1 bash ~/1server.sh hapus` | ALB, target group, Security Group ALB, server, dan Security Group server dihapus. `DependencyViolation`: tunggu 1 menit, ulangi |
