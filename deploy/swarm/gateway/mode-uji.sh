#!/bin/sh
# deploy/swarm/gateway/mode-uji.sh : mengubah salinan konfigurasi gateway DI DALAM image menjadi mode uji stress test.
# Dijalankan oleh deploy/swarm/Dockerfile.gateway hanya bila --build-arg MODE_GATEWAY=uji. Berkas sumber di gateway/ tidak berubah,
# jadi image produksi (MODE_GATEWAY=produksi, bawaan) tetap sama persis. Lihat docs/STRESS-TEST.md bagian 2.
#   1) cache gateway mati di rute puisi dan pencarian, supaya yang terukur adalah layanannya
#   2) batas kirim puisi dan pencarian per IP dinaikkan jauh (login tetap 10 per menit)
#   3) jawaban membawa X-Upstream (replika yang melayani) dan X-Gateway (gateway yang melayani);
#      header ini juga penanda bagi scripts/stres_banding.py bahwa target sedang mode uji
set -eu
N=/etc/nginx

sed -i 's/^\([[:space:]]*\)proxy_cache api_cache;/\1proxy_cache off;/' $N/rute/puisi.conf $N/rute/pencarian.conf
sed -i 's/zone=kirim_puisi:10m rate=5r\/s;/zone=kirim_puisi:10m rate=100000r\/s;/; s/zone=cari:10m       rate=30r\/s;/zone=cari:10m       rate=100000r\/s;/' $N/nginx.conf
printf '%s\n' 'add_header X-Upstream $upstream_addr always;' 'add_header X-Gateway $hostname always;' >> $N/proxy-umum.conf
echo uji > $N/mode-gateway

# gagal saat build bila salah satu perubahan tidak mengenai sasarannya (misalnya berkas sumber berubah bentuk)
if grep -q 'proxy_cache api_cache;' $N/rute/puisi.conf $N/rute/pencarian.conf; then echo "[mode-uji] cache masih aktif"; exit 1; fi
[ "$(grep -c 'rate=100000r/s' $N/nginx.conf)" = 2 ] || { echo "[mode-uji] batas kirim puisi atau pencarian tidak berubah"; exit 1; }
grep -q 'zone=auth_login:10m rate=10r/m' $N/nginx.conf || { echo "[mode-uji] batas login berubah"; exit 1; }
echo "[mode-uji] cache puisi dan pencarian mati, batas kirim puisi dan pencarian 100000 r/s, header X-Upstream dan X-Gateway aktif"
