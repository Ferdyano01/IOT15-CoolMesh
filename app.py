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
    allowed = {"node", "temp", "hum", "sensor_ok", "mesh_online", "door", "limit",
               "relay", "alarm", "muted", "fan_override", "cpu_mhz", "heap", "rssi", "command_ack"}
    if data.keys() - allowed or "temp" not in data or "hum" not in data:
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
    result = {key: None for key in allowed}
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
            log_event("danger" if parsed["alarm"] else "info", ("Simulator" if demo else "Gateway") + " melaporkan alarm " + ("AKTIF." if parsed["alarm"] else "nonaktif."))
        if parsed["relay"] != target["relay"] and parsed["relay"] is not None:
            log_event("info", ("Simulator" if demo else "Gateway") + " melaporkan kipas " + ("ON." if parsed["relay"] else "OFF."))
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


HTML_DASHBOARD = r"""<!DOCTYPE html>
<html lang="id">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>CoolMesh | Monitor Ruang Pendingin</title>
  <style>
    :root {
      --k: #000;
      --w: #fff;
      --bd: 4px solid #000;
      --sh: 8px 8px 0 #000;
      --sh-sm: 4px 4px 0 #000;
      --hatch: repeating-linear-gradient(135deg, #000 0 3px, #fff 3px 9px);
      --hazard: repeating-linear-gradient(135deg, #000 0 14px, #fff 14px 28px);
      --sans: "Arial Black", "Helvetica Neue", Helvetica, Arial, sans-serif;
      --body: Arial, "Helvetica Neue", Helvetica, sans-serif;
      --mono: "Courier New", Courier, monospace;
    }
    * { box-sizing: border-box; }
    html { -webkit-text-size-adjust: 100%; }
    body {
      margin: 0; background: var(--w); color: var(--k);
      font-family: var(--body); font-size: 16px; line-height: 1.35;
      min-height: 100vh;
    }
    .mono { font-family: var(--mono); font-weight: 700; }
    .wrap { max-width: 1360px; margin: 0 auto; padding: 24px 20px 40px; }
    :focus-visible { outline: 4px solid #000; outline-offset: 3px; }

    /* Masthead */
    .mast {
      border: var(--bd); box-shadow: var(--sh); background: var(--k); color: var(--w);
      display: flex; flex-wrap: wrap; gap: 16px 24px;
      align-items: flex-end; justify-content: space-between;
      padding: 18px 22px; margin-bottom: 24px;
    }
    .mast h1 {
      margin: 0; font-family: var(--sans); font-weight: 900;
      font-size: clamp(2.4rem, 7vw, 5rem); line-height: 0.9; letter-spacing: -2px;
      display: flex; align-items: center; gap: 16px;
    }
    .live {
      width: 22px; height: 22px; border: 4px solid var(--w); background: var(--w);
      display: inline-block; flex: none;
      animation: blink 1.2s steps(1, end) infinite;
    }
    @keyframes blink { 50% { background: var(--k); } }
    .mast p { margin: 10px 0 0; font-size: 0.95rem; font-weight: 700; max-width: 52ch; }
    .tools { display: flex; flex-wrap: wrap; gap: 12px; }

    /* Buttons */
    .btn {
      font: inherit; font-weight: 900; font-size: 0.95rem;
      border: 3px solid var(--k); background: var(--w); color: var(--k);
      padding: 10px 16px; cursor: pointer; text-decoration: none;
      box-shadow: var(--sh-sm); display: inline-block;
      transition: transform 0.08s ease, box-shadow 0.08s ease;
    }
    .btn:hover { background: var(--k); color: var(--w); }
    .btn:active { transform: translate(4px, 4px); box-shadow: 0 0 0 var(--k); }
    .btn.on { background: var(--k); color: var(--w); }
    .btn.on:hover { background: var(--w); color: var(--k); }
    .mast .btn { border-color: var(--w); box-shadow: 4px 4px 0 var(--w); }
    .mast .btn:active { box-shadow: 0 0 0 var(--w); }
    .mast .btn:hover { background: var(--k); color: var(--w); outline: 3px solid var(--w); outline-offset: -3px; }
    .mast .btn.on { background: var(--w); color: var(--k); }
    .mast .btn.on:hover { background: var(--k); color: var(--w); }

    /* Chips */
    .chips { display: flex; flex-wrap: wrap; gap: 10px; margin-bottom: 24px; }
    .chip {
      border: 3px solid var(--k); background: var(--w); color: var(--k);
      padding: 4px 10px; font-weight: 900; font-size: 0.85rem; display: inline-block;
    }
    .chip.solid { background: var(--k); color: var(--w); }
    .chip.hatch { background: var(--hatch); color: var(--k); }
    .chip.hatch span { background: var(--w); padding: 0 4px; }

    /* Status banner */
    .banner {
      border: var(--bd); box-shadow: var(--sh); background: var(--w); color: var(--k);
      margin-bottom: 24px; overflow: hidden;
    }
    .banner .stripe { height: 16px; background: var(--hazard); border-bottom: var(--bd); display: none; }
    .banner.warn .stripe, .banner.danger .stripe { display: block; }
    .banner.danger { background: var(--k); color: var(--w); }
    .banner.danger .stripe { animation: slide 1.2s linear infinite; border-bottom-color: var(--w); }
    @keyframes slide { to { background-position: 39.6px 0; } }
    .banner-in {
      padding: 18px 22px; display: flex; flex-wrap: wrap; gap: 16px;
      align-items: center; justify-content: space-between;
    }
    .banner-title {
      font-family: var(--sans); font-weight: 900; line-height: 1;
      font-size: clamp(1.6rem, 4.2vw, 3rem); letter-spacing: -1px;
    }
    .banner-sub { margin-top: 8px; font-weight: 700; max-width: 70ch; }
    .banner.danger .btn { border-color: var(--w); box-shadow: 4px 4px 0 var(--w); }
    .banner.danger .btn:active { box-shadow: 0 0 0 var(--w); }
    .banner.danger .btn:hover { background: var(--k); color: var(--w); outline: 3px solid var(--w); outline-offset: -3px; }
    .banner.danger .btn.on { background: var(--w); color: var(--k); }
    .banner.danger .btn.on:hover { background: var(--k); color: var(--w); }

    /* Layout */
    .hero-grid { display: grid; grid-template-columns: 1.25fr 1fr; gap: 24px; margin-bottom: 24px; }
    .side { display: grid; grid-template-rows: repeat(3, 1fr); gap: 24px; }
    .low-grid { display: grid; grid-template-columns: 1.6fr 1fr; gap: 24px; margin-bottom: 24px; }
    @media (max-width: 1000px) {
      .hero-grid, .low-grid { grid-template-columns: 1fr; }
    }

    .cell {
      border: var(--bd); box-shadow: var(--sh); background: var(--w); color: var(--k);
      display: flex; flex-direction: column;
    }
    .cell-head {
      display: flex; justify-content: space-between; align-items: center; gap: 10px;
      padding: 8px 14px; border-bottom: var(--bd); font-weight: 900; font-size: 1rem;
    }
    .cell-body { padding: 14px; display: flex; flex-direction: column; gap: 10px; flex: 1; justify-content: space-between; }
    .cell.inv { background: var(--k); color: var(--w); }
    .cell.inv .cell-head { border-bottom-color: var(--w); }
    .cell.inv .chip { background: var(--w); color: var(--k); border-color: var(--w); }
    .cell.inv .chip.hatch { background: var(--hatch); }

    .huge {
      font-family: var(--sans); font-weight: 900; line-height: 0.85; letter-spacing: -4px;
      font-size: clamp(5rem, 14vw, 10.5rem); margin: 6px 0 0; word-break: keep-all;
    }
    .huge small { font-size: 0.32em; letter-spacing: 0; margin-left: 8px; }
    .big {
      font-family: var(--sans); font-weight: 900; line-height: 1; letter-spacing: -1.5px;
      font-size: clamp(2rem, 4.2vw, 3rem);
    }
    .big small { font-size: 0.45em; letter-spacing: 0; margin-left: 6px; }
    .note { font-weight: 700; font-size: 0.95rem; }

    /* Segmented meter */
    .seg {
      display: grid; gap: 4px; padding: 4px; border: 3px solid var(--k); background: var(--w);
    }
    .seg-cell { height: 16px; border: 2px solid var(--k); background: var(--w); }
    .seg-cell.on { background: var(--k); }
    .seg-cell.hatch { background: var(--hatch); }
    .cell.inv .seg { border-color: var(--w); background: var(--k); }
    .cell.inv .seg-cell { border-color: var(--w); background: var(--k); }
    .cell.inv .seg-cell.on { background: var(--w); }
    .cell.inv .seg-cell.hatch { background: repeating-linear-gradient(135deg, #fff 0 3px, #000 3px 9px); }

    .fan { width: 34px; height: 34px; flex: none; }
    .spin { animation: spin 0.85s linear infinite; transform-origin: 50% 50%; }
    @keyframes spin { to { transform: rotate(360deg); } }

    /* Topology */
    .topo { display: flex; flex-wrap: wrap; align-items: stretch; gap: 8px; }
    .node {
      flex: 1; min-width: 100px; border: 3px solid var(--k); background: var(--w);
      padding: 8px; box-shadow: var(--sh-sm); font-size: 0.8rem; font-weight: 700;
    }
    .node strong { display: block; font-family: var(--sans); font-size: 0.95rem; margin-bottom: 4px; }
    .node.black { background: var(--k); color: var(--w); }
    .node span { display: block; }
    .join { align-self: center; font-family: var(--sans); font-size: 1.4rem; }

    .scen { margin-top: 18px; border: 3px dashed var(--k); padding: 12px; }
    .scen b { font-family: var(--sans); font-size: 1rem; }
    .scen p { margin: 4px 0 0; font-size: 0.88rem; font-weight: 700; }
    .row { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 10px; }

    /* Chart */
    .legend { display: flex; flex-wrap: wrap; gap: 14px; font-size: 0.85rem; font-weight: 900; align-items: center; }
    .legend i { display: inline-block; width: 34px; height: 0; vertical-align: middle; margin-right: 6px; }
    .l-temp { border-top: 5px solid #000; }
    .l-hum { border-top: 5px dotted #000; }
    .l-lim { border-top: 4px dashed #000; }
    canvas { width: 100%; height: 300px; display: block; background: var(--w); border: 3px solid var(--k); }

    /* Log */
    .logs { max-height: 280px; overflow-y: auto; border: 3px solid var(--k); }
    .log-row {
      display: grid; grid-template-columns: 92px 84px 1fr; gap: 12px; align-items: center;
      padding: 8px 12px; border-bottom: 3px solid var(--k); font-weight: 700; font-size: 0.92rem;
    }
    .log-row:last-child { border-bottom: 0; }
    .log-row .t { font-family: var(--mono); font-weight: 700; }
    .badge { border: 3px solid var(--k); padding: 1px 6px; text-align: center; font-weight: 900; font-size: 0.78rem; background: var(--w); }
    .badge.warn { background: var(--hatch); }
    .badge.warn b { background: var(--w); padding: 0 3px; }
    .badge.danger { background: var(--k); color: var(--w); }
    .log-row.danger { background: var(--k); color: var(--w); }
    .log-row.danger .badge { background: var(--w); color: var(--k); border-color: var(--w); }
    @media (max-width: 620px) {
      .log-row { grid-template-columns: 1fr; gap: 4px; }
    }

    .footer {
      border: var(--bd); box-shadow: var(--sh-sm); background: var(--k); color: var(--w);
      padding: 12px 16px; font-weight: 900; font-size: 0.85rem; text-align: center;
    }

    @media (prefers-reduced-motion: reduce) {
      .live, .spin, .banner.danger .stripe { animation: none; }
      .btn { transition: none; }
    }
  </style>
</head>
<body>
  <div class="wrap">

    <header class="mast">
      <div>
        <h1><span class="live"></span>CoolMesh</h1>
        <p>Monitor ruang pendingin. ESP32 FreeRTOS, painlessMesh, BLE GATT, MQTT dan Blynk.</p>
      </div>
      <div class="tools">
        <input id="access-token" type="password" placeholder="Token akses browser" aria-label="Token akses browser" autocomplete="off" />
        <button class="btn" onclick="unlock()">Masuk</button>
        <button class="btn" onclick="lockDashboard()">Keluar</button>
        <button class="btn" id="btn-sim" onclick="toggleSim()">Mode demo: mati</button>
        <button class="btn" onclick="downloadCsv()">Unduh CSV</button>
      </div>
    </header>

    <div class="chips">
      <span class="chip" id="pill-source">Sumber: menunggu</span>
      <span class="chip" id="pill-mqtt">MQTT: belum diketahui</span>
      <span class="chip mono" id="pill-age">Update: --:--:--</span>
      <span class="chip solid mono" id="pill-packets">0 paket</span>
    </div>

    <section class="banner" id="status-banner" aria-live="polite">
      <div class="stripe"></div>
      <div class="banner-in">
        <div>
          <div class="banner-title" id="banner-title">Belum ada data</div>
          <div class="banner-sub" id="banner-sub">Menunggu paket telemetry dari Gateway, atau nyalakan Mode demo untuk simulasi.</div>
        </div>
        <div class="tools">
          <button class="btn" id="btn-fan" onclick="toggleFan()">Kipas manual: mati</button>
          <button class="btn" id="btn-mute" onclick="muteAlarm()">Bungkam buzzer</button>
        </div>
      </div>
    </section>

    <div class="hero-grid">
      <section class="cell" id="cell-temp">
        <div class="cell-head">
          <span>Suhu ruang</span>
          <span class="chip mono" id="pill-limit">Batas -- °C</span>
        </div>
        <div class="cell-body">
          <div>
            <div class="huge"><span id="val-temp">--</span><small>°C</small></div>
            <div class="note" id="sub-temp" style="margin-top:14px;">Belum ada data</div>
          </div>
          <div class="seg" id="meter-temp"></div>
        </div>
      </section>

      <div class="side">
        <section class="cell" id="cell-hum">
          <div class="cell-head">
            <span>Kelembaban</span>
            <span class="chip mono">DHT22 P4</span>
          </div>
          <div class="cell-body">
            <div>
              <div class="big"><span id="val-hum">--</span><small>%</small></div>
              <div class="note">Kelembaban relatif ruang pendingin</div>
            </div>
            <div class="seg" id="meter-hum"></div>
          </div>
        </section>

        <section class="cell" id="cell-door">
          <div class="cell-head">
            <span>Pintu MC-38</span>
            <span class="chip mono" id="pill-grace">Tenggang 10 d</span>
          </div>
          <div class="cell-body">
            <div>
              <div class="big" id="val-door">Belum diketahui</div>
              <div class="note" id="sub-door">Menunggu laporan perangkat</div>
            </div>
            <div class="seg" id="meter-door"></div>
          </div>
        </section>

        <section class="cell" id="cell-relay">
          <div class="cell-head">
            <span>Aktuator</span>
            <svg class="fan" id="fan-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" aria-hidden="true">
              <circle cx="12" cy="12" r="2.3"/>
              <path d="M12 9.7V3.5L16.5 6.2"/>
              <path d="M14.3 12H20.5L17.8 16.5"/>
              <path d="M12 14.3V20.5L7.5 17.8"/>
              <path d="M9.7 12H3.5L6.2 7.5"/>
            </svg>
          </div>
          <div class="cell-body">
            <div>
              <div class="big" id="val-relay">Kipas: --</div>
              <div class="note" id="sub-buzzer">Buzzer: belum diketahui</div>
            </div>
            <div class="seg" id="meter-relay"></div>
          </div>
        </section>
      </div>
    </div>

    <div class="low-grid">
      <section class="cell">
        <div class="cell-head">
          <span>Grafik telemetry</span>
          <div class="legend">
            <span><i class="l-temp"></i>Suhu °C (kiri)</span>
            <span><i class="l-hum"></i>Kelembaban % (kanan)</span>
            <span><i class="l-lim"></i>Batas suhu</span>
          </div>
        </div>
        <div class="cell-body">
          <canvas id="chart" role="img" aria-label="Grafik suhu dan kelembaban terhadap waktu"></canvas>
        </div>
      </section>

      <section class="cell">
        <div class="cell-head">
          <span>Topologi mesh dan uji skenario</span>
          <span class="chip" id="pill-mesh">Mesh: menunggu</span>
        </div>
        <div class="cell-body" style="justify-content:flex-start;">
          <div class="topo">
            <div class="node black">
              <strong id="node-name">EDGE_01</strong>
              <span class="mono" id="node-cpu">CPU: -- MHz</span>
              <span class="mono" id="node-heap">Heap: -- KB</span>
            </div>
            <div class="join">+</div>
            <div class="node">
              <strong>CoolMeshNet</strong>
              <span class="mono">painlessMesh</span>
              <span class="mono">Port 5555</span>
            </div>
            <div class="join">+</div>
            <div class="node">
              <strong>Gateway</strong>
              <span class="mono" id="node-rssi">RSSI: -- dBm</span>
              <span class="mono">MQTT + HTTP</span>
            </div>
          </div>

          <div class="scen">
            <b>Uji skenario presentasi</b>
            <p>Simulasi terisolasi: bukan bukti hardware dan tidak mengirim perintah ke perangkat.</p>
            <div class="row">
              <button class="btn" id="sc-normal" onclick="setScenario('normal')">Normal</button>
              <button class="btn" id="sc-overheat" onclick="setScenario('overheat')">Overheat</button>
              <button class="btn" id="sc-door" onclick="setScenario('door')">Pintu terbuka</button>
            </div>
          </div>
        </div>
      </section>
    </div>

    <section class="cell" style="margin-bottom:24px;">
      <div class="cell-head">
        <span>Log aktivitas dan peringatan</span>
        <span class="chip mono">Refresh 1,5 d</span>
      </div>
      <div class="cell-body">
        <div class="logs" id="logs"></div>
      </div>
    </section>

    <footer class="footer">
      Kelompok 15 &bull; Ferdyano (2406353723) &bull; Nicholas Edmund Tanaka (2406352986) &bull; David Alexander (2406351592) &bull; Tubagus Dafa Izza Fariz (2406350122)
    </footer>
  </div>

  <script>
    let latestHistory = [];
    const $ = (id) => document.getElementById(id);
    let accessToken = '';
    let latestState = null;
    async function apiFetch(path, options = {}) {
      const response = await fetch(path, { ...options, headers: {
        ...options.headers, 'Authorization': 'Bearer ' + accessToken
      }, cache: 'no-store' });
      if (!response.ok) throw new Error(response.status === 401 ? 'Token akses tidak valid' : 'HTTP ' + response.status);
      return response;
    }
    function unlock() {
      accessToken = $('access-token').value;
      $('access-token').value = '';
      refreshState();
    }
    function lockDashboard() { accessToken = ''; location.reload(); }
    async function downloadCsv() {
      try {
        const response = await apiFetch('/api/export.csv');
        const url = URL.createObjectURL(await response.blob());
        const link = document.createElement('a');
        link.href = url; link.download = 'coolmesh_telemetry.csv'; link.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      } catch (error) { alert(error.message); }
    }

    function esc(v) {
      return String(v).replace(/[&<>"']/g, (c) => (
        { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
      ));
    }

    function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)); }

    // mode: 'on' (hitam penuh) atau 'hatch' (garis diagonal)
    function renderMeter(id, count, mode, total) {
      const el = $(id);
      total = total || 10;
      el.style.gridTemplateColumns = `repeat(${total}, 1fr)`;
      let html = '';
      for (let i = 0; i < total; i++) {
        html += `<div class="seg-cell ${i < count ? mode : ''}"></div>`;
      }
      el.innerHTML = html;
    }

    async function sendControl(payload) {
      try {
        await apiFetch('/api/control', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload)
        });
      } catch (error) { alert(error.message); }
      refreshState();
    }

    function toggleFan() {
      if (!latestState) return;
      const pending = latestState.pending_command;
      const requested = pending && Object.hasOwn(pending, 'fan_override')
        ? pending.fan_override : latestState.state.fan_override;
      sendControl({ fan_override: !requested });
    }
    function muteAlarm() { sendControl({ mute: true }); }
    function toggleSim() { sendControl({ sim_mode: !$('btn-sim').classList.contains('on') }); }
    function setScenario(scen) { sendControl({ sim_mode: true, sim_scenario: scen }); }

    function drawChart(items) {
      const canvas = $('chart');
      const dpr = window.devicePixelRatio || 1;
      const rect = canvas.getBoundingClientRect();
      if (rect.width === 0 || rect.height === 0) return;
      canvas.width = Math.round(rect.width * dpr);
      canvas.height = Math.round(rect.height * dpr);
      const ctx = canvas.getContext('2d');
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

      const W = rect.width, H = rect.height;
      const pad = { l: 46, r: 50, t: 24, b: 34 };
      const cw = W - pad.l - pad.r, ch = H - pad.t - pad.b;

      ctx.fillStyle = '#fff';
      ctx.fillRect(0, 0, W, H);
      ctx.font = 'bold 12px "Courier New", monospace';

      // Grid: 5 interval. Kiri = suhu 0-50 °C, kanan = kelembaban 0-100 %.
      for (let g = 0; g <= 5; g++) {
        const y = pad.t + (ch * g) / 5;
        ctx.strokeStyle = '#000';
        ctx.lineWidth = g === 5 ? 0 : 1;
        if (g !== 5) {
          ctx.save();
          ctx.setLineDash([2, 6]);
          ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(W - pad.r, y); ctx.stroke();
          ctx.restore();
        }
        ctx.fillStyle = '#000';
        ctx.textAlign = 'right';
        ctx.fillText(String(50 - g * 10), pad.l - 8, y + 4);
        ctx.textAlign = 'left';
        ctx.fillText(String(100 - g * 20), W - pad.r + 8, y + 4);
      }
      ctx.textAlign = 'left';

      ctx.strokeStyle = '#000';
      ctx.lineWidth = 4;
      ctx.beginPath();
      ctx.moveTo(pad.l, pad.t);
      ctx.lineTo(pad.l, H - pad.b);
      ctx.lineTo(W - pad.r, H - pad.b);
      ctx.lineTo(W - pad.r, pad.t);
      ctx.stroke();

      if (!items || items.length === 0) {
        ctx.fillStyle = '#000';
        ctx.font = 'bold 15px Arial, sans-serif';
        ctx.fillText('Menunggu data telemetry masuk...', pad.l + 20, pad.t + ch / 2);
        return;
      }

      const xFor = (i) => pad.l + (items.length === 1 ? cw / 2 : (i / (items.length - 1)) * cw);
      const yTemp = (v) => pad.t + ch - (clamp(v, 0, 50) / 50) * ch;
      const yHum = (v) => pad.t + ch - (clamp(v, 0, 100) / 100) * ch;
      function trace(key, yFor) {
        let connected = false;
        items.forEach((item, index) => {
          if (!Number.isFinite(item[key])) { connected = false; return; }
          if (index && item.epoch - items[index - 1].epoch >= 15) connected = false;
          const x = xFor(index), y = yFor(item[key]);
          if (connected) ctx.lineTo(x, y); else ctx.moveTo(x, y);
          connected = true;
        });
      }

      // Kelembaban: titik-titik tebal
      ctx.save();
      ctx.strokeStyle = '#000';
      ctx.lineWidth = 4;
      ctx.setLineDash([2, 7]);
      ctx.lineCap = 'butt';
      ctx.beginPath();
      trace('hum', yHum);
      ctx.stroke();
      ctx.restore();

      // Batas suhu: garis putus-putus + label hitam
      const latestLimit = items[items.length - 1].limit;
      if (Number.isFinite(latestLimit)) {
        const yLim = yTemp(latestLimit);
        ctx.save();
        ctx.setLineDash([16, 8]); ctx.strokeStyle = '#000'; ctx.lineWidth = 3;
        ctx.beginPath(); trace('limit', yTemp); ctx.stroke();
        ctx.restore();
        const label = `BATAS ${latestLimit.toFixed(1)}°C`;
        const lw = ctx.measureText(label).width + 14;
        const ly = clamp(yLim - 22, pad.t + 2, H - pad.b - 22);
        ctx.fillStyle = '#000'; ctx.fillRect(pad.l + 8, ly, lw, 20);
        ctx.fillStyle = '#fff'; ctx.fillText(label, pad.l + 15, ly + 14);
      }

      // Suhu: garis solid tebal
      ctx.strokeStyle = '#000';
      ctx.lineWidth = 5;
      ctx.lineJoin = 'miter';
      ctx.beginPath();
      trace('temp', yTemp);
      ctx.stroke();

      // Titik persegi: putih = normal, hitam besar = alarm
      items.forEach((d, i) => {
        if (!Number.isFinite(d.temp)) return;
        const x = xFor(i), y = yTemp(d.temp);
        const s = d.alarm ? 11 : 8;
        ctx.fillStyle = d.alarm ? '#000' : '#fff';
        ctx.fillRect(x - s / 2, y - s / 2, s, s);
        ctx.strokeStyle = '#000';
        ctx.lineWidth = 3;
        ctx.strokeRect(x - s / 2, y - s / 2, s, s);
      });

      ctx.fillStyle = '#000';
      ctx.font = 'bold 12px "Courier New", monospace';
      const marks = Array.from(new Set([0, Math.floor(items.length / 2), items.length - 1]));
      marks.forEach((i) => {
        const x = xFor(i);
        ctx.fillText(items[i].time, clamp(x - 28, pad.l - 6, W - pad.r - 56), H - 10);
      });
    }

    async function refreshState() {
      if (!accessToken) return;
      try {
        const res = await apiFetch('/api/state');
        const payload = await res.json();
        latestState = payload;
        const s = payload.state;
        latestHistory = payload.history || [];
        const stale = payload.data_status === 'stale';
        const noData = payload.data_status === 'no_data';
        const current = !stale && !noData;
        const sensorFault = current && s.sensor_ok === false;
        const measured = current && s.sensor_ok === true;
        const tempValid = measured && Number.isFinite(s.temp);
        const humValid = measured && Number.isFinite(s.hum);
        const limitValid = Number.isFinite(s.limit);
        const over = tempValid && limitValid && s.temp > s.limit;
        const fmt = (value, digits = 1) => Number.isFinite(value) ? value.toFixed(digits) : '--';

        $('pill-source').textContent = `Sumber: ${s.source}`;
        $('pill-source').className = 'chip' + (s.sim_mode ? ' solid' : '');
        $('pill-mqtt').textContent = !payload.mqtt_enabled ? 'MQTT: dinonaktifkan'
          : (s.mqtt_connected ? 'MQTT: TLS terhubung' : 'MQTT: offline');
        $('pill-mqtt').className = 'chip' + (s.mqtt_connected ? ' solid' : '');
        $('pill-age').textContent = `Update: ${s.last_updated}` + (stale ? ' (data basi / mesh offline)' : '');
        $('pill-age').className = 'chip mono' + (stale ? ' solid' : '');
        $('pill-packets').textContent = `${s.packet_count} paket`;

        $('btn-sim').textContent = `Mode demo: ${s.sim_mode ? 'nyala' : 'mati'}`;
        $('btn-sim').classList.toggle('on', !!s.sim_mode);
        const fanLabel = current && s.fan_override !== null ? (s.fan_override ? 'nyala' : 'mati') : 'belum diketahui';
        const pending = payload.pending_command;
        $('btn-fan').textContent = `Kipas manual: ${fanLabel}` +
          (pending && Object.hasOwn(pending, 'fan_override') ? ` (menunggu ${pending.fan_override ? 'ON' : 'OFF'})` : '');
        $('btn-fan').classList.toggle('on', current && s.fan_override === true);
        $('btn-mute').textContent = pending && pending.mute ? 'Mute: menunggu konfirmasi' : 'Bungkam buzzer';
        ['normal', 'overheat', 'door'].forEach(k => {
          $('sc-' + k).classList.toggle('on', s.sim_mode && s.sim_scenario === k);
        });

        $('val-temp').textContent = tempValid ? fmt(s.temp, 2) : '--';
        $('val-hum').textContent = humValid ? fmt(s.hum, 2) : '--';
        $('pill-limit').textContent = `Batas ${fmt(s.limit)} °C`;
        $('sub-temp').textContent = sensorFault ? 'Sensor gagal; pembacaan tidak tersedia'
          : (!current ? 'Belum ada data terkini' : (!limitValid ? 'Batas belum dilaporkan'
            : `${fmt(s.temp - s.limit)} °C ${over ? 'melebihi' : 'terhadap'} batas BLE`));
        $('cell-temp').classList.toggle('inv', over || sensorFault);
        renderMeter('meter-temp', tempValid && limitValid ? clamp(Math.round(s.temp / Math.max(1, s.limit * 1.25) * 20), 0, 20) : 0, 'on', 20);
        renderMeter('meter-hum', humValid ? clamp(Math.round(s.hum / 10), 0, 10) : 0, 'on', 10);

        const doorKnown = current && s.door !== null;
        const doorOpen = doorKnown && s.door === 1;
        const grace = payload.grace_remaining_sec;
        $('val-door').textContent = !doorKnown ? 'Belum diketahui' : (doorOpen ? 'Terbuka' : 'Tertutup');
        $('pill-grace').textContent = doorOpen ? `Estimasi sisa ${fmt(grace)} d` : 'Tenggang 10 d';
        $('sub-door').textContent = !doorKnown ? 'Menunggu laporan perangkat terkini'
          : (doorOpen ? 'Timer perkiraan dashboard; status alarm mengikuti perangkat.' : 'GPIO 33 LOW ke GND');
        $('cell-door').classList.toggle('inv', doorOpen && s.alarm === 1);
        renderMeter('meter-door', !doorKnown ? 0 : (doorOpen ? clamp(Math.round(10 - grace), 0, 10) : 10), 'on', 10);

        const relayKnown = current && s.relay !== null;
        const relayOn = relayKnown && s.relay === 1;
        $('val-relay').textContent = !relayKnown ? 'Kipas: belum diketahui' : (relayOn ? 'Kipas nyala' : 'Kipas mati');
        $('fan-svg').classList.toggle('spin', relayOn);
        $('cell-relay').classList.toggle('inv', relayOn);
        renderMeter('meter-relay', relayOn ? 10 : 0, 'on', 10);
        const buzz = !current || s.alarm === null || s.muted === null ? 'belum diketahui'
          : (s.alarm ? (s.muted ? 'dibungkam' : 'aktif') : 'diam');
        $('sub-buzzer').textContent = `Buzzer: ${buzz}${s.sim_mode ? ' (simulasi)' : ''}`;

        const banner = $('status-banner'), title = $('banner-title'), sub = $('banner-sub');
        if (noData || stale) {
          banner.className = 'banner warn';
          title.textContent = noData ? 'Belum ada data' : 'Data basi / mesh offline';
          sub.textContent = 'Kondisi aktual tidak diketahui. Periksa Gateway dan mesh; jangan menganggap sistem aman.';
        } else if (sensorFault) {
          banner.className = 'banner danger'; title.textContent = 'Sensor gagal';
          sub.textContent = 'Suhu/kelembaban tidak tersedia. Kebijakan demo tegangan rendah: alarm dan kipas wajib ON. Periksa laporan aktuator.';
        } else if (payload.data_status === 'incomplete') {
          banner.className = 'banner warn'; title.textContent = 'Telemetry belum lengkap';
          sub.textContent = 'Nilai yang tidak dilaporkan tetap tidak diketahui; tunggu paket lengkap dari firmware.';
        } else if (s.alarm === 1) {
          banner.className = 'banner danger'; title.textContent = s.muted ? 'Darurat, buzzer dibungkam' : 'Darurat: alarm aktif';
          sub.textContent = over ? `Suhu ${fmt(s.temp)} °C melewati batas ${fmt(s.limit)} °C.` : 'Alarm dilaporkan perangkat. Periksa pintu dan kondisi sensor.';
        } else if (over) {
          banner.className = 'banner danger'; title.textContent = 'Suhu melewati batas';
          sub.textContent = 'Alarm belum dilaporkan aktif. Periksa perangkat; kondisi ini tidak aman.';
        } else if (doorOpen) {
          banner.className = 'banner warn'; title.textContent = 'Pintu terbuka';
          sub.textContent = `Perkiraan tenggang tersisa ${fmt(grace)} detik. Status alarm mengikuti perangkat.`;
        } else {
          banner.className = 'banner'; title.textContent = 'Sistem aman';
          sub.textContent = `Laporan terkini: ${fmt(s.temp)} °C, pintu tertutup, alarm nonaktif.`;
        }
        if (s.sim_mode) sub.textContent += ' SIMULASI — bukan bukti hardware.';
        $('node-name').textContent = s.node;
        $('node-cpu').textContent = `CPU: ${current ? fmt(s.cpu_mhz, 0) : '--'} MHz`;
        $('node-heap').textContent = `Heap: ${current && s.heap !== null ? fmt(s.heap / 1024) : '--'} KB`;
        $('node-rssi').textContent = `RSSI: ${current ? fmt(s.rssi, 0) : '--'} dBm`;
        $('pill-mesh').textContent = current && s.mesh_online === true ? 'Mesh: online' : 'Mesh: tidak terkonfirmasi';
        $('pill-mesh').className = 'chip' + (current && s.mesh_online === true ? ' solid' : '');

        // Log
        const evs = payload.events || [];
        $('logs').innerHTML = evs.length ? evs.map((ev) => {
          const lvl = ['ok', 'info', 'warn', 'danger'].includes(ev.level) ? ev.level : 'info';
          const badge = lvl === 'warn'
            ? `<span class="badge warn"><b>WARN</b></span>`
            : `<span class="badge ${lvl}">${lvl.toUpperCase()}</span>`;
          return `<div class="log-row ${lvl}"><span class="t">${esc(ev.time)}</span>${badge}<span>${esc(ev.message)}</span></div>`;
        }).join('') : '<div class="log-row"><span class="t">--:--:--</span><span class="badge">INFO</span><span>Belum ada event tercatat.</span></div>';

        drawChart(latestHistory);
      } catch (e) {
        latestState = null;
        $('pill-age').textContent = e.message;
        $('pill-age').className = 'chip solid mono';
        $('status-banner').className = 'banner warn';
        $('banner-title').textContent = 'Status tidak terkonfirmasi';
        $('banner-sub').textContent = 'Masukkan token browser yang valid dan periksa koneksi dashboard.';
        ['val-temp', 'val-hum'].forEach(id => $(id).textContent = '--');
        $('val-relay').textContent = 'Kipas: belum diketahui';
        $('fan-svg').classList.remove('spin');
        $('val-door').textContent = 'Belum diketahui';
        $('sub-door').textContent = 'Menunggu laporan perangkat terkini';
        $('sub-buzzer').textContent = 'Buzzer: belum diketahui';
        $('sub-temp').textContent = 'Belum ada data terkini';
        $('btn-fan').textContent = 'Kipas manual: belum diketahui';
        $('btn-fan').classList.remove('on');
        $('pill-mesh').textContent = 'Mesh: tidak terkonfirmasi';
        $('node-cpu').textContent = 'CPU: -- MHz';
        $('node-heap').textContent = 'Heap: -- KB';
        $('node-rssi').textContent = 'RSSI: -- dBm';
        ['temp', 'hum', 'door', 'relay'].forEach(key => renderMeter('meter-' + key, 0, 'on', key === 'temp' ? 20 : 10));
      }
    }

    window.addEventListener('resize', () => drawChart(latestHistory));
    refreshState();
    setInterval(refreshState, 1500);
  </script>
</body>
</html>
"""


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
        if age is None:
            status = "no_data"
        elif age >= STALE_SECONDS or s["mesh_online"] is False:
            status = "stale"
        elif s["sensor_ok"] is False:
            status = "sensor_fault"
        elif any(s[key] is None for key in ("mesh_online", "door", "limit", "relay", "alarm", "muted", "fan_override", "cpu_mhz", "heap", "rssi", "command_ack")):
            status = "incomplete"
        elif s["alarm"]:
            status = "alarm"
        elif s["temp"] > s["limit"] or s["door"]:
            status = "warning"
        else:
            status = "normal"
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