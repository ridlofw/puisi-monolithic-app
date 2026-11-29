#!/usr/bin/env bash
# deploy/aws/penembak.sh : instance PENEMBAK stress test (docs/PANDUAN-STRESS-TEST-AWS.md). Dijalankan dari AWS CloudShell akun yang menjalankan
# penembak (rencana: akun Pison, us-east-1). Penembak dikendalikan lewat SSM (tanpa SSH, tanpa port masuk, tanpa kunci atau kredensial tersimpan;
# izinnya dari LabInstanceProfile bawaan lab, yang juga dibutuhkan agen SSM).
#
#   bash penembak.sh luncurkan [N]     # N penembak t3.small Amazon Linux 2023 (bawaan 1, maks 3), Security Group tanpa port masuk
#   bash penembak.sh tunggu            # tunggu SSM, python3, git, chrony siap
#   bash penembak.sh kode              # ambil repo dari GitHub (cabang yang sama dengan ~/penembak/kode) di semua penembak
#   bash penembak.sh target single=http://<alb-single> scalable=http://<alb-scalable>   # simpan target di semua penembak
#   bash penembak.sh jalankan '--skenario 1'   # stres_banding.py di latar belakang di semua penembak, mulai serentak 30 detik lagi
#   bash penembak.sh log               # baris terakhir log tiap penembak (ulangi sampai muncul "bukti:")
#   bash penembak.sh ambil             # kemas folder bukti terbaru tiap penembak, unduh ke ~/penembak/bukti, cetak link laporan.html (1 jam)
#   bash penembak.sh masuk [no]        # sesi terminal interaktif di penembak (untuk demo live: lalu `sudo -i` dan `demo`)
#   bash penembak.sh cek               # vCPU, selisih jam (chrony), python, commit
#   YA=1 bash penembak.sh hapus        # hapus penembak, Security Group, dan bucket bukti
#
# Persiapan di CloudShell (sekali): git clone -b <cabang> https://github.com/ridlofw/puisi-monolithic-app.git ~/penembak/kode
export AWS_PAGER=""
export AWS_CLI_AUTO_PROMPT=off
REGION="${AWS_REGION:-us-east-1}"; export AWS_REGION="$REGION"
TIPE="${TIPE:-t3.small}"
SG_NAMA="puisi-penembak-sg"
W="$HOME/penembak"; mkdir -p "$W"
TSV="$W/penembak.tsv"                     # nama <tab> instance-id
KODE_DIR="$W/kode"
REPO="${REPO:-https://github.com/ridlofw/puisi-monolithic-app.git}"
DIR=/opt/penembak

bersih() {
  sed -u -E \
    -e 's#:(assumed-role|user|role)/([A-Za-z0-9+=,.@_-]+)/[^[:space:]"]+#:\1/\2/<sesi>#g' \
    -e 's/user[0-9]+=[^"[:space:],]+/<sesi>/g' \
    -e 's/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/<email>/g' \
    -e 's/(ASIA|AKIA|AIDA|AROA)[A-Z0-9]{12,}/<id-kunci>/g' \
    -e 's/[0-9]{12}/<akun>/g'
}
gagal() { echo "[GAGAL] $*"; exit 1; }
semua_no() { awk -F'\t' '{print NR}' "$TSV" 2>/dev/null; }
id_dari() { awk -F'\t' -v n="$1" 'NR==n{print $2}' "$TSV"; }

# ssm <no> <perintah>: sama dengan 1server.sh, untuk penembak nomor <no>
ssm() {
  local no="$1"; shift
  local id; id="$(id_dari "$no")"; [ -n "$id" ] || { echo "[GAGAL] penembak $no tidak ada di $TSV"; return 1; }
  local pj; pj="$(mktemp)"
  python3 -c 'import json,sys; print(json.dumps({"commands":[sys.argv[1]],"executionTimeout":["1700"]}))' "$*" > "$pj"
  local cid st="" i err
  cid="$(aws ssm send-command --instance-ids "$id" --document-name AWS-RunShellScript --parameters "file://$pj" --query Command.CommandId --output text 2>&1)" \
    || { echo "[GAGAL kirim ssm] $cid"; rm -f "$pj"; return 1; }
  rm -f "$pj"
  for i in $(seq 1 "${SSM_TUNGGU:-80}"); do
    st="$(aws ssm get-command-invocation --command-id "$cid" --instance-id "$id" --query Status --output text 2>/dev/null)"
    case "$st" in Success|Failed|Cancelled|TimedOut) break;; esac
    sleep 3
  done
  aws ssm get-command-invocation --command-id "$cid" --instance-id "$id" --query StandardOutputContent --output text 2>/dev/null
  err="$(aws ssm get-command-invocation --command-id "$cid" --instance-id "$id" --query StandardErrorContent --output text 2>/dev/null | head -8)"
  [ -n "$err" ] && [ "$err" != "None" ] && echo "[stderr] $err"
  [ "$st" = "Success" ] || { echo "[status ssm: ${st:-tak-diketahui}]"; return 1; }
}

# di_semua <perintah>: jalankan di semua penembak bersamaan, keluaran diberi awalan pN
di_semua() {
  local no d; d="$(mktemp -d)"
  for no in $(semua_no); do ( ssm "$no" "$*" > "$d/$no" 2>&1 ) & done
  wait
  for no in $(semua_no); do sed "s/^/p$no: /" "$d/$no"; done
  rm -rf "$d"
}

luncurkan() {
  local n="${1:-1}" VPC SG AMI SUB i ID nama
  case "$n" in 1|2|3) ;; *) gagal "jumlah penembak 1 sampai 3" ;; esac
  VPC="$(aws ec2 describe-vpcs --filters Name=isDefault,Values=true --query 'Vpcs[0].VpcId' --output text)"
  [ -n "$VPC" ] && [ "$VPC" != None ] || gagal "VPC bawaan tidak ditemukan"
  SG="$(aws ec2 describe-security-groups --filters Name=group-name,Values=$SG_NAMA Name=vpc-id,Values="$VPC" --query 'SecurityGroups[0].GroupId' --output text 2>/dev/null)"
  if [ -z "$SG" ] || [ "$SG" = None ]; then
    SG="$(aws ec2 create-security-group --group-name $SG_NAMA --description "puisi penembak stress test" --vpc-id "$VPC" --query GroupId --output text)" || gagal "create-security-group"
    echo "Security Group $SG_NAMA dibuat (tanpa port masuk)"
  fi
  echo "$SG" > "$W/sg"
  AMI="$(aws ssm get-parameter --name /aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64 --query Parameter.Value --output text)"
  SUB="$(aws ec2 describe-subnets --filters Name=availability-zone,Values="${REGION}a" Name=default-for-az,Values=true --query 'Subnets[0].SubnetId' --output text)"
  cat > "$W/user-data.sh" <<'EOF'
#!/bin/bash
exec > /var/log/penembak-user-data.log 2>&1
set -x
dnf install -y git python3 chrony
systemctl enable --now chronyd
mkdir -p /opt/penembak && chmod 777 /opt/penembak
touch /var/log/penembak-siap
EOF
  : > "$TSV.baru"
  for i in $(seq 1 "$n"); do
    nama="puisi-penembak-$i"
    ID="$(aws ec2 describe-instances --filters Name=tag:Name,Values="$nama" Name=instance-state-name,Values=pending,running --query 'Reservations[0].Instances[0].InstanceId' --output text 2>/dev/null)"
    if [ -z "$ID" ] || [ "$ID" = None ]; then
      ID="$(aws ec2 run-instances --image-id "$AMI" --instance-type "$TIPE" --count 1 --subnet-id "$SUB" --security-group-ids "$SG" \
        --iam-instance-profile Name=LabInstanceProfile --user-data "file://$W/user-data.sh" \
        --block-device-mappings 'DeviceName=/dev/xvda,Ebs={VolumeSize=10,VolumeType=gp3}' \
        --tag-specifications "ResourceType=instance,Tags=[{Key=Name,Value=$nama}]" \
        --query 'Instances[0].InstanceId' --output text 2>"$W/err.txt")" || gagal "meluncurkan $nama: $(head -c 400 "$W/err.txt")"
      echo "$nama dibuat ($ID)"
    else
      echo "$nama sudah ada ($ID)"
    fi
    printf '%s\t%s\n' "$nama" "$ID" >> "$TSV.baru"
  done
  mv "$TSV.baru" "$TSV"
  aws ec2 wait instance-running --instance-ids $(cut -f2 "$TSV") || gagal "penembak tidak Running"
  aws ec2 describe-instances --instance-ids $(cut -f2 "$TSV") --query 'Reservations[].Instances[].[Tags[?Key==`Name`]|[0].Value,InstanceType,Placement.AvailabilityZone,State.Name]' --output text | sort
  aws ec2 describe-instance-credit-specifications --instance-ids $(cut -f2 "$TSV") --query 'InstanceCreditSpecifications[].CpuCredits' --output text | sed 's/^/kredit CPU: /'
  echo "Langkah berikut: bash penembak.sh tunggu   (2 sampai 4 menit)"
}

tunggu() {
  local no id st i
  for no in $(semua_no); do
    id="$(id_dari "$no")"
    for i in $(seq 1 60); do
      st="$(aws ssm describe-instance-information --filters "Key=InstanceIds,Values=$id" --query 'InstanceInformationList[0].PingStatus' --output text 2>/dev/null)"
      [ "$st" = Online ] && break; sleep 10
    done
    echo "p$no SSM: ${st:-belum terdaftar}"
    [ "$st" = Online ] || gagal "SSM belum melihat penembak $no. Tunggu sebentar lalu ulangi."
  done
  SSM_TUNGGU=200 di_semua "cloud-init status --wait >/dev/null 2>&1; test -f /var/log/penembak-siap && python3 --version && git --version && systemctl is-active chronyd && nproc | sed 's/^/vCPU /'"
}

kode() {
  [ -d "$KODE_DIR/.git" ] || gagal "$KODE_DIR belum ada. Jalankan dulu: git clone -b <cabang> $REPO $KODE_DIR"
  local cab; cab="${CABANG:-$(git -C "$KODE_DIR" rev-parse --abbrev-ref HEAD)}"
  echo "cabang: $cab   commit di CloudShell: $(git -C "$KODE_DIR" log -1 --format='%h %s')"
  # perintah SSM berjalan sebagai root tanpa HOME, padahal git config --global membutuhkannya (temuan Pison 29 Nov)
  di_semua "set -e; export HOME=/root; if [ -d $DIR/.git ]; then cd $DIR && git fetch -q --depth 1 origin $cab && git checkout -q -B $cab FETCH_HEAD; else git clone -q --depth 1 -b $cab $REPO $DIR.baru && cp -a $DIR.baru/. $DIR/ && rm -rf $DIR.baru; fi; chmod -R a+rwX $DIR; git config --global --add safe.directory $DIR; cd $DIR && echo \"commit: \$(git log -1 --format='%h %s')\"; \
    printf '%s\n' '#!/bin/sh' 'cd $DIR && exec python3 scripts/stres_banding.py --cepat \"\$@\"' > /usr/local/bin/demo && chmod 755 /usr/local/bin/demo"
}

# target nama=url ...: disimpan di /etc/profile.d/stres.sh (dibaca stres_banding.py lewat STRES_TARGET)
target() {
  [ $# -ge 1 ] || gagal "pakai: bash penembak.sh target single=http://<alb-single> scalable=http://<alb-scalable>"
  local t; t="$(IFS=,; echo "$*")"
  case "$t" in *http://*) ;; *) gagal "setiap target berbentuk nama=http://alamat" ;; esac
  di_semua "echo 'export STRES_TARGET=\"$t\"' > /etc/profile.d/stres.sh && . /etc/profile.d/stres.sh && for x in \$(echo \$STRES_TARGET | tr ',' ' '); do u=\${x#*=}; printf '%s %s\n' \"\${x%%=*}\" \"\$(curl -s -m 5 -o /dev/null -w 'healthz=%{http_code} waktu=%{time_total}s' \$u/healthz)\"; done"
}

# jalankan '<argumen>': mulai serentak di semua penembak pada epoch yang sama (jam disinkronkan chrony)
jalankan() {
  local n mulai no
  n="$(semua_no | wc -l)"; mulai=$(( $(date +%s) + ${JEDA_MULAI:-30} ))
  echo "mulai serentak pada $(date -u -d "@$mulai" +%T) UTC di $n penembak: stres_banding.py $*"
  for no in $(semua_no); do
    ssm "$no" ". /etc/profile.d/stres.sh 2>/dev/null; cd $DIR && (setsid nohup python3 -u scripts/stres_banding.py $* --mulai-pada $mulai --nama p$no --jumlah-penembak $n > $DIR/jalan.log 2>&1 < /dev/null &); sleep 1; echo 'p$no berjalan'" &
  done
  wait
  echo "pantau: bash penembak.sh log   (ulangi sampai muncul baris 'bukti:')"
}

log() { di_semua "tail -${BARIS:-40} $DIR/jalan.log 2>/dev/null || echo 'belum ada jalan.log'"; }

# ambil: kemas folder bukti terbaru tiap penembak ke bucket S3 sementara, unduh ke CloudShell, cetak link presigned laporan.html (berlaku 1 jam)
ambil() {
  local B no f
  B="$(cat "$W/bucket" 2>/dev/null)"
  if [ -z "$B" ]; then
    B="puisi-bukti-$RANDOM$RANDOM"
    aws s3api create-bucket --bucket "$B" >/dev/null 2>"$W/err.txt" || gagal "membuat bucket: $(head -c 300 "$W/err.txt")"
    echo "$B" > "$W/bucket"
  fi
  di_semua "cd $DIR && d=\$(ls -td bukti-stres/*/ 2>/dev/null | head -1) && [ -n \"\$d\" ] && n=\$(basename \$d) && tar czf /tmp/\$n.tgz \$d jalan.log && aws s3 cp --quiet /tmp/\$n.tgz s3://$B/\$n.tgz && aws s3 cp --quiet --content-type 'text/html; charset=utf-8' \$d/laporan.html s3://$B/\$n-laporan.html && echo \"diunggah \$n\""
  mkdir -p "$W/bukti"
  aws s3 cp --quiet --recursive "s3://$B/" "$W/bukti/" --exclude '*' --include '*.tgz'
  for f in "$W"/bukti/*.tgz; do [ -f "$f" ] && tar xzf "$f" -C "$W/bukti" && echo "diekstrak: $(basename "$f" .tgz)"; done
  echo "folder bukti di CloudShell: $W/bukti/bukti-stres/"
  for f in $(aws s3 ls "s3://$B/" | awk '{print $4}' | grep -- '-laporan.html$'); do
    echo "laporan $f (buka di browser laptop, berlaku 1 jam):"; aws s3 presign "s3://$B/$f" --expires-in 3600
  done
  echo "unduh semuanya ke laptop: cd $W/bukti && zip -qr ~/bukti.zip bukti-stres, lalu CloudShell Actions > Download file > /home/cloudshell-user/bukti.zip"
}

masuk() {
  local id; id="$(id_dari "${1:-1}")"; [ -n "$id" ] || gagal "penembak ${1:-1} tidak ada"
  echo "di dalam sesi: sudo -i, lalu: demo   (sama dengan stres_banding.py --cepat). Keluar: exit dua kali."
  aws ssm start-session --target "$id"
}

cek() {
  di_semua "nproc | sed 's/^/vCPU /'; chronyc tracking 2>/dev/null | grep -E 'System time|Leap'; python3 --version; cd $DIR 2>/dev/null && git log -1 --format='commit %h %s'; cat /etc/profile.d/stres.sh 2>/dev/null | sed 's#//[^,\"]*#//<alb>#g'"
}

hapus() {
  [ "${YA:-}" = "1" ] || { echo "Ini MENGHAPUS semua penembak, Security Group $SG_NAMA, dan bucket bukti. Jalankan: YA=1 bash penembak.sh hapus"; return 0; }
  local SG B; SG="$(cat "$W/sg" 2>/dev/null)"; B="$(cat "$W/bucket" 2>/dev/null)"
  if [ -s "$TSV" ]; then
    aws ec2 terminate-instances --instance-ids $(cut -f2 "$TSV") >/dev/null && echo "penembak dihentikan, menunggu terminated..."
    aws ec2 wait instance-terminated --instance-ids $(cut -f2 "$TSV") && echo "penembak terminated" && rm -f "$TSV"
  fi
  [ -n "$SG" ] && aws ec2 delete-security-group --group-id "$SG" && echo "Security Group dihapus" && rm -f "$W/sg"
  [ -n "$B" ] && aws s3 rb "s3://$B" --force >/dev/null && echo "bucket $B dihapus" && rm -f "$W/bucket"
}

set -o pipefail
case "${1:-}" in
  luncurkan) luncurkan "${2:-1}" 2>&1 | bersih ;;
  tunggu|kode|log|ambil|cek|hapus) "$1" 2>&1 | bersih ;;
  target|jalankan) c="$1"; shift; "$c" "$@" 2>&1 | bersih ;;
  masuk) masuk "${2:-1}" ;;
  *) sed -n '2,17p' "$0" ;;
esac
