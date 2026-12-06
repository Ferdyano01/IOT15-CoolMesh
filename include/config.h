#pragma once

#if __has_include("secrets.h")
#include "secrets.h"
#endif

#ifndef COOLMESH_MESH_PASSWORD
#define COOLMESH_MESH_PASSWORD ""
#endif
#ifndef COOLMESH_MESH_CHANNEL
#define COOLMESH_MESH_CHANNEL 11
#endif
#ifndef COOLMESH_WIFI_SSID
#define COOLMESH_WIFI_SSID ""
#endif
#ifndef COOLMESH_WIFI_PASSWORD
#define COOLMESH_WIFI_PASSWORD ""
#endif
#ifndef COOLMESH_HTTP_URL
#define COOLMESH_HTTP_URL ""
#endif
#ifndef COOLMESH_API_TOKEN
#define COOLMESH_API_TOKEN ""
#endif
#ifndef COOLMESH_ROOT_CA
#define COOLMESH_ROOT_CA ""
#endif
#ifndef COOLMESH_MQTT_HOST
#define COOLMESH_MQTT_HOST ""
#endif
#ifndef COOLMESH_MQTT_PORT
#define COOLMESH_MQTT_PORT 8883
#endif
#ifndef COOLMESH_MQTT_USERNAME
#define COOLMESH_MQTT_USERNAME ""
#endif
#ifndef COOLMESH_MQTT_PASSWORD
#define COOLMESH_MQTT_PASSWORD ""
#endif
#ifndef COOLMESH_MQTT_CA
#define COOLMESH_MQTT_CA ""
#endif
#ifndef COOLMESH_MQTT_TOPIC_PREFIX
#define COOLMESH_MQTT_TOPIC_PREFIX "iot15/coolmesh"
#endif
#ifndef COOLMESH_BLYNK_ENABLED
#define COOLMESH_BLYNK_ENABLED 0
#endif
