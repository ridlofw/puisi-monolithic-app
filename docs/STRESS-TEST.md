# Stress Test: Single vs Scalable di AWS

**Status: alat selesai dan diuji di laptop (29 Nov 2026); belum ada angka AWS.** Semua angka di dokumen ini berasal dari uji yang sudah dijalankan dan disebut sumbernya.
Kolom hasil diisi sesudah run resmi, dari folder bukti, tidak dari ingatan.

Rujukan: Bab 10.5 diktat (Stress Testing), target di [`SLO.md`](SLO.md), cara membaca grafik dan CloudWatch di
[`PANDUAN-CLOUDWATCH-DAN-STRESS-TEST.md`](PANDUAN-CLOUDWATCH-DAN-STRESS-TEST.md).

## 1. Tujuan

1. Menyebut angka **Single** (1 server, setiap komponen satu, worker 1) dan **Scalable** (9 server) untuk jalur baca dan jalur pengolahan.
2. Menemukan tiga titik (bagian 3) di kedua versi, lalu menjelaskan penyebabnya (bottleneck) dengan angka server.
3. Membuktikan perilaku konfigurasi produksi di bawah beban: cache, throttling 429, tanpa 5xx (10.5.3).
4. Membuktikan Scalable tetap melayani saat satu layanan atau satu server mati **sambil dibebani** (10.5.4).

## 2. Topologi dan konfigurasi

```
akun Pison (us-east-1)                                 akun Ridlo (us-east-1)
  penembak t3.small (1, bisa sampai 3)                    ALB Scalable --> gateway s1..s3 --> layanan s1..s9
     |-- HTTP --> ALB Single --> server Single
     '-- HTTP (antar akun, satu region) ------------------> ALB Scalable
```

| | Single | Scalable |
|---|---|---|
| Server | 1 `t3.small` (2 vCPU, 1909 MB RAM, swap 4 GiB) | 9 `t3.small` (swap 3 GiB tiap server) |
| Cara jalan | Docker Compose ([`deploy/aws/1server/compose.yaml`](../deploy/aws/1server/compose.yaml)) | Docker Swarm ([`deploy/swarm/stack.yaml`](../deploy/swarm/stack.yaml) + override) |
| Gateway | 1 | 3 (mode global di s1 sampai s3) |
| poem-service | 1 | 3 (s4 sampai s6) |
| Worker auto-tagging, klasifikasi-genre | 1 dan 1 (**Single Worker**) | 3 dan 3 (mode global) |
| Redis | 1, tanpa Sentinel | 3 node + 3 Sentinel |
| Database puisi | 1 MySQL | klaster MySQL 3 node + 2 router |
| Jalur masuk saat uji | **ALB** (baru, bagian 8) | ALB yang sudah ada ([`deploy/aws/alb.sh`](../deploy/aws/alb.sh)) |
| Kredit CPU | `unlimited` | `unlimited` |

Aturan yang sama untuk kedua versi:
- Ditembak lewat **ALB masing-masing**, bukan CloudFront (cache edge dan jarak ikut terukur bila lewat CloudFront).
- Penembak di region yang sama. Satu penembak `t3.small`, `--proses 2`. Penembak tambahan (sampai 3) hanya bila Scalable belum patah saat penembak jenuh.
- Image gateway yang sama di kedua versi untuk setiap skenario: **mode uji** (`v4-gw-stres`) atau **produksi** (`v4-gw`). Tag yang dipakai tercatat di `meta.json`.
- Data awal sama: jumlah puisi di galeri sama sebelum skenario 1 dan 3 (lihat urutan di bagian 9).

**Mode uji** (image gateway terpisah, konfigurasi produksi tidak berubah): `proxy_cache` dimatikan di rute puisi dan pencarian, dan batas `limit_req`
dinaikkan, supaya yang terukur adalah layanan, bukan cache nginx atau batas per IP. Alasannya di bagian 3 file tugas: uji 23 Nov hampir seluruhnya HIT cache
gateway (5 halaman galeri, cache 10 detik), dan satu penembak berbagi satu batas per IP. Tidak ada header bypass cache di image produksi.

## 3. Definisi yang diukur

Cara membaca ketiganya dari tabel per tahap ada di
[`PANDUAN-CLOUDWATCH-DAN-STRESS-TEST.md` bagian 4.2](PANDUAN-CLOUDWATCH-DAN-STRESS-TEST.md#42-tiga-titik-yang-dicari). Batas angkanya di sini:

| Titik | Definisi yang bisa diukur | Dibaca dari |
|---|---|---|
| **Titik jenuh** | tahap pertama yang `rps`-nya naik kurang dari 10 persen dibanding tahap sebelumnya, padahal pengguna ditambah | kolom rps per tahap |
| **Titik hancur SLO** | tahap pertama dengan **P99 di atas 500 ms** atau **galat di atas 1 persen**. Dilaporkan sebagai "di antara tahap N dan tahap sebelumnya" | kolom P99 dan galat |
| **Titik hancur total** (di panduan disebut "titik rusak") | tahap pertama dengan 5xx atau habis waktu di atas 5 persen, **atau** ada layanan yang restart, mati karena memori penuh, atau target ALB tidak sehat | kolom 5xx dan habis waktu, `hitung`/`cek`, `HealthyHostCount` ALB |

- **Galat** = jawaban 5xx + habis waktu (batas 10 detik per request) + koneksi putus. **429 bukan galat** (sistem sengaja menolak); dilaporkan di kolom sendiri.
- **Tahap tidak sah (dibatasi klien):** CPU penembak di atas sekitar 70 persen (dibaca dari `/proc/stat`). Tahap itu ditandai dan **tidak dipakai** untuk menyimpulkan titik mana pun.
- **Rasio** = angka Scalable dibagi angka Single, untuk rps puncak dan untuk jumlah pengguna terakhir yang masih memenuhi SLO.

## 4. Skenario

Satu run resmi = keempat skenario versi lengkap. Demo kelas = skenario 1 versi `--cepat` (3 tahap x 8 detik per versi, di bawah 2 menit).

### Skenario 1: jalur baca, Single vs Scalable (inti, live di kelas)

| Butir | Isi |
|---|---|
| Gateway | mode uji (`v4-gw-stres`) |
| Campuran | 50 persen galeri `GET /api/puisi?hal=1..5`, 50 persen detail `GET /api/puisi/<id acak>`. Tanpa pencarian (dipisah ke skenario 3) |
| Tahap pengguna | 10, 40, 80, 160, 320, 480, 640, berhenti lebih awal bila titik hancur total tercapai atau penembak jenuh |
| Durasi | 20 detik per tahap + 5 detik jeda, sekitar 3 menit per versi; kedua versi berurutan supaya terlihat di grafik ALB per 1 menit |
| Metrik per tahap | rps, P50, P95, P99, persen galat, persen 429, CPU penembak, gateway yang melayani (header `X-Gateway`), CPU tiap container gateway dan poem-service (`9server.sh catat`; di Swarm poem-service dijangkau lewat VIP, jadi header `X-Upstream` hanya menunjukkan satu alamat), memori server (`memori` tiap 20 detik dari CloudShell), Single juga `vmstat 1` (`si`, `so`, `wa`) |
| Kriteria lulus per tahap | P99 di bawah 500 ms **dan** galat di bawah 1 persen |
| Uji dianggap sah bila | tahap yang dipakai untuk kesimpulan tidak dibatasi klien; image, data, dan tahap sama di kedua versi |
| Keluaran | per versi: rps puncak, P50, P95, P99, galat, ketiga titik; lalu rasio Scalable dibanding Single |
| Catatan | tanpa cache gateway, galeri dan detail tetap dilayani cache Redis milik poem-service (TTL 60 detik, `services/puisi/public/index.php`, header `X-Cache-Layer: redis`). Jadi yang terukur adalah gateway, PHP poem-service, dan Redis; MySQL hanya saat cache kosong. Itu perilaku asli layanan, dan ditulis di analisis |

### Skenario 2: jalur pengolahan asinkron, Single Worker vs Scalable (10.5.1)

| Butir | Isi |
|---|---|
| Gateway | mode uji (batas kirim puisi dilonggarkan) |
| Cara (usulan) | **300 `POST /api/puisi` lewat ALB**, `Idempotency-Key` unik per request, satu akun uji yang login sekali (login dibatasi 10 per menit per IP). Ini jalur asli pengguna: poem-service, outbox relay, RabbitMQ, worker |
| Alternatif yang ditolak | menerbitkan event langsung ke RabbitMQ (`scripts/kirim_event.py`): butuh API management yang memang tidak dibuka, dan event untuk puisi yang tidak ada di database ikut diproses `q.puisi-hasil` serta `q.pencarian-indeks` |
| Yang dibandingkan | Single: 1 worker auto-tagging, 1 klasifikasi-genre. Scalable: 3 dan 3. `prefetch_count=1` di keduanya |
| Metrik | waktu kirim 300 puisi; **detik sampai semua puisi punya hasil `auto-tagging` dan `klasifikasi-genre`**, dibaca penembak dari `GET /api/puisi/<id>` tiap sekitar 3 detik (cache detail dihapus consumer saat hasil masuk, jadi tidak basi); puisi per detik; P50 dan P99 waktu tunggu per puisi; status 202 vs galat saat kirim. Pendukung dari server: isi antrean dan DLQ tiap 5 detik (`9server.sh antrean`, `1server.sh antrean`). Emosi dan audio dicatat sebagai info (TTS 1 worker di kedua versi) |
| Kriteria lulus | 300 dari 300 diterima (202), kedua antrean kosong, DLQ tidak bertambah, tidak ada puisi yang hilang (jumlah sebelum dan sesudah cocok) |
| Akun uji | username `uji` + 8 heksa dan nama `Penguji Ketahanan`, supaya `9server.sh bersihkan` menghapusnya sesudah run |
| Risiko | 300 job suara di server paling ketat (Single dengan swap; Scalable s7 sampai s9). Bila ada yang mati karena memori penuh, ditulis apa adanya |

Contoh antrean dibaca lewat SSM di server (`rabbitmqctl list_queues name messages`), satu baris ringkas per contoh,
karena keluaran SSM dipotong sekitar 24.000 karakter (temuan 28 Nov, `PANDUAN-DEPLOY-AWS.md` bagian 11a). Skenario 2 dijalankan dari **satu** penembak saja.

### Skenario 3: konfigurasi produksi, cache dan throttling aktif (10.5.3)

| Butir | Isi |
|---|---|
| Gateway | **produksi** (`v4-gw`), di kedua versi |
| Campuran | campuran asli `scripts/uji_stres.py`: 50 persen galeri, 25 persen detail, 25 persen pencarian kata acak |
| Tahap | 10, 40, 160, 320, 20 detik per tahap |
| Metrik | sama dengan skenario 1, ditambah persen 429, contoh isi 429 (harus JSON), dan `cache=` di log gateway (rasio HIT) |
| Kriteria lulus | **0 persen 5xx**; setiap 429 berbentuk JSON dengan `Retry-After`; sistem melambat, tidak rusak |
| Catatan jujur | semua pengguna virtual satu penembak = satu IP, jadi 429 di sini mengukur batas per IP, bukan trafik nyata. Scalable punya 3 gateway (ALB membagi rata), jadi batas totalnya sekitar 3 kali Single |

### Skenario 4: Scalable sambil ada yang mati (10.5.4)

Beban **tetap**, bukan bertahap, karena satu siklus mati sampai pulih sekitar 2 sampai 5 menit (bagian 5). Penembak menjalankan
`--skenario 4 --pengguna N --detik 600`, dengan N sekitar 60 persen dari tahap terakhir Scalable yang masih memenuhi SLO di skenario 1. Hasilnya deret per 5 detik
(rps, P99, galat). Ridlo memicu kejadian dari CloudShell akunnya. Kedua garis waktu disatukan lewat **jam UTC** (epoch) yang dicetak keduanya.

| # | Kejadian | Perintah (akun Ridlo) | Diharapkan | Status cara |
|---|---|---|---|---|
| 4a | master Redis mati (layanan) | `bash ~/9server.sh ujiredis` | Sentinel memilih master baru dalam detik; galat sekitar 0. Di mode uji GET benar-benar sampai ke Redis, jadi kali ini probe-nya bermakna (28 Nov tertolong cache gateway) | **terbukti** 28 Nov tanpa beban: 9 detik |
| 4b | satu server mati | `PANTAU=420 bash ~/9server.sh matikan <no>` | lihat tabel bagian 5 | **terbukti** 28 Nov dengan beban ringan |
| 4c | satu layanan mati | `bash ~/9server.sh henti <layanan> [server] [detik]` (baru, bagian 6) | layanan replika lain mengambil alih; Swarm menyalakan task baru | **belum ada, belum diuji** |

- Server untuk 4b dipilih **menurut peran saat run**, bukan nomor tetap, karena penempatan berubah tiap run (28 Nov PRIMARY poem-db pindah 1, 3, lalu 2; master Redis pindah redis-3 ke redis-1).
  Usulan: (1) satu server gateway (s1, s2, atau s3, bukan yang memegang master Redis), (2) server yang memegang PRIMARY poem-db menurut `bash ~/9server.sh klaster`.
- `matikan` menjalankan pemantau sendiri dan `uji_e2e.py` (sekitar 120 puisi uji per siklus). Sesudahnya `bash ~/9server.sh bersihkan`, lalu `YA=1`.
- Opsional, hanya bila waktu cukup: **Single mati** sebagai pembanding (bagian 5, baris terakhir).

## 5. Apa yang terjadi bila server mati

Sumber: [`bukti-aws/log-cloudshell/deploy-9server-sentinel-28nov.txt`](bukti-aws/log-cloudshell/deploy-9server-sentinel-28nov.txt) baris 460 sampai 528,
[`PANDUAN-DEPLOY-AWS.md` bagian 8 dan 11a](PANDUAN-DEPLOY-AWS.md#8-uji-ketahanan-opsional-matikan-satu-server), [`LAPORAN-EKSPERIMEN-AWS.md`](LAPORAN-EKSPERIMEN-AWS.md) bagian 7.
Uji 28 Nov 14:14 sampai 15:47 UTC, `9server.sh matikan semua`, 43 layanan, commit `c8958af`.

Batas data ini, berlaku untuk **semua baris**:
- **Bukan di bawah stres.** Beban saat itu hanya 1 `GET /api/puisi` per detik + 1 kirim puisi tiap 5 detik. Perilaku di bawah beban stres **belum diuji**; itu tujuan skenario 4.
- **Bukti terkuat adalah probe tulis** (1.076 tulis berkunci, 0 gagal). Probe GET lemah karena `GET /api/puisi` dilayani cache gateway 10 detik.
- **Isi server berlaku saat uji 28 Nov.** PRIMARY dan master Redis berpindah selama uji; run berikutnya bisa berbeda.
- "Pulih sesudah Start" dihitung dari jam di log (Start sampai `44 layanan penuh`). Pemeriksaan tiap 15 detik, jadi ketelitiannya sekitar 15 detik.

| Server | Isinya saat uji 28 Nov | Akibat saat mati | e2e saat mati | Pulih sesudah Start | Probe 10 menit | Belum diuji |
|---|---|---|---|---|---|---|
| s1 | Leader Swarm, registry, gateway, RabbitMQ-1, OpenSearch-1, redis-1, sentinel-1 | 6 GET gagal (5 x 502, 1 habis waktu) dalam 20 detik pertama, sampai ALB menandai gateway tidak sehat | 10/10 | 130 detik | GET 590 gagal 6; tulis 118 gagal 0 (2 dikirim ulang) | di bawah stres |
| s2 | gateway, RabbitMQ-2, OpenSearch-2, redis-2, sentinel-2, search-service | 7 GET gagal (jenis tidak tercatat di ringkasan) | 10/10 | 90 detik | GET 591 gagal 7; tulis 119 gagal 0 (1) | kesehatan klaster OpenSearch saat mati tidak dicatat; di bawah stres |
| s3 | gateway, RabbitMQ-3, OpenSearch-3, **master Redis (redis-3)**, sentinel-3 | master Redis pindah ke redis-1; puisi baru terlambat masuk pencarian (terindeks sesudah s3 hidup) | 9/10 | 107 detik | GET 594 gagal 6; tulis 119 gagal 0 (1) | di bawah stres |
| s4 | **PRIMARY poem-db (poem-db-1)**, router-1, poem-service, genre | PRIMARY pindah ke poem-db-3 | 10/10 | 35 detik | GET 600 gagal 0; tulis 120 gagal 0 | di bawah stres |
| s5 | poem-db-2, router-2, poem-service, genre | tidak terlihat | 10/10 | 35 detik | GET 600 gagal 0; tulis 120 gagal 0 | di bawah stres |
| s6 | **PRIMARY poem-db (poem-db-3)**, poem-service, genre | PRIMARY pindah ke poem-db-2 | 10/10 | 36 detik | GET 600 gagal 0; tulis 120 gagal 0 | di bawah stres |
| s7 | **SeaweedFS (audio)**, **PRIMARY auth-db dan tts-db** | PRIMARY auth pindah ke auth-db-3, tts ke tts-db-2; login tetap jalan; **audio tidak dibuat** sampai s7 hidup, lalu menyusul | 9/10 | 72 detik | GET 600 gagal 0; tulis 120 gagal 0 | di bawah stres |
| s8 | **PRIMARY tts-db (tts-db-2)**, auth-db-2 | PRIMARY tts pindah ke tts-db-1 | 10/10 | 53 detik | GET 600 gagal 0; tulis 120 gagal 0 | di bawah stres |
| s9 | **PRIMARY auth-db (auth-db-3)**, tts-db-3 | PRIMARY auth pindah ke auth-db-1 | 10/10 | 35 detik | GET 600 gagal 0; tulis 120 gagal 0 | di bawah stres |
| **Single** | semuanya | **belum pernah diuji.** Perkiraan dari kode: semua request gagal (ALB 502 atau 503) sampai server hidup lagi. Sesudah Start, Docker menyala sendiri (`systemctl enable --now docker` di user-data `1server.sh`) dan container memakai `restart: unless-stopped`, jadi diperkirakan kembali sendiri; lamanya tidak diketahui (swap, OpenSearch lambat start) | belum | belum | belum | semuanya |

Catatan Single: alamat DNS publik server berganti sesudah Stop dan Start, padahal asal `/api` CloudFront Single adalah alamat itu (`1server.sh buka` menulisnya ke `alb-dns`).
Lewat ALB (target per instance) jalur uji tetap jalan; lewat CloudFront tidak, sampai asalnya diperbarui.

Belum diuji sama sekali (dari `LAPORAN-EKSPERIMEN-AWS.md` bagian 7): dua server mati bersamaan, satu zona mati (s1, s4, s7), mati total lalu hidup,
`docker kill` gateway, rolling update `start-first`.

## 6. Mematikan satu layanan (perintah baru, belum diuji)

Yang sudah ada dan terbukti: `9server.sh ujiredis` (scale master Redis ke 0 lalu 1) dan `9server.sh matikan <no>` (Stop server).
Untuk satu layanan, ada jebakan: sebagian besar layanan aplikasi berjalan **mode global** (`gateway`, `poem-service`, `poem-relay`, `poem-consumer`,
`auto-tagging`, `klasifikasi-genre`, `analisis-emosi`, `auth-service`), dan `docker service scale` menolak layanan global. Rancangan:

| Perintah usulan | Jenis layanan | Cara | Yang diamati |
|---|---|---|---|
| `9server.sh henti <layanan> <detik>` | replika (`redis-N`, `rabbitmq-N`, `search-service`, `search-consumer`, `text-to-speech`, `seaweedfs`) | `docker service scale puisi_<layanan>=0`, tunggu, lalu kembali ke jumlah semula | apakah replika lain atau failover mengambil alih |
| `9server.sh henti <layanan> <server>` | global (daftar di atas) | `kill -9` proses utama container itu di server tersebut lewat SSM (meniru crash) | detik sampai Swarm menyalakan task baru (self-healing); 2 replika lain tetap melayani |
| `1server.sh henti <layanan> <detik>` | Single | `docker compose stop <layanan>`, tunggu, lalu `start` | Single tanpa cadangan: worker mati berarti antrean menumpuk lalu menyusul; poem-service mati berarti `/api/puisi` gagal |

`kill -9` pada proses container dipilih karena paling mirip crash sungguhan. Versi Single memakai `stop` dan `start` biasa, karena tujuannya hanya
menunjukkan bahwa tanpa replika layanan itu berhenti total. Semua perintah di bagian ini **belum diuji di AWS** dan ditandai begitu sampai dijalankan.

## 7. Keamanan panel

Dicek dari kode di branch ini (29 Nov 2026):

| Panel | Di AWS | Bukti di kode |
|---|---|---|
| RabbitMQ management (15672) | **tidak dibuka ke luar** di kedua versi. Image `rabbitmq:4-management` tetap menjalankan panel di dalam jaringan internal | [`stack.yaml`](../deploy/swarm/stack.yaml) baris 255; tidak ada `ports` untuk rabbitmq di `stack.yaml` maupun [`1server/compose.yaml`](../deploy/aws/1server/compose.yaml) |
| Grafana, Prometheus, Loki | **tidak dipasang sama sekali** (bukan sekadar ditutup); pemantauan memakai CloudWatch | `stack.yaml` baris 69; `1server/compose.yaml` baris 15 |
| Gateway | satu-satunya port yang dibuka: 80 | `stack.yaml` baris 230 sampai 234; `1server/compose.yaml` baris 57 |
| Registry Swarm (5000) | dibuka mode ingress **tanpa autentikasi**, tetapi Security Group hanya mengizinkan antar-server dan port 80 dari ALB | [`stack.registry.yaml`](../deploy/swarm/stack.registry.yaml) baris 16 sampai 20; [`9server.sh`](../deploy/aws/9server.sh) baris 120; [`alb.sh`](../deploy/aws/alb.sh) baris 28 sampai 29 |
| Security Group Single | port 80 hanya dari prefix list CloudFront | [`1server.sh`](../deploy/aws/1server.sh) fungsi `buka` |
| `/stub_status` nginx | dibatasi alamat privat (`allow 10.0.0.0/8` dan seterusnya, `deny all`) | [`gateway/rute/status.conf`](../gateway/rute/status.conf) |

Pemeriksaan yang bisa dijalankan siapa pun saat lab menyala (harus `403`, bukan `200`):
`curl -s -o /dev/null -w '%{http_code}\n' http://<alamat-alb>/stub_status`. Dari laptop, `http://<ip-publik-server>:15672` dan `:5000` harus habis waktu.

**Cara melihat isi panel dengan aman (terbukti):** lewat SSM dari CloudShell, tanpa membuka port:
`bash ~/9server.sh jalankan 1 'docker exec $(docker ps -qf name=puisi_rabbitmq-1) rabbitmqctl list_queues name messages consumers'`,
`bash ~/9server.sh kuorum`, `redis`, `memori`, `cek`.

**SSM port forwarding ke panel web: belum diuji dan tidak dipakai untuk presentasi.** Penghalangnya: laptop Ridlo belum punya AWS CLI dan plugin Session Manager;
port yang diteruskan di dalam CloudShell tidak bisa dibuka dengan browser; dan di Swarm port 15672 ada di jaringan overlay, bukan di port server, jadi meneruskan
ke port 15672 server tidak sampai ke panel tanpa container perantara tambahan.

**Risiko bila panel dibuka ke internet:** RabbitMQ memakai sandi bawaan `puisi:puisi` (`stack.yaml` baris 90): siapa pun bisa membaca, menghapus, atau
menerbitkan pesan palsu (misalnya hasil analisis palsu) dan menghapus antrean. Registry tanpa autentikasi: orang luar bisa mendorong image palsu yang lalu
ditarik Swarm. Grafana di Compose laptop memakai `admin/admin` ([`compose/observability.yaml`](../compose/observability.yaml) baris 43 sampai 44).
**Rencana B (laptop):** Compose laptop membuka 15672 sampai 15674, 3000, 9090, 9093, 3100 di semua antarmuka jaringan, jadi bisa dijangkau dari Wi-Fi kampus
bila firewall Windows mengizinkan. `compose.stres.yaml` akan mengikatnya ke `127.0.0.1`.

## 8. Yang dibangun

Langkah CloudShell untuk Pison dan Ridlo: [`PANDUAN-STRESS-TEST-AWS.md`](PANDUAN-STRESS-TEST-AWS.md).

| Bagian | Berkas | Diuji |
|---|---|---|
| Image gateway mode uji (`MODE_GATEWAY=uji`, tag `v4-gw-stres` atau `single-stres`) | [`deploy/swarm/gateway/mode-uji.sh`](../deploy/swarm/gateway/mode-uji.sh), [`Dockerfile.gateway`](../deploy/swarm/Dockerfile.gateway) | laptop: konfigurasi uji berubah sesuai rancangan; **image produksi identik** dengan sebelum perubahan (checksum isi `/etc/nginx` dan halaman sama) |
| `mode uji\|produksi`, `henti`, `catat`, `antrean`, `meta`, `pantau1menit`, `kredit` | [`9server.sh`](../deploy/aws/9server.sh), [`1server.sh`](../deploy/aws/1server.sh) | sintaks dan kutipan perintah jarak jauh di laptop; `antrean` dijalankan terhadap RabbitMQ laptop. **Belum di AWS** |
| ALB untuk Single | [`alb.sh`](../deploy/aws/alb.sh) dengan `VERSI=single` (lewat `1server.sh alb`) | **belum di AWS**. Security Group ALB Single membuka port 80 untuk internet, sama seperti ALB Scalable, karena IP publik penembak berganti tiap peluncuran |
| Penembak | [`deploy/aws/penembak.sh`](../deploy/aws/penembak.sh) | sintaks; **belum di AWS** |
| Alat uji | [`scripts/stres_banding.py`](../scripts/stres_banding.py) (memakai `pilih_path` dan `persentil` dari `uji_stres.py`) | laptop terhadap dua gateway mode uji: skenario 1 sampai 4, `--cepat` 59 sampai 61 detik (tiga kali), dua penembak serentak plus `gabung` (selisih mulai 8 ms), Python 3.9 Linux di container |

Folder bukti per jalan `bukti-stres/<waktu>-<penembak>/`: `meta.json` (alamat ALB disamarkan), `hasil-<versi>.json`, `request-<versi>.csv.gz` (per request:
waktu, jenis, status, ms, replika, gateway), `distribusi-upstream.json` (dari header `X-Upstream` dan `X-Gateway`; di Swarm upstream adalah VIP, lihat catatan di berkasnya), `ringkasan.md`, `laporan.html` mandiri dengan grafik SVG.
Ditambah dari CloudShell: `meta-single.txt`, `meta-scalable.txt`, `memori-uji.txt`, `vmstat-uji.txt`, dan tangkapan CloudWatch tanpa nomor akun.
`bukti-stres/` ada di `.gitignore`; satu folder run resmi di-commit dengan `git add -f`.

Bila penembak jenuh sebelum SLO patah, rps puncak, pengguna terakhir lulus SLO, dan rasionya diberi tanda `*` (batas bawah, bukan kemampuan server).
Aturan ini ditambahkan setelah uji laptop menghasilkan rasio 16x yang semata-mata disebabkan penembak jenuh.

## 9. Urutan run resmi per versi

| Urutan | Skenario | Alasan urutan |
|---|---|---|
| 1 | skenario 2 (300 puisi) | sekaligus mengisi galeri dengan data yang sama di kedua versi |
| 2 | tunggu semua antrean kosong, termasuk suara | sisa pengolahan tidak boleh ikut terukur di skenario berikutnya; lamanya dicatat |
| 3 | skenario 1 (mode uji) | inti |
| 4 | ganti ke produksi, skenario 3 | |
| 5 | Scalable saja: skenario 4 (mode uji) | butuh angka skenario 1 untuk memilih N |
| 6 | `bersihkan` | data uji hilang dari galeri |

## 10. Hasil

Angka run resmi diisi sesudah run ulang. Run pertama dicatat apa adanya di bawah sebagai bukti "sebelum perbaikan".

### 10a. U3 pertama, 29 Nov 2026 (sebelum perbaikan)

Skenario 1, tiap tahap 20 detik, jam UTC. Single dijalankan lebih dulu, lalu Scalable.

| Pengguna | Single mulai | Scalable mulai | 504 Scalable (semua tepat ~3.002 ms) |
|---|---|---|---|
| 10 | 07:42:36 | 07:44:48 | 0 |
| 40 | 07:43:01 | 07:45:14 | 18 |
| 80 | 07:43:26 | 07:45:41 | 24 |
| 160 | 07:43:51 | 07:46:06 | 143 |
| 320 | 07:44:26 | 07:46:32 | 56 |

- rps puncak Scalable 1.133 dan Single 552 (2,05 kali). SLO patah di 40 sampai 80 pengguna di keduanya.
- **Single**: nol 504. Galatnya 503 dan habis waktu 10 detik; sebabnya RAM habis lalu swap (`vmstat`: tersedia 65 MB, iowait 53%, `so` 8 MB/s pada 07:44).
- **Scalable**: semua 504 adalah `upstream timed out (110) while connecting to upstream` dari gateway ke VIP poem-service (`proxy_connect_timeout 3s`).

Hasil pemeriksaan sesudah run (CloudShell, hanya baca):

| Dugaan | Bukti | Kesimpulan |
|---|---|---|
| Kredit CPU t3 habis | 9 instance `unlimited`, saldo 0 sampai 16 tapi tidak terkuras, surplus ditagih 0 (metrik surplus CloudWatch bisa terlambat muncul) | bukan penyebab |
| Worker Apache habis | poem-service global 3 replika (s4, s5, s6), Apache prefork bawaan `MaxRequestWorkers 150`; AH00161 tercatat sekali pukul 07:46:43. Tetapi `ListenOverflows = ListenDrops = 0` di ketiga replika, jadi antrean accept tidak pernah meluap, dan 40 klien bersamaan langsung ke satu replika (tanpa gateway) selesai 10.720 dari 10.720 | bukan penyebab 504 connect |
| Memori | s4 dan s5 turun ke tersedia 140 sampai 149 MB, swap ~480 sampai 490 MB, load 17 dan 13 pada 07:46:47. Memori pribadi satu anak Apache: ~2,2 MB tepat sesudah fork, tetapi ~7,0 MB rata-rata (maks 8,5 MB) sesudah beban terus-menerus; 150 anak x ~7 MB = ~1 GB, sepadan dengan pertumbuhan memori+swap s4 (+478 MB dan +485 MB) | nyata di tahap 160 dan 320, dan sebagian besar dijelaskan oleh 150 worker Apache; porsi poem-db, router, relay, consumer di server yang sama tidak dipisah |
| Tabel conntrack kernel penuh | `nf_conntrack: table full, dropping packet` di netns container poem-service pada **s4, s5, s6** sejak 07:46:20 sampai 07:46:51 UTC (50, 50, 40 baris; log kernel dibatasi lajunya); batas bawaan 65.536; gateway s1 sampai s3 tidak punya baris itu. Semua 241 baris `upstream timed out` di log gateway jatuh pada menit 07:45 (42) dan 07:46 (199), semuanya `while connecting`, semuanya ke satu alamat VIP 10.0.2.51:8080 | **penyebab terbukti untuk 504 di tahap 160 dan 320** (menit 07:46, 199 dari 241). Paket SYN yang dibuang menimbulkan ulang di 1 dan 3 detik, cocok dengan 3.002 ms |
| 504 di tahap 40 dan 80 | 42 timeout pada menit 07:45, sebelum pesan "table full" pertama (07:46:20) | **belum dijelaskan**. Jangan dihubungkan ke Apache atau conntrack sebelum run ulang |

Catatan: dua kali pencarian log gateway yang memakai `--until` gagal karena versi Docker ini tidak punya opsi itu; yang dipakai hanya `--since 07:25:00Z`.

### 10b. Revisi sesudah U3

| Perubahan | Berlaku untuk | Alasan |
|---|---|---|
| `services/puisi/apache-prefork.conf`: `MaxRequestWorkers 40`, `ServerLimit 40`, `StartServers 20`, `MinSpareServers 20`, `MaxSpareServers 40` | **Single dan Scalable** (image `services/puisi` yang sama; angka sama supaya perbandingan setara) | 150 worker x ~7 MB = ~1 GB memicu swap di s4/s5; batas 40 = ~282 MB. Juga membatasi koneksi MySQL tetap (`max_connections` 100) dan CPU yang berebut di server 2 vCPU; worker disiapkan di awal. Terverifikasi di s4, s5, s6 sesudah rolling update: 41 proses Apache dan 40 klien bersamaan tetap 100% sukses (~740 sampai 810 rps per replika, sama dengan sebelum dibatasi). **Tidak dijanjikan memperbaiki 504** (penyebab 504 ada di conntrack) |
| `9server.sh conntrack` dan baris di user-data `luncurkan`: `nf_conntrack_max` 65.536 menjadi 131.072, disimpan di `/etc/sysctl.d/99-puisi-conntrack.conf` | **khusus Scalable** (9 server) | tabel penuh terjadi di jalur VIP Swarm dan overlay yang tidak ada di Single (Single satu host dengan bridge Docker, nol 504). Batas ini global: namespace container membacanya langsung tanpa restart (diuji di s4: host dan container poem-service sama-sama 131072) |
| `proxy_connect_timeout 3s` **tidak diubah** | | melonggarkan hanya menyembunyikan masalah dan membuat perbandingan tidak setara |

Yang sudah dipasang di Scalable (29 Nov 2026, 08:2x UTC): batas conntrack 131.072 di kesembilan server (runtime dan `/etc/sysctl.d`); image `localhost:5000/puisi-poem:v4-prefork` dibangun di server 1 dari commit `cecf85e` (hanya `services/puisi/Dockerfile` dan `apache-prefork.conf` diambil ke `/opt/puisi`; `apachectl -t`: Syntax OK) dan `docker service update` **hanya** `puisi_poem-service` (rolling, 1 replika tiap 10 detik). `poem-relay` dan `poem-consumer` tetap di image `v4` (tidak melayani HTTP). Catatan: `docker stack deploy` dengan `TAG=v4` mengembalikan poem-service ke image lama; ulangi `docker service update --image <digest v4-prefork>` sesudahnya. Single: bangun ulang `poem-service` dari commit yang sama (`docker compose build poem-service`) supaya batas worker ikut.

Dipantau saat run ulang: baris `table full` di `dmesg` (`9server.sh conntrack` mencetak jumlahnya), `ListenOverflows` dan `ListenDrops`, jumlah 504 per tahap, dan memori s4 sampai s6. Bila 504 di tahap 40 dan 80 tetap ada, penyebabnya bukan salah satu dari ketiganya.

### 10c. U3 ulang (15.44 WIB, sesudah revisi 1) dan penyelidikan sisa 504

Ringkasan U3 ulang (08:44:36 sampai 08:49:03 UTC; angka dari Pison, bukti mentah `meta.json`, CSV, dan `vmstat` ada di Pison):

| | Single | Scalable |
|---|---|---|
| rps puncak | 563 | 1.082 (1,92 kali Single) |
| P99 di 10 pengguna | 50 ms | 29 ms |
| lulus SLO sampai (pengguna) | 80 | 40 |
| P99 di 320 pengguna | 6.340 ms | 2.110 ms |
| galat di 320 pengguna | 0% | 0% (U3 pertama: 14,8%) |
| hancur total | tidak tercapai | tidak tercapai |

Batas 40 worker Apache terbukti: keduanya 0% galat sampai 320 pengguna. Single masih swap di tahap 160 sampai 320 (tersedia 70 MB, iowait 42%) tetapi tidak ambruk, hanya lambat. Catatan jujur: Scalable lulus SLO hanya sampai 40 pengguna (Single sampai 80) karena sisa 504 connect 3 detik dan keterlambatan 1,0 detik di tahap 40 sampai 160 (di bawah); keunggulan Scalable ada di rps puncak dan P99 beban tinggi, bukan di ambang SLO.

**Tahap tambahan 640 dan 1280 pengguna (09:32:36 sampai 09:34:36 UTC)**, untuk mencari titik hancur total. CPU penembak 11 sampai 36%, tidak jenuh, jadi tidak ada tanda `*`.

| Pengguna | Single (rps sukses, galat) | Scalable (rps sukses, galat) |
|---|---|---|
| 640 | 598, 0,28% | 1.306, 3,94% |
| 1280 | 379, **84,7%** (hancur total: 39.427 HTTP 500 cepat, ±90 ms, dari poem-service) | 1.423, 4,3% (tetap berdiri) |

Catatan alat: ringkasan lama `stres_banding.py` menghitung semua respons selesai sebagai rps, jadi Single 1280 terbaca 2.409 rps (rasio 0,59 kali) padahal yang sukses hanya 379. Diperbaiki di commit `39ce26d`: puncak, titik jenuh, grafik, dan rasio memakai `rps_sukses`; tabel menampilkan juga `rps semua`. Dengan angka sukses, rps puncak Scalable 1.423 melawan Single 598 (sekitar 2,4 kali).

Pemeriksaan sesudah tahap tinggi (09:38 sampai 09:40 UTC, hanya baca): `table full` tidak bertambah (tetap 50 / 50 / 40, terakhir 07:46:48 sampai 07:46:51), isi conntrack 491 / 520 / 120 dari 131.072. Memori s4 sampai s6 tidak memburuk: tersedia 925 / 931 / 935 MB, swap 576 / 567 / 494 MB (sebelumnya 582 / 573 / 501), jadi batas 40 worker menahan memori sampai 1280 pengguna. **Antrean accept replika poem di s4 meluap: `ListenOverflows = ListenDrops = 773`** (s5 dan s6 = 0; penghitung sejak task dibuat ulang 09:14 UTC), konsisten dengan SYN yang dibuang dan galat 3,94% sampai 4,3% di Scalable pada tahap 640 dan 1280. Satu replika kewalahan, dua lainnya tidak; belum diselidiki mengapa s4. Antrean RabbitMQ semua 0.

Hasil penembak: 504 masih **16 / 34 / 26** pada tahap 40 / 80 / 160, dan request lambat menumpuk tepat 1,0 sampai 1,1 detik (30 / 71 / 132 / 411 pada tahap 40 sampai 320). Jadi conntrack penuh gugur sebagai penyebab. Gejalanya tetap: SYN pertama ke VIP poem-service hilang lalu diulang di 1 detik dan 3 detik. Bukti sesudah run (hanya baca, CloudShell):

| Pemeriksaan | Hasil |
|---|---|
| `table full` di dmesg s4 sampai s6 | tetap 50 / 50 / 40, terakhir 07:46:48 sampai 07:46:51 UTC (U3 pertama); tidak ada yang baru selama U3 ulang. Batas 131.072 |
| Antrean accept Apache | `ListenOverflows = ListenDrops = TCPReqQFullDrop = 0` di s4, s5, s6 |
| Worker Apache habis | `AH00161` = 0 sejak 08:40 UTC (batas 40 tidak pernah penuh) |
| 76 baris `upstream timed out` sejak 08:40 UTC | cocok dengan 16 + 34 + 26; **67 dari gateway s3**, 3 dari s1, 6 dari s2 (U3 pertama: 119 / 103 / 19). Timeout tidak merata antar gateway |
| `TCPSynRetrans` di container gateway (sejak container berdiri) | s1 1.172, s2 214, s3 1.628; sama dengan `TCPTimeouts`; `AttemptFails` 0. Yang hilang adalah SYN pertama |
| IPVS `conn_reuse_mode` | di jaringan `puisi_puisi` (tempat VIP 10.0.2.51) **sudah 0**, `expire_nodest_conn` 1 di s1, s2, s3 (kernel 6.18.62, Docker 25.0.18). Yang bernilai 1 hanya jaringan registry dan `ingress_sbox`, yang tidak dilewati jalur gateway ke poem. Dugaan "conn_reuse_mode membuang SYN" tidak berlaku untuk jalur ini |
| Reproduksi sintetis dari gateway (`wget`, 40 koneksi paralel, `/sehat`, ±570 req/s) | s1 ke VIP: 5.705 request, 0 gagal, 0 request >= 900 ms, maks 250 ms; s3 ke VIP: 5.023 request, 0 lambat, `TCPSynRetrans` +0; s3 langsung ke task: 5.211 request, 0 lambat. **Tidak bisa direproduksi** dengan beban sintetis |

Percobaan `docker service update --endpoint-mode dnsrr puisi_poem-service` (09:12 UTC) **tidak menghasilkan keadaan bersih** dan dikembalikan ke `vip`: DNS gateway tetap menyertakan VIP lama 10.0.2.51 di samping tiga IP task (.150, .151, .152) sehingga ±1/4 request masih lewat IPVS, sehingga hasil ukur akan tercampur dan berisiko 504 palsu bila entri basi itu hilang. Sesudah dikembalikan ke `vip`, `service inspect` menampilkan VIP baru 10.0.2.153 yang tidak terjangkau dari gateway, sementara gateway tetap memakai 10.0.2.51 yang terjangkau. Gateway di-rolling-restart (`--force`, 09:21 UTC) dan diverifikasi di s1, s2, s3: DNS = 10.0.2.51, 10 dari 10 request lewat gateway sukses. **Jangan membolak-balik `endpoint-mode` di Swarm yang sedang dipakai uji**; Docker 25.0.18 meninggalkan sisa. Bila dnsrr mau dicoba, lakukan dari awal dengan stack baru (`stack.yaml`: `endpoint_mode: dnsrr` di poem-service).

**Status penyebab 504 (jujur):** dua penyebab terbukti dan sudah diperbaiki (memori/swap oleh 150 worker, tabel conntrack penuh). Sisa 504 connect 3 detik dan keterlambatan 1,0 detik di tahap 40 sampai 160 **belum terjelaskan**: SYN pertama ke VIP hilang, terkonsentrasi di satu gateway (s3), dan tidak bisa direproduksi dengan beban sintetis. Dicatat sebagai keterbatasan Scalable pada jalur VIP Swarm di bawah beban nyata.

### 10d. Skenario 3 dan 4 (29 Nov 2026)

**Skenario 3, mode produksi (09:46:31 sampai 09:48:55 UTC, angka dari Pison).** rps sukses Single 3.198 dan Scalable 3.327 (1,04 kali), P99 8 ms dan 17 ms, cache HIT sekitar 98%, 429 sekitar 24% (batas produksi per IP, satu penembak). Penembak jenuh sejak 40 pengguna (CPU 78 sampai 92%), jadi angka ber-`*` adalah batas bawah. Kesimpulan: di produksi cache gateway menutupi beda arsitektur, sebab itu skenario 1 dan 2 memakai mode uji.

**Skenario 4, Scalable saja, 24 pengguna selama 600 detik (penembak mulai 10:00:53 UTC).** Kejadian dipicu dari CloudShell Ridlo; jam UTC detik berikut dicocokkan dengan CSV mentah penembak.

| Kejadian | Jam (UTC) | Hasil |
|---|---|---|
| 4a: `docker service scale puisi_redis-3=0` (master Redis, di s3) | 10:02:10 | Sentinel `+sdown` 10:02:16.769, `+odown` 10:02:16.841, `+switch-master` ke redis-1 pada **10:02:18.969** (8 detik sesudah scale 0); 3 Sentinel sepakat, tilt 0 |
| 4a: `scale puisi_redis-3=1` | 10:02:24 | redis-3 kembali sebagai replika (slave) pada 10:02:36; redis-1 master dengan 2 replika tersambung |
| 4a: probe `GET /api/puisi` 1 per detik | 10:02:06 sampai 10:04:09 | 113 probe, 0 bukan 200 |
| 4b: Stop s4 (PRIMARY poem-db-1) | 10:04:52 | s4 berhenti total 10:05:25 (33 detik) |
| 4b: saat s4 mati (snapshot 10:06:25) | | PRIMARY poem-db pindah ke **poem-db-3 (s6)**; 40 dari 44 layanan penuh (poem-service, poem-relay, poem-consumer, klasifikasi-genre 3/2, 1 node Down); `uji_e2e.py` lewat ALB 10 dari 10 tahap LULUS (register, login, kirim puisi, detail, tag, genre, emosi, audio, pencarian) |
| 4b: Start s4 | 10:06:46 | s4 running 10:07:04; 10:07:22 (150 detik sejak Stop): **44 layanan penuh**, poem-db-1 kembali sebagai SECONDARY, PRIMARY tetap poem-db-3 |
| 4b: pemantau lewat ALB selama s4 mati | 10:04:09 sampai 10:11:33 | 420 baris, tidak ada yang bukan 200 atau 202; GET 418 (gagal 0); tulis 84 (gagal 0, kirim ulang 0 kali) |

**Keanehan sebelum kejadian pertama (Pison, 10:01:05 sampai 10:01:50 UTC).** Penembak mencatat 145 galat 504 dan throughput turun dua kali, masing-masing sekitar 10 detik, sebelum 4a dipicu (10:02:10). Dugaan awal Pison: gateway "memanas" sesudah dikembalikan ke mode uji pukul 09:57 (rolling selesai 09:56:36); itu tidak terbukti. Log gateway (`docker service logs`, hanya `--since 09:55`, hanya baca) menunjukkan: 149 baris `upstream timed out` sejak 09:55, **148 di menit 10:01** (pertama 10:01:09.977 UTC) dan 1 di 10:09 (10:09:33), semuanya `while connecting to upstream` ke VIP poem-service 10.0.2.51:8080, dan **148 dari gateway di host s3** (1 dari s2, 0 dari s1). Ini tanda tangan yang sama dengan U3 (SYN pertama ke VIP hilang, terkonsentrasi di gateway s3, 504 tepat 3,002 ms), bukan pemanasan umum: gateway sudah berjalan sekitar 5 menit, dan dua gateway lain nyaris bersih. Jadi catatan ini masuk keterbatasan yang sama dengan sisa 504 di bagian 10c (jalur VIP Swarm di bawah beban nyata, penyebab belum terjelaskan). Dari 10:02 sampai 10:09 tidak ada lonjakan 504 di log gateway selama failover Redis dan s4 mati. Yang tidak bisa dipastikan dari log ini: mengapa gejala muncul saat beban stabil 24 pengguna dan hanya selama 45 detik. Pison menyimpan linimasa kejadian di `skenario4-kegagalan/kejadian-ridlo-dan-kecocokan.md` (di sisi Pison).

**Scalable tidak sehat sesudah skenario 4 (10:27 sampai 10:37 UTC) dan pemulihannya.** Penembak Pison dan `curl` mendapat sekitar 40% `GET /api/puisi/<id>` dengan 503 `Layanan basis data sedang tidak tersedia.` (±0,6 detik; Single 0 dari 10), sisanya 404 normal; galeri (`?hal=1`) 20 dari 20 OK; isi ulang galeri (skenario 2) hanya 69 dari 100 diterima (286 kirim ulang). Pemeriksaan (hanya baca, lalu satu tindakan): (1) uji langsung ke tiap replika poem-service di s4, s5, s6: detail x40 hasilnya 404 / 503 = 6 / 34 (s5) dan 5 / 35 (s6), jadi **semua replika sama**, bukan hanya yang di s4; (2) dari dalam tiap replika, **ketujuh host DB** (router-1/2 pada 6446 dan 6447, poem-db-1/2/3) menjawab `SQLSTATE[HY000] [1040] Too many connections`; (3) log poem-service sejak 10:20: 8.556 baris, 2.567 baris "Semua node database tulis sedang diputus circuit breaker" (akibat), 100+11 "Tidak ada node database tulis (Primary) yang terjangkau: ... [1040] Too many connections"; (4) di ketiga node `max_connections = 100`, `Threads_connected` = 101 (batas ditambah jatah root), `Max_used_connections` = 101, `Connection_errors_max_connections` = 73 / 210 / 662 (s4 / s5 / s6); 98 koneksi `Sleep` per node dari akun `poem` lewat IP router, idle rata-rata 194 sampai 1.697 detik (maks ±30 menit). **Penyebab:** koneksi MySQL persisten Apache poem-service (`DB_PERSISTEN=1`, `MaxConnectionsPerChild 0`) tidak terlepas dan memenuhi `max_connections` 100 sesudah failover (4b) mengganti PRIMARY ke poem-db-3. Dugaan "replika masih menunjuk ke poem-db-1" tidak terbukti. **Pemulihan:** `docker service update --force --update-parallelism 1 --update-delay 10s puisi_poem-service` (10:37:02 sampai 10:37:28 UTC); sesudahnya detail x30 lewat ALB = 30 kali 404 (0 kali 503), galeri 20 dari 20 OK, tiap replika detail x40 = 40 kali 404, `Threads_connected` 31 / 35 / 74 dari 100. **Risiko yang masih ada (belum diperbaiki):** dengan 3 replika x 40 worker dan koneksi persisten, jumlah koneksi bisa melewati 100 lagi di bawah beban atau sesudah failover (primary sudah 74 lima menit sesudah restart). Opsi: naikkan `max_connections` di tiga node DB (jumlah koneksi idle membebani memori server 2 GB), atau `DB_PERSISTEN=0` (tombol darurat (a) di `override-9server.yaml`), atau turunkan `MaxRequestWorkers`. Setelah failover DB, restart poem-service (`--force`) dan cek `Threads_connected`.

Setelah run: `9server.sh bersihkan` menghapus 3 akun uji dan 185 puisi uji (sisa 0), Redis galeri dan pencarian dibuat basi, 44 layanan penuh. Peran akhir: master Redis redis-1, PRIMARY poem-db poem-db-3 (s6). Catatan jujur: 4c (matikan satu layanan, `henti`) belum diuji; 4b hanya satu server (s4), tidak ada s2 atau server gateway. Beban 24 pengguna adalah 60% dari tahap terakhir yang lulus SLO di Scalable (40), jadi ringan. Gateway Scalable dikembalikan ke mode uji (`v4-gw-stres`); kembalikan ke produksi dengan `9server.sh mode produksi` sebelum demo.

## 11. Keterbatasan dan revisi

Diisi dengan angka sesudah run. Yang sudah pasti benar saat ini:
- Penembak hanya `t3.small`; jumlah penembak dan tahap yang dibatasi klien ditulis di sini.
- Penembak punya sedikit IP, jadi throttling per IP di skenario 3 tidak mewakili trafik nyata.
- `t3.small` burstable dengan kredit `unlimited`: CPU tidak diperlambat, kelebihannya ditagih (`CPUSurplusCreditsCharged` dicatat).
- Single memakai swap (RAM tersedia 286 dari 1909 MB sesudah e2e, `PANDUAN-DEPLOY-AWS-1-SERVER.md`). Porsi perlambatan dari memori dan dari CPU ditulis dari `vmstat` dan `EBSReadBytes`.
- Scalable adalah 9 server tetap: tidak ada autoscaling (10.5.4), dan sandbox menghentikan instance ke-10.
- CloudWatch bawaan per 5 menit dan tanpa memori; apakah detailed monitoring 1 menit diizinkan sandbox ditulis di sini.
- Sesi lab sekitar 3 jam lalu semuanya dihapus, jadi setiap uji dijalankan di deploy baru.
- Uji server mati 28 Nov dengan beban ringan, bukan beban stres (bagian 5).
- Panel dan registry tidak terbuka ke internet, tetapi memakai sandi bawaan atau tanpa autentikasi di jaringan internal (bagian 7). ALB Scalable masih bisa dijangkau langsung lewat HTTP.
- Sisa SPOF Hands On 3: S1 Redis Sentinel dan S3 tarik image sudah ditutup (bukti di `bukti-revisi-handson-3/` dan bagian 11a `PANDUAN-DEPLOY-AWS.md`); S2 SeaweedFS masih usulan, dan audio memang berhenti saat s7 mati.
