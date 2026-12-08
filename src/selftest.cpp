#include <Arduino.h>
#include <Wire.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
#include <DHT.h>

constexpr uint8_t SdaPin = 21;
constexpr uint8_t SclPin = 22;
constexpr uint8_t RelayPin = 26;
constexpr uint8_t BuzzerPin = 27;
constexpr uint8_t ButtonPin = 14;
constexpr uint8_t DhtPin = 4;
constexpr uint8_t DoorPin = 33;
constexpr uint8_t LedPin = 2;
constexpr uint8_t CableOutPin = 18;
constexpr uint8_t CableInPin = 19;

constexpr uint32_t DebounceMs = 30;
constexpr uint32_t InputPollMs = 5;
constexpr uint32_t CablePollMs = 100;
constexpr uint32_t DhtPollMs = 2500;
constexpr uint32_t RenderMs = 200;
constexpr uint32_t HeartbeatMs = 500;
constexpr uint32_t RelayStepMs = 3000;

enum class RelayDrive { Released, Low, High };

struct ActiveLowInput {
    uint8_t pin;
    bool active;
    bool candidate;
    uint32_t since;
};

Adafruit_SSD1306 display(128, 64, &Wire, -1);
DHT dht(DhtPin, DHT22);

ActiveLowInput button{ButtonPin, false, false, 0};
ActiveLowInput doorContact{DoorPin, false, false, 0};
RelayDrive relayDrive = RelayDrive::Released;
bool oledReady = false;
uint8_t oledAddress = 0;
uint32_t buttonPresses = 0;
bool cableOk = false;
bool cableCandidate = false;
bool dhtOk = false;
float temperature = NAN;
float humidity = NAN;
uint32_t lastInputPoll = 0;
uint32_t lastCablePoll = 0;
uint32_t lastDhtPoll = 0;
uint32_t lastRender = 0;
uint32_t lastHeartbeat = 0;

const char* relayName(RelayDrive drive) {
    switch (drive) {
        case RelayDrive::Low: return "LOW";
        case RelayDrive::High: return "HIGH";
        default: return "LEPAS";
    }
}

void beginInput(ActiveLowInput& input) {
    pinMode(input.pin, INPUT_PULLUP);
    input.active = digitalRead(input.pin) == LOW;
    input.candidate = input.active;
    input.since = millis();
}

bool updateInput(ActiveLowInput& input, uint32_t now) {
    const bool raw = digitalRead(input.pin) == LOW;
    if (raw != input.candidate) {
        input.candidate = raw;
        input.since = now;
    }
    if (input.candidate == input.active || now - input.since < DebounceMs) return false;
    input.active = input.candidate;
    return true;
}

bool probeCable() {
    pinMode(CableInPin, INPUT_PULLDOWN);
    digitalWrite(CableOutPin, HIGH);
    delayMicroseconds(200);
    const bool followsHigh = digitalRead(CableInPin) == HIGH;
    pinMode(CableInPin, INPUT_PULLUP);
    digitalWrite(CableOutPin, LOW);
    delayMicroseconds(200);
    const bool followsLow = digitalRead(CableInPin) == LOW;
    return followsHigh && followsLow;
}

void readDht(bool force) {
    const float t = dht.readTemperature(false, force);
    const float h = dht.readHumidity();
    const bool ok = isfinite(t) && isfinite(h);
    temperature = ok ? t : NAN;
    humidity = ok ? h : NAN;
    if (ok != dhtOk) {
        if (ok) Serial.printf("[DHT] Terbaca: %.1f C, %.1f %%\n", t, h);
        else Serial.println("[DHT] Tidak terbaca lagi. Cek +, out, - modul DHT22.");
    }
    dhtOk = ok;
}

void render() {
    if (!oledReady) return;
    display.clearDisplay();
    display.setTextColor(SSD1306_WHITE);
    display.setTextSize(1);
    display.setCursor(0, 0);
    display.print("CoolMesh SELFTEST");
    display.setCursor(0, 11);
    display.printf("Tombol: %s n=%lu", button.active ? "DITEKAN" : "LEPAS",
                   static_cast<unsigned long>(buttonPresses));
    display.setCursor(0, 22);
    display.printf("Pintu : %s", doorContact.active ? "TUTUP" : "BUKA");
    display.setCursor(0, 33);
    if (dhtOk) display.printf("DHT22 : %.1fC %.0f%%", temperature, humidity);
    else display.print("DHT22 : tidak ada");
    display.setCursor(0, 44);
    display.printf("Relay : %s", relayName(relayDrive));
    display.setCursor(0, 55);
    display.printf("Kabel : %s", cableOk ? "SAMBUNG" : "-");
    display.display();
}

void service() {
    const uint32_t now = millis();
    if (now - lastInputPoll >= InputPollMs) {
        lastInputPoll = now;
        if (updateInput(button, now)) {
            if (button.active) {
                ++buttonPresses;
                Serial.printf("[TOMBOL] DITEKAN (ke-%lu)\n", static_cast<unsigned long>(buttonPresses));
            } else {
                Serial.println("[TOMBOL] dilepas");
            }
        }
        if (updateInput(doorContact, now))
            Serial.println(doorContact.active ? "[PINTU] TERTUTUP (magnet dekat)" : "[PINTU] TERBUKA");
    }
    if (now - lastCablePoll >= CablePollMs) {
        lastCablePoll = now;
        const bool connected = probeCable();
        if (connected == cableCandidate && connected != cableOk) {
            cableOk = connected;
            Serial.println(cableOk ? "[KABEL] TERSAMBUNG, jalur ini bagus" : "[KABEL] terputus atau dicabut");
        }
        cableCandidate = connected;
    }
    if (now - lastDhtPoll >= DhtPollMs) {
        lastDhtPoll = now;
        readDht(false);
    }
    if (now - lastHeartbeat >= HeartbeatMs) {
        lastHeartbeat = now;
        digitalWrite(LedPin, !digitalRead(LedPin));
    }
    if (now - lastRender >= RenderMs) {
        lastRender = now;
        render();
    }
}

void hold(uint32_t durationMs) {
    const uint32_t started = millis();
    while (millis() - started < durationMs) {
        service();
        delay(2);
    }
}

void setRelay(RelayDrive drive) {
    relayDrive = drive;
    if (drive == RelayDrive::Released) {
        pinMode(RelayPin, INPUT);
    } else {
        pinMode(RelayPin, OUTPUT);
        digitalWrite(RelayPin, drive == RelayDrive::Low ? LOW : HIGH);
    }
    Serial.printf("[RELAY] GPIO%u = %s\n", static_cast<unsigned>(RelayPin), relayName(drive));
    render();
}

void releaseI2cBus() {
    Wire.end();
    pinMode(SdaPin, INPUT_PULLUP);
    pinMode(SclPin, OUTPUT_OPEN_DRAIN);
    digitalWrite(SclPin, HIGH);
    for (uint8_t pulse = 0; pulse < 9 && digitalRead(SdaPin) == LOW; ++pulse) {
        digitalWrite(SclPin, LOW);
        delayMicroseconds(10);
        digitalWrite(SclPin, HIGH);
        delayMicroseconds(10);
    }
    pinMode(SdaPin, OUTPUT_OPEN_DRAIN);
    digitalWrite(SdaPin, LOW);
    delayMicroseconds(10);
    digitalWrite(SdaPin, HIGH);
    delayMicroseconds(10);
    Wire.begin(SdaPin, SclPin);
    Wire.setTimeOut(20);
}

void scanI2c() {
    releaseI2cBus();
    Serial.printf("[I2C] Scan pada SDA=GPIO%u SCL=GPIO%u\n", static_cast<unsigned>(SdaPin),
                  static_cast<unsigned>(SclPin));
    uint8_t found = 0;
    oledAddress = 0;
    for (uint8_t address = 1; address < 127; ++address) {
        Wire.beginTransmission(address);
        if (Wire.endTransmission() != 0) continue;
        ++found;
        Serial.printf("[I2C] Ada perangkat di 0x%02X\n", address);
        if (address == 0x3C || address == 0x3D) oledAddress = address;
    }
    if (!found) Serial.println("[I2C] Kosong. Cek VCC, GND, SCL, SDA pada OLED.");
    oledReady = oledAddress != 0 && display.begin(SSD1306_SWITCHCAPVCC, oledAddress);
    if (oledReady) Serial.printf("[OLED] OK di 0x%02X, layar aktif\n", oledAddress);
    else Serial.println("[OLED] Tidak aktif");
    render();
}

void squareWave(uint32_t frequencyHz, uint32_t durationMs) {
    const uint32_t halfPeriodUs = 500000UL / frequencyHz;
    const uint32_t started = millis();
    while (millis() - started < durationMs) {
        const uint32_t burstStarted = millis();
        while (millis() - burstStarted < 100) {
            digitalWrite(BuzzerPin, HIGH);
            delayMicroseconds(halfPeriodUs);
            digitalWrite(BuzzerPin, LOW);
            delayMicroseconds(halfPeriodUs);
        }
        delay(1);
    }
}

void testBuzzer() {
    Serial.printf("[BUZZER] Langkah 1: GPIO%u HIGH tetap selama 1 detik\n", static_cast<unsigned>(BuzzerPin));
    digitalWrite(BuzzerPin, HIGH);
    hold(1000);
    digitalWrite(BuzzerPin, LOW);
    hold(600);
    Serial.println("[BUZZER] Langkah 2: gelombang kotak 2 kHz selama 1 detik");
    squareWave(2000, 1000);
    Serial.println("[BUZZER] Bunyi di langkah 1 dan 2: buzzer aktif, cocok dengan firmware gateway.");
    Serial.println("[BUZZER] Bunyi di langkah 2 saja: buzzer pasif, firmware perlu memakai nada.");
    Serial.println("[BUZZER] Tidak bunyi sama sekali: balik kaki buzzer, lalu cek baris breadboard.");
}

void testRelay() {
    Serial.println("[RELAY] Uji otomatis. Catat di langkah mana relay klik dan LED statusnya menyala.");
    for (const RelayDrive drive : {RelayDrive::Low, RelayDrive::High, RelayDrive::Released}) {
        setRelay(drive);
        hold(RelayStepMs);
    }
    Serial.println("[RELAY] ON saat LOW saja: active LOW, firmware gateway sudah cocok.");
    Serial.println("[RELAY] Sekali ON lalu tidak mau OFF: pasang satu LED seri di kabel IN, kaki panjang ke arah relay.");
    Serial.println("[RELAY] ON saat HIGH saja: active HIGH, logika di gateway dibalik.");
    Serial.println("[RELAY] Tidak pernah klik: VCC relay harus ke 5V/VIN, cek GND, dan cek arah LED seri.");
}

void printStatus() {
    Serial.println("--- Status ---");
    Serial.printf("OLED   : %s\n", oledReady ? "aktif" : "tidak aktif");
    Serial.printf("Tombol : %s, ditekan %lu kali (GPIO%u)\n", button.active ? "DITEKAN" : "lepas",
                  static_cast<unsigned long>(buttonPresses), static_cast<unsigned>(ButtonPin));
    Serial.printf("Pintu  : %s (GPIO%u)\n",
                  doorContact.active ? "TERTUTUP" : "TERBUKA atau sensor tidak terpasang",
                  static_cast<unsigned>(DoorPin));
    if (dhtOk) Serial.printf("DHT22  : %.1f C, %.1f %% (GPIO%u)\n", temperature, humidity,
                             static_cast<unsigned>(DhtPin));
    else Serial.printf("DHT22  : tidak terbaca (GPIO%u)\n", static_cast<unsigned>(DhtPin));
    Serial.printf("Relay  : IN = %s (GPIO%u)\n", relayName(relayDrive), static_cast<unsigned>(RelayPin));
    Serial.printf("Kabel  : %s (GPIO%u ke GPIO%u)\n", cableOk ? "tersambung" : "tidak ada sambungan",
                  static_cast<unsigned>(CableOutPin), static_cast<unsigned>(CableInPin));
}

void printHelp() {
    Serial.println();
    Serial.println("=== CoolMesh self-test ===");
    Serial.println("Pin sama dengan firmware asli:");
    Serial.println("  OLED SDA=21 SCL=22 | Relay IN=26 | Buzzer=27 | Tombol=14");
    Serial.println("  DHT22=4 | Pintu MC-38=33 | Uji kabel: 18 ke 19");
    Serial.println("Perintah (ketik satu huruf):");
    Serial.println("  i  scan I2C dan nyalakan OLED");
    Serial.println("  s  status semua");
    Serial.println("  z  uji buzzer");
    Serial.println("  r  uji relay otomatis: LOW, HIGH, lepas, masing-masing 3 detik");
    Serial.println("  1  relay IN = LOW     2  relay IN = HIGH     3  relay IN = lepas");
    Serial.println("  d  baca DHT22 sekarang");
    Serial.println("  h  bantuan ini");
    Serial.println("Tombol, pintu, dan uji kabel dipantau terus. Perubahan langsung dicetak.");
}

void handleCommand(char command) {
    switch (command) {
        case 'i': scanI2c(); break;
        case 's': printStatus(); break;
        case 'z': testBuzzer(); break;
        case 'r': testRelay(); break;
        case '1': setRelay(RelayDrive::Low); break;
        case '2': setRelay(RelayDrive::High); break;
        case '3': setRelay(RelayDrive::Released); break;
        case 'd':
            readDht(true);
            if (dhtOk) Serial.printf("[DHT] %.1f C, %.1f %%\n", temperature, humidity);
            else Serial.println("[DHT] Tidak terbaca. Cek + ke 3V3, out ke GPIO4, - ke GND.");
            break;
        case 'h':
        case '?': printHelp(); break;
        default: break;
    }
}

void setup() {
    Serial.begin(115200);
    pinMode(RelayPin, INPUT);
    pinMode(BuzzerPin, OUTPUT);
    digitalWrite(BuzzerPin, LOW);
    pinMode(LedPin, OUTPUT);
    pinMode(CableOutPin, OUTPUT);
    beginInput(button);
    beginInput(doorContact);
    dht.begin();
    delay(300);
    printHelp();
    scanI2c();
    printStatus();
}

void loop() {
    service();
    while (Serial.available()) handleCommand(static_cast<char>(Serial.read()));
    delay(2);
}
