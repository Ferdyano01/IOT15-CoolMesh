# Naskah Presentasi CoolMesh RTOS — Kelompok 15

Naskah mengikuti slide yang dibangkitkan dari `docs/report_source.json`. Nama dan NPM: Ferdyano (2406353723), Nicholas Edmund Tanaka (2406352986), David Alexander (2406351592), **Tubagus Dafa Izza Fariz (2406350122)**. Proyek dirancang untuk kipas pendingin DC tegangan rendah, bukan instalasi cold storage industri. **Rangkaian fisik dua node, BLE GATT, dan dashboard HTTPS live telah dirakit dan terverifikasi pada 8 dan 14 Desember 2026.**

## Slide 1 — CoolMesh RTOS | Ferdyano

Perkenalkan anggota Kelompok 15. CoolMesh membagi tugas sensor dan aktuator pada dua ESP32 untuk pemantauan pendinginan tegangan rendah. Rangkaian fisik lengkap dua node (EDGE DHT22 + MC-38 + BLE menuju GATEWAY OLED, tombol mute, buzzer aktif, dan relay kipas DC 5 V) beserta jalur HTTPS TLS live menuju dashboard Flask telah terverifikasi pada perangkat.

## Slide 2 — Introduction | Ferdyano

Masalahnya adalah suhu tinggi, pintu terbuka lama, dan kehilangan data sensor yang tidak segera diketahui. Gateway menjalankan keputusan lokal tanpa bergantung pada keberhasilan cloud. Sensor fault atau mesh stale memicu alarm dan fan ON. Kebijakan ini khusus untuk demonstrator pendinginan tegangan rendah, bukan kebijakan universal semua mesin.

## Slide 3 — Alur implementasi | Nicholas Edmund Tanaka

Edge membaca sensor, memvalidasi data, lalu mengirim snapshot melalui queue dan painlessMesh. Gateway memeriksa paket, durasi pintu, dan freshness, kemudian memperbarui output lokal serta telemetry HTTPS TLS ke dashboard. MeshTask terpisah dari CloudTask agar pekerjaan TLS tidak dijalankan dalam task mesh yang sama. Tidak ada broker kontrol publik plaintext.

## Slide 4 — Wiring | Nicholas Edmund Tanaka

Jelaskan wiring tegangan rendah yang telah dirakit: GPIO4 untuk DHT22, GPIO33 untuk kontak pintu MC-38, GPIO21/22 untuk OLED SSD1306 (`0x3C`), GPIO26 melalui satu LED seri ke IN modul relay active LOW agar logika 3.3 V dapat memutus koil 5 V, GPIO27 ke buzzer aktif, dan GPIO14 untuk tombol mute. Seluruh input ESP32 bekerja pada 3.3 V dan beban menggunakan kipas DC 5 V tegangan rendah, bukan mains.

## Slide 5 — Pemetaan modul | David Alexander

Tujuh modul inti terpetakan dan teruji fisik: task management, queue, mutex, software timer, BLE GATT, CPU frequency scaling, dan painlessMesh — ditambah jalur Wi-Fi/HTTPS TLS (Modul 7). Queue satu slot menyimpan sampel paling baru. DisplayTask memiliki I2C sendiri. Timer pintu memberi task notification kepada actuator. CPU mengubah clock 80/240 MHz, bukan light/deep sleep; penghematan energi belum diukur.

## Slide 6 — Fault dan kontrol | David Alexander

Sensor gagal dikirim sebagai temp/hum null dengan sensor_ok=false, bukan angka dummy. Mesh stale setidaknya 15 detik atau belum ada data menyebabkan fan dan alarm ON. Tenggang pintu 10 detik dimulai saat gateway menerima status terbuka. Mute hanya membungkam buzzer; override OFF tidak menonaktifkan fan fail-safe. Command ID string uint64 monotonik dan ack mencegah duplicate diterapkan ulang. Dashboard hanya menyimpan satu pending command selama 30 detik dan berhenti mengirim setelah ack atau expiry.

## Slide 7 — Keamanan dan demo | Tubagus Dafa Izza Fariz

Dashboard default loopback; akses LAN memerlukan TLS dengan CA terverifikasi (termasuk SAN `DNS` + `IP` untuk kompatibilitas mbedTLS 2.x pada ESP32). Token UI berbeda dari token ingestion gateway, tidak hardcoded dalam HTML, dan dimasukkan operator saat membuka halaman. MQTT default OFF dan wajib TLS terverifikasi bila diaktifkan. Mode demo terisolasi tidak mengirim kontrol hardware dan telemetry live tidak menimpa tampilan demo.

## Slide 8 — Hardware: Rangkaian lengkap dua node | Nicholas Edmund Tanaka

Tunjukkan foto rangkaian fisik lengkap (`docs/images/hardware_overview.jpg`). Pada 8 Desember 2026 seluruh komponen gateway (OLED, tombol mute, buzzer aktif, relay dengan LED seri, dan kipas 5 V) telah diuji dengan firmware `selftest` lalu diuji bersama node edge (video demo: https://youtu.be/MAA-CIB7BT8).

## Slide 9 — Hardware: OLED Gateway & status AMAN | David Alexander

Tunjukkan tampilan OLED SSD1306 dari dekat (`docs/images/hardware_gateway_online_aman.jpg`). Layar menampilkan status `COOLMESH ONLINE`, suhu/kelembaban aktual dari `EDGE_01`, batas suhu BLE, status pintu, status kipas, serta status `AMAN`, `ALARM`, atau `ALARM MUTED`.

## Slide 10 — Acceptance | Tubagus Dafa Izza Fariz

Jelaskan skenario penerimaan: normal, overheat (termasuk via BLE `MAX:<suhu>`), pintu sebelum dan setelah tenggang 10 detik, sensor dilepas, mesh terputus >=15 detik, mute, recovery, override ber-ack, penolakan payload invalid, autentikasi TLS/token, serta isolasi mode demo dan ekspor CSV. Seluruh hasil disertai log Serial, respons API, foto rangkaian, dan video demonstrasi.

## Slide 11 — Hasil dan batas bukti | Tubagus Dafa Izza Fariz

Sampaikan hasil aktual pada Appendix C laporan:
- Pengujian software: 22 unit test dashboard dan 14 kasus native kontrol firmware lulus, serta build ESP32 `edge`, `gateway`, dan kompilasi opt-in Blynk lulus.
- Pengujian hardware (8 Des): EDGE (DHT22 + MC-38) → painlessMesh → GATEWAY (OLED, tombol mute, buzzer aktif, relay + kipas 5 V, alarm pintu 10 dtk, fail-safe saat edge mati) lulus.
- Pengujian hardware (14 Des): BLE GATT `CoolMesh-Node1` (`MAX:32.0` ↔ `MAX:25.0`, tolak `MAX:999`/`BAD:26`, CPU scaling `80 ↔ 240 MHz`, alarm/recovery gateway, re-advertising) serta Wi-Fi + HTTPS TLS dashboard live dan kontrol `fan_override` ber-`command_ack` lulus.
- Batas bukti yang tetap disampaikan jujur: broker MQTT eksternal, akun Blynk nyata, kalibrasi sensor, dan pengukuran konsumsi daya belum dilakukan.

## Slide 12 — Conclusion | Ferdyano

CoolMesh telah menyatukan rancangan, kode, pengujian software, dan verifikasi fisik dua node ESP32 untuk tujuh modul inti plus jalur Wi-Fi/HTTPS TLS terautentikasi menuju dashboard. PDF, DOCX, source, README, slide, foto rangkaian lengkap, dan video demo tersedia pada repository publik `https://github.com/Ferdyano01/IOT15-CoolMesh`. Terima kasih.

## Slide hasil tambahan (Appendix C) | Tubagus Dafa Izza Fariz

Generator menambahkan slide ringkasan hasil aktual setelah penutup dari `docs/verification_results.json`. Sampaikan lingkup pengujian dan bukti lengkapnya pada Appendix C laporan sesuai batas bukti yang teramati.
