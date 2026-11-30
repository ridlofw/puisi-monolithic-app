<?php
declare(strict_types=1);

require_once dirname(__DIR__) . '/vendor/autoload.php';

use Pencarian\Cache;
use Pencarian\Konfig;
use Pencarian\OpenSearch;
use Pencarian\Pemutus;
use Pencarian\QueryBuilder;

header('Content-Type: application/json; charset=utf-8');

function balas(int $kode, string $status, string $pesan, array $tambahan = []): never
{
    http_response_code($kode);
    echo json_encode(['status' => $status, 'pesan' => $pesan] + $tambahan, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
    exit;
}

$metode = $_SERVER['REQUEST_METHOD'] ?? 'GET';
$path   = rtrim(parse_url($_SERVER['REQUEST_URI'] ?? '/', PHP_URL_PATH) ?: '/', '/') ?: '/';

$os = new OpenSearch('', Pemutus::bawaan());

//Hanya memeriksa proses ini hidup. Sengaja tidak memanggil OpenSearch: bila healthcheck gagal saat OpenSearch mati, Swarm mengganti container yang seharusnya menyajikan salinan basi. Status sirkuit disertakan sebagai informasi.
if ($path === '/sehat' && $metode === 'GET') {
    balas(200, 'sukses', 'Search service sehat.', ['sirkuit_opensearch' => Pemutus::bawaan()->status(OpenSearch::TUJUAN)]);
}

if ($path !== '/api/search') {
    balas(404, 'error', 'Rute tidak ditemukan.');
}
if ($metode !== 'GET') {
    header('Allow: GET');
    balas(405, 'error', 'Method tidak diizinkan. Gunakan GET.');
}

$param = static function (string $k): string {
    $v = $_GET[$k] ?? '';
    if (!is_string($v)) {
        balas(400, 'error', "Parameter $k harus berupa teks tunggal.");
    }
    return $v;
};

try {
    $p     = QueryBuilder::parameter($param('q'), $param('genre'), $param('tag'), $param('hal'));
    $badan = QueryBuilder::bangun($p['q'], $p['genre'], $p['tag'], (string) $p['hal']);
} catch (\InvalidArgumentException $e) {
    balas(400, 'error', $e->getMessage());
}

//Versi dibaca sebelum query ke OpenSearch. Bila indeks berubah di tengah jalan, hasil lama tersimpan di key versi lama yang sudah tidak dibaca siapa pun. Redis mati: versi null, pencarian tanpa cache.
Cache::aktifkanPemutus();
$versi = Cache::versi();
$kunci = $versi !== null ? Cache::kunci($versi, $p) : null;
if ($kunci !== null && ($tersimpan = Cache::ambil($kunci)) !== null) {
    header('X-Cache-Layer: redis');
    balas(200, 'sukses', 'Pencarian selesai.', $tersimpan);
}

try {
    [$kode, $respons] = $os->minta('POST', '/' . Konfig::INDEKS . '/_search', $badan);
    if ($kode === 404) {
        //indeks belum ada: belum ada puisi yang bisa dicari, bukan kesalahan
        $respons = [];
    } elseif ($kode !== 200) {
        throw new \RuntimeException('OpenSearch menjawab HTTP ' . $kode);
    }
} catch (\Throwable $e) {
    error_log('search gagal: ' . $e->getMessage() . ' rid=' . preg_replace('/[^A-Za-z0-9._-]/', '', $_SERVER['HTTP_X_REQUEST_ID'] ?? '-'));
    //degradasi halus: hasil terakhir yang pernah berhasil lebih berguna daripada 503
    $basi = Cache::ambilBasi($p);
    if ($basi !== null) {
        header('X-Cache-Layer: redis-basi');
        balas(200, 'sukses', 'OpenSearch sedang tidak tersedia, menampilkan hasil tersimpan.', $basi + ['basi' => true]);
    }
    balas(503, 'error', 'Layanan pencarian sementara tidak tersedia.');
}

$hasil = QueryBuilder::hasil($respons);
$isi   = ['data' => $hasil['data'], 'total' => $hasil['total'], 'hal' => $p['hal']];
if ($kunci !== null && $kode === 200) {
    Cache::simpan($kunci, $isi);
}
if ($kode === 200) {
    Cache::simpanBasi($p, $isi);
}
header('X-Cache-Layer: opensearch');
balas(200, 'sukses', 'Pencarian selesai.', $isi);
