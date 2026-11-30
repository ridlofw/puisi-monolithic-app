# search-service

Pencarian puisi. PHP tanpa framework, OpenSearch lewat REST dengan curl. Pemilik: Evan.

| Proses | Berkas | Tugas |
|---|---|---|
| `search-service` (2 replika) | `public/index.php` | `GET /api/search?q=&genre=&tag=&hal=` |
| `search-consumer` (3 replika di Compose) | `bin/consumer.php` | mengonsumsi `q.pencarian-indeks` dan memperbarui indeks |

## Saat OpenSearch tidak tersedia

Request web ke OpenSearch melewati circuit breaker (`src/Pemutus.php`). Setelah 3 kegagalan beruntun sirkuit
terbuka 10 detik dan OpenSearch dilewati, lalu satu request uji menentukan sirkuit ditutup atau dibuka lagi.
Keadaan sirkuit disimpan per container. Consumer tidak memakai breaker, agar event yang gagal tetap diulang
lewat antrean.

Setiap query yang berhasil juga disimpan di Redis sebagai salinan tanpa versi selama 30 menit. Bila
OpenSearch gagal, salinan itu disajikan dengan `X-Cache-Layer: redis-basi` dan `basi: true`. Bila tidak ada
salinan, jawabannya 503.

`GET /sehat` hanya memeriksa bahwa proses web hidup dan tetap 200 saat OpenSearch mati, supaya container
tidak diganti justru ketika salinan basi dibutuhkan. Kolom `sirkuit_opensearch` (`closed`, `open`,
`half_open`) adalah keadaan terakhir yang tercatat, bukan pemeriksaan langsung ke OpenSearch.

## Puisi privat tidak bisa dicari

Setiap query selalu memuat syarat `must_not visibilitas = privat` dan `exists tgl_submit`
(`QueryBuilder::bangun`), tidak bisa dimatikan lewat parameter. Puisi tanpa nilai `visibilitas` dianggap
publik. Nilainya datang dari `data.visibilitas` pada `puisi.dibuat` (`publik` atau `privat`).

- Nilai tidak ada atau `null`: tidak ditulis, puisi dianggap publik dan dokumen lama tidak berubah.
- `publik` atau `privat`: ditulis setelah huruf kecil dan trim. Nilai lain (`rahasia`, string kosong,
  bukan teks) ditulis sebagai `privat`, jadi salah tulis menyembunyikan puisi, bukan membukanya.
- Puisi yang diubah menjadi privat harus menerbitkan `puisi.dibuat` lagi dengan `visibilitas: "privat"`.
  Consumer menimpa nilainya, dan puisi itu hilang dari pencarian.
- Event analisis tidak pernah menyentuh `visibilitas`.

## Sinkronisasi indeks (eventual consistency)

| Event | Kolom yang ditulis |
|---|---|
| `puisi.dibuat` | `judul`, `isi`, `penulis`, `tgl_submit`, `visibilitas` |
| `puisi.dianalisis` `auto-tagging` | `tag`, `kategori` |
| `puisi.dianalisis` `klasifikasi-genre` | `genre` |
| `puisi.dianalisis` `analisis-emosi`, `audio.siap` | tidak ada, di-ack saja |

Setiap event ditulis lewat `_update` dengan `doc_as_upsert` pada dokumen berid `puisi_id`, dan hanya
menulis kolomnya sendiri. Akibatnya:

- **Urutan event tidak penting.** Hasil analisis yang datang lebih dulu membuat dokumen sebagian, lalu
  `puisi.dibuat` melengkapinya. Dokumen sebagian itu belum bisa dicari karena belum punya `tgl_submit`, kolom yang hanya ditulis `puisi.dibuat`.
- **Idempoten.** Event yang sama dua kali menulis nilai yang sama pada id yang sama, jumlah dokumen tetap.
- **Tidak instan.** OpenSearch me-refresh indeks setiap detik, jadi puisi baru dapat dicari beberapa detik
  setelah event diterima, dan hasil analisis menyusul sesudah worker selesai.

Kegagalan mengikuti kontrak bagian 4: percobaan 1 dan 2 diterbitkan ulang ke queue dengan header
`x-percobaan` naik, percobaan 3 di-reject dan masuk `q.pencarian-indeks.dlq`. Consumer tidak berhenti
saat OpenSearch mati, ia hanya menggagalkan pesannya.

Setiap update menunggu refresh indeks sekitar 1 detik, jadi Compose menjalankan 3 consumer paralel pada
queue yang sama. Update memakai `retry_on_conflict=3` karena dua event satu puisi bisa mengenai dokumen yang
sama bersamaan. Deploy AWS (`deploy/aws/override-9server.yaml`) juga menjalankan 3 consumer, satu per server
pool pencarian: diuji 30 Nov 2026, 120 event indeks 99,9 s dengan 1 consumer menjadi 39,6 s dengan 3 consumer.

### Memutar ulang DLQ sesudah OpenSearch pulih

Saat OpenSearch mati, event yang datang gagal tiga kali dalam beberapa detik lalu masuk `q.pencarian-indeks.dlq`,
dan tidak ada yang mengambilnya kembali. Puisi yang dikirim, di-tag, atau dianalisis selama gangguan tidak muncul
atau tidak diperbarui di pencarian. Hal yang sama terjadi pada deploy AWS dari nol, karena puisi uji dibuat
sebelum pencarian dipasang. Setelah OpenSearch pulih:

```
python scripts/putar_ulang_dlq.py           # lihat isi DLQ, tidak memindah apa pun
python scripts/putar_ulang_dlq.py --ya      # pindahkan kembali ke q.pencarian-indeks
```

Setiap pesan disalin dulu ke berkas cadangan, header percobaan dibuang supaya consumer mencoba tiga kali lagi,
dan pesan yang gagal diterbitkan dikembalikan ke DLQ. Aman diulang karena consumer memakai `doc_as_upsert`.
Di AWS skrip dijalankan dari container di jaringan Swarm; perintahnya ada di kepala skrip.

## Cache

Dua lapis, keduanya menjaga aturan "puisi privat tidak muncul" karena yang disimpan adalah jawaban query yang
sudah difilter.

| Lapis | Di mana | TTL | Dibuang oleh |
|---|---|---|---|
| Nginx `proxy_cache` | gateway, key memuat query string | 10 detik | kedaluwarsa |
| Redis cache-aside | search-service, key `cari:v{versi}:{sha1 parameter}` | 120 detik | naiknya `cari:versi` |

- Parameter dibersihkan sebelum di-hash (`QueryBuilder::parameter`), jadi urutan parameter, spasi, dan
  huruf besar kecil tidak membuat entri ganda.
- Consumer menjalankan `INCR cari:versi` setiap kali sebuah event benar-benar mengubah indeks. Key lama tidak
  dihapus, hanya tidak terbaca lagi. Event ganda (OpenSearch menjawab `noop`) tidak membuang cache.
- Consumer menulis dengan `refresh=wait_for`, jadi versi baru hanya naik setelah perubahan bisa dicari.
  Tanpa itu, pencarian yang datang di antara tulis dan refresh akan menyimpan hasil basi di key baru.
- `X-Cache-Layer` bernilai `redis`, `opensearch`, atau `redis-basi`. Lapisan Nginx terlihat di `X-Cache-Status`. Lewat
  gateway, jawaban yang sama dalam 10 detik datang dari Nginx dan membawa `X-Cache-Layer` aslinya,
  jadi untuk menguji Redis panggil search-service langsung.
- Redis mati: `Cache::versi()` mengembalikan null dan pencarian jalan dari OpenSearch. Consumer tidak
  menggagalkan pesan hanya karena Redis, jadi bila Redis tidak terjangkau saat indeks berubah, hasil lama yang
  masih tersimpan hidup paling lama 120 detik.

## Uji

```
docker compose run --rm --no-deps search-service vendor/bin/phpunit
docker compose exec -T search-service php bin/indeks_contoh.php     # data contoh langsung ke indeks
python scripts/kirim_event.py puisi.dibuat services/pencarian/data/event-dibuat-publik.json
```
