#pragma once
// Copy to secrets.h (ignored by Git). Never commit real credentials.
// Generate a random shared mesh password; use the same file on both nodes.
#define COOLMESH_MESH_PASSWORD ""
#define COOLMESH_MESH_CHANNEL 11
#define COOLMESH_WIFI_SSID ""
#define COOLMESH_WIFI_PASSWORD ""

// Optional HTTPS dashboard. Certificate must cover the URL hostname/IP.
// Match COOLMESH_API_TOKEN to the dashboard .env (at least 32 characters).
#define COOLMESH_HTTP_URL ""
#define COOLMESH_API_TOKEN ""
#define COOLMESH_ROOT_CA ""

// Optional private MQTT broker: verified TLS and authenticated ACL-restricted user.
#define COOLMESH_MQTT_HOST ""
#define COOLMESH_MQTT_PORT 8883
#define COOLMESH_MQTT_USERNAME ""
#define COOLMESH_MQTT_PASSWORD ""
#define COOLMESH_MQTT_CA ""
#define COOLMESH_MQTT_TOPIC_PREFIX "iot15/coolmesh/your-site"

// Optional Blynk TLS connection. Fill actual values before enabling.
#define COOLMESH_BLYNK_ENABLED 0
#define BLYNK_TEMPLATE_ID ""
#define BLYNK_TEMPLATE_NAME "CoolMesh RTOS"
#define BLYNK_AUTH_TOKEN ""
