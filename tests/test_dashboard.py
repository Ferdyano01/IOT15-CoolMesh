import copy
import csv
import importlib.util
import io
import json
import os
from pathlib import Path
import socket
import ssl
import struct
import sys
import unittest
from unittest import mock


TEST_ENV = {
    "COOLMESH_API_TOKEN": "device-test-token-" + "d" * 40,
    "COOLMESH_UI_TOKEN": "browser-test-token-" + "u" * 40,
    "COOLMESH_MQTT_ENABLED": "false",
}
SPEC = importlib.util.spec_from_file_location(
    "coolmesh_dashboard_test", Path(__file__).resolve().parents[1] / "app.py"
)
dashboard = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = dashboard
# Tests neither read local credentials nor contact a broker during module import.
with mock.patch.dict(os.environ, TEST_ENV, clear=True), \
        mock.patch("dotenv.load_dotenv", return_value=False), \
        mock.patch("socket.create_connection", side_effect=AssertionError("Network on import")):
    SPEC.loader.exec_module(dashboard)


def telemetry(**changes):
    result = {
        "node": "EDGE_01", "temp": 24.5, "hum": 61.0,
        "sensor_ok": True, "mesh_online": True, "door": 0, "limit": 28.0,
        "relay": 0, "alarm": 0, "muted": 0, "fan_override": False,
        "cpu_mhz": 80, "heap": 214500, "rssi": -55, "command_ack": "0",
    }
    result.update(changes)
    return result


class PacketSocket:
    def __init__(self, data, *, eof_timeout=False):
        self.data = bytearray(data)
        self.timeout = 1
        self.eof_timeout = eof_timeout
        self.requested = []
        self.sent = []

    def recv(self, count):
        self.requested.append(count)
        if not self.data and self.eof_timeout:
            raise socket.timeout()
        # Exercise fragmented reads, rather than assuming TCP packet boundaries.
        count = min(count, 2)
        result = bytes(self.data[:count])
        del self.data[:count]
        return result

    def gettimeout(self):
        return self.timeout

    def settimeout(self, value):
        self.timeout = value

    def sendall(self, data):
        self.sent.append(data)


class DashboardTests(unittest.TestCase):
    def setUp(self):
        dashboard.app.config.update(dashboard.load_config(TEST_ENV), TESTING=True)
        dashboard.system_state.clear()
        dashboard.system_state.update(dashboard.empty_state())
        dashboard.demo_state.clear()
        dashboard.demo_state.update(dashboard.empty_state())
        dashboard.history.clear()
        dashboard.demo_history.clear()
        dashboard.events.clear()
        dashboard.sim_mode = False
        dashboard.sim_scenario = "normal"
        dashboard.mqtt_connected = False
        dashboard.pending_command = dashboard.pending_deadline = None
        dashboard.last_command_id = 0
        self.now = 100.0
        self.epoch = 1800000000.0
        self.ns = 1800000000000000000
        for name, fn in (("monotonic", lambda: self.now), ("time", lambda: self.epoch),
                         ("time_ns", lambda: self.ns)):
            patcher = mock.patch.object(dashboard.time, name, side_effect=fn)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = dashboard.app.test_client()
        self.device = {"Authorization": "Bearer " + TEST_ENV["COOLMESH_API_TOKEN"]}
        self.browser = {"Authorization": "Bearer " + TEST_ENV["COOLMESH_UI_TOKEN"]}

    def ingest(self, data=None, path="/api/telemetry"):
        return self.client.post(path, json=telemetry() if data is None else data, headers=self.device)

    def control(self, data):
        return self.client.post("/api/control", json=data, headers=self.browser)

    def state(self, path="/api/state"):
        response = self.client.get(path, headers=self.browser)
        self.assertEqual(response.status_code, 200)
        return response.get_json()

    def snapshot(self):
        return copy.deepcopy((dashboard.system_state, dashboard.demo_state, list(dashboard.history),
                              list(dashboard.demo_history), list(dashboard.events),
                              dashboard.pending_command, dashboard.pending_deadline,
                              dashboard.last_command_id, dashboard.sim_mode, dashboard.sim_scenario))

    def test_no_data_and_stale_boundary_do_not_report_normal(self):
        initial = self.state()
        self.assertEqual(initial["data_status"], "no_data")
        self.assertIsNone(initial["data_age_sec"])
        for key in ("temp", "hum", "relay", "fan_override", "alarm", "cpu_mhz"):
            self.assertIsNone(initial["state"][key])
        self.assertEqual(initial["history"], [])
        self.ingest()
        self.now += 14.999
        self.assertEqual(self.state()["data_status"], "normal")
        self.now = 115.0
        self.assertEqual(self.state()["data_status"], "stale")
        # Fresh transport traffic does not make an offline mesh healthy.
        self.ingest(telemetry(mesh_online=False, relay=1, alarm=1))
        stale = self.state()
        self.assertEqual(stale["data_age_sec"], 0)
        self.assertEqual(stale["data_status"], "stale")
        self.assertIsNone(stale["history"][-1]["temp"])
        self.ingest()
        self.assertEqual(self.state()["data_status"], "normal")

    def test_gateway_boot_reports_unknown_cpu_and_offline_sensor_safely(self):
        response = self.ingest(telemetry(temp=None, hum=None, sensor_ok=False,
                                         mesh_online=False, cpu_mhz=None, heap=0, relay=1, alarm=1))
        self.assertEqual(response.status_code, 200)
        state = self.state()
        self.assertEqual(state["data_status"], "stale")
        self.assertIsNone(state["state"]["cpu_mhz"])
        self.assertEqual(state["state"]["command_ack"], "0")
        self.ingest(telemetry(cpu_mhz=160))
        self.assertEqual(self.state()["state"]["cpu_mhz"], 160)

    def test_overheat_without_reported_alarm_is_not_marked_safe(self):
        self.ingest(telemetry(temp=32, alarm=0, relay=0))
        state = self.state()
        self.assertEqual(state["data_status"], "warning")
        self.assertEqual(state["state"]["alarm"], 0)
        self.assertEqual(state["state"]["relay"], 0)

    def test_sensor_fault_and_recovery_preserve_chart_gaps_and_csv_nulls(self):
        self.ingest()
        self.now += 1
        response = self.ingest(telemetry(temp=None, hum=None, sensor_ok=False, relay=1, alarm=1, cpu_mhz=240))
        self.assertEqual(response.status_code, 200)
        fault = self.state()
        self.assertEqual(fault["data_status"], "sensor_fault")
        self.assertIsNone(fault["state"]["temp"])
        self.assertIsNone(fault["state"]["hum"])
        self.assertEqual(fault["state"]["relay"], 1)
        self.assertEqual(fault["state"]["cpu_mhz"], 240)
        self.assertIsNone(fault["history"][-1]["temp"])
        self.now += 1
        self.ingest(telemetry(temp=25.25, hum=62.75))
        recovered = self.state()
        self.assertEqual(recovered["data_status"], "normal")
        self.assertEqual([row["temp"] for row in recovered["history"]], [24.5, None, 25.25])
        self.assertTrue(any("pulih" in event["message"] for event in recovered["events"]))
        response = self.client.get("/api/export.csv", headers=self.browser)
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response.headers["Content-Disposition"])
        rows = list(csv.DictReader(io.StringIO(response.get_data(as_text=True))))
        self.assertEqual(rows[1]["Suhu (C)"], "")
        self.assertEqual(rows[1]["Kelembaban (%)"], "")
        self.assertEqual(rows[1]["Sensor OK"], "False")
        self.assertEqual(rows[1]["Relay"], "1")
        self.assertEqual(rows[2]["Suhu (C)"], "25.25")
        self.assertEqual(rows[2]["Sumber"], "HTTP Gateway")

    def test_observed_blynk_override_is_not_replaced_by_dashboard_defaults(self):
        response = self.ingest(telemetry(fan_override=True, relay=1, cpu_mhz=160))
        self.assertEqual(response.get_json(), {"status": "success"})
        state = self.state()
        self.assertIs(state["fan_override"], True)
        self.assertIs(state["state"]["fan_override"], True)
        self.assertEqual(state["state"]["cpu_mhz"], 160)
        self.assertIsNone(state["pending_command"])
        self.assertEqual(self.ingest(telemetry(fan_override=True, relay=1)).get_json(), {"status": "success"})
        self.ingest(telemetry(fan_override=False))
        self.assertIs(self.state()["fan_override"], False)

    def test_pending_retries_same_id_until_ack_without_optimistic_state(self):
        self.ingest()
        command = self.control({"fan_override": True, "mute": True}).get_json()["control"]
        self.assertEqual(command, {"command_id": str(self.ns), "fan_override": True, "mute": True})
        waiting = self.state()
        self.assertIs(waiting["fan_override"], False)
        self.assertEqual(waiting["state"]["muted"], 0)
        self.assertEqual(waiting["pending_command"], command)
        for _ in range(2):
            self.assertEqual(self.ingest().get_json(), dict(command, status="success"))
        self.assertEqual(self.ingest(telemetry(command_ack=command["command_id"], fan_override=True,
                                             relay=1, alarm=1, muted=1)).get_json(), {"status": "success"})
        self.assertIsNone(self.state()["pending_command"])
        # Repeated acknowledgement must not resurrect/repeat a one-shot mute.
        self.assertEqual(self.ingest(telemetry(command_ack=command["command_id"], fan_override=True)).get_json(),
                         {"status": "success"})

    def test_new_pending_merges_fields_and_old_ack_cannot_clear_it(self):
        first = self.control({"mute": True}).get_json()["control"]
        second = self.control({"fan_override": True}).get_json()["control"]
        third = self.control({"fan_override": False}).get_json()["control"]
        self.assertGreater(int(second["command_id"]), int(first["command_id"]))
        self.assertGreater(int(third["command_id"]), int(second["command_id"]))
        self.assertEqual(third, {"command_id": str(self.ns + 2), "fan_override": False, "mute": True})
        response = self.ingest(telemetry(command_ack=first["command_id"]))
        self.assertEqual(response.get_json(), dict(third, status="success"))
        self.assertEqual(self.state()["pending_command"], third)
        self.ingest(telemetry(command_ack=third["command_id"]))
        self.assertIsNone(self.state()["pending_command"])

    def test_pending_expires_at_thirty_seconds_without_changing_reported_state(self):
        self.ingest(telemetry(fan_override=True, relay=1))
        command = self.control({"fan_override": False, "mute": True}).get_json()["control"]
        self.now += 29.999
        self.assertEqual(self.ingest(telemetry(fan_override=True, relay=1)).get_json()["command_id"], command["command_id"])
        self.now = 130.0
        self.assertEqual(self.ingest(telemetry(fan_override=True, relay=1)).get_json(), {"status": "success"})
        result = self.state()
        self.assertIsNone(result["pending_command"])
        self.assertIs(result["fan_override"], True)
        self.assertIsNone(result["pending_expires_in_sec"])
        newer = self.control({"fan_override": False}).get_json()["control"]
        self.assertNotIn("mute", newer)

    def test_command_ids_advance_past_ack_after_dashboard_restart_or_clock_rollback(self):
        gateway_id = str(self.ns + 100)
        self.ingest(telemetry(command_ack=gateway_id))
        first = self.control({"mute": True}).get_json()["control"]
        self.assertEqual(int(first["command_id"]), int(gateway_id) + 1)
        self.ns -= 1000
        second = self.control({"fan_override": True}).get_json()["control"]
        self.assertEqual(int(second["command_id"]), int(first["command_id"]) + 1)
        # Client-selected/repeated command IDs are not accepted by the browser API.
        before = self.snapshot()
        self.assertEqual(self.control({"command_id": second["command_id"], "mute": True}).status_code, 400)
        self.assertEqual(self.snapshot(), before)

    def test_invalid_telemetry_is_rejected_atomically_including_ack(self):
        self.ingest()
        command = self.control({"mute": True}).get_json()["control"]
        baseline = self.snapshot()
        bad_changes = [
            {"temp": float("nan")}, {"hum": float("inf")}, {"limit": "-Infinity"},
            {"temp": True}, {"hum": 101}, {"temp": -41}, {"door": 0.5},
            {"relay": 2}, {"alarm": "yes"}, {"heap": -1}, {"cpu_mhz": 80.5},
            {"rssi": 1}, {"fan_override": "on"}, {"node": "=HYPERLINK(\"bad\")"},
            {"sensor_ok": False}, {"temp": None}, {"command_ack": 5},
            {"command_ack": "-1"}, {"command_ack": "01"},
            {"command_ack": str(1 << 64)}, {"unexpected": 1},
            {"temperature": 99}, {"limit": float("nan"), "command_ack": command["command_id"]},
        ]
        for changes in bad_changes:
            with self.subTest(changes=changes):
                self.assertEqual(self.ingest(telemetry(**changes)).status_code, 400)
                self.assertEqual(self.snapshot(), baseline)
        for body in (None, [], "bad", {}, {"node": "EDGE_01"}):
            with self.subTest(body=body):
                response = self.client.post("/api/telemetry", data=json.dumps(body),
                                            content_type="application/json", headers=self.device)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(self.snapshot(), baseline)
        response = self.client.post("/api/telemetry", data="{" + " " * 17000,
                                    content_type="application/json", headers=self.device)
        self.assertEqual(response.status_code, 413)
        self.assertEqual(self.snapshot(), baseline)

    def test_invalid_controls_cannot_partially_mutate_demo_or_pending(self):
        self.control({"fan_override": True})
        baseline = self.snapshot()
        for body in ({}, [], None, {"fan_override": "false"}, {"fan_override": 1},
                     {"mute": False}, {"fan_override": False, "mute": "true"},
                     {"sim_mode": "true"}, {"sim_mode": True, "sim_scenario": "missing"},
                     {"sim_scenario": "normal"}, {"sim_mode": True, "mute": True}):
            with self.subTest(body=body):
                response = self.client.post("/api/control", data=json.dumps(body),
                                            content_type="application/json", headers=self.browser)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(self.snapshot(), baseline)

    def test_aliases_form_and_csv_remain_supported_without_invented_device_state(self):
        response = self.ingest({"node_id": "EDGE_01", "temperature": 25.5, "humidity": 60}, path="/update")
        self.assertEqual(response.status_code, 200)
        state = self.state("/api/data")
        self.assertEqual(state["state"]["temp"], 25.5)
        self.assertEqual(state["data_status"], "incomplete")
        for key in ("relay", "alarm", "cpu_mhz", "fan_override", "mesh_online"):
            self.assertIsNone(state["state"][key])
        response = self.client.post("/data", data={"node": "EDGE_01", "temp": "26.5", "hum": "62",
                                                  "door": "1", "sensor_ok": "true"}, headers=self.device)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.state()["state"]["door"], 1)
        response = self.client.post("/update", data="EDGE_01,27.5,63", content_type="text/plain", headers=self.device)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.state()["state"]["temp"], 27.5)

    def test_auth_roles_protect_all_data_and_mutation_routes(self):
        baseline = self.snapshot()
        for route in ("/api/telemetry", "/data", "/update"):
            for headers in ({}, self.browser, {"Authorization": "Bearer wrong"}):
                self.assertEqual(self.client.post(route, json=telemetry(), headers=headers).status_code, 401)
        for headers in ({}, self.device):
            self.assertEqual(self.client.post("/api/control", json={"sim_mode": True}, headers=headers).status_code, 401)
            for route in ("/api/state", "/api/data", "/api/export.csv"):
                self.assertEqual(self.client.get(route, headers=headers).status_code, 401)
        self.assertEqual(self.snapshot(), baseline)
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertNotIn(TEST_ENV["COOLMESH_API_TOKEN"], page.get_data(as_text=True))
        self.assertNotIn(TEST_ENV["COOLMESH_UI_TOKEN"], page.get_data(as_text=True))
        self.assertEqual(page.headers["Cache-Control"], "no-store")
        self.assertNotIn("Set-Cookie", page.headers)
        # No cookies/query-string tokens or cross-origin CORS exception substitute for the bearer.
        self.assertEqual(self.client.get("/api/state?token=" + TEST_ENV["COOLMESH_UI_TOKEN"]).status_code, 401)
        preflight = self.client.options("/api/control", headers={"Origin": "https://untrusted.invalid",
                                                                 "Access-Control-Request-Method": "POST"})
        self.assertNotIn("Access-Control-Allow-Origin", preflight.headers)

    def test_demo_isolates_inputs_commands_history_and_exports(self):
        self.ingest(telemetry(temp=22, fan_override=True, relay=1))
        live_state = copy.deepcopy(dashboard.system_state)
        live_history = list(dashboard.history)
        self.control({"mute": True})
        self.assertEqual(self.control({"sim_mode": True, "sim_scenario": "overheat"}).status_code, 200)
        self.assertIsNone(dashboard.pending_command)
        self.assertIs(self.state()["state"]["sim_mode"], True)
        self.control({"fan_override": True})
        self.control({"mute": True})
        before = self.state()
        self.assertEqual(before["state"]["muted"], 1)
        response = self.ingest(telemetry(temp=5, fan_override=False, command_ack=str(self.ns + 500)))
        self.assertEqual(response.get_json(), {"status": "ignored_demo"})
        self.assertEqual(self.state(), before)
        self.assertEqual(dashboard.system_state, live_state)
        self.assertEqual(list(dashboard.history), live_history)
        sock = PacketSocket(b"")
        self.assertFalse(dashboard.mqtt_publish_pending(sock))
        self.assertEqual(sock.sent, [])
        response = self.client.get("/api/export.csv", headers=self.browser)
        rows = list(csv.DictReader(io.StringIO(response.get_data(as_text=True))))
        self.assertTrue(all(row["Sumber"] == "Simulator Demo (bukan hardware)" for row in rows))
        self.now += 20
        self.control({"sim_mode": False})
        state = self.state()
        self.assertEqual(state["data_status"], "stale")
        self.assertEqual(state["state"]["temp"], 22)
        self.assertIsNone(state["pending_command"])
        self.assertEqual(self.ingest().get_json(), {"status": "success"})

    def test_demo_door_timer_and_fault_free_recovery_are_deterministic(self):
        self.control({"sim_mode": True, "sim_scenario": "door"})
        self.assertEqual(self.state()["state"]["alarm"], 0)
        self.now += 10
        dashboard.simulator_step(1)
        self.assertEqual(self.state()["state"]["alarm"], 1)
        self.assertEqual(self.state()["grace_remaining_sec"], 0)
        self.control({"sim_scenario": "normal"})
        state = self.state()
        self.assertEqual(state["state"]["alarm"], 0)
        self.assertEqual(state["state"]["door"], 0)
        self.assertIsNone(state["grace_remaining_sec"])

    def test_mqtt_pending_has_same_id_as_http_and_stops_on_ack_or_expiry(self):
        dashboard.app.config["MQTT_TOPIC_PREFIX"] = "iot15/coolmesh/test-installation"
        command = self.control({"mute": True}).get_json()["control"]
        sock = PacketSocket(b"")
        self.assertTrue(dashboard.mqtt_publish_pending(sock))
        self.assertTrue(dashboard.mqtt_publish_pending(sock))
        self.assertEqual(sock.sent[0], sock.sent[1])
        kind, _, body = dashboard._read_packet(PacketSocket(sock.sent[0]))
        self.assertEqual(kind, 3)
        topic_length = struct.unpack("!H", body[:2])[0]
        self.assertEqual(body[2:2 + topic_length].decode(), "iot15/coolmesh/test-installation/control")
        self.assertEqual(json.loads(body[2 + topic_length:]), command)
        self.ingest(telemetry(command_ack=command["command_id"]))
        self.assertFalse(dashboard.mqtt_publish_pending(sock))
        self.control({"mute": True})
        self.now += 30
        self.assertFalse(dashboard.mqtt_publish_pending(sock))
        self.assertEqual(len(sock.sent), 2)

    def test_mqtt_rejects_wrong_topic_retained_and_malformed_messages(self):
        dashboard.app.config["MQTT_TOPIC_PREFIX"] = "iot15/coolmesh/test-installation"
        before = self.snapshot()
        body = dashboard._encode_str("other/telemetry") + json.dumps(telemetry()).encode()
        self.assertFalse(dashboard.mqtt_receive(0x30, body))
        body = dashboard._encode_str("iot15/coolmesh/test-installation/telemetry") + json.dumps(telemetry()).encode()
        self.assertFalse(dashboard.mqtt_receive(0x31, body))
        for flags, invalid in ((0x32, body), (0x30, b"\x00\xffshort"), (0x30, b"\x00")):
            with self.assertRaises(ValueError):
                dashboard.mqtt_receive(flags, invalid)
        self.assertEqual(self.snapshot(), before)
        self.assertTrue(dashboard.mqtt_receive(0x30, body))
        self.assertEqual(self.state()["state"]["source"], "MQTT Live")
        self.control({"sim_mode": True})
        before = self.snapshot()
        self.assertFalse(dashboard.mqtt_receive(0x30, body))
        self.assertEqual(self.snapshot(), before)

    def test_mqtt_packet_length_bound_and_partial_timeout_fail_closed(self):
        sock = PacketSocket(b"\x30" + dashboard._encode_rem_len(dashboard.MAX_PACKET_BYTES + 1))
        with self.assertRaises(ConnectionError):
            dashboard._read_packet(sock)
        self.assertEqual(sock.timeout, 1)
        self.assertLessEqual(max(sock.requested), 1)
        for raw in (b"\x30\x80", b"\x30\x05ab"):
            with self.subTest(raw=raw), self.assertRaises(ConnectionError):
                dashboard._read_packet(PacketSocket(raw, eof_timeout=True))
        with self.assertRaises(socket.timeout):
            dashboard._read_packet(PacketSocket(b"", eof_timeout=True))

    def test_export_without_data_contains_only_headers(self):
        response = self.client.get("/api/export.csv", headers=self.browser)
        rows = list(csv.reader(io.StringIO(response.get_data(as_text=True))))
        self.assertEqual(len(rows), 1)
        self.assertIn("Sensor OK", rows[0])


class ConfigurationTests(unittest.TestCase):
    def test_startup_refuses_missing_weak_or_shared_tokens(self):
        for env in ({}, {"COOLMESH_API_TOKEN": "short"},
                    dict(TEST_ENV, COOLMESH_UI_TOKEN=TEST_ENV["COOLMESH_API_TOKEN"]),
                    dict(TEST_ENV, COOLMESH_UI_TOKEN="x" * 31),
                    dict(TEST_ENV, COOLMESH_UI_TOKEN="x" * 32 + "\n")):
            with self.subTest(env_keys=list(env)), self.assertRaises(RuntimeError):
                dashboard.load_config(env)

    def test_plaintext_listener_cannot_be_exposed_to_lan(self):
        config = dashboard.load_config(TEST_ENV)
        self.assertEqual(config["HOST"], "127.0.0.1")
        for updates in ({"COOLMESH_HOST": "0.0.0.0"}, {"COOLMESH_HOST": "192.168.1.2"},
                        {"COOLMESH_TLS_CERT": "/cert.pem"}):
            with self.subTest(updates=updates), self.assertRaises(RuntimeError):
                dashboard.load_config(dict(TEST_ENV, **updates))
        secure = dashboard.load_config(dict(TEST_ENV, COOLMESH_HOST="0.0.0.0",
                                            COOLMESH_TLS_CERT="/cert.pem", COOLMESH_TLS_KEY="/key.pem"))
        self.assertEqual(secure["TLS_CERT"], "/cert.pem")

    def test_mqtt_disabled_and_enabled_requires_verified_private_configuration(self):
        disabled = dashboard.load_config(TEST_ENV)
        self.assertFalse(disabled["MQTT_ENABLED"])
        with mock.patch.dict(dashboard.app.config, disabled), \
                mock.patch.object(dashboard.socket, "create_connection") as connect:
            dashboard.mqtt_worker(None)
            connect.assert_not_called()
        complete = dict(TEST_ENV, COOLMESH_MQTT_ENABLED="true", COOLMESH_MQTT_HOST="broker.example.invalid",
                        COOLMESH_MQTT_USERNAME="site-client", COOLMESH_MQTT_PASSWORD="private-password",
                        COOLMESH_MQTT_CA="/trusted-ca.pem", COOLMESH_MQTT_TOPIC_PREFIX="iot15/coolmesh/unique-site")
        for key in ("HOST", "USERNAME", "PASSWORD", "CA", "TOPIC_PREFIX"):
            incomplete = dict(complete)
            incomplete.pop("COOLMESH_MQTT_" + key)
            with self.subTest(missing=key), self.assertRaises(RuntimeError):
                dashboard.load_config(incomplete)
        for topic in ("coolmesh/ui", "public", "iot15/#", "iot15/+", "iot15//site", "iot15/site/"):
            with self.subTest(topic=topic), self.assertRaises(RuntimeError):
                dashboard.load_config(dict(complete, COOLMESH_MQTT_TOPIC_PREFIX=topic))
        config = dashboard.load_config(complete)
        self.assertEqual(config["MQTT_PORT"], 8883)
        with mock.patch.dict(dashboard.app.config, config), \
                mock.patch.object(dashboard.ssl, "create_default_context", wraps=ssl.create_default_context) as create:
            # Exercise the actual verification policy without depending on a local CA file.
            with mock.patch.dict(dashboard.app.config, {"MQTT_CA": None}):
                context = dashboard.mqtt_tls_context()
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(context.check_hostname)
            create.assert_called_once_with(cafile=None)
        with mock.patch.dict(dashboard.app.config, config), \
                mock.patch.object(dashboard.ssl, "create_default_context") as create:
            dashboard.mqtt_tls_context()
            create.assert_called_once_with(cafile="/trusted-ca.pem")
            packet = dashboard._build_connect("test-client")
        kind, _, body = dashboard._read_packet(PacketSocket(packet))
        self.assertEqual(kind, 1)
        self.assertEqual(body[7], 0xC2)
        offset = 10
        values = []
        for _ in range(3):
            length = struct.unpack("!H", body[offset:offset + 2])[0]
            values.append(body[offset + 2:offset + 2 + length].decode())
            offset += 2 + length
        self.assertEqual(values, ["test-client", "site-client", "private-password"])


if __name__ == "__main__":
    unittest.main()
