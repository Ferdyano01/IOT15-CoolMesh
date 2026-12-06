#include "control_logic.h"
#include <cassert>
#include <cstdio>
#include <limits>

using namespace coolmesh;

static Sample healthy(uint32_t at = 1000) {
    Sample s;
    s.temp = 25;
    s.hum = 60;
    s.sensorOk = true;
    s.received = true;
    s.receivedAt = at;
    return s;
}

int main() {
    unsigned cases = 0;
    {
        const auto o = evaluate(Sample{}, 0, false);
        assert(!o.meshOnline && o.fault && o.relay && o.alarm);
        ++cases; // Boot cannot report a fabricated safe reading.
    }
    {
        const auto o = evaluate(healthy(), 1000, false);
        assert(o.meshOnline && !o.fault && !o.relay && !o.alarm);
        ++cases;
    }
    {
        auto s = healthy();
        s.sensorOk = false;
        s.temp = s.hum = NAN;
        const auto o = evaluate(s, 1000, false);
        assert(o.fault && o.relay && o.alarm);
        s = healthy(2000);
        assert(!evaluate(s, 2000, false).alarm);
        ++cases; // Sensor failure and recovery.
    }
    {
        auto s = healthy();
        assert(!evaluate(s, 15999, false).fault);
        const auto o = evaluate(s, 16000, false);
        assert(!o.meshOnline && o.fault && o.alarm && o.relay);
        s.receivedAt = 16001;
        assert(!evaluate(s, 16001, false).alarm);
        ++cases; // Exact stale boundary and mesh recovery.
    }
    {
        auto s = healthy(UINT32_MAX - 1000);
        assert(!evaluate(s, 1000, false).fault);
        assert(evaluate(s, 14000, false).fault);
        ++cases; // millis() rollover.
    }
    {
        auto s = healthy();
        s.temp = 28;
        assert(!evaluate(s, 1000, false).alarm);
        s.temp = 28.1f;
        const auto o = evaluate(s, 1000, false);
        assert(o.overheat && o.alarm && o.relay);
        ++cases;
    }
    {
        auto s = healthy();
        s.doorOpen = true;
        s.doorOpenedAt = 1000;
        assert(!evaluate(s, 10999, false).alarm);
        const auto o = evaluate(s, 11000, false);
        assert(o.doorAlarm && o.alarm && !o.relay);
        s.doorOpen = false;
        assert(!evaluate(s, 11001, false).alarm);
        ++cases; // Door grace boundary and closing.
    }
    {
        auto s = healthy();
        s.doorOpen = true;
        s.doorOpenedAt = 10500;
        assert(!evaluate(s, 11000, false).alarm);
        ++cases; // Old timer expiry cannot alarm after close/reopen.
    }
    {
        const auto o = evaluate(healthy(), 1000, true);
        assert(o.relay && !o.alarm);
        assert(evaluate(Sample{}, 1000, false).relay);
        ++cases; // Manual-off cannot defeat fail-safe cooling.
    }
    {
        assert(!validReading(NAN, 50));
        assert(!validReading(25, INFINITY));
        assert(!validReading(25, -1));
        assert(!validReading(25, 101));
        assert(!validReading(-41, 50));
        assert(!validReading(81, 50));
        assert(validReading(-40, 0) && validReading(80, 100));
        ++cases;
    }
    {
        float limit = 28;
        assert(parseLimit("-18.5", limit) && limit == -18.5f);
        assert(parseLimit("0", limit) && limit == 0);
        assert(parseLimit("80", limit) && limit == 80);
        assert(!parseLimit("26.5junk", limit) && limit == 80);
        assert(!parseLimit("nan", limit));
        assert(!parseLimit("inf", limit));
        assert(!parseLimit("81", limit));
        assert(!parseLimit("", limit));
        assert(!parseLimit(nullptr, limit));
        ++cases;
    }
    {
        uint64_t id = 0;
        assert(parseCommandId("18446744073709551615", id) && id == UINT64_MAX);
        assert(!parseCommandId("18446744073709551616", id));
        assert(!parseCommandId("-1", id));
        assert(!parseCommandId("1x", id));
        assert(!parseCommandId("0", id));
        assert(!parseCommandId("01", id));
        assert(!parseCommandId(nullptr, id));
        ++cases;
    }
    {
        uint64_t ack = 0;
        bool fan = false, mute = false;
        assert(applyCommand(10, ack, true, true, false, fan, mute));
        assert(fan && ack == 10);
        fan = false; // A subsequent Blynk event wins over an old retry.
        assert(!applyCommand(10, ack, true, true, false, fan, mute));
        assert(!applyCommand(9, ack, true, true, false, fan, mute));
        assert(!fan && ack == 10);
        assert(applyCommand(11, ack, true, true, false, fan, mute) && fan);
        ++cases;
    }
    {
        uint64_t ack = 0;
        bool fan = false, mute = false;
        assert(applyCommand(1, ack, false, false, true, fan, mute) && mute);
        mute = false; // Actuator consumed one-shot mute.
        assert(!applyCommand(1, ack, false, false, true, fan, mute) && !mute);
        assert(!applyCommand(2, ack, false, false, false, fan, mute) && ack == 1);
        ++cases;
    }
    std::printf("PASS: %u firmware policy cases\n", cases);
}
