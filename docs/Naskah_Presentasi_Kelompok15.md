# Naskah Presentasi CoolMesh RTOS — Kelompok 15

Naskah mengikuti slide yang dibangkitkan dari `docs/report_source.json`. Nama dan NPM: Ferdyano (2406353723), Nicholas Edmund Tanaka (2406352986), David Alexander (2406351592), **Tubagus Dafa Izza Fariz (2406350122)**. Proyek dirancang untuk kipas pendingin DC tegangan rendah, bukan instalasi cold storage industri. **Rangkaian fisik belum dibangun: 1 ESP32 unplugged dan 1 ESP32 pada breadboard.**

## Slide 1 — CoolMesh RTOS | Ferdyano

Perkenalkan anggota Kelompok 15. Rancangan CoolMesh membagi tugas sensor dan aktuator pada dua ESP32. Kode dan pengujian software tersedia, tetapi rangkaian fisik belum dibangun. Saat ini satu ESP32 unplugged dan satu ESP32 pada breadboard. Foto dalam `New Folder With Items` adalah foto percobaan gagal untuk identifikasi komponen, bukan bukti perakitan final atau hardware berhasil.

## Slide 2 — Introduction | Ferdyano

Masalahnya adalah suhu tinggi, pintu terbuka lama, dan kehilangan data sensor yang tidak segera diketahui. Gateway menjalankan keputusan lokal tanpa bergantung pada keberhasilan cloud. Sensor fault atau mesh stale memicu alarm dan fan ON. Kebijakan ini khusus untuk demonstrator pendinginan tegangan rendah, bukan kebijakan universal semua mesin.

## Slide 3 — Alur implementasi | Nicholas Edmund Tanaka

Edge membaca sensor, memvalidasi data, lalu mengirim snapshot melalui queue dan painlessMesh. Gateway memeriksa paket, durasi pintu, dan freshness, kemudian memperbarui output serta telemetry. MeshTask terpisah dari CloudTask agar pekerjaan TLS tidak dijalankan dalam task mesh yang sama. HTTPS dan MQTT TLS hanya aktif jika kredensial serta CA telah dikonfigurasi; tidak ada broker kontrol publik plaintext.

## Slide 4 — Wiring | Nicholas Edmund Tanaka

Jelaskan rancangan GPIO4 untuk DHT22, GPIO33 untuk kontak pintu, GPIO21/22 untuk OLED, GPIO26 untuk relay active LOW, GPIO27 ke driver buzzer, dan GPIO14 untuk tombol mute. Wiring ini belum dirakit sebagai sistem CoolMesh. Input ESP32 hanya 3.3 V. Kipas memerlukan catu dan relay sesuai rating, bukan daya dari GPIO. Jangan menghubungkan mains pada breadboard. Polaritas, rating modul, dan fungsi fisik harus diperiksa saat perakitan.

## Slide 5 — Pemetaan modul | David Alexander

Tujuh modul inti: task management, queue, mutex, software timer, BLE, CPU frequency scaling, dan mesh. Queue satu slot menyimpan sampel paling baru. DisplayTask memiliki I2C sendiri. Timer pintu memberi task notification kepada actuator; tidak ada klaim binary semaphore event yang tidak digunakan. CPU mengubah clock 80/240 MHz, bukan light/deep sleep. Penghematan energi belum diukur.

## Slide 6 — Fault dan kontrol | David Alexander

Sensor gagal dikirim sebagai temp/hum null dengan sensor_ok=false, bukan angka dummy. Mesh stale setidaknya 15 detik atau belum ada data menyebabkan fan dan alarm ON. Tenggang pintu dimulai saat gateway menerima status terbuka; respons fisik juga mencakup sampling sensor hingga tiga detik dan latensi jaringan. Mute hanya membungkam buzzer. Override OFF tidak menonaktifkan fan fail-safe. Command ID string uint64 monotonik dan ack mencegah duplicate diterapkan ulang. Dashboard hanya menyimpan satu pending command selama 30 detik, menggabungkan permintaan baru, lalu berhenti mengirim setelah ack atau expiry. Ack bukan pengukuran putaran kipas. Expiry bukan bukti perangkat tidak menerima command.

## Slide 7 — Keamanan dan demo | Tubagus Dafa Izza Fariz

Dashboard default loopback; akses LAN memerlukan TLS. Token UI berbeda dari token ingestion gateway, tidak hardcoded dalam HTML, dan dimasukkan operator saat membuka halaman. MQTT default OFF, wajib TLS terverifikasi, akun, dan topic khusus bila diaktifkan. Mode demo tidak mengirim kontrol hardware dan telemetry live tidak boleh menimpa tampilan demo. Tunjukkan label sumber data agar demo tidak disalahartikan sebagai hardware.

## Slide 8 — Status hardware aktual | Nicholas Edmund Tanaka

Rangkaian CoolMesh belum dibangun. Saat ini tersedia satu ESP32 unplugged dan satu ESP32 pada breadboard. Seluruh foto dalam `New Folder With Items` berasal dari percobaan gagal untuk identifikasi komponen; foto tersebut tidak menunjukkan status perakitan atau inventaris terkini. Foto dikeluarkan dari bukti laporan dan slide. Foto rangkaian final serta pengujian fisik masih harus dibuat setelah perakitan benar-benar dilakukan.

## Slide 9 — Acceptance | Tubagus Dafa Izza Fariz

Jelaskan skenario normal, overheat, pintu sebelum dan setelah tenggang, sensor dilepas, mesh terputus, mute, recovery, override, duplicate/older ID, ack, expiry, input invalid, autentikasi, dan isolasi demo. Untuk cloud Blynk, V4 fault harus terlihat karena V0/V1 tidak di-refresh saat fault. Jangan melakukan tindakan fisik tanpa catu dan wiring yang aman. Simpan Serial log kedua node dan pengamatan aktuator sebagai bukti.

## Slide 10 — Hasil dan batas bukti | Tubagus Dafa Izza Fariz

Sampaikan hanya hasil software yang tercantum dalam Appendix C laporan. Rangkaian hardware belum dibangun; build dan unit test tidak membuktikan sensor, mesh, relay, atau buzzer fisik bekerja. Foto identifikasi percobaan gagal bukan bukti acceptance. Kalibrasi, pengukuran energi, dan cloud nyata belum terverifikasi. Video MP4 lama adalah arsip historis, bukan acceptance versi terkini. Perakitan, foto rangkaian final, dan demonstrasi fisik tetap diperlukan sesuai ketentuan.

## Slide 11 — Conclusion | Ferdyano

CoolMesh memetakan tujuh modul inti ke rancangan dan kode dua node dengan fault eksplisit serta kontrol ber-ack. PDF, source, README, dan slide tersedia, tetapi rangkaian hardware belum dibangun dan foto rangkaian final belum tersedia. Nama repository yang dituju adalah IOT15-CoolMesh; rename hanya boleh diklaim setelah pemilik/admin melakukannya. Perakitan serta acceptance fisik masih harus dilakukan. Terima kasih.

## Slide hasil tambahan bila tersedia

Generator menambahkan slide setelah penutup bila `--results` diberikan. Pembicara Tubagus Dafa Izza Fariz menyebut lingkup perintah dan hasil aktualnya, lalu menunjukkan bukti lengkap pada Appendix C. Jangan menyimpulkan hasil software sebagai keberhasilan hardware, cloud, atau semua acceptance.
