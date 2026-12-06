#include <Arduino.h>
#include <DHT.h>
#include <painlessMesh.h>
#include <ArduinoJson.h>
#include <BLEDevice.h>
#include <BLEServer.h>
#include <BLEUtils.h>
#include "config.h"
#include "control_logic.h"

constexpr uint8_t DhtPin = 4;
constexpr uint8_t DoorPin = 33;
constexpr uint8_t HeartbeatPin = 2;
constexpr char ServiceUuid[] = "4fafc201-1fb5-459e-8fcc-c5c9c331914b";
constexpr char CharacteristicUuid[] = "beb5483e-36e1-4688-b7f5-ea07361b26a8";

DHT dht(DhtPin, DHT22);
Scheduler userScheduler;
painlessMesh mesh;
SemaphoreHandle_t configMutex;
QueueHandle_t sensorQueue;
float maxTempLimit = 28.0f;

struct SensorData {
    float temperature;
    float humidity;
    float limit;
    bool doorOpen;
    bool sensorOk;
    uint32_t heap;
    uint32_t cpuMhz;
};

static void require(bool ok, const char* reason) {
    if (ok) return;
    Serial.printf("[FATAL] %s\n", reason);
    for (;;) delay(1000);
}

void heartbeatCallback(TimerHandle_t) {
    digitalWrite(HeartbeatPin, !digitalRead(HeartbeatPin));
}

class ConfigCallbacks : public BLECharacteristicCallbacks {
    void onWrite(BLECharacteristic* characteristic) override {
        const std::string value = characteristic->getValue();
        float limit;
        if (value.rfind("MAX:", 0) != 0 ||
            !coolmesh::parseLimit(value.c_str() + 4, limit)) {
            Serial.println("[BLE] Gunakan MAX:<suhu -40 sampai 80>, tanpa akhiran.");
            return;
        }
        xSemaphoreTake(configMutex, portMAX_DELAY);
        maxTempLimit = limit;
        xSemaphoreGive(configMutex);
        Serial.printf("[BLE] Batas suhu: %.1f C\n", limit);
    }
};

class ServerCallbacks : public BLEServerCallbacks {
    void onDisconnect(BLEServer*) override {
        BLEDevice::startAdvertising();
    }
};

void SensorTask(void*) {
    TickType_t lastWake = xTaskGetTickCount();
    for (;;) {
        const float t = dht.readTemperature();
        const float h = dht.readHumidity();
        const bool valid = coolmesh::validReading(t, h);
        const bool doorOpen = digitalRead(DoorPin) == HIGH;
        xSemaphoreTake(configMutex, portMAX_DELAY);
        const float limit = maxTempLimit;
        xSemaphoreGive(configMutex);

        // Frequency scaling only: radio and FreeRTOS stay awake. No sleep claim.
        const uint32_t frequency = valid && !doorOpen && t <= limit ? 80 : 240;
        if (getCpuFrequencyMhz() != frequency) setCpuFrequencyMhz(frequency);
        SensorData data{valid ? t : NAN, valid ? h : NAN, limit, doorOpen,
                        valid, ESP.getFreeHeap(), getCpuFrequencyMhz()};
        // Keep the newest sample rather than replaying a backlog after a stall.
        xQueueOverwrite(sensorQueue, &data);
        if (!valid) Serial.println("[Sensor] DHT22 gagal: sensor_ok=false, bukan data dummy.");
        vTaskDelayUntil(&lastWake, pdMS_TO_TICKS(3000));
    }
}

void MeshCommTask(void*) {
    SensorData data;
    for (;;) {
        mesh.update();
        if (xQueueReceive(sensorQueue, &data, 0) == pdPASS) {
            StaticJsonDocument<384> doc;
            doc["node"] = "EDGE_01";
            if (data.sensorOk) {
                doc["temp"] = data.temperature;
                doc["hum"] = data.humidity;
            } else {
                doc["temp"] = nullptr;
                doc["hum"] = nullptr;
            }
            doc["sensor_ok"] = data.sensorOk;
            doc["door"] = data.doorOpen ? 1 : 0;
            doc["limit"] = data.limit;
            doc["heap"] = data.heap;
            doc["cpu_mhz"] = data.cpuMhz;
            String message;
            serializeJson(doc, message);
            mesh.sendBroadcast(message);
            Serial.println("[Mesh TX] " + message);
        }
        vTaskDelay(pdMS_TO_TICKS(10));
    }
}

void setup() {
    Serial.begin(115200);
    require(strlen(COOLMESH_MESH_PASSWORD) >= 8 && strlen(COOLMESH_MESH_PASSWORD) <= 63,
            "Atur password mesh acak 8-63 karakter di include/secrets.h.");
    pinMode(DoorPin, INPUT_PULLUP);
    pinMode(HeartbeatPin, OUTPUT);
    dht.begin();
    sensorQueue = xQueueCreate(1, sizeof(SensorData));
    configMutex = xSemaphoreCreateMutex();
    require(sensorQueue && configMutex, "Alokasi sinkronisasi gagal.");
    TimerHandle_t heartbeat = xTimerCreate("Heartbeat", pdMS_TO_TICKS(1000), pdTRUE,
                                          nullptr, heartbeatCallback);
    require(heartbeat && xTimerStart(heartbeat, 0) == pdPASS, "Heartbeat timer gagal.");

    BLEDevice::init("CoolMesh-Node1");
    BLEServer* server = BLEDevice::createServer();
    server->setCallbacks(new ServerCallbacks());
    BLEService* service = server->createService(ServiceUuid);
    BLECharacteristic* characteristic = service->createCharacteristic(
        CharacteristicUuid, BLECharacteristic::PROPERTY_WRITE);
    characteristic->setCallbacks(new ConfigCallbacks());
    service->start();
    BLEDevice::getAdvertising()->start();

    mesh.setDebugMsgTypes(ERROR | STARTUP);
    mesh.init("CoolMeshNet", COOLMESH_MESH_PASSWORD, &userScheduler, 5555,
              WIFI_AP_STA, COOLMESH_MESH_CHANNEL);
    require(xTaskCreatePinnedToCore(MeshCommTask, "MeshCommTask", 6144, nullptr,
                                   2, nullptr, 0) == pdPASS, "Mesh task gagal.");
    require(xTaskCreatePinnedToCore(SensorTask, "SensorTask", 4096, nullptr,
                                   3, nullptr, 1) == pdPASS, "Sensor task gagal.");
}

void loop() {
    vTaskDelete(nullptr);
}