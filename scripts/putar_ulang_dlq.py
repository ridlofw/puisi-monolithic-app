"""Memutar ulang pesan dari dead letter queue ke queue kerjanya, misalnya sesudah OpenSearch pulih.

Masalah yang ditangani: saat OpenSearch mati, search-consumer mencoba tiap event 3 kali (jeda 1 s dan 2 s), lalu
event dipindah ke q.pencarian-indeks.dlq. Tidak ada yang mengambilnya kembali, sehingga puisi yang dikirim,
di-tag, atau dianalisis selama gangguan tidak pernah muncul atau tidak pernah diperbarui di pencarian.

    python scripts/putar_ulang_dlq.py                    lihat isi DLQ saja (tidak memindah apa pun)
    python scripts/putar_ulang_dlq.py --ya               pindahkan semua pesan DLQ ke q.pencarian-indeks
    python scripts/putar_ulang_dlq.py --ya --batas 10    pindahkan paling banyak 10 pesan
    python scripts/putar_ulang_dlq.py --dlq q.auto-tagging.dlq --ya     DLQ lain, tujuan = nama tanpa .dlq

Cara kerja dan pengaman:
- Pesan diambil SATU per satu dari DLQ, disalin dulu ke berkas cadangan (JSON per baris), lalu diterbitkan ke
  queue tujuan lewat exchange bawaan. Bila penerbitan gagal, pesan dikembalikan ke DLQ; bila itu juga gagal,
  isinya tetap ada di berkas cadangan.
- Header x-percobaan dan x-death dibuang supaya consumer menganggapnya pesan baru (3 percobaan lagi).
  Header x-diputar-ulang ditambahkan sebagai jejak.
- Jumlah yang diproses dibatasi pada isi DLQ saat skrip mulai, jadi pesan yang gagal lagi dan kembali ke DLQ
  tidak diputar berulang-ulang dalam satu kali jalan.
- Aman diulang: search-consumer menyimpan dengan doc_as_upsert per puisi_id, jadi pesan ganda tidak
  menggandakan dokumen.
- --opensearch URL (opsional) memeriksa /_cluster/health dulu dan menolak memutar bila klaster merah atau
  tidak terjangkau, karena pesan hanya akan kembali ke DLQ.
- Mode lihat (tanpa --ya) mengambil --intip pesan pertama (bawaan 5) dalam SATU permintaan lalu mengembalikannya
  ke DLQ. Satu permintaan, karena quorum queue menaruh pesan yang dikembalikan di depan antrean: lima permintaan
  terpisah akan menampilkan pesan yang sama lima kali.
- Pengembalian pesan oleh mode lihat: sampai RabbitMQ 4.2 setiap pengembalian menaikkan delivery-count, dan pesan
  yang melewati delivery-limit (bawaan 20) di-dead-letter atau dibuang; DLQ ini tidak punya dead letter exchange.
  Sejak RabbitMQ 4.3 pengembalian biasa hanya menaikkan acquired-count dan tidak dihitung terhadap batas itu
  (https://www.rabbitmq.com/blog/2026/04/23/rabbitmq-4.3-release). Proyek ini memakai rabbitmq:4-management
  (teruji di 4.4.1: satu pesan diambil 34 kali dan tetap ada), jadi risikonya hanya berlaku bila image disematkan
  ke 4.0 sampai 4.2. Mode --ya tidak mengembalikan pesan, jadi tidak terkena.

Di AWS (port management RabbitMQ tidak dibuka), jalankan dari container di jaringan Swarm, misalnya:
    docker run --rm --network puisi_puisi -v /opt/puisi:/app:ro -w /app -e RABBITMQ_API=http://rabbitmq-1:15672/api \\
        python:3.12-alpine python scripts/putar_ulang_dlq.py --opensearch http://opensearch:9200 --ya
"""
import argparse
import datetime
import json
import os
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rabbit  # noqa: E402

# header yang dibuang sebelum diterbitkan ulang: penghitung percobaan consumer, penghitung pengiriman quorum queue
# (x-delivery-count, x-acquired-count sejak RabbitMQ 4.3), dan jejak dead letter RabbitMQ
HEADER_DIBUANG = {'x-percobaan', 'x-death', 'x-delivery-count', 'x-acquired-count', 'x-first-death-exchange', 'x-first-death-queue',
                  'x-first-death-reason', 'x-last-death-exchange', 'x-last-death-queue', 'x-last-death-reason'}
# properti AMQP yang disalin apa adanya
PROPERTI_DISALIN = ('content_type', 'content_encoding', 'delivery_mode', 'priority', 'correlation_id',
                    'message_id', 'type', 'timestamp', 'app_id')


def q(nama):
    return urllib.parse.quote(nama, safe='')


def info_queue(nama):
    return rabbit.panggil('GET', '/queues/%s/%s' % (rabbit.VHOST, q(nama)))


def ambil(dlq):
    """Ambil satu pesan dan hapus dari DLQ."""
    hasil = rabbit.panggil('POST', '/queues/%s/%s/get' % (rabbit.VHOST, q(dlq)), {
        'count': 1,
        'ackmode': 'ack_requeue_false',
        'encoding': 'auto',
        'truncate': 5000000,
    })
    return hasil[0] if hasil else None


def intip(dlq, jumlah):
    """Ambil sampai `jumlah` pesan dalam SATU permintaan lalu kembalikan semuanya ke DLQ.

    Satu permintaan, bukan satu per pesan: quorum queue menaruh pesan yang dikembalikan di depan antrean,
    jadi permintaan satu-satu berulang akan mendapat pesan yang sama.
    """
    return rabbit.panggil('POST', '/queues/%s/%s/get' % (rabbit.VHOST, q(dlq)), {
        'count': jumlah,
        'ackmode': 'ack_requeue_true',
        'encoding': 'auto',
        'truncate': 50000,
    }) or []


def terbitkan(tujuan, pesan, headers):
    """Terbitkan ke queue lewat exchange bawaan. True bila RabbitMQ melaporkan pesan ter-route."""
    prop = {k: v for k, v in (pesan.get('properties') or {}).items() if k in PROPERTI_DISALIN}
    prop['delivery_mode'] = 2
    prop['headers'] = headers
    try:
        jawab = rabbit.panggil('POST', '/exchanges/%s/amq.default/publish' % rabbit.VHOST, {
            'properties': prop,
            'routing_key': tujuan,
            'payload': pesan['payload'],
            'payload_encoding': pesan.get('payload_encoding', 'string'),
        })
    except SystemExit as e:  # rabbit.panggil keluar dengan SystemExit saat HTTP gagal
        print('  galat terbit ke %s: %s' % (tujuan, e))
        return False
    return bool(jawab and jawab.get('routed'))


def ringkas(pesan):
    """Satu baris keterangan: tipe event, puisi_id, percobaan terakhir, alasan dead letter."""
    headers = (pesan.get('properties') or {}).get('headers') or {}
    tipe = puisi_id = event_id = '?'
    if pesan.get('payload_encoding', 'string') == 'string':
        try:
            amplop = json.loads(pesan['payload'])
            tipe = amplop.get('tipe', '?')
            event_id = str(amplop.get('event_id', '?'))[:8]
            puisi_id = (amplop.get('data') or {}).get('puisi_id', '?')
        except (ValueError, AttributeError):
            tipe = 'bukan JSON'
    alasan = headers.get('x-first-death-reason') or '?'
    return 'tipe=%s puisi_id=%s event=%s percobaan=%s alasan=%s' % (
        tipe, puisi_id, event_id, headers.get('x-percobaan', 1), alasan)


def cek_opensearch(url):
    try:
        with urllib.request.urlopen(url.rstrip('/') + '/_cluster/health', timeout=8) as res:
            status = json.loads(res.read()).get('status')
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise SystemExit('OpenSearch %s tidak terjangkau (%s). Pesan tidak diputar.' % (url, e))
    print('OpenSearch: status %s' % status)
    if status not in ('green', 'yellow'):
        raise SystemExit('Klaster OpenSearch %s. Tunggu sampai green atau yellow; pesan tidak diputar.' % status)


def berkas_cadangan(pilihan):
    nama = 'dlq-cadangan-%s.jsonl' % datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    if pilihan:
        return pilihan
    for folder in (os.getcwd(), tempfile.gettempdir()):
        if os.access(folder, os.W_OK):
            return os.path.join(folder, nama)
    raise SystemExit('Tidak ada folder yang bisa ditulis untuk berkas cadangan; pakai --cadangan PATH.')


def main():
    ap = argparse.ArgumentParser(description='Putar ulang pesan dead letter queue ke queue kerjanya.')
    ap.add_argument('--dlq', default='q.pencarian-indeks.dlq', help='nama DLQ (bawaan q.pencarian-indeks.dlq)')
    ap.add_argument('--tujuan', help='queue tujuan (bawaan: nama DLQ tanpa akhiran .dlq)')
    ap.add_argument('--batas', type=int, default=0, help='paling banyak sekian pesan (0 = semua)')
    ap.add_argument('--ya', action='store_true', help='benar-benar memindahkan; tanpa ini hanya melihat')
    ap.add_argument('--intip', type=int, default=5, help='mode lihat: jumlah pesan yang diintip (bawaan 5)')
    ap.add_argument('--opensearch', help='URL OpenSearch untuk diperiksa sebelum memutar, mis. http://opensearch:9200')
    ap.add_argument('--cadangan', help='berkas cadangan JSON per baris (bawaan: dlq-cadangan-<waktu>.jsonl)')
    a = ap.parse_args()

    tujuan = a.tujuan or (a.dlq[:-4] if a.dlq.endswith('.dlq') else None)
    if not tujuan:
        raise SystemExit('Nama DLQ tidak berakhiran .dlq; sebutkan --tujuan.')

    info_dlq = info_queue(a.dlq)
    info_tujuan = info_queue(tujuan)
    jumlah = info_dlq.get('messages_ready', 0)
    if a.batas:
        jumlah = min(jumlah, a.batas)
    print('DLQ %s: %d pesan siap. Tujuan %s: %d pesan, %d consumer.' % (
        a.dlq, info_dlq.get('messages_ready', 0), tujuan,
        info_tujuan.get('messages_ready', 0), info_tujuan.get('consumers', 0)))
    if jumlah == 0:
        print('Tidak ada yang perlu diputar.')
        return

    if not a.ya:
        n = max(0, min(jumlah, a.intip))
        print('Mode lihat (tanpa --ya): %d pesan pertama, dikembalikan ke DLQ.' % n)
        for pesan in intip(a.dlq, n):
            print('  ' + ringkas(pesan))
        print('Belum ada yang dipindah. Untuk memindah: tambahkan --ya')
        return

    if info_tujuan.get('consumers', 0) == 0:
        print('PERINGATAN: queue tujuan belum punya consumer; pesan akan menunggu di sana sampai consumer menyala.')
    if a.opensearch:
        cek_opensearch(a.opensearch)
    else:
        print('Catatan: OpenSearch tidak diperiksa (tanpa --opensearch). Pastikan sudah pulih, '
              'atau pesan akan kembali ke DLQ.')

    path = berkas_cadangan(a.cadangan)
    print('Berkas cadangan: %s' % path)
    dipindah = dikembalikan = hilang = 0
    jejak = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    with open(path, 'a', encoding='utf-8') as cadangan:
        for i in range(jumlah):
            pesan = ambil(a.dlq)
            if not pesan:
                break
            cadangan.write(json.dumps(pesan, ensure_ascii=False) + '\n')
            cadangan.flush()
            headers_asli = (pesan.get('properties') or {}).get('headers') or {}
            headers = {k: v for k, v in headers_asli.items() if k not in HEADER_DIBUANG}
            headers['x-diputar-ulang'] = jejak
            if terbitkan(tujuan, pesan, headers):
                dipindah += 1
                print('  [%d/%d] dipindah   %s' % (i + 1, jumlah, ringkas(pesan)))
            elif terbitkan(a.dlq, pesan, headers_asli):
                dikembalikan += 1
                print('  [%d/%d] GAGAL, dikembalikan ke DLQ: %s' % (i + 1, jumlah, ringkas(pesan)))
            else:
                hilang += 1
                print('  [%d/%d] GAGAL terbit ke mana pun; isi ada di berkas cadangan: %s' % (
                    i + 1, jumlah, ringkas(pesan)))

    print('-- %d dipindah ke %s, %d dikembalikan ke DLQ, %d hanya ada di berkas cadangan' % (
        dipindah, tujuan, dikembalikan, hilang))
    print('Periksa beberapa detik lagi: python scripts/status_antrian.py  (DLQ harus 0 bila semua berhasil diproses)')
    sys.exit(0 if dikembalikan == 0 and hilang == 0 else 1)


if __name__ == '__main__':
    main()
