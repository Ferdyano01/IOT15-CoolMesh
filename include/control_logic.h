#pragma once
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <cerrno>

namespace coolmesh {
constexpr uint32_t MeshTimeoutMs = 15000;
constexpr uint32_t DoorGraceMs = 10000;

inline bool validReading(float temp, float hum) {
    return std::isfinite(temp) && std::isfinite(hum) &&
           temp >= -40.0f && temp <= 80.0f && hum >= 0.0f && hum <= 100.0f;
}

inline bool parseLimit(const char* text, float& limit) {
    if (!text || !*text) return false;
    char* end = nullptr;
    errno = 0;
    float value = std::strtof(text, &end);
    if (errno || end == text || *end || !std::isfinite(value) || value < -40 || value > 80)
        return false;
    limit = value;
    return true;
}

inline bool parseCommandId(const char* text, uint64_t& id) {
    if (!text || !*text || *text == '0') return false;
    uint64_t value = 0;
    for (const char* p = text; *p; ++p) {
        if (*p < '0' || *p > '9') return false;
        unsigned digit = static_cast<unsigned>(*p - '0');
        if (value > (UINT64_MAX - digit) / 10) return false;
        value = value * 10 + digit;
    }
    id = value;
    return true;
}

struct Sample {
    float temp = NAN;
    float hum = NAN;
    float limit = 28.0f;
    bool sensorOk = false;
    bool doorOpen = false;
    bool received = false;
    uint32_t receivedAt = 0;
    uint32_t doorOpenedAt = 0;
};

struct Outputs {
    bool meshOnline;
    bool fault;
    bool overheat;
    bool doorAlarm;
    bool relay;
    bool alarm;
};

inline Outputs evaluate(const Sample& s, uint32_t now, bool fanOverride) {
    const bool online = s.received && uint32_t(now - s.receivedAt) < MeshTimeoutMs;
    const bool fault = !online || !s.sensorOk || !validReading(s.temp, s.hum);
    const bool overheat = !fault && s.temp > s.limit;
    const bool doorAlarm = s.doorOpen && uint32_t(now - s.doorOpenedAt) >= DoorGraceMs;
    // Low-voltage cooling demonstrator: loss of trustworthy sensing keeps fan on.
    return {online, fault, overheat, doorAlarm,
            fault || overheat || fanOverride, fault || overheat || doorAlarm};
}

inline bool applyCommand(uint64_t id, uint64_t& lastId,
                         bool hasFan, bool fan, bool mute,
                         bool& fanOverride, bool& muteRequested) {
    if (id <= lastId || (!hasFan && !mute)) return false;
    if (hasFan) fanOverride = fan;
    if (mute) muteRequested = true;
    lastId = id;
    return true;
}
} // namespace coolmesh
