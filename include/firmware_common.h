#pragma once
// Firmware-only helpers shared by the Edge and Gateway nodes.
// Kept apart from control_logic.h, which must stay buildable on a PC for the native tests.
#include <Arduino.h>
#include "config.h"

namespace coolmesh {
constexpr char MeshPrefix[] = "CoolMeshNet";
constexpr uint16_t MeshPort = 5555;
constexpr char EdgeNodeId[] = "EDGE_01";

// Halts boot and prints why. Used only for configuration and allocation failures.
inline void require(bool ok, const char* reason) {
    if (ok) return;
    Serial.printf("[FATAL] %s\n", reason);
    for (;;) delay(1000);
}

inline void requireMeshPassword() {
    const size_t length = strlen(COOLMESH_MESH_PASSWORD);
    require(length >= 8 && length <= 63, "Atur password mesh acak 8-63 karakter di include/secrets.h.");
}
} // namespace coolmesh
