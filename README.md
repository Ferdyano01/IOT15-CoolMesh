# CoolMesh RTOS — IOT15-CoolMesh

Proyek akhir **Real Time System and Internet of Things, Kelompok 15, Universitas Indonesia (2026)**. Rancangan, perangkat lunak, dan integrasi awal prototipe dua ESP32 yang memonitor serta mengontrol kipas pendingin **tegangan rendah**. Proyek ini bukan pengendali keselamatan cold storage industri.

| Anggota | NPM |
| --- | --- |
| Ferdyano | 2406353723 |
| Nicholas Edmund Tanaka | 2406352986 |
| David Alexander | 2406351592 |
| Tubagus Dafa Izza Fariz | 2406350122 |

**Status aktual:** integrasi hardware **dua node ESP32 beserta jalur BLE dan dashboard HTTPS lokal telah terverifikasi secara fisik**: Node 1 (**EDGE**) membaca DHT22 dan sensor pintu MC-38 lalu mengirim telemetry via `painlessMesh` (channel 11); Node 2 (**GATEWAY**) menerima telemetry `EDGE_01`, menampilkannya pada **OLED SSD1306** (`COOLMESH ONLINE`, lihat `docs/images/hardware_oled_online.jpg`), serta mengendalikan tombol mute `GPIO14`, buzzer aktif, dan relay + kipas DC 5 V (diuji 8 Desember 2026; video: https://youtu.be/MAA-CIB7BT8). Pada **14 Desember 2026**, uji fisik **BLE GATT (`CoolMesh-Node1`)** memverifikasi perubahan batas suhu (`MAX:32.0` ↔ `MAX:25.0`), penolakan payload invalid, transisi CPU scaling `80 ↔ 240 MHz`, alarm/recovery pada gateway, dan re-advertising; selain itu **Wi-Fi + HTTPS TLS terautentikasi** dari gateway ke dashboard Flask (`app.py`) beserta kontrol dua arah `fan_override` ber-`command_ack` juga telah terverifikasi pada hardware. Broker MQTT eksternal dan akun Blynk nyata tetap opsional dan belum diuji.

## Introduction

### 1.1 Problem Statement

Pemantauan suhu, kelembaban, dan pintu diperlukan untuk mengetahui gangguan pendinginan. Ketergantungan pada satu loop atau koneksi internet dapat menunda pembacaan maupun respons. Data sensor yang gagal atau sudah basi juga tidak boleh ditampilkan sebagai kondisi aman.

### 1.2 Proposed Solution

CoolMesh membagi tugas menjadi **edge (`src/edge.cpp`, `EDGE_01`)** untuk DHT22, kontak pintu MC-38, BLE GATT, dan telemetry mesh; serta **gateway (`src/gateway.cpp`)** untuk keputusan lokal, OLED, relay kipas, buzzer, tombol mute, dan jembatan dashboard. FreeRTOS mengatur task, queue, mutex, dan software timer. Dashboard Flask (`app.py`) memisahkan data live dari demonstrasi sintetis.

Jaringan cloud bersifat opsional: MQTT hanya aktif dengan TLS terverifikasi, autentikasi, dan topic proyek khusus; gateway menuju dashboard menggunakan HTTPS + CA + Bearer token. Blynk merupakan integrasi opt-in yang belum dibuktikan berjalan dengan akun nyata. Kontrol lokal tidak membutuhkan keberhasilan cloud.

### 1.3 Acceptance Criteria

- Dua ESP32 saling bertukar telemetry valid melalui painlessMesh; hanya identitas `EDGE_01` diterima untuk sumber sensor yang didukung.
- Suhu melebihi `limit` mengaktifkan kipas dan alarm. Pintu terbuka terus-menerus setidaknya 10 detik mengaktifkan alarm; menutupnya sebelum tenggang berakhir membatalkan alarm pintu.
- Sensor gagal atau data mesh berumur **>=15000 ms** memicu **alarm dan kipas ON**. Mute hanya membungkam buzzer, bukan menghapus status fault atau menonaktifkan pendinginan.
- Operator dapat mengubah batas suhu lewat BLE, memberi override kipas, dan mute; command yang sama tidak diterapkan ulang. Dashboard menampilkan keadaan yang dilaporkan perangkat.
- Dashboard menolak input tidak valid dan akses tanpa autentikasi. Demo tidak menerbitkan perintah hardware, dan telemetry live tidak merusak state demo.
- Semua klaim keberhasilan memiliki log/hasil eksekusi atau observasi fisik yang dapat ditelusuri; foto dan simulasi tidak menggantikan acceptance hardware.

### 1.4 Roles and Responsibilities

Pembagian fokus berikut mengikuti rancangan kerja kelompok, bukan pernyataan bahwa kontribusi atau seluruh tugas telah terverifikasi. Riwayat commit individu tetap menjadi bukti kontribusi yang diwajibkan ketentuan.

| Peran | Tanggung jawab | Anggota |
| --- | --- | --- |
| Integrasi | Build configuration, dashboard, repository, dokumentasi | Ferdyano |
| Edge | Sensor, BLE, CPU scaling, task edge | Nicholas Edmund Tanaka |
| Gateway | OLED, aktuator, timer pintu, sinkronisasi state | David Alexander |
| Konektivitas dan evaluasi | Mesh, integrasi jaringan, acceptance, presentasi | Tubagus Dafa Izza Fariz |

### 1.5 Timeline and Milestones

Ketentuan menetapkan pengumpulan **6 Desember 2026 pukul 23.59 WIB** dan presentasi **7–12 Desember 2026** sesuai kesepakatan asisten. Tabel interval berikut adalah rencana penutupan milestone, **bukan rekonstruksi tanggal kerja atau bukti selesai**. Tanggal historis desain, pengembangan, dan perakitan tidak dicatat secara terverifikasi dalam laporan ini.

| Milestone | Interval rencana | 6 Des | 7–12 Des | Kriteria penutupan |
| --- | --- | --- | --- | --- |
| Hardware design | 6 Des 2026 | Rencana | — | Skematik dan rating modul diperiksa |
| Software development | 6 Des 2026 | Rencana | — | Source dan hasil pengujian aktual disimpan |
| Integrasi hardware/software | 6–12 Des 2026 | Rencana | Rencana | Log dua node dan skenario fault fisik |
| Final assembly dan acceptance | 7–12 Des 2026 | — | Rencana | Demonstrasi fisik bersama asisten |

## Implementation

### 2.1 Hardware Design and Schematic

Rancangan memerlukan dua ESP32 DevKit (`esp32dev`), DHT22, kontak magnetik MC-38, OLED SSD1306 I2C, modul relay active LOW yang kompatibel logika 3.3 V, kipas DC tegangan rendah, buzzer dengan driver yang sesuai, tombol, breadboard, kabel, dan catu USB. Status pemasangan perangkat saat ini: Node 1 (**EDGE**) telah terpasang dan diuji dengan DHT22 serta kontak magnetik MC-38; Node 2 (**GATEWAY**) telah terpasang dan diuji dengan OLED SSD1306 (serta uji bypass input mute `GPIO14` ke `GND`). Sejak 8 Desember 2026 tombol mute, buzzer aktif, serta relay dan kipas DC 5 V juga terpasang dan diuji pada gateway. Urutan pemasangan dan cara uji tiap komponen ada di `docs/wiring-guide.html`.

| Node | Komponen | GPIO/koneksi | Perilaku |
| --- | --- | --- | --- |
| Edge | DHT22 DATA | GPIO4; pull-up 4.7–10 kΩ ke 3.3 V bila belum ada pada modul | Suhu dan kelembaban; data invalid ditandai fault |
| Edge | MC-38 | GPIO33 ke kontak lalu GND; `INPUT_PULLUP` | LOW tertutup, HIGH terbuka; periksa orientasi magnet dan kontak dengan multimeter |
| Edge | LED bawaan | GPIO2 | Heartbeat timer 1 detik |
| Gateway | OLED SSD1306 | SDA GPIO21; SCL GPIO22; I2C `0x3C` | VCC/pull-up sesuai 3.3 V dan spesifikasi modul |
| Gateway | Relay IN | GPIO26 lewat satu LED seri, kaki panjang LED ke arah relay | Active LOW; ON untuk overheat, override, atau fault/stale |
| Gateway | Buzzer aktif | GPIO27 ke kaki +, kaki − ke GND | HIGH meminta bunyi saat alarm belum di-mute |
| Gateway | Tombol mute | GPIO14 ke tombol lalu GND; `INPUT_PULLUP` | Active LOW |

**Rangkaian yang dirakit:** modul relay berkoil 5 V dan kipas 5 V (WFX W3010SM) mengambil daya dari pin 5V ESP32 gateway, yaitu 5 V dari USB, tanpa sekering. Pin 3.3 V ESP32 dapat menyalakan modul relay ini tetapi tidak dapat mematikannya lagi, baik dengan HIGH maupun dengan pin dilepas. Satu LED yang dipasang seri pada kabel IN menyelesaikan hal itu, jadi LED tersebut bagian dari rangkaian.

**Keselamatan wiring:** putuskan catu sebelum mengubah kabel. Gunakan hanya tegangan DC rendah. ESP32 tidak toleran input 5 V; jangan memberi beban kipas atau kumparan relay langsung dari GPIO. Relay harus memiliki driver/proteksi yang sesuai; gunakan transistor/driver dan proteksi beban induktif sesuai datasheet bila diperlukan. Catu aktuator harus sesuai rating dan arus beban, dengan ground kontrol bersama untuk modul non-isolated. Jangan menyatukan dua sumber catu USB/5 V tanpa desain power yang benar. Sambungan beban: `+DC -> sekering -> COM relay; NO -> +kipas; -kipas -> -DC`. Rancangan ini tidak mencakup mains atau kompresor.

**Kebijakan fail-safe:** fan ON dipilih untuk demonstrasi pendinginan tegangan rendah ketika sensor fault atau mesh stale. Ini hanya berlaku ketika gateway dan catu aktuator masih bekerja; bukan jaminan kipas tetap hidup saat kehilangan daya, reset, kabel putus, atau relay rusak. Bukan kebijakan universal untuk mesin lain.

### 2.2 Software Development

![Alur implementasi terkini: sensor, validasi, keputusan lokal, dan perintah ber-ack. Diagram bukan bukti pengujian.](docs/images/current_flow.png)

**Task dan sinkronisasi:** edge menjalankan `SensorTask` pada Core 1 (prioritas 3, stack 4096, sampel 3 detik) dan `MeshCommTask` pada Core 0 (prioritas 2, stack 6144). `sensorQueue` berkapasitas satu memakai `xQueueOverwrite` sehingga snapshot terbaru tidak tertahan oleh antrean lama; `configMutex` melindungi ambang BLE dan `heartbeatTimer` mengendalikan LED. Gateway memisahkan `MeshTask` (Core 0, prioritas 2, stack 6144) dari `CloudTask` (Core 0, prioritas 1, stack 12288) agar pekerjaan TLS tidak memblokir servicing mesh dalam task yang sama. `ActuatorTask` (Core 1, prioritas 3, stack 3072) bangun lewat task notification atau setiap 100 ms; `DisplayTask` (Core 1, prioritas 1, stack 4096) berjalan 500 ms dan menjadi pemilik tunggal I2C. State bersama dilindungi mutex. Timer pintu one-shot 10 detik memberi notification ke actuator, yang memeriksa durasi aktual agar tutup/buka ulang tidak memakai alarm lama. Tidak ada binary semaphore event atau mutex I2C yang tidak diperlukan. Batas stack ini adalah konfigurasi, bukan hasil pengukuran pemakaian.

**Pemetaan modul praktikum:** tujuh modul inti (2, 3, 4, 5, 6, 8, 10) dipetakan ke implementasi tanpa memerlukan layanan cloud aktif. Keberadaan kode tidak sama dengan demonstrasi hardware yang sudah lulus.

| Modul | Konsep | Bukti implementasi dan cara demonstrasi |
| --- | --- | --- |
| 2 — Task Management | Task periodik dan pinned-to-core | `src/edge.cpp`: `SensorTask`, `MeshCommTask`, `vTaskDelayUntil`; amati log jadwal saat mesh berjalan |
| 3 — Queue | Pertukaran snapshot antar-task | `src/edge.cpp`: `sensorQueue`; pembaca jaringan menerima data sensor melalui queue |
| 4 — Sinkronisasi | Mutex | `src/edge.cpp`: `configMutex`; `src/gateway.cpp`: mutex state; ubah BLE sambil membaca telemetry |
| 5 — Software Timer | Periodik dan one-shot | `heartbeatTimer` pada edge, timer grace pintu pada gateway; ukur LED dan tenggang pintu |
| 6 — BLE | GATT characteristic | `src/edge.cpp`: `ConfigCallbacks`, perintah `MAX:<nilai>`; cek ambang yang diterima |
| 8 — Power Management | CPU frequency scaling | `src/edge.cpp`: pengaturan 80/240 MHz dan pelaporan CPU aktual; **bukan sleep** dan belum ada pengukuran energi |
| 10 — Mesh | Komunikasi antardevice | painlessMesh di kedua firmware; buktikan telemetry `EDGE_01` diterima gateway |
| 7 — Wi-Fi, MQTT, HTTP (opsional) | Transport terenkripsi | `src/gateway.cpp` dan `app.py`: HTTPS atau MQTT TLS terautentikasi; memerlukan konfigurasi dan uji nyata |
| 9 — Blynk (opsional) | IoT platform | V0 suhu, V1 kelembaban, V2 pintu, V3 override, **V4 fault**; V0/V1 tidak di-refresh saat fault sehingga V4 wajib ditampilkan menonjol; belum diuji dengan akun nyata |

**Batas implementasi:** CPU frequency scaling mengubah clock, bukan light/deep sleep. Tidak ada klaim penghematan daya sebelum pengukuran. Node-RED, webhook, atau integrasi cloud yang tidak diimplementasikan bukan deliverable aktif. Library di `platformio.ini` dan manifest Python harus dicocokkan dengan library praktikum; persetujuan asisten diperlukan bila ada library tambahan, dan persetujuan tersebut tidak diasumsikan telah diperoleh.

**Kontrak telemetry JSON gateway:** `node="EDGE_01"`; `temp` dan `hum` numerik finite saat valid, `null` saat gagal; `sensor_ok` dan `mesh_online` boolean; `door`, `relay`, `alarm`, `muted` bernilai 0/1; `limit` finite; `fan_override` boolean keadaan aktual perangkat; `cpu_mhz` nilai aktual yang dilaporkan edge; `heap`, `rssi`; `command_ack` string desimal. Nilai invalid tidak diganti 25 °C/60%. Angka clock tidak disimpulkan dari status alarm gateway. `alarm` tetap dapat aktif ketika `muted=1`.

**Kontrak kontrol:** `command_id` adalah positive uint64 monotonik yang dikodekan sebagai string desimal, dibuat dari `time.time_ns()` dengan penjagaan monotonicity. Field opsional hanya `fan_override` boolean dan `mute=true`. Gateway menerima ID yang lebih besar dari ID terakhir yang diterima, mengabaikan duplicate/older, lalu melaporkan `command_ack`. Dashboard menyimpan paling banyak satu command pending dengan expiry 30 detik, menggabungkan field permintaan baru, dan mengulang hanya sampai ack/expiry. Respons tanpa pending tidak berisi field kontrol sehingga default dashboard tidak menimpa perubahan Blynk. Ack menunjukkan penerimaan command oleh firmware, bukan pengukuran mekanis kipas. Expiry berarti dashboard berhenti mencoba; bukan bukti bahwa perangkat belum pernah menerima command.

### 2.3 Hardware and Software Integration

**Firmware — jalankan dari root repository:**

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt platformio==6.1.19
cp -n include/secrets.example.h include/secrets.h
# Isi konfigurasi lokal sebelum upload. Platform ESP32 dipin ke 6.12.0.
.venv/bin/pio run -e edge
.venv/bin/pio run -e gateway
.venv/bin/pio run -e edge -t upload --upload-port /dev/PORT_EDGE
.venv/bin/pio run -e gateway -t upload --upload-port /dev/PORT_GATEWAY
.venv/bin/pio device monitor --port /dev/PORT_GATEWAY --baud 115200
```

Ganti port dengan perangkat yang benar dan jangan mengunggah dua firmware ke board yang sama secara tidak sengaja. `include/config.h` berisi default aman; `include/secrets.h` adalah konfigurasi lokal yang diabaikan Git. Jangan menaruh password, token, private key, atau file konfigurasi rahasia ke repository. Build/upload di atas adalah **instruksi**, bukan hasil eksekusi.

**Uji rangkaian per komponen:** `selftest` adalah firmware terpisah untuk memeriksa rangkaian tanpa WiFi dan mesh, dengan pin yang sama seperti firmware asli. Upload dengan `pio run -e selftest -t upload`, buka Serial Monitor 115200, lalu ikuti `docs/wiring-guide.html`.

| Konfigurasi firmware | Pengisian |
| --- | --- |
| `COOLMESH_MESH_PASSWORD` | Wajib diisi, minimal 8 karakter, sama pada kedua node |
| `COOLMESH_MESH_CHANNEL` | Default 11; samakan kedua node dan kanal router 2.4 GHz |
| `COOLMESH_WIFI_SSID`, `COOLMESH_WIFI_PASSWORD` | Jaringan lokal 2.4 GHz untuk gateway |
| `COOLMESH_HTTP_URL` | URL HTTPS dashboard berakhiran `/api/telemetry`, bukan HTTP plaintext |
| `COOLMESH_API_TOKEN` | Token gateway minimal 32 karakter, sama dengan konfigurasi gateway pada dashboard |
| `COOLMESH_ROOT_CA` | PEM CA yang memverifikasi sertifikat HTTPS; hostname/SAN harus cocok |
| `COOLMESH_MQTT_HOST`, `COOLMESH_MQTT_PORT` | Kosong/nonaktif secara default; broker privat TLS, port default 8883 |
| `COOLMESH_MQTT_USERNAME`, `COOLMESH_MQTT_PASSWORD`, `COOLMESH_MQTT_CA` | Akun broker dan PEM CA; jangan menonaktifkan verifikasi TLS |
| `COOLMESH_MQTT_TOPIC_PREFIX` | Prefix proyek/site khusus, misalnya `iot15/coolmesh/lab15`; suffix `/telemetry` dan `/control` |
| `COOLMESH_BLYNK_ENABLED` | Default 0; aktifkan hanya dengan kredensial nyata dan persetujuan penggunaan layanan |
| `BLYNK_TEMPLATE_ID`, `BLYNK_TEMPLATE_NAME`, `BLYNK_AUTH_TOKEN` | Di `secrets.h` bila Blynk diaktifkan; V0/V1/V2 telemetry, V3 override, **V4 fault wajib terlihat** karena nilai V0/V1 tidak di-refresh saat fault |

**BLE:** scan `CoolMesh-Node1` melalui nRF Connect. Service UUID `4fafc201-1fb5-459e-8fcc-c5c9c331914b`, characteristic `beb5483e-36e1-4688-b7f5-ea07361b26a8`. Tulis contoh `MAX:26.5` (rentang -40 sampai 80 °C, nilai finite tanpa teks tambahan), lalu periksa limit pada telemetry. Tempatkan demo BLE hanya di lingkungan tepercaya; keamanan transport dashboard tidak berarti characteristic BLE memiliki otorisasi operator yang sama.

**Dashboard:** buat environment Python, pasang dependensi runtime, isi konfigurasi lokal `.env`, kemudian jalankan aplikasi. `python-dotenv` membaca `.env` tanpa menimpa environment yang telah diekspor. Jangan commit `.env` atau private key.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python app.py
```

Isi `.env` sebelum menjalankan perintah terakhir dengan nilai berikut. Buat dua token acak ASCII yang berbeda menggunakan password manager atau `secrets.token_urlsafe(32)` secara lokal; jangan memakai contoh teks sebagai token atau mempublikasikannya pada screenshot/log.

| Environment dashboard | Nilai/peran |
| --- | --- |
| `COOLMESH_API_TOKEN` | Wajib, minimal 32 karakter; hanya ingestion gateway; sama dengan firmware |
| `COOLMESH_UI_TOKEN` | Wajib, minimal 32 karakter dan berbeda dari API token; operator state/control/CSV |
| `COOLMESH_HOST`, `COOLMESH_PORT` | Default `127.0.0.1`, `5000`; loopback tidak dapat dijangkau ESP32 |
| `COOLMESH_TLS_CERT`, `COOLMESH_TLS_KEY` | Path sertifikat server dan private key; wajib untuk bind nonloopback |
| `COOLMESH_MQTT_ENABLED` | Default `false`; gunakan `true` hanya bila semua konfigurasi MQTT siap |
| `COOLMESH_MQTT_HOST`, `COOLMESH_MQTT_PORT` | Host broker TLS privat dan port, default port 8883 |
| `COOLMESH_MQTT_USERNAME`, `COOLMESH_MQTT_PASSWORD` | Kredensial akun broker dengan ACL topic proyek |
| `COOLMESH_MQTT_CA` | **Path berkas** CA PEM pada Python; berbeda dari **isi PEM** macro firmware |
| `COOLMESH_MQTT_TOPIC_PREFIX` | Prefix unik sama dengan gateway, misalnya `iot15/coolmesh/lab15` |

Startup menolak token tidak ada, terlalu pendek, atau sama. Halaman `/` adalah shell UI publik tanpa telemetry/rahasia; masukkan **UI token** pada field autentikasi. Token hanya disimpan di memori JavaScript selama halaman aktif, bukan HTML hardcoded, cookie, atau local storage. API menggunakan header `Authorization: Bearer <token>`. Akses loopback lokal pada `http://127.0.0.1:5000` (atau port lain seperti `5055` bila port `5000` dipakai layanan sistem seperti AirPlay macOS); untuk LAN gunakan hostname/IP sertifikat yang sesuai melalui **HTTPS**, firewall terbatas jaringan lab, dan `COOLMESH_HOST` nonloopback dengan cert/key. Jangan kirim token melalui HTTP LAN. Firmware harus mempercayai CA penandatangan server dan URL harus cocok dengan SAN sertifikat (untuk akses IP LAN pada mbedTLS 2.x / Arduino-ESP32 2.0.17, sertakan `DNS:<IP_LAN>` bersama `IP:<IP_LAN>` pada SAN sertifikat server); jangan memakai `setInsecure` atau menonaktifkan verifikasi hostname. Flask built-in server ditujukan untuk demo terkontrol, bukan deployment internet produksi.

| Endpoint | Token | Perilaku |
| --- | --- | --- |
| `POST /api/telemetry` (alias `/data`, `/update`) | API token gateway | Terima telemetry JSON valid; respons hanya `status` jika tidak ada pending; jika pending, sertakan ID dan field kontrol yang diminta |
| `GET /api/state` (alias `/api/data`) | UI token | Snapshot status, history, events, dan status command/source |
| `POST /api/control` | UI token | Permintaan override/mute atau pengaturan demo; jangan kirim token gateway untuk kontrol operator |
| `GET /api/export.csv` | UI token | Ekspor history dari sumber/mode yang ditampilkan |

**Mode demo:** aktifkan melalui UI hanya untuk skenario sintetis. Mengaktifkannya membatalkan pending command; kontrol demo tidak dipublish ke MQTT atau dikembalikan ke gateway. History demo terpisah dan telemetry live tidak mengubah tampilan demo. Saat kembali ke live, nilai yang sah berasal dari perangkat, bukan nilai demo. Pembatalan pending tidak menarik kembali command yang sudah diterima perangkat; gunakan tombol lokal jika perlu menangani alarm fisik.
**Kredensial lama:** password Wi-Fi pernah berada pada source yang dipublikasikan. Memindahkannya ke file ignored tidak mencabut akses atau menghapus riwayat. Pemilik jaringan harus **merotasi kredensial yang pernah dipublikasikan**, memperbarui perangkat lokal, dan memeriksa secret lain yang mungkin pernah terpapar. Jangan force-push untuk menyamarkan riwayat. Konfigurasi lokal yang diisi tidak membuktikan bahwa MQTT/Blynk/HTTPS telah terhubung.


## Testing and Evaluation

### 3.1 Testing

Berikut **prosedur acceptance dan hasil yang diharapkan**, bukan laporan kelulusan. Catat versi firmware, konfigurasi tanpa rahasia, waktu pengamatan, Serial log kedua board, respons API, dan video/foto output nyata. Uji dengan beban DC rendah; jangan memanaskan sensor atau beban secara berbahaya. Tunggu sampling/pengiriman sebelum menilai hasil.

Tenggang pintu 10 detik dimulai saat gateway menerima pembukaan. Waktu dari perubahan kontak fisik mencakup interval sampling edge hingga 3 detik serta latensi mesh; jangan mengklaim buzzer tepat 10 detik setelah magnet digeser. Pada CPU scaling, kondisi aman termasuk suhu sama dengan limit; nilai actual harus dibaca dari edge.

| ID | Tindakan | Hasil yang diharapkan | Bukti yang diperlukan |
| --- | --- | --- | --- |
| A01 | Kedua board aktif, DHT valid, pintu tutup, suhu di bawah limit | Telemetry `EDGE_01`; OLED sesuai; alarm/fan OFF tanpa override | Log kedua node dan observasi output |
| A02 | Ubah limit via BLE di bawah suhu aktual | Limit baru; alarm dan fan ON | Nilai BLE, telemetry, relay/kipas, buzzer |
| A03 | Buka pintu lalu tutup sebelum 10 s | Countdown batal; tidak ada alarm pintu tertunda | Timestamp kontak dan output |
| A04 | Buka pintu terus >=10 s | Alarm pintu aktif; bukan otomatis overheat | Timestamp dan bunyi/status alarm |
| A05 | Lepas data/catu sensor dengan prosedur aman | `sensor_ok=false`, temp/hum null; alarm/fan ON | Telemetry fault dan output fisik |
| A06 | Matikan edge atau putus mesh >=15 s | `mesh_online=false`; alarm/fan ON walau sampel lama normal | Timestamp paket terakhir dan aktuator |
| A07 | Tekan mute atau kirim mute saat alarm | Buzzer diam; alarm dan fan fault tetap aktif | Log, telemetry, observasi fisik |
| A08 | Pulihkan sensor/mesh dan kondisi aman | Fault hilang setelah data valid; mute reset, aturan normal kembali | Urutan telemetry dan output |
| A09 | Override ON lalu OFF; kirim ID duplicate/older | Hanya ID baru diterima; OFF tidak mengalahkan overheat/fault | `command_id`, `command_ack`, `fan_override` |
| A10 | Putus jalur control/ack >30 s | Pending expired; tidak mengirim default selamanya | Waktu command, respons, status expiry |
| A11 | Kirim fan lalu mute sebelum ack; ack command gabungan | Kedua field tidak hilang; pending selesai setelah ack | Urutan request dan ack |
| A12 | Ubah V3 Blynk tanpa pending dashboard | Telemetry actual berubah; dashboard tidak menimpa | Akun nyata dan log Blynk/gateway; belum terverifikasi |
| A13 | Kirim NaN/Infinity, tipe salah, node salah, ID invalid | Request/paket ditolak tanpa mengubah state sah | Respons validasi dan state sebelum/sesudah |
| A14 | Akses tanpa kredensial; sertifikat tidak dipercaya | Akses ditolak; tidak ada koneksi insecure fallback | HTTP status/log TLS tanpa menampilkan rahasia |
| A15 | Aktifkan demo, klik kontrol, kirim live telemetry | Demo terisolasi; tidak ada perintah hardware; kembali live menampilkan live | Log transport, state demo/live, observasi browser |
| A16 | Export CSV pada live dan demo | Header dan nilai konsisten; sumber data tidak tersamarkan | Berkas CSV dan mode aktif |
| A17 | Bandingkan normal dan fault/pintu pada edge | `cpu_mhz` mengikuti clock aktual; bukan klaim tidur atau penghematan daya | Log edge dan telemetry; pengukuran arus terpisah |

Pengujian software terarah (jalankan setelah dependensi tersedia; perintah berikut bukan klaim kelulusan):

```sh
.venv/bin/python -m unittest discover -s tests -p 'test_dashboard.py' -v
clang++ -std=c++11 -Wall -Wextra -Werror -Iinclude tests/test_control_logic.cpp -o /tmp/coolmesh-control-test
/tmp/coolmesh-control-test
# Compile/link jalur Blynk dengan fixture, bukan koneksi akun nyata. JANGAN upload fixture.
.venv/bin/pio run -e gateway -t clean
PLATFORMIO_BUILD_FLAGS='-DCORE_DEBUG_LEVEL=0 -include tests/blynk_compile_config.h' .venv/bin/pio run -e gateway
# Kembalikan hasil build ke konfigurasi lokal normal sebelum upload.
.venv/bin/pio run -e gateway
```

Build `edge` dan `gateway` terpisah memakai perintah pada 2.3; catat log aktual dan jangan menyalin ukuran RAM/flash versi lama. Kasus native menguji kebijakan kontrol tanpa ESP32, bukan driver sensor, Wi-Fi, atau real-time hardware.

### 3.2 Result

**Hardware (integrasi parsial terverifikasi):** pengujian fisik dua node telah mengonfirmasi jalur **DHT22 + MC-38 → EDGE → painlessMesh (channel 11) → GATEWAY → OLED SSD1306**. Sensor DHT22 terbaca valid (`29.8–30.5 °C`, `48.4–48.6%`), kontak pintu MC-38 berubah konsisten antara `door:0` (magnet dekat) dan `door:1` (magnet jauh), layar OLED menampilkan `COOLMESH ONLINE` beserta suhu/kelembapan, batas suhu, status pintu, `Fan:ON`, dan `ALARM` (`docs/images/hardware_oled_online.jpg`), serta jalur mute `GPIO14` merespons bypass ke `GND` (`ALARM MUTED`).

**Hardware, 8 Desember 2026:** rangkaian gateway diuji per komponen dengan firmware `selftest`, lalu bersama node edge dengan firmware gateway. OLED terdeteksi di `0x3C`. Tombol mute terbaca setelah satu kabel jumper yang putus diganti. Buzzer berbunyi pada level HIGH tetap, jadi bertipe aktif. Relay menyala saat IN LOW dan baru dapat dimatikan setelah satu LED dipasang seri pada kabel IN. Kipas 5 V berputar hanya saat relay ON. Dengan kedua node menyala, log gateway mencatat `muted=1` saat tombol ditekan, `fault=0` saat data edge masuk, dan alarm tanpa fault setelah pintu terbuka 10 detik. Saat node edge mati, kipas dan buzzer menyala sebagai fail-safe. Video demonstrasi: https://youtu.be/MAA-CIB7BT8.

**Hardware, 14 Desember 2026 (BLE GATT & HTTPS TLS Dashboard Live):** pengujian fisik BLE pada `CoolMesh-Node1` dengan pintu tertutup (`door:0`, suhu aktual `28.8 °C`) memverifikasi penulisan `MAX:32.0` (`limit=32`, `cpu_mhz=80`, gateway `alarm=0`), `MAX:25.0` (`limit=25`, `cpu_mhz` naik ke `240`, gateway `alarm=1 fault=0`), penolakan payload invalid `MAX:999` dan `BAD:26` tanpa mengubah `limit`, pemulihan dengan `MAX:32.0` (`cpu_mhz` kembali ke `80`, gateway `alarm=0 fault=0`), serta re-advertising otomatis setelah disconnect. Pada tanggal yang sama, gateway dikonfigurasi dengan Wi-Fi 2.4 GHz (channel 11, root bridge painlessMesh), sinkronisasi NTP, CA TLS lokal, dan Bearer token; gateway berhasil mengirim telemetry live `POST /api/telemetry` (`200 OK`) ke dashboard `app.py` (`source="HTTP Gateway"`, `mesh_online=true`, `sensor_ok=true`, `rssi=-57`) serta mengeksekusi perintah dua arah `fan_override=true` (`relay=1`) dan `fan_override=false` (`relay=0`) dengan `command_ack` cocok. **Belum diuji secara fisik:** broker MQTT TLS eksternal dan akun Blynk nyata.

**Software:** hasil terkini dicatat pada Appendix C PDF/DOCX hanya bila generator menerima `--results` dengan hasil eksekusi aktual. Tanpa input itu, laporan menyatakan “belum dilaporkan”. Build sukses tidak membuktikan wiring benar; unit test tidak membuktikan perangkat fisik; screenshot demo tidak boleh disebut live telemetry.

**Arsip historis:** `docs/Video_Presentasi_CoolMesh_Kelompok15.mp4` dipertahankan sebagai video presentasi versi lama. Klaim/diagram di dalamnya **bukan acceptance atau verifikasi implementasi terkini**. Gunakan slide dan naskah terkini untuk presentasi, serta demonstrasi fisik sesuai ketentuan.

### 3.3 Evaluation

Rancangan memisahkan pengambilan data, jaringan, dan output lokal; representasi fault eksplisit menghindari angka sensor palsu. Identitas command dan ack mencegah duplicate diterapkan ulang selama state penerimaan berlaku. Pending command bersifat sementara/in-memory; restart dashboard/gateway bukan jaminan delivery tepat-sekali lintas reboot. Gunakan sumber kontrol tepercaya dan jangan replay command lama setelah reboot.

Keterbatasan yang belum dibuktikan meliputi kalibrasi DHT22, jangkauan mesh, stabilitas BLE/Wi-Fi bersamaan, waktu respons worst-case saat TLS reconnect, kestabilan catu, polaritas modul relay aktual, konsumsi daya 80/240 MHz, serta akses Blynk nyata. Angka periode task adalah konfigurasi, bukan pengukuran jaminan hard real-time. Kegagalan OLED tidak boleh dianggap kegagalan seluruh fungsi aktuator; ukur secara terpisah. Penggunaan lapangan memerlukan enclosure, pengujian kelistrikan, dan analisis risiko tambahan.

## Conclusion

CoolMesh menyediakan rancangan, implementasi perangkat lunak, prosedur evaluasi, dan integrasi fisik dua node ESP32 dengan pemetaan tujuh modul inti (ditambah jalur Wi-Fi/HTTPS TLS), fault eksplisit, dan kontrol ber-ack. **Jalur fisik EDGE (DHT22 + MC-38 + BLE GATT + CPU scaling) → painlessMesh → GATEWAY (OLED SSD1306, tombol mute, buzzer, relay + kipas DC 5 V) → HTTPS TLS Dashboard (`app.py`, telemetry live & kontrol `fan_override` ber-ack) telah terverifikasi pada 8 dan 14 Desember 2026.** Broker MQTT eksternal, akun Blynk nyata, sleep, dan pengukuran konsumsi daya belum dibuktikan dan tidak diklaim.

Repository publik pengumpulan telah menggunakan nama sesuai ketentuan pada [Ferdyano01/IOT15-CoolMesh](https://github.com/Ferdyano01/IOT15-CoolMesh). Persyaratan submission lainnya mencakup kontribusi commit individu berkala (jangan force-push riwayat kontribusi), asisten di grup komunikasi, persetujuan library tambahan, dan demonstrasi rangkaian fisik saat presentasi.

## References

- [1] Tim Praktikum IoT, “Ketentuan Proyek Akhir IoT 2026,” materi Emas, 2026. Acuan: minimum enam modul, komunikasi antardevice, README lima bagian, PDF, source, foto asli, dan demo fisik.
- [2] Tim Praktikum IoT, “Format Laporan Proyek Akhir IOT,” template Emas. Acuan struktur bab/subbab, Preface, References, Appendix A schematic, dan Appendix B documentation.
- [3] FreeRTOS, “FreeRTOS Documentation.” [Online]. Available: https://www.freertos.org/Documentation/00-Overview.
- [4] Espressif Systems, “Arduino-ESP32 Documentation.” [Online]. Available: https://docs.espressif.com/projects/arduino-esp32/en/latest/.
- [5] painlessMesh, “painlessMesh.” [Online]. Available: https://gitlab.com/painlessMesh/painlessMesh.
- [6] B. Blanchon, “ArduinoJson 6 Documentation.” [Online]. Available: https://arduinojson.org/v6/doc/.
- [7] Pallets, “Flask Documentation.” [Online]. Available: https://flask.palletsprojects.com/.
- [8] Blynk, “Blynk Documentation.” [Online]. Available: https://docs.blynk.io/. Referensi integrasi opsional; bukan bukti koneksi cloud.
- [9] Adafruit, “DHT Sensor Library” dan “Adafruit SSD1306.” [Online]. Available: https://github.com/adafruit/DHT-sensor-library dan https://github.com/adafruit/Adafruit_SSD1306.

## Appendices

### Appendix A: Project Schematic

![Skematik koneksi logis terkini untuk dua node dan beban DC rendah; rating serta polaritas modul fisik wajib diperiksa.](docs/images/current_wiring.png)

Skematik ini mendokumentasikan koneksi yang dirancang; bukan bukti foto bahwa semua kabel telah mengikuti skematik. Pinout tabel pada 2.1 dan source firmware menjadi rujukan implementasi. Identitas pin pada modul DHT/OLED/relay harus mengikuti label/datasheet komponen, bukan warna kabel foto.

**Diagram arsip tetap disimpan:** `docs/images/arsitektur_sistem.png`, `rtos_dual_core.png`, `wiring_pinout.png`, dan `uml_*.png` berguna sebagai riwayat rancangan. Bagian yang menyebut ext0/sleep, alarm semaphore tanpa consumer, broker publik plaintext, Node-RED, atau alur kontrol tanpa ack adalah **usang**. `ui_normal.png` dan `ui_overheat.png` adalah tangkapan layar historis, bukan verifikasi UI/telemetry versi terkini. Jangan gunakan arsip tersebut untuk mengalahkan kontrak dan skematik terkini.

### Appendix B: Documentation

![Dokumentasi hardware tahap integrasi dua node: GATEWAY OLED SSD1306 menampilkan COOLMESH ONLINE dengan telemetry live dari EDGE (29.8 C, 48.6%, batas 28.0 C, status pintu, Fan:ON, dan ALARM) melalui painlessMesh.](docs/images/hardware_oled_online.jpg)

Foto di atas mendokumentasikan pengujian fisik parsial yang berhasil (EDGE DHT22 + MC-38 → painlessMesh → GATEWAY OLED). Dua foto berikut menunjukkan rangkaian lengkap pada 8 Desember 2026.

![Rangkaian lengkap: gateway dengan OLED, tombol mute, buzzer, dan LED seri relay; modul relay dan kipas 5 V; node edge dengan DHT22 dan sensor pintu MC-38.](docs/images/hardware_overview.jpg)

![Gateway dari dekat: OLED menampilkan COOLMESH ONLINE, Max:28.0 C, Door:CLOSE, Fan:OFF, dan AMAN.](docs/images/hardware_gateway_online_aman.jpg)

Video demonstrasi rangkaian: https://youtu.be/MAA-CIB7BT8

Pengujian software dicatat terpisah pada hasil berikut:

![Verifikasi browser desktop pada mode demo overheat terisolasi. Angka sintetis, bukan pengukuran sensor atau bukti cloud.](docs/images/qa_demo_desktop.png)

![Verifikasi browser 390 px memakai payload fault sintetis melalui API HTTP loopback terautentikasi. Label HTTP Gateway menunjukkan endpoint yang diuji, bukan board fisik; suhu dan kelembaban tampil tidak tersedia.](docs/images/qa_sensor_fault_mobile.png)

### Submission Artifacts and Generation

- [Laporan PDF](docs/Laporan_Finpro_CoolMesh_Kelompok15.pdf) — format laporan wajib untuk pengumpulan.
- [Laporan DOCX](docs/Laporan_Finpro_CoolMesh_Kelompok15.docx) — versi editabel.
- [Slide PPTX](docs/Presentasi_Finpro_CoolMesh_Kelompok15.pptx) dan [naskah presentasi](docs/Naskah_Presentasi_Kelompok15.md).
- Sumber narasi laporan: `README.md`; metadata, diagram, isi slide, speaker notes: `docs/report_source.json`; generator: `docs/generate_submission.py`.
- Manifest generator: `requirements-docs.txt`. Generator memakai python-docx, ReportLab, python-pptx, dan Pillow; tidak memerlukan Microsoft Office dan tidak menjalankan test.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-docs.txt
.venv/bin/python docs/generate_submission.py --results docs/verification_results.json
```

Untuk menyertakan hasil software **yang benar-benar dijalankan**, berikan `--results path/to/results.json`. Bentuk JSON adalah array objek dengan string `scope`, `command`, `result`, `evidence` (output aktual/lokasi artefak). Jangan mengisi hasil perkiraan atau menyalin klaim versi lama. Generator menambahkan Appendix C hasil aktual dan slide hasil; tanpa input, status eksplisit belum dilaporkan. Regenerasi setelah perubahan README/metadata/hasil, dan periksa PDF serta slide sebelum pengumpulan.
