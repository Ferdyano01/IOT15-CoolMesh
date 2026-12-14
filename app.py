import csv
import hmac
import io
import ipaddress
import json
import math
import os
import secrets
import socket
import ssl
import struct
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

from flask import Flask, Response, jsonify, request
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))


def load_config(environ=None):
    env = os.environ if environ is None else environ
    config = {}
    for name in ("API_TOKEN", "UI_TOKEN"):
        value = env.get("COOLMESH_" + name, "")
        if len(value) < 32 or not value.isascii() or any(c.isspace() for c in value):
            raise RuntimeError(f"COOLMESH_{name} wajib berupa token acak ASCII minimal 32 karakter")
        config[name] = value
    if hmac.compare_digest(config["API_TOKEN"], config["UI_TOKEN"]):
        raise RuntimeError("Token perangkat dan browser harus berbeda")
    config["HOST"] = env.get("COOLMESH_HOST", "127.0.0.1")
    config["PORT"] = int(env.get("COOLMESH_PORT", "5000"))
    config["TLS_CERT"] = env.get("COOLMESH_TLS_CERT", "")
    config["TLS_KEY"] = env.get("COOLMESH_TLS_KEY", "")
    if bool(config["TLS_CERT"]) != bool(config["TLS_KEY"]):
        raise RuntimeError("COOLMESH_TLS_CERT dan COOLMESH_TLS_KEY harus diisi bersama")
    try:
        loopback = ipaddress.ip_address(config["HOST"]).is_loopback
    except ValueError:
        loopback = config["HOST"] == "localhost"
    if not loopback and not config["TLS_CERT"]:
        raise RuntimeError("Akses LAN memerlukan sertifikat HTTPS dan private key")
    enabled = env.get("COOLMESH_MQTT_ENABLED", "false").lower()
    if enabled not in ("true", "false", "1", "0"):
        raise RuntimeError("COOLMESH_MQTT_ENABLED harus true atau false")
    config["MQTT_ENABLED"] = enabled in ("true", "1")
    config["MQTT_PORT"] = int(env.get("COOLMESH_MQTT_PORT", "8883"))
    for name in ("HOST", "USERNAME", "PASSWORD", "CA", "TOPIC_PREFIX"):
        config["MQTT_" + name] = env.get("COOLMESH_MQTT_" + name, "")
    if config["MQTT_ENABLED"]:
        if not all(config["MQTT_" + name] for name in ("HOST", "USERNAME", "PASSWORD", "CA", "TOPIC_PREFIX")):
            raise RuntimeError("MQTT memerlukan host, username, password, CA, dan TOPIC_PREFIX khusus proyek")
        topic = config["MQTT_TOPIC_PREFIX"]
        if (len(topic.encode("utf-8")) > 256 or any(c in topic for c in "+#\x00")
                or any(c.isspace() for c in topic) or any(not p for p in topic.split("/"))
                or len(topic.split("/")) < 2 or topic.lower() in ("coolmesh/ui", "coolmesh/test", "test/test")):
            raise RuntimeError("Gunakan topic prefix khusus instalasi, misalnya iot15/coolmesh/acak")
    if not 1 <= config["PORT"] <= 65535 or not 1 <= config["MQTT_PORT"] <= 65535:
        raise RuntimeError("Port tidak valid")
    return config


app = Flask(__name__)
app.config.update(load_config(), MAX_CONTENT_LENGTH=16384)
STALE_SECONDS = 15
COMMAND_TTL = 30
MAX_PACKET_BYTES = 16384
MAX_COMMAND_ID = (1 << 64) - 1
TELEMETRY_FIELDS = frozenset(("node", "temp", "hum", "sensor_ok", "mesh_online", "door", "limit",
                              "relay", "alarm", "muted", "fan_override", "cpu_mhz", "heap", "rssi", "command_ack"))
# Fields a complete Gateway report carries; any of them missing means status "incomplete".
GATEWAY_FIELDS = ("mesh_online", "door", "limit", "relay", "alarm", "muted", "fan_override",
                  "cpu_mhz", "heap", "rssi", "command_ack")
state_lock = threading.RLock()
history = deque(maxlen=40)
demo_history = deque(maxlen=40)
events = deque(maxlen=30)


def empty_state():
    return {
        "node": "EDGE_01", "temp": None, "hum": None, "door": None,
        "limit": None, "relay": None, "fan_override": None, "alarm": None,
        "muted": None, "heap": None, "cpu_mhz": None, "rssi": None,
        "sensor_ok": None, "mesh_online": None, "command_ack": None,
        "source": "Menunggu Gateway...", "last_updated": "--:--:--",
        "last_rx_epoch": None, "last_rx_monotonic": None,
        "door_opened_monotonic": None, "packet_count": 0,
    }


system_state = empty_state()
demo_state = empty_state()
sim_mode = False
sim_scenario = "normal"
mqtt_connected = False
pending_command = None
pending_deadline = None
last_command_id = 0


def log_event(level, message):
    with state_lock:
        events.appendleft({"time": datetime.now().strftime("%H:%M:%S"), "level": level, "message": message})


def _num(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ValueError("nilai numerik diperlukan")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("nilai tidak berhingga")
    return result


def _integer(value, minimum, maximum):
    result = _num(value)
    if not result.is_integer() or not minimum <= result <= maximum:
        raise ValueError("integer di luar rentang")
    return int(result)


def _flag(value):
    if type(value) is bool:
        return value
    if type(value) is int and value in (0, 1):
        return bool(value)
    if isinstance(value, str) and value in ("0", "1", "true", "false"):
        return value in ("1", "true")
    raise ValueError("flag harus boolean atau 0/1")


def _command_id(value):
    if (not isinstance(value, str) or not value.isascii() or not value.isdecimal()
            or len(value) > 20 or (len(value) > 1 and value.startswith("0"))):
        raise ValueError("command_ack harus string desimal uint64")
    result = int(value)
    if result > MAX_COMMAND_ID:
        raise ValueError("command_ack di luar rentang")
    return result


def validate_telemetry(payload):
    if not isinstance(payload, dict):
        raise ValueError("payload harus berupa objek")
    data = dict(payload)
    for alias, canonical in (("temperature", "temp"), ("humidity", "hum"), ("node_id", "node")):
        if alias in data:
            if canonical in data and data[alias] != data[canonical]:
                raise ValueError("alias bertentangan")
            data[canonical] = data.pop(alias)
    if data.keys() - TELEMETRY_FIELDS or "temp" not in data or "hum" not in data:
        raise ValueError("field telemetry tidak valid")
    if data.get("node", "EDGE_01") != "EDGE_01":
        raise ValueError("node tidak dikenal")
    sensor_ok = _flag(data["sensor_ok"]) if "sensor_ok" in data else True
    if not sensor_ok:
        if data["temp"] is not None or data["hum"] is not None:
            raise ValueError("sensor gagal harus mengirim null")
        temp = hum = None
    else:
        temp, hum = _num(data["temp"]), _num(data["hum"])
        if not -40 <= temp <= 80 or not 0 <= hum <= 100:
            raise ValueError("pembacaan DHT22 di luar rentang")
    result = {key: None for key in TELEMETRY_FIELDS}
    result.update(node="EDGE_01", temp=temp, hum=hum, sensor_ok=sensor_ok)
    if "limit" in data:
        result["limit"] = _num(data["limit"])
    for key in ("mesh_online", "fan_override", "door", "relay", "alarm", "muted"):
        if key in data:
            value = _flag(data[key])
            result[key] = value if key in ("mesh_online", "fan_override") else int(value)
    for key, lo, hi in (("cpu_mhz", 1, 1000), ("heap", 0, 0xFFFFFFFF), ("rssi", -127, 0)):
        if key in data and not (key == "cpu_mhz" and data[key] is None):
            result[key] = _integer(data[key], lo, hi)
    if "command_ack" in data:
        _command_id(data["command_ack"])
        result["command_ack"] = data["command_ack"]
    return result


def _pending_locked():
    global pending_command, pending_deadline
    if pending_command is not None and time.monotonic() >= pending_deadline:
        pending_command = pending_deadline = None
        log_event("warn", "Perintah kedaluwarsa tanpa konfirmasi Gateway.")
    return pending_command


def apply_telemetry(payload, source_name="HTTP", *, demo=False):
    global pending_command, pending_deadline, last_command_id
    parsed = validate_telemetry(payload)
    with state_lock:
        if demo != sim_mode:
            return False
        target, rows = (demo_state, demo_history) if demo else (system_state, history)
        now = time.monotonic()
        epoch = time.time()
        ts = datetime.fromtimestamp(epoch).strftime("%H:%M:%S")
        reporter = "Simulator" if demo else "Gateway"
        if parsed["door"] == 1:
            if target["door"] != 1 or target["door_opened_monotonic"] is None:
                target["door_opened_monotonic"] = now
                log_event("warn", "Pintu TERBUKA. Masa tenggang 10 detik (perkiraan dashboard).")
        else:
            if target["door"] == 1 and parsed["door"] == 0:
                log_event("ok", "Pintu kembali TERTUTUP.")
            target["door_opened_monotonic"] = None
        if parsed["sensor_ok"] is False and target["sensor_ok"] is not False:
            log_event("danger", "Sensor gagal: suhu dan kelembaban tidak tersedia.")
        elif parsed["sensor_ok"] and target["sensor_ok"] is False:
            log_event("ok", "Sensor pulih; pembacaan kembali tersedia.")
        if parsed["alarm"] != target["alarm"] and parsed["alarm"] is not None:
            log_event("danger" if parsed["alarm"] else "info",
                      f"{reporter} melaporkan alarm {'AKTIF.' if parsed['alarm'] else 'nonaktif.'}")
        if parsed["relay"] != target["relay"] and parsed["relay"] is not None:
            log_event("info", f"{reporter} melaporkan kipas {'ON.' if parsed['relay'] else 'OFF.'}")
        if not demo:
            command = _pending_locked()
            if parsed["command_ack"] is not None:
                ack = int(parsed["command_ack"])
                last_command_id = max(last_command_id, ack)
                if command is not None and ack >= int(command["command_id"]):
                    pending_command = pending_deadline = None
                    log_event("ok", "Gateway mengonfirmasi perintah dashboard.")
        target.update(parsed, source=source_name, last_updated=ts, last_rx_epoch=epoch,
                      last_rx_monotonic=now, packet_count=target["packet_count"] + 1)
        row = dict(parsed, time=ts, epoch=epoch, source=source_name)
        if parsed["mesh_online"] is False:
            row["temp"] = row["hum"] = None
        rows.append(row)
        return True


# MQTT 3.1.1, QoS 0. Commands are retried by ID until telemetry acknowledges them.
def _encode_rem_len(n):
    out = bytearray()
    while True:
        byte = n % 128
        n //= 128
        out.append(byte | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _encode_str(value):
    encoded = value.encode("utf-8")
    return struct.pack("!H", len(encoded)) + encoded


def _build_connect(client_id):
    header = _encode_str("MQTT") + b"\x04\xc2" + struct.pack("!H", 30)
    body = _encode_str(client_id) + _encode_str(app.config["MQTT_USERNAME"]) + _encode_str(app.config["MQTT_PASSWORD"])
    return b"\x10" + _encode_rem_len(len(header) + len(body)) + header + body


def _build_subscribe(packet_id, topic):
    body = struct.pack("!H", packet_id) + _encode_str(topic) + b"\x00"
    return b"\x82" + _encode_rem_len(len(body)) + body


def _build_publish(topic, payload_str):
    body = _encode_str(topic) + payload_str.encode("utf-8")
    return b"\x30" + _encode_rem_len(len(body)) + body


def _read_exact(sock, size):
    buf = bytearray()
    while len(buf) < size:
        chunk = sock.recv(size - len(buf))
        if not chunk:
            raise ConnectionError("EOF")
        buf.extend(chunk)
    return bytes(buf)


def _read_packet(sock):
    first = sock.recv(1)
    if not first:
        raise ConnectionError("EOF")
    old_timeout = sock.gettimeout()
    sock.settimeout(8)
    try:
        length = 0
        for index in range(4):
            byte = _read_exact(sock, 1)[0]
            length += (byte & 0x7F) * (128 ** index)
            if length > MAX_PACKET_BYTES:
                raise ConnectionError("Paket MQTT terlalu besar")
            if not byte & 0x80:
                break
        else:
            raise ConnectionError("Remaining length tidak valid")
        try:
            body = _read_exact(sock, length)
        except socket.timeout as exc:
            raise ConnectionError("Paket MQTT terpotong") from exc
        return first[0] >> 4, first[0], body
    except socket.timeout as exc:
        raise ConnectionError("Header MQTT terpotong") from exc
    finally:
        sock.settimeout(old_timeout)


def mqtt_tls_context():
    return ssl.create_default_context(cafile=app.config["MQTT_CA"])


def mqtt_publish_pending(sock):
    with state_lock:
        command = _pending_locked()
        if sim_mode or command is None:
            return False
        sock.sendall(_build_publish(app.config["MQTT_TOPIC_PREFIX"] + "/control", json.dumps(command)))
        return True


def mqtt_receive(flags, body):
    if flags & 0x06 or len(body) < 2:
        raise ValueError("Hanya PUBLISH QoS 0 didukung")
    size = struct.unpack("!H", body[:2])[0]
    if size == 0 or size + 2 > len(body):
        raise ValueError("Topic MQTT tidak valid")
    topic = body[2:2 + size].decode("utf-8")
    if topic != app.config["MQTT_TOPIC_PREFIX"] + "/telemetry":
        return False
    # Retained packets are historical, not proof that the edge is online now.
    if flags & 1:
        return False
    return apply_telemetry(json.loads(body[2 + size:]), "MQTT Live")


def mqtt_worker(context):
    global mqtt_connected
    if not app.config["MQTT_ENABLED"]:
        return
    client_id = "CoolMeshDash-" + secrets.token_hex(6)
    while True:
        try:
            with socket.create_connection((app.config["MQTT_HOST"], app.config["MQTT_PORT"]), timeout=8) as raw:
                with context.wrap_socket(raw, server_hostname=app.config["MQTT_HOST"]) as sock:
                    sock.sendall(_build_connect(client_id))
                    kind, _, body = _read_packet(sock)
                    if kind != 2 or body != b"\x00\x00":
                        raise ConnectionError("CONNACK ditolak")
                    sock.sendall(_build_subscribe(1, app.config["MQTT_TOPIC_PREFIX"] + "/telemetry"))
                    kind, _, body = _read_packet(sock)
                    if kind != 9 or body != b"\x00\x01\x00":
                        raise ConnectionError("SUBACK ditolak")
                    with state_lock:
                        mqtt_connected = True
                    log_event("info", "MQTT TLS terhubung dengan verifikasi sertifikat.")
                    sock.settimeout(1)
                    last_ping = last_reply = time.monotonic()
                    last_send = 0.0
                    while True:
                        now = time.monotonic()
                        if now - last_reply >= 45:
                            raise ConnectionError("Broker tidak menjawab keepalive")
                        if now - last_send >= 2:
                            mqtt_publish_pending(sock)
                            last_send = now
                        if now - last_ping >= 15:
                            sock.sendall(b"\xc0\x00")
                            last_ping = now
                        try:
                            kind, flags, body = _read_packet(sock)
                        except socket.timeout:
                            continue
                        last_reply = time.monotonic()
                        if kind == 3:
                            try:
                                mqtt_receive(flags, body)
                            except (TypeError, ValueError, OverflowError):
                                log_event("warn", "Telemetry MQTT tidak valid ditolak.")
        except (OSError, ValueError):
            with state_lock:
                mqtt_connected = False
            log_event("warn", "Koneksi MQTT TLS gagal/terputus; mencoba lagi.")
            time.sleep(5)


def simulator_step(step):
    with state_lock:
        if not sim_mode:
            return
        limit = 28.0
        fan = bool(demo_state["fan_override"])
        if sim_scenario == "overheat":
            temp, hum, door, alarm = limit + 2.4 + math.sin(step * .5) * .6, 72.0, 0, 1
        elif sim_scenario == "door":
            started = demo_state["door_opened_monotonic"]
            elapsed = time.monotonic() - started if started is not None else 0
            temp, hum, door, alarm = limit - 1.2, 68.0, 1, int(elapsed >= 10)
        else:
            temp, hum, door, alarm = 24.5 + math.sin(step * .4) * 1.3, 61.0, 0, 0
        apply_telemetry({
            "node": "EDGE_01", "temp": temp, "hum": hum, "sensor_ok": True,
            "mesh_online": True, "door": door, "limit": limit,
            "relay": int(temp > limit or fan), "alarm": alarm,
            "muted": int(bool(demo_state["muted"]) and alarm == 1),
            "fan_override": fan, "heap": 214500, "cpu_mhz": 240 if door or alarm else 80,
            "rssi": -55, "command_ack": "0",
        }, "Simulator Demo (bukan hardware)", demo=True)


def simulator_worker():
    step = 0
    while True:
        time.sleep(2.5)
        step += 1
        simulator_step(step)


HTML_DASHBOARD = (Path(__file__).resolve().parent / "web" / "dashboard.html").read_text(encoding="utf-8")


@app.before_request
def authenticate():
    if request.path == "/" and request.method == "GET":
        return None
    device = request.path in ("/api/telemetry", "/data", "/update")
    expected = app.config["API_TOKEN" if device else "UI_TOKEN"]
    provided = request.headers.get("Authorization", "")
    if not hmac.compare_digest(provided.encode("utf-8"), ("Bearer " + expected).encode("utf-8")):
        return jsonify(status="error", message="Token akses diperlukan"), 401
    return None


@app.after_request
def security_headers(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
    return response


@app.route("/", methods=["GET"])
def index():
    return Response(HTML_DASHBOARD, mimetype="text/html")


def data_status(s, age):
    if age is None:
        return "no_data"
    if age >= STALE_SECONDS or s["mesh_online"] is False:
        return "stale"
    if s["sensor_ok"] is False:
        return "sensor_fault"
    if any(s[key] is None for key in GATEWAY_FIELDS):
        return "incomplete"
    if s["alarm"]:
        return "alarm"
    if s["temp"] > s["limit"] or s["door"]:
        return "warning"
    return "normal"


@app.route("/api/state", methods=["GET"])
@app.route("/api/data", methods=["GET"])
def get_state():
    with state_lock:
        target = demo_state if sim_mode else system_state
        s = dict(target)
        command = _pending_locked()
        pending = dict(command) if command is not None and not sim_mode else None
        now = time.monotonic()
        age = now - s["last_rx_monotonic"] if s["last_rx_monotonic"] is not None else None
        grace = max(0.0, 10 - (now - s["door_opened_monotonic"])) if s["door_opened_monotonic"] is not None else None
        status = data_status(s, age)
        s.pop("last_rx_monotonic")
        s.pop("door_opened_monotonic")
        s.update(sim_mode=sim_mode, sim_scenario=sim_scenario, mqtt_connected=mqtt_connected)
        return jsonify(state=s, history=list(demo_history if sim_mode else history), events=list(events),
                       fan_override=s["fan_override"], pending_command=pending,
                       pending_expires_in_sec=max(0, pending_deadline - now) if pending else None,
                       grace_remaining_sec=grace, data_age_sec=round(age, 1) if age is not None else None,
                       data_status=status, mqtt_enabled=app.config["MQTT_ENABLED"])


def validate_control(data):
    if not isinstance(data, dict) or not data or data.keys() - {"fan_override", "mute", "sim_mode", "sim_scenario"}:
        raise ValueError("Objek perintah tidak valid")
    for key in ("fan_override", "mute", "sim_mode"):
        if key in data and type(data[key]) is not bool:
            raise ValueError("Nilai perintah harus boolean")
    if "mute" in data and data["mute"] is not True:
        raise ValueError("mute hanya menerima true")
    if "sim_scenario" in data and data["sim_scenario"] not in ("normal", "overheat", "door"):
        raise ValueError("Skenario tidak dikenal")
    if ({"sim_mode", "sim_scenario"} & data.keys()) and ({"fan_override", "mute"} & data.keys()):
        raise ValueError("Pisahkan pergantian mode dari perintah aktuator")
    return data


@app.route("/api/control", methods=["POST"])
def post_control():
    global sim_mode, sim_scenario, pending_command, pending_deadline, last_command_id
    try:
        data = validate_control(request.get_json(silent=True))
        with state_lock:
            next_mode = data.get("sim_mode", sim_mode)
            if "sim_scenario" in data and not next_mode:
                raise ValueError("Skenario hanya untuk mode demo")
            device_command = {key: data[key] for key in ("fan_override", "mute") if key in data}
            if device_command and not next_mode:
                command = _pending_locked()
                next_id = max(time.time_ns(), last_command_id + 1)
                if next_id > MAX_COMMAND_ID:
                    raise ValueError("Ruang ID perintah habis")
                merged = dict(command) if command else {}
                merged.update(device_command, command_id=str(next_id))
                last_command_id = next_id
                pending_command = merged
                pending_deadline = time.monotonic() + COMMAND_TTL
                log_event("info", "Perintah menunggu konfirmasi Gateway (maksimum 30 detik).")
            if next_mode != sim_mode:
                pending_command = pending_deadline = None
                if next_mode:
                    demo_state.clear()
                    demo_state.update(empty_state())
                    demo_history.clear()
                sim_mode = next_mode
                log_event("info", "Mode demo terisolasi " + ("aktif." if sim_mode else "nonaktif."))
            sim_scenario = data.get("sim_scenario", sim_scenario)
            if sim_mode:
                if "fan_override" in device_command:
                    demo_state["fan_override"] = device_command["fan_override"]
                if device_command.get("mute"):
                    demo_state["muted"] = 1
                simulator_step(0)
            return jsonify(status="ok", control=dict(pending_command) if pending_command else {}, sim_mode=sim_mode)
    except (TypeError, ValueError):
        return jsonify(status="error", message="Perintah tidak valid"), 400


@app.route("/api/telemetry", methods=["POST"])
@app.route("/data", methods=["POST"])
@app.route("/update", methods=["POST"])
def receive_telemetry():
    if request.is_json:
        payload = request.get_json(silent=True)
    elif request.form:
        payload = request.form.to_dict()
    else:
        parts = [part.strip() for part in request.get_data(as_text=True).strip().split(",")]
        payload = {"node": parts[0], "temp": parts[1], "hum": parts[2]} if len(parts) == 3 else None
    try:
        with state_lock:
            accepted = apply_telemetry(payload, "HTTP Gateway")
            response = {"status": "success" if accepted else "ignored_demo"}
            command = _pending_locked()
            if accepted and command is not None:
                response.update(command)
            return jsonify(response)
    except (TypeError, ValueError, OverflowError):
        return jsonify(status="error", message="Nilai telemetry tidak valid"), 400


@app.route("/api/export.csv", methods=["GET"])
def export_csv():
    with state_lock:
        rows = list(demo_history if sim_mode else history)
    buf = io.StringIO()
    writer = csv.writer(buf)
    keys = ("time", "temp", "hum", "limit", "door", "relay", "alarm", "sensor_ok", "mesh_online",
            "fan_override", "muted", "cpu_mhz", "heap", "rssi", "command_ack", "source", "epoch")
    writer.writerow(["Waktu", "Suhu (C)", "Kelembaban (%)", "Batas BLE (C)", "Pintu", "Relay", "Alarm",
                     "Sensor OK", "Mesh Online", "Fan Override", "Muted", "CPU MHz", "Heap", "RSSI", "Command Ack", "Sumber", "Epoch"])
    for row in rows:
        writer.writerow(row[key] for key in keys)
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=coolmesh_telemetry.csv"})


if __name__ == "__main__":
    # No broker traffic or threads are started by import (including WSGI imports).
    tls = None
    if app.config["TLS_CERT"]:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        tls.load_cert_chain(app.config["TLS_CERT"], app.config["TLS_KEY"])
    if app.config["MQTT_ENABLED"]:
        context = mqtt_tls_context()
        threading.Thread(target=mqtt_worker, args=(context,), daemon=True).start()
    threading.Thread(target=simulator_worker, daemon=True).start()
    log_event("info", "Dashboard dimulai; menunggu telemetry autentik atau demo terisolasi.")
    app.run(host=app.config["HOST"], port=app.config["PORT"], ssl_context=tls, debug=False)