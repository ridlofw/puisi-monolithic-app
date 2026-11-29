"""Stress test pembanding Single vs Scalable lewat ALB masing-masing (docs/STRESS-TEST.md, Bab 10.5).

    python3 scripts/stres_banding.py --target single=http://ALB1 --target scalable=http://ALB2 --skenario 1
    python3 scripts/stres_banding.py --cepat                       demo kelas: skenario 1, 3 tahap x 8 detik per versi
    python3 scripts/stres_banding.py --skenario 2 --jumlah 300     300 kirim puisi, ukur waktu sampai tag dan genre selesai
    python3 scripts/stres_banding.py --skenario 4 --pengguna 200 --detik 600 --target scalable=http://ALB2
    python3 scripts/stres_banding.py gabung bukti-stres/A bukti-stres/B     satukan hasil beberapa penembak

Target juga bisa dari STRES_TARGET="single=http://...,scalable=http://..." (ditulis deploy/aws/penembak.sh di penembak).
Skenario 1, 2, 4 butuh gateway mode uji (tanpa cache, header X-Upstream); skenario 3 butuh gateway produksi.
Mode dikenali dari header X-Upstream dan dicatat di meta.json. Galat = 5xx, habis waktu (10 detik), atau putus; 429 dihitung terpisah.
Tahap dengan CPU penembak di atas 70 persen ditandai "dibatasi klien" dan tidak dipakai untuk menentukan titik jenuh dan titik hancur.
"""
import argparse
import csv
import gzip
import http.client
import json
import multiprocessing as mp
import os
import random
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import uji_stres  # noqa: E402

SLO_P99_MS = uji_stres.SLO_P99 * 1000
SLO_GALAT_PERSEN = uji_stres.SLO_GALAT * 100
BATAS_KLIEN = 70.0
BATAS_TOTAL = 5.0
WIB = timezone(timedelta(hours=7))
TAHAP = {'1': [10, 40, 80, 160, 320, 480, 640], '3': [10, 40, 160, 320]}
CEPAT = [10, 40, 160]
KOLOM_CSV = ['skenario', 'versi', 'pengguna', 'waktu', 'jenis', 'status', 'ms', 'upstream', 'gateway', 'cache']
BAIT = [
    'Pergi ke pasar membeli padi,\nPulang ke rumah membawa pinang,\nJika engkau berbaik hati,\nHidup bersama terasa tenang.',
    'Senja turun di tepi laut,\nAngin membawa rindu yang jauh,\nBulan pucat di balik kabut,\nHati menanti tak pernah luruh.',
    'Hujan pagi membasahi kota,\nJalan tua sunyi dan basah,\nKupandang wajahmu dalam cerita,\nKenangan lama tak pernah pudar.',
]


# ---------------------------------------------------------------- HTTP dengan koneksi tetap per pengguna virtual

class Klien:
    def __init__(self, url):
        u = urllib.parse.urlsplit(url)
        self.host, self.port, self.conn, self.dipakai = u.hostname, u.port or 80, None, 0

    def tutup(self):
        if self.conn:
            self.conn.close()
        self.conn, self.dipakai = None, 0

    def minta(self, metode, path, isi=None, kepala=None):
        """Kembalikan (status, badan, header penting). Status 0 berarti putus atau habis waktu."""
        for _ in range(2):
            if self.conn is None:
                self.conn = http.client.HTTPConnection(self.host, self.port, timeout=10)
            bekas = self.dipakai > 0
            try:
                self.conn.request(metode, path, body=isi, headers=kepala or {})
                res = self.conn.getresponse()
                badan = res.read()
                self.dipakai += 1
                h = {'up': res.getheader('X-Upstream', ''), 'gw': res.getheader('X-Gateway', ''),
                     'cache': res.getheader('X-Cache-Status', ''), 'retry': res.getheader('Retry-After', ''),
                     'jenis': res.getheader('Content-Type', '')}
                if (res.getheader('Connection') or '').lower() == 'close':
                    self.tutup()
                return res.status, badan, h
            except (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError):
                self.tutup()
                # koneksi lama yang ditutup server saat diam boleh diulang sekali; koneksi baru yang putus adalah galat
                if bekas:
                    continue
                return 0, b'', {}
            except (socket.timeout, OSError, http.client.HTTPException):
                self.tutup()
                return 0, b'', {}
        return 0, b'', {}


def json_atau_none(badan):
    try:
        return json.loads(badan.decode('utf-8'))
    except (ValueError, UnicodeDecodeError):
        return None


# ---------------------------------------------------------------- beban baca (skenario 1, 3, 4)

def pemilih(campuran, ids):
    ids = ids or [1]
    if campuran == 'baca':
        def pilih():
            if random.random() < 0.5:
                return '/api/puisi?hal=%d' % random.randint(1, 5), 'galeri'
            return '/api/puisi/%d' % random.choice(ids), 'detail'
    else:
        def pilih():
            p = uji_stres.pilih_path(max(ids), ids)
            return p, 'galeri' if '?hal=' in p else 'cari' if p.startswith('/api/search') else 'detail'
    return pilih


def pengguna_virtual(url, pilih, batas, hasil):
    k, catatan = Klien(url), []
    while time.time() < batas:
        path, jenis = pilih()
        t0, p0 = time.time(), time.perf_counter()
        st, _, h = k.minta('GET', path)
        catatan.append((round(t0, 3), jenis, st, round((time.perf_counter() - p0) * 1000, 1),
                        h.get('up', ''), h.get('gw', ''), h.get('cache', '')))
    k.tutup()
    hasil.extend(catatan)


def jalankan_benang(url, campuran, ids, pengguna, batas):
    pilih, hasil = pemilih(campuran, ids), []
    benang = [threading.Thread(target=pengguna_virtual, args=(url, pilih, batas, hasil), daemon=True) for _ in range(pengguna)]
    for b in benang:
        b.start()
    for b in benang:
        b.join()
    return hasil


def proses_anak(url, campuran, ids, pengguna, batas, antre):
    antre.put(jalankan_benang(url, campuran, ids, pengguna, batas))


def baca_cpu():
    try:
        with open('/proc/stat') as f:
            n = [int(x) for x in f.readline().split()[1:]]
        return sum(n), n[3] + (n[4] if len(n) > 4 else 0)
    except OSError:
        return None


def persen_cpu(a, b):
    if not a or not b or b[0] == a[0]:
        return None
    return round(100.0 * (1 - (b[1] - a[1]) / (b[0] - a[0])), 1)


def beban(url, campuran, ids, pengguna, detik, proses):
    mulai = time.time()
    batas = mulai + detik
    cpu0 = baca_cpu()
    if proses <= 1 or pengguna < proses:
        rek = jalankan_benang(url, campuran, ids, pengguna, batas)
    else:
        antre, anak = mp.Queue(), []
        bagian = [pengguna // proses + (1 if i < pengguna % proses else 0) for i in range(proses)]
        for n in bagian:
            p = mp.Process(target=proses_anak, args=(url, campuran, ids, n, batas, antre))
            p.start()
            anak.append(p)
        rek = []
        for _ in anak:
            rek.extend(antre.get())
        for p in anak:
            p.join()
    return rek, mulai, persen_cpu(cpu0, baca_cpu())


# ---------------------------------------------------------------- ringkasan dan titik

def persentil(nilai, p):
    return uji_stres.persentil(nilai, p)


def hitung_kunci(rek, i):
    hasil = {}
    for r in rek:
        if r[i]:
            hasil[r[i]] = hasil.get(r[i], 0) + 1
    return dict(sorted(hasil.items(), key=lambda x: -x[1]))


def ringkas(rek, pengguna, detik, mulai, cpu):
    n = len(rek)
    akhir = mulai + detik
    selesai = sum(1 for r in rek if r[0] + r[3] / 1000.0 <= akhir)
    dur = [r[3] for r in rek]
    status = {}
    for r in rek:
        status[str(r[2])] = status.get(str(r[2]), 0) + 1
    galat = sum(1 for r in rek if r[2] == 0 or r[2] >= 500)
    # rps_sukses: hanya respons 1xx sampai 3xx yang selesai dalam jendela (bukan putus, 429, atau 5xx). 'rps' menghitung SEMUA respons
    # selesai, termasuk 500 yang cepat; saat server ambruk angka itu naik padahal yang sukses turun (U3 29 Nov, Single 1280: 2.409 vs 379).
    sukses = sum(1 for r in rek if 0 < r[2] < 400 and r[0] + r[3] / 1000.0 <= akhir)
    h = {
        'pengguna': pengguna, 'detik': detik, 'mulai': round(mulai, 3), 'request': n,
        'rps': round(selesai / float(detik), 1), 'rps_sukses': round(sukses / float(detik), 1),
        'p50_ms': round(persentil(dur, 0.50), 1), 'p95_ms': round(persentil(dur, 0.95), 1),
        'p99_ms': round(persentil(dur, 0.99), 1),
        'galat_persen': round(100.0 * galat / n, 2) if n else 100.0,
        'persen_429': round(100.0 * status.get('429', 0) / n, 2) if n else 0.0,
        'jumlah_5xx': sum(v for k, v in status.items() if k.isdigit() and int(k) >= 500),
        'jumlah_putus': status.get('0', 0), 'status': status,
        'upstream': hitung_kunci(rek, 4), 'gateway': hitung_kunci(rek, 5), 'cache': hitung_kunci(rek, 6),
        'cpu_penembak': cpu,
    }
    h['lulus_slo'] = n > 0 and h['p99_ms'] <= SLO_P99_MS and h['galat_persen'] <= SLO_GALAT_PERSEN
    h['dibatasi_klien'] = cpu is not None and cpu >= BATAS_KLIEN
    return h


def rps_ok(h):
    """rps sukses sebuah tahap. Hasil lama (meta.json sebelum rps_sukses ada) dihitung dari 'status' (jumlah respons 1xx sampai 3xx
    dibagi detik; sedikit berbeda karena memuat semua request, bukan hanya yang selesai dalam jendela); tanpa status, memakai rps."""
    if 'rps_sukses' in h:
        return h['rps_sukses']
    st, detik = h.get('status'), h.get('detik')
    if st and detik:
        return round(sum(v for k, v in st.items() if k.isdigit() and 0 < int(k) < 400) / float(detik), 1)
    return h['rps']


def titik(tahap):
    sah = [h for h in tahap if not h['dibatasi_klien']]
    t = {'jenuh': None, 'hancur_slo': None, 'lulus_terakhir': None, 'hancur_total': None, 'puncak': None,
         'tahap_dibatasi_klien': [h['pengguna'] for h in tahap if h['dibatasi_klien']]}
    if not sah:
        return t
    for a, b in zip(sah, sah[1:]):
        if rps_ok(b) < rps_ok(a) * 1.10:
            t['jenuh'] = b['pengguna']
            break
    for h in sah:
        if not h['lulus_slo']:
            t['hancur_slo'] = h['pengguna']
            break
        t['lulus_terakhir'] = h['pengguna']
    for h in sah:
        if h['galat_persen'] > BATAS_TOTAL:
            t['hancur_total'] = h['pengguna']
            break
    p = max(sah, key=rps_ok)
    t['puncak'] = {k: p[k] for k in ('pengguna', 'rps', 'p50_ms', 'p95_ms', 'p99_ms', 'galat_persen')}
    t['puncak']['rps_sukses'] = rps_ok(p)
    # penembak jenuh sebelum SLO patah: angka puncak dan lulus terakhir hanya batas bawah kemampuan server
    t['terpotong_klien'] = bool(t['tahap_dibatasi_klien']) and t['hancur_slo'] is None
    return t


# ---------------------------------------------------------------- tampilan

def jam():
    return datetime.now(WIB).strftime('%H:%M:%S WIB')


def cetak_kepala_tahap(versi):
    print('\n--- %s ---' % versi.upper(), flush=True)
    print('%8s %9s %9s %8s %8s %8s %8s %7s %6s %5s  %s' % ('pengguna', 'rps ok', 'rps semua', 'P50 ms', 'P95 ms', 'P99 ms',
                                                           'galat%', '429%', 'CPU%', 'gw', 'SLO'), flush=True)


def cetak_tahap(h):
    tanda = 'ok' if h['lulus_slo'] else 'LANGGAR'
    if h['dibatasi_klien']:
        tanda += ' (dibatasi klien)'
    print('%8d %9.1f %9.1f %8.1f %8.1f %8.1f %8.2f %7.2f %6s %5d  %s' % (
        h['pengguna'], rps_ok(h), h['rps'], h['p50_ms'], h['p95_ms'], h['p99_ms'], h['galat_persen'], h['persen_429'],
        '-' if h['cpu_penembak'] is None else '%.0f' % h['cpu_penembak'], len(h['gateway']), tanda), flush=True)


def teks_titik(nilai, tahap, kunci):
    if nilai is None:
        return 'tidak tercapai'
    sebelum = [h['pengguna'] for h in tahap if h['pengguna'] < nilai and not h['dibatasi_klien']]
    if kunci == 'hancur_slo':
        return 'antara %d dan %d' % (sebelum[-1], nilai) if sebelum else 'sudah di tahap pertama (%d)' % nilai
    return '%d pengguna' % nilai


def rasio(a, b):
    if not a or not b:
        return '-'
    return '%.2fx' % (float(b) / float(a))


def baris_banding(hasil, skenario):
    """Baris tabel akhir: (label, single, scalable, rasio)."""
    s, c = hasil.get('single', {}).get(skenario), hasil.get('scalable', {}).get(skenario)
    ts, tc = (s or {}).get('titik', {}), (c or {}).get('titik', {})
    ps, pc = ts.get('puncak') or {}, tc.get('puncak') or {}
    bs, bc = ts.get('terpotong_klien'), tc.get('terpotong_klien')

    def tanda(nilai, potong):
        return nilai if nilai is None or not potong else '%s *' % nilai

    def rasio_aman(a, b):
        r = rasio(a, b)
        return r if r == '-' or not (bs or bc) else r + ' *'

    baris = [
        ('rps puncak (sukses)', tanda(ps.get('rps_sukses', ps.get('rps')), bs), tanda(pc.get('rps_sukses', pc.get('rps')), bc),
         rasio_aman(ps.get('rps_sukses', ps.get('rps')), pc.get('rps_sukses', pc.get('rps')))),
        ('rps semua respons di tahap itu (termasuk galat)', ps.get('rps'), pc.get('rps'), ''),
        ('P99 saat puncak (ms)', ps.get('p99_ms'), pc.get('p99_ms'), ''),
        ('pengguna terakhir lulus SLO', tanda(ts.get('lulus_terakhir'), bs), tanda(tc.get('lulus_terakhir'), bc),
         rasio_aman(ts.get('lulus_terakhir'), tc.get('lulus_terakhir'))),
        ('titik jenuh', teks_titik(ts.get('jenuh'), (s or {}).get('tahap', []), 'jenuh') if s else None,
         teks_titik(tc.get('jenuh'), (c or {}).get('tahap', []), 'jenuh') if c else None, ''),
        ('titik hancur SLO', teks_titik(ts.get('hancur_slo'), (s or {}).get('tahap', []), 'hancur_slo') if s else None,
         teks_titik(tc.get('hancur_slo'), (c or {}).get('tahap', []), 'hancur_slo') if c else None, ''),
        ('titik hancur total', teks_titik(ts.get('hancur_total'), [], '') if s else None,
         teks_titik(tc.get('hancur_total'), [], '') if c else None, ''),
        ('gateway yang melayani', len(gabung_hitungan([x['gateway'] for x in (s or {}).get('tahap', [])])) or None,
         len(gabung_hitungan([x['gateway'] for x in (c or {}).get('tahap', [])])) or None, ''),
        ('tahap dibatasi klien', ', '.join(map(str, ts.get('tahap_dibatasi_klien') or [])) or '-' if s else None,
         ', '.join(map(str, tc.get('tahap_dibatasi_klien') or [])) or '-' if c else None, ''),
    ]
    return baris


BINTANG = '* penembak jenuh sebelum SLO patah: angka ini batas bawah kemampuan server, bukan batasnya; tambah penembak'


def ada_bintang(hasil, skenario):
    return any(((isi.get(skenario) or {}).get('titik') or {}).get('terpotong_klien') for isi in hasil.values())


def cetak_tabel_akhir(hasil, skenario):
    baris = baris_banding(hasil, skenario)
    garis = '=' * 78
    print('\n' + garis)
    print('   HASIL SKENARIO %s   (SLO: P99 <= %d ms dan galat <= %g persen)' % (skenario, SLO_P99_MS, SLO_GALAT_PERSEN))
    print(garis)
    print('   %-30s %14s %14s %10s' % ('', 'SINGLE', 'SCALABLE', 'RASIO'))
    for label, a, b, r in baris:
        print('   %-30s %14s %14s %10s' % (label, '-' if a is None else a, '-' if b is None else b, r))
    if ada_bintang(hasil, skenario):
        print('   ' + BINTANG)
    print(garis, flush=True)


# ---------------------------------------------------------------- data awal dan mode gateway

def kenali_target(nama, url):
    k = Klien(url)
    st, badan, h = k.minta('GET', '/api/puisi?hal=1')
    ids, hal = [], 1
    while st == 200 and hal <= 40:
        data = (json_atau_none(badan) or {}).get('data') or []
        if not data:
            break
        ids += [p['id'] for p in data if isinstance(p, dict) and 'id' in p]
        hal += 1
        st, badan, _ = k.minta('GET', '/api/puisi?hal=%d' % hal)
    k.tutup()
    mode = 'uji' if h.get('up') else ('produksi' if h else 'tidak terjangkau')
    return {'versi': nama, 'mode_gateway': mode, 'jumlah_puisi_terbaca': len(ids), 'ids': sorted(set(ids))}


def periksa_mode(info, skenario, paksa):
    perlu = 'produksi' if skenario == '3' else 'uji'
    if info['mode_gateway'] == perlu:
        return True
    pesan = '[PERINGATAN] %s: gateway terbaca %s, skenario %s butuh mode %s' % (info['versi'], info['mode_gateway'], skenario, perlu)
    print(pesan, flush=True)
    if paksa:
        print('  dilanjutkan karena --paksa; dicatat di meta.json', flush=True)
        return True
    print('  ganti mode dulu (9server.sh mode %s / 1server.sh mode %s), atau pakai --paksa' % (perlu, perlu), flush=True)
    return False


# ---------------------------------------------------------------- skenario

def skenario_bertahap(skenario, versi, url, ids, daftar, detik, jeda, proses, penulis):
    campuran = 'baca' if skenario == '1' else 'asli'
    cetak_kepala_tahap(versi)
    tahap, upstream = [], {}
    for n in daftar:
        rek, mulai, cpu = beban(url, campuran, ids, n, detik, proses)
        h = ringkas(rek, n, detik, mulai, cpu)
        tahap.append(h)
        for k, v in h['upstream'].items():
            upstream[k] = upstream.get(k, 0) + v
        penulis.tulis(skenario, versi, n, rek)
        cetak_tahap(h)
        if h['galat_persen'] > BATAS_TOTAL:
            print('   berhenti: titik hancur total (galat di atas %g persen)' % BATAS_TOTAL, flush=True)
            break
        if len(tahap) >= 2 and tahap[-1]['dibatasi_klien'] and tahap[-2]['dibatasi_klien']:
            print('   berhenti: penembak jenuh dua tahap berturut-turut; tambah penembak untuk tahap lebih tinggi', flush=True)
            break
        time.sleep(jeda)
    return {'tahap': tahap, 'titik': titik(tahap), 'upstream_total': upstream}


def skenario_tetap(versi, url, ids, pengguna, detik, proses, penulis, jendela=5):
    """Skenario 4: beban tetap, deret per jendela 5 detik dicetak langsung (jam UTC untuk disandingkan dengan log CloudShell)."""
    print('\n--- %s: beban tetap %d pengguna selama %d detik ---' % (versi.upper(), pengguna, detik), flush=True)
    print('%-10s %10s %8s %8s %8s %6s %6s' % ('jam UTC', 'epoch', 'rps', 'P99 ms', 'galat%', '5xx', 'putus'), flush=True)
    hasil, selesai = {}, threading.Event()

    def kerja():
        hasil['rek'], hasil['mulai'], hasil['cpu'] = beban(url, 'baca', ids, pengguna, detik, proses)
        selesai.set()

    # pengamat terpisah: satu Klien ringan mengukur tiap detik supaya deret tetap tampil langsung walau beban di proses lain
    threading.Thread(target=kerja, daemon=True).start()
    pantau, k, t_awal = [], Klien(url), time.time()
    berikut = t_awal + jendela
    jendela_ini = []
    while not selesai.is_set():
        t0, p0 = time.time(), time.perf_counter()
        st, _, _ = k.minta('GET', '/api/puisi?hal=1')
        jendela_ini.append((st, (time.perf_counter() - p0) * 1000))
        if time.time() >= berikut:
            dur = [d for _, d in jendela_ini]
            g = sum(1 for s, _ in jendela_ini if s == 0 or s >= 500)
            print('%-10s %10d %8s %8.1f %8.1f %6d %6d   (pengamat)' % (
                datetime.now(timezone.utc).strftime('%H:%M:%S'), int(time.time()), '-', persentil(dur, 0.99),
                100.0 * g / len(jendela_ini), sum(1 for s, _ in jendela_ini if s >= 500),
                sum(1 for s, _ in jendela_ini if s == 0)), flush=True)
            pantau.append(jendela_ini)
            jendela_ini, berikut = [], berikut + jendela
        time.sleep(max(0.0, 0.2 - (time.time() - t0)))
    k.tutup()
    rek = hasil['rek']
    penulis.tulis('4', versi, pengguna, rek)
    deret = deret_waktu(rek, hasil['mulai'], detik, jendela)
    print('\nderet lengkap dari semua pengguna virtual:', flush=True)
    for d in deret:
        print('%-10s %10d %8.1f %8.1f %8.2f %6d %6d' % (
            datetime.fromtimestamp(d['epoch'], timezone.utc).strftime('%H:%M:%S'), d['epoch'], d['rps'], d['p99_ms'],
            d['galat_persen'], d['jumlah_5xx'], d['jumlah_putus']), flush=True)
    h = ringkas(rek, pengguna, detik, hasil['mulai'], hasil['cpu'])
    return {'ringkasan': h, 'deret': deret}


def deret_waktu(rek, mulai, detik, jendela):
    kotak = {}
    for r in rek:
        i = int((r[0] - mulai) // jendela)
        kotak.setdefault(i, []).append(r)
    deret = []
    for i in range(int(detik // jendela) + 1):
        isi = kotak.get(i, [])
        if not isi:
            continue
        dur = [r[3] for r in isi]
        g = sum(1 for r in isi if r[2] == 0 or r[2] >= 500)
        deret.append({'epoch': int(mulai + i * jendela), 'rps': round(len(isi) / float(jendela), 1),
                      'p99_ms': round(persentil(dur, 0.99), 1), 'galat_persen': round(100.0 * g / len(isi), 2),
                      'jumlah_5xx': sum(1 for r in isi if r[2] >= 500), 'jumlah_putus': sum(1 for r in isi if r[2] == 0)})
    return deret


def skenario_olah(versi, url, jumlah, serentak, tunggu, penulis):
    """Skenario 2: kirim puisi lewat POST /api/puisi, lalu ukur waktu sampai auto-tagging dan klasifikasi-genre selesai."""
    print('\n--- %s: %d kiriman puisi, %d serentak ---' % (versi.upper(), jumlah, serentak), flush=True)
    k = Klien(url)
    akun = 'uji' + uuid.uuid4().hex[:8]
    kj = {'Content-Type': 'application/json'}
    st, _, _ = k.minta('POST', '/api/auth/register', json.dumps(
        {'username': akun, 'password': 'rahasia123', 'nama': 'Penguji Ketahanan', 'no_id': '0'}).encode(), kj)
    st2, badan, _ = k.minta('POST', '/api/auth/login', json.dumps({'username': akun, 'password': 'rahasia123'}).encode(), kj)
    token = ((json_atau_none(badan) or {}).get('data') or {}).get('token') if st2 == 200 else None
    k.tutup()
    if not token:
        print('   [GAGAL] register %s, login %s: tidak ada token' % (st, st2), flush=True)
        return {'galat': 'login gagal (register %s, login %s)' % (st, st2)}

    antre, kunci, diterima, catat_kirim = list(range(jumlah)), threading.Lock(), {}, []
    ulang = {'429': 0, 'lain': 0}

    def kirim():
        kl = Klien(url)
        while True:
            with kunci:
                if not antre:
                    break
                i = antre.pop()
            isi = json.dumps({'judul': 'Uji stres %d %s' % (i, akun[3:]), 'isi': BAIT[i % len(BAIT)],
                              'tgl_submit': time.strftime('%Y-%m-%d'), 'kategori': '', 'keyword': ''}).encode()
            kepala = dict(kj, Authorization='Bearer ' + token, **{'Idempotency-Key': uuid.uuid4().hex})
            for coba in range(6):
                t0, p0 = time.time(), time.perf_counter()
                s, b, h = kl.minta('POST', '/api/puisi', isi, kepala)
                ms = (time.perf_counter() - p0) * 1000
                with kunci:
                    catat_kirim.append((round(t0, 3), 'kirim', s, round(ms, 1), h.get('up', ''), h.get('gw', ''), ''))
                if s == 202:
                    pid = ((json_atau_none(b) or {}).get('data') or {}).get('id')
                    with kunci:
                        diterima[pid] = t0 + ms / 1000.0
                    break
                # kirim ulang dengan kunci yang sama, seperti web/js/kirim.js
                with kunci:
                    ulang['429' if s == 429 else 'lain'] += 1
                time.sleep(float(h.get('retry') or 1) if s == 429 else 1 + coba)
        kl.tutup()

    t_mulai = time.time()
    benang = [threading.Thread(target=kirim) for _ in range(serentak)]
    for b in benang:
        b.start()
    for b in benang:
        b.join()
    t_kirim = time.time() - t_mulai
    print('   %s kirim selesai %.1f detik: diterima %d dari %d, kirim ulang 429=%d lain=%d' % (
        jam(), t_kirim, len(diterima), jumlah, ulang['429'], ulang['lain']), flush=True)

    sumber = {'tag': 'auto-tagging', 'genre': 'klasifikasi-genre', 'emosi': 'analisis-emosi'}
    selesai = {pid: {} for pid in diterima if pid}
    batas = time.time() + tunggu
    catat_cek = []

    def cek(daftar):
        kl = Klien(url)
        for pid in daftar:
            t0, p0 = time.time(), time.perf_counter()
            s, b, _ = kl.minta('GET', '/api/puisi/%s' % pid)
            catat_cek.append((round(t0, 3), 'cek', s, round((time.perf_counter() - p0) * 1000, 1), '', '', ''))
            d = (json_atau_none(b) or {}).get('data') or {} if s == 200 else {}
            analisis = d.get('analisis') or {}
            for kunci_s, nama_s in sumber.items():
                if nama_s in analisis and kunci_s not in selesai[pid]:
                    selesai[pid][kunci_s] = time.time()
            if d.get('url_audio') and 'audio' not in selesai[pid]:
                selesai[pid]['audio'] = time.time()
        kl.tutup()

    while time.time() < batas:
        sisa = [p for p, s in selesai.items() if not ('tag' in s and 'genre' in s)]
        if not sisa:
            break
        bagi = [sisa[i::8] for i in range(8)]
        bn = [threading.Thread(target=cek, args=(x,)) for x in bagi if x]
        for b in bn:
            b.start()
        for b in bn:
            b.join()
        n = {x: sum(1 for s in selesai.values() if x in s) for x in ('tag', 'genre', 'emosi', 'audio')}
        print('   %s +%4.0f detik  tag %d/%d  genre %d/%d  emosi %d  audio %d' % (
            jam(), time.time() - t_mulai, n['tag'], len(selesai), n['genre'], len(selesai), n['emosi'], n['audio']), flush=True)
        time.sleep(3)
    penulis.tulis('2', versi, jumlah, catat_kirim + catat_cek)

    hasil = {'jumlah': jumlah, 'serentak': serentak, 'diterima': len(diterima), 'durasi_kirim_detik': round(t_kirim, 1),
             'kirim_ulang': ulang, 'status_kirim': {}}
    for r in catat_kirim:
        hasil['status_kirim'][str(r[2])] = hasil['status_kirim'].get(str(r[2]), 0) + 1
    for x in ('tag', 'genre', 'emosi', 'audio'):
        waktu = [s[x] for s in selesai.values() if x in s]
        lat = [s[x] - diterima[p] for p, s in selesai.items() if x in s]
        hasil[x] = {'selesai': len(waktu),
                    'detik_sampai_semua': round(max(waktu) - t_mulai, 1) if len(waktu) == len(selesai) and waktu else None,
                    'p50_detik': round(persentil(lat, 0.5), 1), 'p99_detik': round(persentil(lat, 0.99), 1)}
        if hasil[x]['detik_sampai_semua']:
            hasil[x]['puisi_per_detik'] = round(len(selesai) / hasil[x]['detik_sampai_semua'], 2)
    hasil['catatan'] = 'detik dihitung dari kiriman pertama; dicek tiap sekitar 3 detik, jadi ketelitian sekitar 3 detik'
    return hasil


# ---------------------------------------------------------------- bukti

class Penulis:
    def __init__(self, folder):
        self.folder, self.berkas = folder, {}

    def tulis(self, skenario, versi, pengguna, rek):
        jalur = os.path.join(self.folder, 'request-%s.csv.gz' % versi)
        baru = not os.path.exists(jalur)
        with gzip.open(jalur, 'at', newline='', encoding='utf-8') as f:
            w = csv.writer(f)
            if baru:
                w.writerow(KOLOM_CSV)
            for r in rek:
                w.writerow([skenario, versi, pengguna] + list(r))


def samarkan(url):
    # alamat ALB dan IP publik tidak boleh masuk repositori
    host = urllib.parse.urlsplit(url).hostname or ''
    host = re.sub(r'\d{6,}', '<id>', host)
    return re.sub(r'\b\d{1,3}(\.\d{1,3}){3}\b', '<ip>', host)


def perintah_aman(argv):
    # alamat target dan path folder lokal tidak ikut dicatat
    keluar, lewati = ['stres_banding.py'], False
    for x in argv:
        if lewati:
            keluar.append('<folder>')
            lewati = False
            continue
        lewati = x == '--folder'
        keluar.append(re.sub(r'//[^ ,]+', '//<alb>', x) if 'http' in x else x)
    return ' '.join(keluar)


def commit_lokal():
    try:
        return subprocess.run(['git', '-C', os.path.dirname(os.path.abspath(__file__)), 'log', '-1', '--format=%h %s'],
                              capture_output=True, text=True, timeout=5).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def waktu_dua(t):
    return {'utc': datetime.fromtimestamp(t, timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC'),
            'wib': datetime.fromtimestamp(t, WIB).strftime('%Y-%m-%d %H:%M:%S WIB'), 'epoch': round(t, 3)}


def simpan_semua(folder, meta, hasil):
    with open(os.path.join(folder, 'meta.json'), 'w', encoding='utf-8') as f:
        json.dump(meta, f, indent=2, ensure_ascii=False)
    for versi, isi in hasil.items():
        with open(os.path.join(folder, 'hasil-%s.json' % versi), 'w', encoding='utf-8') as f:
            json.dump(isi, f, indent=2, ensure_ascii=False)
    distribusi = {v: {sk: {'upstream': d.get('upstream_total'),
                           'gateway': gabung_hitungan([t['gateway'] for t in d.get('tahap', [])])}
                      for sk, d in isi.items() if isinstance(d, dict) and 'tahap' in d}
                  for v, isi in hasil.items()}
    distribusi['catatan'] = ('upstream = alamat poem-service dari header X-Upstream. Di Swarm poem-service dijangkau lewat VIP, jadi Scalable '
                             'menampilkan satu alamat; pembagian per replika dibaca dari CPU container di memori-uji.txt (9server.sh catat)')
    with open(os.path.join(folder, 'distribusi-upstream.json'), 'w', encoding='utf-8') as f:
        json.dump(distribusi, f, indent=2)
    with open(os.path.join(folder, 'ringkasan.md'), 'w', encoding='utf-8') as f:
        f.write(ringkasan_md(meta, hasil))
    with open(os.path.join(folder, 'laporan.html'), 'w', encoding='utf-8') as f:
        f.write(laporan_html(meta, hasil))


def gabung_hitungan(daftar):
    hasil = {}
    for d in daftar:
        for k, v in d.items():
            hasil[k] = hasil.get(k, 0) + v
    return hasil


def ringkasan_md(meta, hasil):
    b = ['# Ringkasan stress test %s' % meta['mulai']['wib'], '',
         'Penembak: %s (%s), commit penembak `%s`. Mode gateway: %s.' % (
             meta['penembak']['nama'], meta['penembak']['jumlah'], meta['commit_penembak'],
             ', '.join('%s %s' % (v, i['mode_gateway']) for v, i in meta['target'].items())), '']
    for sk in ('1', '3'):
        if not any(sk in isi for isi in hasil.values()):
            continue
        b += ['## Skenario %s' % sk, '', '| | Single | Scalable | Rasio |', '|---|---|---|---|']
        for label, x, y, r in baris_banding(hasil, sk):
            b.append('| %s | %s | %s | %s |' % (label, '-' if x is None else x, '-' if y is None else y, r or ''))
        b.append('')
        if ada_bintang(hasil, sk):
            b += [BINTANG, '']
        for versi, isi in hasil.items():
            if sk not in isi:
                continue
            b += ['**%s**' % versi.capitalize(), '',
                  '| Pengguna | rps sukses | rps semua | P50 ms | P95 ms | P99 ms | Galat | 429 | CPU penembak | SLO |', '|---|---|---|---|---|---|---|---|---|---|']
            for h in isi[sk]['tahap']:
                b.append('| %d | %.1f | %.1f | %.1f | %.1f | %.1f | %.2f %% | %.2f %% | %s | %s |' % (
                    h['pengguna'], rps_ok(h), h['rps'], h['p50_ms'], h['p95_ms'], h['p99_ms'], h['galat_persen'], h['persen_429'],
                    '-' if h['cpu_penembak'] is None else '%.0f %%' % h['cpu_penembak'],
                    ('ok' if h['lulus_slo'] else '**melanggar**') + (' (dibatasi klien)' if h['dibatasi_klien'] else '')))
            b.append('')
    if any('2' in isi for isi in hasil.values()):
        b += ['## Skenario 2', '', '| | Single | Scalable |', '|---|---|---|']
        s, c = hasil.get('single', {}).get('2', {}), hasil.get('scalable', {}).get('2', {})
        for label, f in [('diterima', lambda d: d.get('diterima')),
                         ('detik kirim', lambda d: d.get('durasi_kirim_detik')),
                         ('detik sampai semua ber-tag', lambda d: (d.get('tag') or {}).get('detik_sampai_semua')),
                         ('detik sampai semua ber-genre', lambda d: (d.get('genre') or {}).get('detik_sampai_semua')),
                         ('puisi per detik (tag)', lambda d: (d.get('tag') or {}).get('puisi_per_detik')),
                         ('puisi per detik (genre)', lambda d: (d.get('genre') or {}).get('puisi_per_detik')),
                         ('P99 tunggu tag (detik)', lambda d: (d.get('tag') or {}).get('p99_detik'))]:
            b.append('| %s | %s | %s |' % (label, f(s) if s else '-', f(c) if c else '-'))
        b.append('')
    for versi, isi in hasil.items():
        if '4' in isi:
            h = isi['4']['ringkasan']
            b += ['## Skenario 4 (%s)' % versi, '',
                  'Beban tetap %d pengguna %d detik: %d request, galat %.2f %%, 5xx %d, putus %d, P99 %.1f ms. Deret per 5 detik di hasil-%s.json.' % (
                      h['pengguna'], h['detik'], h['request'], h['galat_persen'], h['jumlah_5xx'], h['jumlah_putus'], h['p99_ms'], versi), '']
    return '\n'.join(b) + '\n'


def svg_garis(judul, seri, kunci, label_y, garis_slo=None):
    lebar, tinggi, kiri, bawah, atas, kanan = 560, 300, 60, 40, 30, 20
    titik_semua = [(h['pengguna'], h[kunci]) for _, tahap in seri for h in tahap]
    if not titik_semua:
        return ''
    # sumbu pengguna berjarak rata per tahap, karena tahap naik berlipat
    urutan = sorted(set(x for x, _ in titik_semua))
    posisi = {x: i for i, x in enumerate(urutan)}
    my = max([y for _, y in titik_semua] + ([garis_slo * 1.1] if garis_slo else [])) or 1
    sx = lambda x: kiri + 10 + (lebar - kiri - kanan - 20) * posisi[x] / float(max(1, len(urutan) - 1))  # noqa: E731
    sy = lambda y: tinggi - bawah - (tinggi - bawah - atas) * y / float(my)  # noqa: E731
    warna = {'single': '#c2410c', 'scalable': '#1d4ed8'}
    o = ['<svg viewBox="0 0 %d %d" role="img" aria-label="%s">' % (lebar, tinggi, judul),
         '<text x="%d" y="18" class="j">%s</text>' % (kiri, judul),
         '<line x1="%d" y1="%d" x2="%d" y2="%d" class="sb"/>' % (kiri, tinggi - bawah, lebar - kanan, tinggi - bawah),
         '<line x1="%d" y1="%d" x2="%d" y2="%d" class="sb"/>' % (kiri, atas, kiri, tinggi - bawah),
         '<text x="%d" y="%d" class="l">pengguna</text>' % (lebar - kanan - 60, tinggi - 8),
         '<text x="4" y="%d" class="l">%s</text>' % (atas - 6, label_y)]
    for i in range(5):
        y = my * i / 4.0
        o.append('<text x="%d" y="%d" class="l" text-anchor="end">%.0f</text>' % (kiri - 6, sy(y) + 4, y))
    for x in sorted(set(x for x, _ in titik_semua)):
        o.append('<text x="%d" y="%d" class="l" text-anchor="middle">%d</text>' % (sx(x), tinggi - bawah + 16, x))
    if garis_slo:
        o.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" class="slo"/><text x="%d" y="%.1f" class="l">SLO %d ms</text>' % (
            kiri, sy(garis_slo), lebar - kanan, sy(garis_slo), lebar - kanan - 80, sy(garis_slo) - 5, garis_slo))
    for nama, tahap in seri:
        pts = ' '.join('%.1f,%.1f' % (sx(h['pengguna']), sy(h[kunci])) for h in tahap)
        o.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="2.5"/>' % (pts, warna.get(nama, '#444')))
        for h in tahap:
            o.append('<circle cx="%.1f" cy="%.1f" r="3.5" fill="%s"/>' % (sx(h['pengguna']), sy(h[kunci]), warna.get(nama, '#444')))
    o.append('</svg>')
    return '\n'.join(o)


def laporan_html(meta, hasil):
    isi = []
    for sk in ('1', '3'):
        seri = [(v, d[sk]['tahap']) for v, d in hasil.items() if sk in d]
        if not seri:
            continue
        for _, tahap in seri:
            for h in tahap:
                h.setdefault('rps_sukses', rps_ok(h))  # hasil lama
        baris = ''.join('<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>' % (
            l, '-' if a is None else a, '-' if b is None else b, r) for l, a, b, r in baris_banding(hasil, sk))
        isi.append('<h2>Skenario %s</h2><div class="t"><table><tr><th></th><th>Single</th><th>Scalable</th><th>Rasio</th></tr>%s</table></div>'
                   '%s<div class="g">%s%s</div>' % (sk, baris, '<p>%s</p>' % BINTANG if ada_bintang(hasil, sk) else '', svg_garis('rps sukses per jumlah pengguna', seri, 'rps_sukses', 'rps'),
                                                 svg_garis('P99 per jumlah pengguna', seri, 'p99_ms', 'ms', SLO_P99_MS)))
    md = ringkasan_md(meta, hasil)
    return '''<!doctype html><html lang="id"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Stress Test Grup C</title><style>
:root{--bg:#fff;--fg:#111;--garis:#999}
@media (prefers-color-scheme:dark){:root{--bg:#111;--fg:#eee;--garis:#666}}
body{background:var(--bg);color:var(--fg);font:16px/1.5 system-ui,sans-serif;margin:0 auto;max-width:1200px;padding:16px}
table{border-collapse:collapse;font-size:20px;margin:8px 0}td,th{border:1px solid var(--garis);padding:6px 12px;text-align:right}
td:first-child,th:first-child{text-align:left}.t{overflow-x:auto}@media (max-width:600px){table{font-size:15px}}.g{display:flex;flex-wrap:wrap;gap:16px}.g svg{width:100%%;max-width:560px}
svg text{fill:var(--fg)}.j{font-size:15px;font-weight:600}.l{font-size:11px}.sb{stroke:var(--garis)}
.slo{stroke:#16a34a;stroke-dasharray:6 4}.leg span{display:inline-block;width:14px;height:4px;margin:0 6px 3px 12px}
pre{white-space:pre-wrap;font-size:13px;border-top:1px solid var(--garis);padding-top:8px}
</style></head><body><h1>Stress Test Single vs Scalable</h1>
<p>Mulai %s (%s), selesai %s. Commit penembak %s. Penembak %s.</p>
<p class="leg"><span style="background:#c2410c"></span>Single<span style="background:#1d4ed8"></span>Scalable<span style="background:#16a34a"></span>SLO</p>
%s<h2>Ringkasan lengkap</h2><pre>%s</pre></body></html>''' % (
        meta['mulai']['wib'], meta['mulai']['utc'], meta.get('selesai', {}).get('wib', '-'), meta['commit_penembak'],
        meta['penembak']['nama'], '\n'.join(isi), md.replace('&', '&amp;').replace('<', '&lt;'))


# ---------------------------------------------------------------- gabung hasil beberapa penembak

def gabung(folder_list, keluar):
    rek = {}
    metas = []
    for d in folder_list:
        metas.append(json.load(open(os.path.join(d, 'meta.json'), encoding='utf-8')))
        for nama in os.listdir(d):
            m = re.match(r'request-(.+)\.csv\.gz$', nama)
            if not m:
                continue
            with gzip.open(os.path.join(d, nama), 'rt', encoding='utf-8') as f:
                for b in csv.DictReader(f):
                    kunci = (b['skenario'], b['versi'], int(b['pengguna']))
                    rek.setdefault(kunci, []).append((float(b['waktu']), b['jenis'], int(b['status']), float(b['ms']),
                                                      b['upstream'], b['gateway'], b['cache']))
    asal = {}
    for d in folder_list:
        for nama in os.listdir(d):
            m = re.match(r'hasil-(.+)\.json$', nama)
            if m:
                asal.setdefault(m.group(1), []).append(json.load(open(os.path.join(d, nama), encoding='utf-8')))
    hasil = {}
    for versi, daftar in asal.items():
        for sk in ('1', '3'):
            per_tahap = {}
            for isi in daftar:
                for h in (isi.get(sk) or {}).get('tahap', []):
                    per_tahap.setdefault(h['pengguna'], []).append(h)
            if not per_tahap:
                continue
            tahap, up = [], {}
            for n in sorted(per_tahap):
                hs = per_tahap[n]
                cpu = [h['cpu_penembak'] for h in hs if h['cpu_penembak'] is not None]
                h = ringkas(rek.get((sk, versi, n), []), n * len(hs), hs[0]['detik'], min(x['mulai'] for x in hs),
                            max(cpu) if cpu else None)
                h['pengguna_per_penembak'], h['jumlah_penembak'] = n, len(hs)
                tahap.append(h)
                up = gabung_hitungan([up, h['upstream']])
            hasil.setdefault(versi, {})[sk] = {'tahap': tahap, 'titik': titik(tahap), 'upstream_total': up}
    os.makedirs(keluar, exist_ok=True)
    meta = dict(metas[0])
    meta['penembak'] = {'nama': ', '.join(m['penembak']['nama'] for m in metas), 'jumlah': len(metas)}
    meta['digabung_dari'] = [os.path.basename(os.path.normpath(d)) for d in folder_list]
    meta['selisih_mulai_detik'] = round(max(m['mulai']['epoch'] for m in metas) - min(m['mulai']['epoch'] for m in metas), 3)
    simpan_semua(keluar, meta, hasil)
    for sk in ('1', '3'):
        if any(sk in isi for isi in hasil.values()):
            cetak_tabel_akhir(hasil, sk)
    print('hasil gabungan: %s' % keluar)


# ---------------------------------------------------------------- utama

def baca_target(daftar):
    teks = list(daftar or [])
    if not teks and os.environ.get('STRES_TARGET'):
        teks = [x for x in os.environ['STRES_TARGET'].split(',') if x.strip()]
    target = {}
    for t in teks:
        nama, _, url = t.partition('=')
        if not url.startswith('http'):
            raise SystemExit('target harus berbentuk nama=http://alamat, bukan %r' % t)
        target[nama.strip()] = url.strip().rstrip('/')
    if not target:
        raise SystemExit('belum ada target: --target single=http://... --target scalable=http://... atau STRES_TARGET')
    return target


def main():
    if len(sys.argv) > 1 and sys.argv[1] == 'gabung':
        ap = argparse.ArgumentParser(prog='stres_banding.py gabung')
        ap.add_argument('folder', nargs='+')
        ap.add_argument('--keluar')
        a = ap.parse_args(sys.argv[2:])
        gabung(a.folder, a.keluar or os.path.join('bukti-stres', datetime.now(WIB).strftime('%Y%m%d-%H%M%S') + '-gabung'))
        return

    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--target', action='append', help='nama=http://alamat, boleh diulang')
    ap.add_argument('--skenario', default='1', choices=['1', '2', '3', '4', 'semua'])
    ap.add_argument('--cepat', action='store_true', help='demo: skenario 1, 3 tahap x 8 detik per versi, di bawah 2 menit')
    ap.add_argument('--tahap', help='daftar pengguna, mis. 10,40,160')
    ap.add_argument('--detik', type=int, help='detik per tahap (bawaan 20), atau lama beban tetap skenario 4 (bawaan 600)')
    ap.add_argument('--jeda', type=float, default=5)
    ap.add_argument('--proses', type=int, default=2, help='jumlah proses penembak (bawaan 2 = vCPU t3.small)')
    ap.add_argument('--pengguna', type=int, default=100, help='skenario 4: pengguna tetap')
    ap.add_argument('--jumlah', type=int, default=300, help='skenario 2: jumlah kiriman puisi')
    ap.add_argument('--serentak', type=int, default=20, help='skenario 2: kiriman bersamaan')
    ap.add_argument('--tunggu', type=int, default=900, help='skenario 2: batas tunggu pengolahan, detik')
    ap.add_argument('--mulai-pada', type=float, help='epoch mulai serentak untuk beberapa penembak')
    ap.add_argument('--nama', default=socket.gethostname().split('.')[0], help='nama penembak di folder bukti')
    ap.add_argument('--jumlah-penembak', type=int, default=1)
    ap.add_argument('--folder', default='bukti-stres')
    ap.add_argument('--paksa', action='store_true', help='lanjut walau mode gateway tidak cocok')
    a = ap.parse_args()

    if a.cepat:
        a.skenario, a.tahap, a.detik, a.jeda = '1', a.tahap or ','.join(map(str, CEPAT)), a.detik or 8, 2
    target = baca_target(a.target)
    mulai = time.time()
    folder = os.path.join(a.folder, datetime.fromtimestamp(mulai, WIB).strftime('%Y%m%d-%H%M%S') + '-' + a.nama)
    os.makedirs(folder, exist_ok=True)
    commit = commit_lokal()
    print('=' * 78)
    print('   STRESS TEST SINGLE vs SCALABLE   commit %s' % (commit or '-'))
    print('   mulai %s  (%s)' % (waktu_dua(mulai)['wib'], waktu_dua(mulai)['utc']))
    print('   target: %s   proses: %d   penembak: %s' % (', '.join(target), a.proses, a.nama))
    print('=' * 78, flush=True)

    info = {v: kenali_target(v, u) for v, u in target.items()}
    for v, i in info.items():
        print('   %-9s gateway %-9s puisi di galeri %d' % (v, i['mode_gateway'], i['jumlah_puisi_terbaca']), flush=True)
    if a.mulai_pada:
        while time.time() < a.mulai_pada:
            print('   menunggu mulai serentak: %.0f detik lagi' % (a.mulai_pada - time.time()), flush=True)
            time.sleep(min(5, max(0.05, a.mulai_pada - time.time())))

    daftar_sk = ['2', '1', '3', '4'] if a.skenario == 'semua' else [a.skenario]
    penulis, hasil, mode_dipaksa = Penulis(folder), {v: {} for v in target}, []
    for sk in daftar_sk:
        print('\n######## SKENARIO %s  %s ########' % (sk, jam()), flush=True)
        for versi, url in target.items():
            # skenario 4 hanya untuk Scalable bila target scalable ada (kejadian mati dipicu di akun Scalable)
            if sk == '4' and 'scalable' in target and versi != 'scalable':
                continue
            if not periksa_mode(info[versi], sk, a.paksa):
                continue
            if info[versi]['mode_gateway'] != ('produksi' if sk == '3' else 'uji'):
                mode_dipaksa.append('%s skenario %s' % (versi, sk))
            if sk in ('1', '3'):
                daftar = [int(x) for x in (a.tahap or ','.join(map(str, TAHAP[sk]))).split(',') if x.strip()]
                hasil[versi][sk] = skenario_bertahap(sk, versi, url, info[versi]['ids'], daftar, a.detik or 20, a.jeda, a.proses, penulis)
            elif sk == '2':
                hasil[versi][sk] = skenario_olah(versi, url, a.jumlah, a.serentak, a.tunggu, penulis)
                info[versi] = dict(info[versi], **{k: v for k, v in kenali_target(versi, url).items() if k == 'ids'})
            else:
                hasil[versi][sk] = skenario_tetap(versi, url, info[versi]['ids'], a.pengguna, a.detik or 600, a.proses, penulis)
        if sk in ('1', '3') and any(sk in h for h in hasil.values()):
            cetak_tabel_akhir(hasil, sk)

    selesai = time.time()
    meta = {
        'mulai': waktu_dua(mulai), 'selesai': waktu_dua(selesai), 'commit_penembak': commit,
        'perintah': perintah_aman(sys.argv[1:]),
        'target': {v: {'alamat': samarkan(u), 'mode_gateway': info[v]['mode_gateway'],
                       'jumlah_puisi_awal': info[v]['jumlah_puisi_terbaca']} for v, u in target.items()},
        'mode_tidak_cocok_dipaksa': mode_dipaksa,
        'penembak': {'nama': a.nama, 'jumlah': a.jumlah_penembak, 'proses': a.proses, 'cpu': os.cpu_count()},
        'slo': {'p99_ms': SLO_P99_MS, 'galat_persen': SLO_GALAT_PERSEN},
        'aturan': {'dibatasi_klien_cpu_persen': BATAS_KLIEN, 'hancur_total_galat_persen': BATAS_TOTAL, 'habis_waktu_detik': 10},
        'catatan': 'commit dan replika yang ter-deploy di server dicatat terpisah: meta-single.txt dan meta-scalable.txt (9server.sh meta, 1server.sh meta)',
    }
    simpan_semua(folder, meta, hasil)
    print('\n   selesai %s  (%s), %.0f detik' % (waktu_dua(selesai)['wib'], waktu_dua(selesai)['utc'], selesai - mulai))
    print('   bukti: %s' % os.path.abspath(folder), flush=True)


if __name__ == '__main__':
    main()
