#include "config.h"
#include <Arduino.h>
#include <Wire.h>
#include <painlessMesh.h>
#include <ArduinoJson.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <PubSubClient.h>
#include <HTTPClient.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
#include <time.h>
#include "control_logic.h"
#if COOLMESH_BLYNK_ENABLED
#include <BlynkSimpleEsp32_SSL.h>
#endif

constexpr uint8_t RelayPin = 26;
constexpr uint8_t BuzzerPin = 27;
constexpr uint8_t ButtonPin = 14;
Adafruit_SSD1306 display(128, 64, &Wire, -1);
Scheduler userScheduler;
painlessMesh mesh;
WiFiClientSecure mqttTransport;
PubSubClient mqttClient(mqttTransport);
SemaphoreHandle_t stateMutex;
TimerHandle_t doorGraceTimer;
TaskHandle_t actuatorTaskHandle;
bool oledReady = false;
bool mqttEnabled = false;
bool httpEnabled = false;
String telemetryTopic;
String controlTopic;

struct SystemState {
    coolmesh::Sample sample;
    bool fanOverride = false;
    bool muteRequested = false;
    bool muted = false;
    uint64_t commandAck = 0;
    uint32_t edgeHeap = 0;
    uint32_t edgeCpuMhz = 0;
};
SystemState state;

static void require(bool ok, const char* reason) {
    if (ok) return;
    Serial.printf("[FATAL] %s\n", reason);
    for (;;) delay(1000);
}

SystemState snapshot() {
    // All holders perform bounded memory updates only, never network/I2C work.
    xSemaphoreTake(stateMutex, portMAX_DELAY);
    const SystemState copy = state;
    xSemaphoreGive(stateMutex);
    return copy;
}

void applyControlPayload(const char* text, size_t length) {
    StaticJsonDocument<384> doc;
    if (deserializeJson(doc, text, length)) return;
    uint64_t id;
    if (!coolmesh::parseCommandId(doc["command_id"].as<const char*>(), id)) return;
    const bool hasFan = doc.containsKey("fan_override");
    if ((hasFan && !doc["fan_override"].is<bool>()) ||
        (doc.containsKey("mute") && !doc["mute"].is<bool>())) return;
    xSemaphoreTake(stateMutex, portMAX_DELAY);
    coolmesh::applyCommand(id, state.commandAck, hasFan, doc["fan_override"] | false,
                          doc["mute"] | false, state.fanOverride, state.muteRequested);
    xSemaphoreGive(stateMutex);
}

void mqttCallback(char* topic, byte* payload, unsigned int length) {
    if (controlTopic != topic || !length || length > 384) return;
    applyControlPayload(reinterpret_cast<const char*>(payload), length);
}

#if COOLMESH_BLYNK_ENABLED
BLYNK_WRITE(V3) {
    xSemaphoreTake(stateMutex, portMAX_DELAY);
    state.fanOverride = param.asInt() == 1;
    xSemaphoreGive(stateMutex);
}
#endif

void doorGraceCallback(TimerHandle_t) {
    // Timer service never waits on a mutex. The actuator validates current state.
    xTaskNotifyGive(actuatorTaskHandle);
}

void receivedCallback(uint32_t, String& message) {
    StaticJsonDocument<384> doc;
    if (deserializeJson(doc, message) ||
        strcmp(doc["node"] | "", "EDGE_01") != 0 ||
        !doc["sensor_ok"].is<bool>() || !doc["door"].is<int>() ||
        !doc["limit"].is<float>()) return;
    const int door = doc["door"].as<int>();
    const float limit = doc["limit"].as<float>();
    if ((door != 0 && door != 1) || !isfinite(limit) || limit < -40 || limit > 80) return;
    const bool sensorOk = doc["sensor_ok"].as<bool>();
    const float temp = doc["temp"].as<float>();
    const float hum = doc["hum"].as<float>();
    if (sensorOk && (!doc["temp"].is<float>() || !doc["hum"].is<float>() ||
                     !coolmesh::validReading(temp, hum))) return;
    const uint32_t now = millis();
    xSemaphoreTake(stateMutex, portMAX_DELAY);
    const bool opened = door == 1 && !state.sample.doorOpen;
    state.sample.temp = sensorOk ? temp : NAN;
    state.sample.hum = sensorOk ? hum : NAN;
    state.sample.sensorOk = sensorOk;
    state.sample.doorOpen = door == 1;
    state.sample.limit = limit;
    state.sample.received = true;
    state.sample.receivedAt = now;
    if (opened) state.sample.doorOpenedAt = now;
    state.edgeHeap = doc["heap"] | 0U;
    state.edgeCpuMhz = doc["cpu_mhz"] | 0U;
    xSemaphoreGive(stateMutex);
    if (opened) xTimerReset(doorGraceTimer, 0);
    else if (door == 0) xTimerStop(doorGraceTimer, 0);
    // The elapsed-time check also protects against a full timer command queue.
    xTaskNotifyGive(actuatorTaskHandle);
}

void MeshTask(void*) {
    for (;;) {
        mesh.update();
        vTaskDelay(pdMS_TO_TICKS(10));
    }
}

void ActuatorTask(void*) {
    bool wasAlarm = false;
    bool wasFault = false;
    bool wasButtonPressed = false;
    bool wasMuted = false;
    bool firstStatus = true;
    for (;;) {
        const bool buttonPressed = digitalRead(ButtonPin) == LOW;
        xSemaphoreTake(stateMutex, portMAX_DELAY);
        const auto outputs = coolmesh::evaluate(state.sample, millis(), state.fanOverride);
        if (!outputs.alarm || !wasAlarm || (outputs.fault && !wasFault)) state.muted = false;
        if (outputs.alarm && (buttonPressed || state.muteRequested)) state.muted = true;
        state.muteRequested = false;
        const bool muted = state.muted;
        const bool buzzer = outputs.alarm && !muted;
        xSemaphoreGive(stateMutex);
        digitalWrite(RelayPin, outputs.relay ? LOW : HIGH);
        digitalWrite(BuzzerPin, buzzer ? HIGH : LOW);
        if (firstStatus || buttonPressed != wasButtonPressed || muted != wasMuted ||
            outputs.alarm != wasAlarm || outputs.fault != wasFault) {
            Serial.printf("[Control] GPIO%u=%s alarm=%d fault=%d muted=%d\n",
                          static_cast<unsigned>(ButtonPin), buttonPressed ? "LOW" : "HIGH",
                          outputs.alarm, outputs.fault, muted);
            firstStatus = false;
        }
        wasButtonPressed = buttonPressed;
        wasMuted = muted;
        wasAlarm = outputs.alarm;
        wasFault = outputs.fault;
        ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(100));
    }
}

void DisplayTask(void*) {
    for (;;) {
        const auto s = snapshot();
        const auto outputs = coolmesh::evaluate(s.sample, millis(), s.fanOverride);
        // Only this task accesses I2C after setup; no unused I2C mutex.
        if (oledReady) {
            display.clearDisplay();
            display.setTextColor(SSD1306_WHITE);
            display.setTextSize(1);
            display.setCursor(0, 0);
            display.printf("COOLMESH %s", outputs.meshOnline ? "ONLINE" : "OFFLINE");
            display.setCursor(0, 14);
            if (!outputs.fault) display.printf("T:%.1f C H:%.1f%%", s.sample.temp, s.sample.hum);
            else display.print("T:-- C H:--%");
            display.setCursor(0, 26);
            display.printf("Max:%.1f C", s.sample.limit);
            display.setCursor(0, 38);
            display.printf("Door:%s Fan:%s", s.sample.doorOpen ? "OPEN" : "CLOSE", outputs.relay ? "ON" : "OFF");
            display.setCursor(0, 52);
            if (outputs.fault) display.print(outputs.meshOnline ? "SENSOR FAULT" : "NO FRESH EDGE DATA");
            else display.print(outputs.alarm ? (s.muted ? "ALARM MUTED" : "ALARM") : "AMAN");
            display.display();
        }
        vTaskDelay(pdMS_TO_TICKS(500));
    }
}

void CloudTask(void*) {
    uint32_t lastPublish = 0;
    uint32_t lastRetry = 0;
    uint32_t lastDiag = 0;
    bool clockStarted = false;
    bool wifiLogged = false;
    bool ntpLogged = false;
    bool httpsLogged = false;
    const String clientId = "CoolMesh-" + String(uint32_t(ESP.getEfuseMac()), HEX);
    for (;;) {
        if (WiFi.status() == WL_CONNECTED) {
            if (!wifiLogged) {
                Serial.printf("[Cloud] WiFi terhubung IP=%s ch=%d rssi=%d\n",
                              WiFi.localIP().toString().c_str(), WiFi.channel(), WiFi.RSSI());
                wifiLogged = true;
            }
            if (!clockStarted) {
                configTime(0, 0, "time.google.com", "time.nist.gov", "pool.ntp.org");
                clockStarted = true;
            }
            // TLS needs a real clock for certificate validity checks.
            if (time(nullptr) >= 1700000000) {
                if (!ntpLogged) {
                    Serial.printf("[Cloud] NTP tersinkron epoch=%ld\n", static_cast<long>(time(nullptr)));
                    ntpLogged = true;
                }
#if COOLMESH_BLYNK_ENABLED
                if (Blynk.connected()) Blynk.run();
#endif
                if (millis() - lastRetry >= 5000) {
                    lastRetry = millis();
                    if (mqttEnabled && !mqttClient.connected() &&
                        mqttClient.connect(clientId.c_str(), COOLMESH_MQTT_USERNAME, COOLMESH_MQTT_PASSWORD))
                        mqttClient.subscribe(controlTopic.c_str());
#if COOLMESH_BLYNK_ENABLED
                    if (!Blynk.connected()) Blynk.connect(1000);
#endif
                }
                if (mqttEnabled) mqttClient.loop();
                if (millis() - lastPublish >= 3000) {
                    lastPublish = millis();
                    const auto s = snapshot();
                    const auto outputs = coolmesh::evaluate(s.sample, millis(), s.fanOverride);
                    StaticJsonDocument<768> doc;
                    doc["node"] = "EDGE_01";
                    if (!outputs.fault) {
                        doc["temp"] = s.sample.temp;
                        doc["hum"] = s.sample.hum;
                    } else {
                        doc["temp"] = nullptr;
                        doc["hum"] = nullptr;
                    }
                    doc["sensor_ok"] = s.sample.sensorOk && outputs.meshOnline;
                    doc["mesh_online"] = outputs.meshOnline;
                    doc["door"] = s.sample.doorOpen ? 1 : 0;
                    doc["limit"] = s.sample.limit;
                    doc["relay"] = outputs.relay ? 1 : 0;
                    doc["fan_override"] = s.fanOverride;
                    doc["alarm"] = outputs.alarm ? 1 : 0;
                    doc["muted"] = outputs.alarm && s.muted ? 1 : 0;
                    doc["heap"] = s.edgeHeap;
                    if (s.edgeCpuMhz) doc["cpu_mhz"] = s.edgeCpuMhz;
                    else doc["cpu_mhz"] = nullptr;
                    doc["rssi"] = WiFi.RSSI();
                    char ack[21];
                    snprintf(ack, sizeof(ack), "%llu", static_cast<unsigned long long>(s.commandAck));
                    doc["command_ack"] = ack;
                    char buffer[768];
                    const size_t size = serializeJson(doc, buffer, sizeof(buffer));
                    if (mqttEnabled && mqttClient.connected() &&
                        !mqttClient.publish(telemetryTopic.c_str(), reinterpret_cast<const uint8_t*>(buffer),
                                            static_cast<unsigned int>(size), false))
                        Serial.println("[MQTT] Publish gagal.");
                    if (httpEnabled) {
                        WiFiClientSecure transport;
                        transport.setCACert(COOLMESH_ROOT_CA);
                        HTTPClient http;
                        http.setConnectTimeout(3000);
                        http.setTimeout(3000);
                        if (http.begin(transport, COOLMESH_HTTP_URL)) {
                            http.addHeader("Content-Type", "application/json");
                            http.addHeader("Authorization", "Bearer " + String(COOLMESH_API_TOKEN));
                            const int code = http.POST(reinterpret_cast<uint8_t*>(buffer), size);
                            if (code == 200 && http.getSize() > 0 && http.getSize() <= 384) {
                                if (!httpsLogged) {
                                    Serial.println("[HTTPS] Telemetry diterima dashboard (200 OK).");
                                    httpsLogged = true;
                                }
                                const String response = http.getString();
                                if (response.length() <= 1024)
                                    applyControlPayload(response.c_str(), response.length());
                            } else {
                                httpsLogged = false;
                                char err[96] = {};
                                const int sslErr = transport.lastError(err, sizeof(err));
                                Serial.printf("[HTTPS] Rejected/failed: %d ssl=%d (%s) heap=%u maxblk=%u\n",
                                              code, sslErr, err, ESP.getFreeHeap(), ESP.getMaxAllocHeap());
                            }
                            http.end();
                        }
                    }
#if COOLMESH_BLYNK_ENABLED
                    if (Blynk.connected()) {
                        if (!outputs.fault) {
                            Blynk.virtualWrite(V0, s.sample.temp);
                            Blynk.virtualWrite(V1, s.sample.hum);
                        }
                        Blynk.virtualWrite(V2, s.sample.doorOpen ? 1 : 0);
                        Blynk.virtualWrite(V3, s.fanOverride ? 1 : 0);
                        Blynk.virtualWrite(V4, outputs.fault ? 1 : 0);
                    }
#endif
                }
            }
        } else {
            wifiLogged = false;
            if (strlen(COOLMESH_WIFI_SSID) && millis() - lastDiag >= 5000) {
                lastDiag = millis();
                Serial.printf("[Cloud] Menunggu WiFi (status=%d)\n", static_cast<int>(WiFi.status()));
            }
        }
        vTaskDelay(pdMS_TO_TICKS(20));
    }
}

void setup() {
    Serial.begin(115200);
    // Preload the inactive active-LOW relay level before enabling the output.
    digitalWrite(RelayPin, HIGH);
    pinMode(RelayPin, OUTPUT);
    pinMode(BuzzerPin, OUTPUT);
    pinMode(ButtonPin, INPUT_PULLUP);
    digitalWrite(BuzzerPin, LOW);
    require(strlen(COOLMESH_MESH_PASSWORD) >= 8 && strlen(COOLMESH_MESH_PASSWORD) <= 63,
            "Atur password mesh acak 8-63 karakter di include/secrets.h.");
    stateMutex = xSemaphoreCreateMutex();
    require(stateMutex, "State mutex gagal.");
    doorGraceTimer = xTimerCreate("DoorGrace", pdMS_TO_TICKS(coolmesh::DoorGraceMs),
                                 pdFALSE, nullptr, doorGraceCallback);
    require(doorGraceTimer, "Door timer gagal.");
    Wire.begin(21, 22);
    Wire.setTimeOut(50);
    oledReady = display.begin(SSD1306_SWITCHCAPVCC, 0x3C);
    if (!oledReady) Serial.println("[OLED] Tidak tersedia; kontrol lokal tetap berjalan.");
    require(xTaskCreatePinnedToCore(ActuatorTask, "ActuatorTask", 3072, nullptr, 3,
                                   &actuatorTaskHandle, 1) == pdPASS, "Actuator task gagal.");
    require(xTaskCreatePinnedToCore(DisplayTask, "DisplayTask", 4096, nullptr, 1,
                                   nullptr, 1) == pdPASS, "Display task gagal.");

    mqttEnabled = strlen(COOLMESH_MQTT_HOST) > 0;
    httpEnabled = strlen(COOLMESH_HTTP_URL) > 0;
    if (mqttEnabled) {
        require(strlen(COOLMESH_MQTT_USERNAME) && strlen(COOLMESH_MQTT_PASSWORD) &&
                strlen(COOLMESH_MQTT_CA), "MQTT memerlukan user, password, dan CA TLS.");
        mqttTransport.setCACert(COOLMESH_MQTT_CA);
        mqttTransport.setHandshakeTimeout(5);
        mqttClient.setServer(COOLMESH_MQTT_HOST, COOLMESH_MQTT_PORT);
        mqttClient.setCallback(mqttCallback);
        mqttClient.setSocketTimeout(2);
        require(mqttClient.setBufferSize(1024), "Buffer MQTT gagal.");
        telemetryTopic = String(COOLMESH_MQTT_TOPIC_PREFIX) + "/telemetry";
        controlTopic = String(COOLMESH_MQTT_TOPIC_PREFIX) + "/control";
    }
    if (httpEnabled)
        require(strncmp(COOLMESH_HTTP_URL, "https://", 8) == 0 && strlen(COOLMESH_ROOT_CA) &&
                strlen(COOLMESH_API_TOKEN) >= 32, "HTTPS memerlukan CA dan token >=32 karakter.");
#if COOLMESH_BLYNK_ENABLED
    require(strlen(BLYNK_TEMPLATE_ID) && strlen(BLYNK_AUTH_TOKEN), "Isi konfigurasi Blynk asli.");
    Blynk.config(BLYNK_AUTH_TOKEN);
#endif
    if (strlen(COOLMESH_WIFI_SSID)) {
        WiFi.begin(COOLMESH_WIFI_SSID, COOLMESH_WIFI_PASSWORD);
        const uint32_t started = millis();
        while (WiFi.status() != WL_CONNECTED && millis() - started < 10000) delay(100);
        Serial.printf("[WiFi] Setup status=%d IP=%s ch=%d\n",
                      static_cast<int>(WiFi.status()), WiFi.localIP().toString().c_str(), WiFi.channel());
    }
    const int channel = WiFi.status() == WL_CONNECTED ? WiFi.channel() : COOLMESH_MESH_CHANNEL;
    Serial.printf("[Mesh] Channel %d; konfigurasi Edge harus sama.\n", channel);
    mesh.setDebugMsgTypes(ERROR | STARTUP);
    mesh.init("CoolMeshNet", COOLMESH_MESH_PASSWORD, &userScheduler, 5555, WIFI_AP_STA, channel);
    if (strlen(COOLMESH_WIFI_SSID)) {
        mesh.stationManual(COOLMESH_WIFI_SSID, COOLMESH_WIFI_PASSWORD);
        mesh.setHostname("CoolMesh-Gateway");
        mesh.setRoot(true);
        mesh.setContainsRoot(true);
        WiFi.begin(COOLMESH_WIFI_SSID, COOLMESH_WIFI_PASSWORD);
    }
    mesh.onReceive(receivedCallback);
    require(xTaskCreatePinnedToCore(MeshTask, "MeshTask", 6144, nullptr, 2,
                                   nullptr, 0) == pdPASS, "Mesh task gagal.");
    require(xTaskCreatePinnedToCore(CloudTask, "CloudTask", 12288, nullptr, 1,
                                   nullptr, 0) == pdPASS, "Cloud task gagal.");
}

void loop() {
    vTaskDelete(nullptr);
}