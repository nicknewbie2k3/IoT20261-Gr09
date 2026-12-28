import math
import os
import re
import threading
import time
import paho.mqtt.client as mqtt
from flask import Flask, jsonify, render_template, request

import db
from controller import ControlEngine

app = Flask(__name__)
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
engine = ControlEngine(poll_interval=3.0)

RELAY_STATUS_WILDCARD = "lab/group9/devices/+/relay/status"
AUTO_PUMP_COOLDOWN_SEC = 15.0  # Soak interval between 10s hardware pump bursts
relay_client = mqtt.Client()
relay_lock = threading.Lock()
# Per-device relay state: device_id -> {status, seen, auto_owned, last_auto_stop, last_auto_event}
relay_states = {}


def _relay_set_topic(relay_dev_id):
    return f"lab/group9/devices/{relay_dev_id}/relay/set"


def _resolve_relay_key(device_id):
    """Find matching relay entry for device_id (falls back to legacy 'esp32s3' for 'default')."""
    if device_id in relay_states:
        return device_id
    if device_id == db.DEFAULT_DEVICE_ID and "esp32s3" in relay_states:
        return "esp32s3"
    return device_id


def relay_connect(client, userdata, flags, rc, *args):
    if rc == 0:
        client.subscribe(RELAY_STATUS_WILDCARD)


def relay_disconnect(client, userdata, *args):
    with relay_lock:
        for entry in relay_states.values():
            entry["status"] = None
            entry["auto_owned"] = False


def relay_receive(client, userdata, msg):
    import json
    try:
        parts = msg.topic.strip("/").split("/")
        if len(parts) < 5 or parts[-2] != "relay" or parts[-1] != "status":
            return
        dev_id = parts[-3].strip()
        data = json.loads(msg.payload)
        if data.get("state") not in ("ON", "OFF") or not re.fullmatch(r"[0-9a-f]{8}", data.get("session", "")):
            return
        now = time.monotonic()
        with relay_lock:
            entry = relay_states.setdefault(
                dev_id,
                {"status": None, "seen": 0.0, "auto_owned": False, "last_auto_stop": 0.0, "last_auto_event": None},
            )
            prev_state = entry["status"].get("state") if entry["status"] else None
            entry["status"] = data
            entry["seen"] = now
            # If ESP32's 10s safety timer turned an auto-started pump OFF, start soak cooldown
            if prev_state == "ON" and data["state"] == "OFF" and entry["auto_owned"]:
                entry["auto_owned"] = False
                entry["last_auto_stop"] = now
    except (ValueError, TypeError, AttributeError):
        pass


def handle_auto_relay_decision(device_id, auto_enabled, should_pump, reason):
    """FR3 + FR4: Automatically drive each ESP32's own pump relay with 15s soak cooldown & fault shutoff."""
    now = time.monotonic()
    with relay_lock:
        if not relay_client.is_connected():
            return
        rkey = _resolve_relay_key(device_id)
        entry = relay_states.get(rkey)
        if not entry or not entry["status"] or now - entry["seen"] >= 10:
            return
        curr_state = entry["status"]["state"]
        session = entry["status"]["session"]
        topic = _relay_set_topic(rkey)

        if not auto_enabled:
            if entry["auto_owned"] and curr_state == "ON":
                relay_client.publish(topic, "OFF:" + session, qos=0, retain=False)
                entry["auto_owned"] = False
                entry["last_auto_stop"] = now
                entry["last_auto_event"] = "Auto OFF -> pump stopped"
            return

        if should_pump:
            if curr_state == "OFF":
                if now - entry["last_auto_stop"] >= AUTO_PUMP_COOLDOWN_SEC:
                    res = relay_client.publish(topic, "ON:" + session, qos=0, retain=False)
                    if res.rc == mqtt.MQTT_ERR_SUCCESS:
                        entry["auto_owned"] = True
                        entry["last_auto_event"] = "Auto pump ON (10s max burst)"
        else:
            if curr_state == "ON" and (entry["auto_owned"] or reason in ("soil_sensor_fault", "sensors_inactive")):
                res = relay_client.publish(topic, "OFF:" + session, qos=0, retain=False)
                if res.rc == mqtt.MQTT_ERR_SUCCESS:
                    entry["auto_owned"] = False
                    entry["last_auto_stop"] = now
                    entry["last_auto_event"] = f"Auto pump OFF ({reason})"


relay_client.on_connect = relay_connect
relay_client.on_disconnect = relay_disconnect
relay_client.on_message = relay_receive
engine.on_relay_decision = handle_auto_relay_decision


@app.route("/api/relay", methods=["GET", "POST"])
def api_relay():
    now = time.monotonic()
    req_dev = request.args.get("device_id")
    if request.method == "POST":
        if not request.is_json:
            return jsonify({"error": "JSON required"}), 400
        body = request.get_json(silent=True) or {}
        req_dev = body.get("device_id") or req_dev
    else:
        body = {}

    dev_id = engine.resolve_device_id(req_dev)
    with relay_lock:
        rkey = _resolve_relay_key(dev_id)
        entry = relay_states.get(rkey)
        status = dict(entry["status"]) if entry and entry["status"] and now - entry["seen"] < 10 else None
        cooldown_rem = (
            max(0, int(round(AUTO_PUMP_COOLDOWN_SEC - (now - entry["last_auto_stop"]))))
            if entry and entry["last_auto_stop"]
            else 0
        )
        auto_owned = bool(entry["auto_owned"]) if entry else False
        auto_evt = entry["last_auto_event"] if entry else None

    if request.method == "GET":
        return jsonify(
            {
                "device_id": dev_id,
                "connected": relay_client.is_connected(),
                "state": status["state"] if status else None,
                "auto_active": auto_owned,
                "cooldown_seconds": cooldown_rem,
                "last_auto_event": auto_evt,
            }
        )

    command = body.get("state")
    if command not in ("ON", "OFF"):
        return jsonify({"error": "Invalid state"}), 400
    if not relay_client.is_connected() or not status:
        return jsonify({"error": "Chưa nhận phản hồi từ ESP32"}), 503
    result = relay_client.publish(_relay_set_topic(rkey), command + ":" + status["session"], qos=0, retain=False)
    if result.rc != mqtt.MQTT_ERR_SUCCESS:
        return jsonify({"error": "MQTT publish failed"}), 503
    with relay_lock:
        if entry:
            entry["auto_owned"] = False
            if command == "OFF":
                entry["last_auto_stop"] = time.monotonic()
    return jsonify({"ok": True})


@app.route("/")
def index():
    return render_template("index.html")


def _require_json_body():
    """Require strict application/json Content-Type to prevent simple cross-origin text/plain CSRF."""
    if not request.is_json:
        raise ValueError("Request Content-Type must be application/json.")
    return request.get_json(silent=True) or {}


@app.route("/api/sets", methods=["GET"])
def api_sets():
    try:
        sets = engine.get_sets_overview()
        unassigned = [s for s in sets if not s.get("assigned")]
        return jsonify({"ok": True, "sets": sets, "unassigned": unassigned})
    except Exception as exc:
        app.logger.exception("Error in /api/sets: %s", exc)
        return jsonify({"ok": False, "error": "Internal server error."}), 500


@app.route("/api/sets/assign", methods=["POST"])
def api_assign_set():
    try:
        payload = _require_json_body()
        device_id = payload.get("device_id")
        grid_row = payload.get("grid_row")
        grid_col = payload.get("grid_col")
        updated = db.assign_set_position(device_id, grid_row, grid_col)
        engine.update_set_in_cache(updated)
        sets = engine.get_sets_overview()
        return jsonify({"ok": True, "set": updated, "sets": sets})
    except ValueError as ve:
        return jsonify({"ok": False, "error": str(ve)}), 400
    except Exception as exc:
        app.logger.exception("Error in /api/sets/assign: %s", exc)
        return jsonify({"ok": False, "error": "Internal server error."}), 500


@app.route("/api/sets/unassign", methods=["POST"])
def api_unassign_set():
    try:
        payload = _require_json_body()
        device_id = payload.get("device_id")
        updated = db.unassign_set_position(device_id)
        engine.update_set_in_cache(updated)
        return jsonify({"ok": True, "set": updated, "sets": engine.get_sets_overview()})
    except ValueError as ve:
        return jsonify({"ok": False, "error": str(ve)}), 400
    except Exception as exc:
        app.logger.exception("Error in /api/sets/unassign: %s", exc)
        return jsonify({"ok": False, "error": "Internal server error."}), 500


@app.route("/api/state", methods=["GET"])
def api_state():
    try:
        req_dev = request.args.get("device_id")
        snapshot = engine.get_snapshot(req_dev)
        unack_alerts = engine.get_cached_unack_alerts(device_id=snapshot["device_id"])
        sets = engine.get_sets_overview()
        unassigned = [s for s in sets if not s.get("assigned")]
        return jsonify(
            {
                "ok": True,
                "data": snapshot,
                "unacknowledged_alerts": unack_alerts,
                "sets": sets,
                "unassigned": unassigned,
            }
        )
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/api/history", methods=["GET"])
def api_history():
    try:
        req_dev = request.args.get("device_id")
        limit = request.args.get("limit", default=60, type=int)
        history = engine.get_history(requested_id=req_dev, limit=limit)
        return jsonify({"ok": True, "data": history})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/api/settings", methods=["GET", "POST"])
def api_settings():
    req_dev = request.args.get("device_id")
    if request.method == "GET":
        try:
            dev_id = engine.resolve_device_id(req_dev)
            return jsonify({"ok": True, "data": db.get_settings(dev_id)})
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 500

    try:
        payload = _require_json_body()
        dev_id = engine.resolve_device_id(payload.get("device_id") or req_dev)
        updated = db.update_settings(payload, device_id=dev_id)
        snapshot = engine.apply_settings_in_cache(dev_id, updated)
        return jsonify({"ok": True, "settings": updated, "snapshot": snapshot})
    except ValueError as ve:
        return jsonify({"ok": False, "error": str(ve)}), 400
    except Exception as exc:
        app.logger.exception("Error in /api/settings: %s", exc)
        return jsonify({"ok": False, "error": "Internal server error."}), 500


PRESET_FIELDS = {
    f"{sensor}_{field}"
    for sensor in ("temp", "humidity", "soil", "water")
    for field in ("target", "min", "max", "tolerance")
}


def validate_preset(values):
    if not isinstance(values, dict) or set(values) != PRESET_FIELDS:
        raise ValueError("Expected only targets, limits and tolerances for all four sensors.")
    for key, value in values.items():
        if type(value) not in (int, float) or abs(value) > 1e308 or not math.isfinite(value):
            raise ValueError(f"Invalid number for {key}.")
        if key.endswith("_tolerance") and value < 0:
            raise ValueError(f"{key} cannot be negative.")
        if not key.startswith("temp_") and not 0 <= value <= 100:
            raise ValueError(f"{key} must be between 0 and 100%.")
        if key.startswith("soil_") and not float(value).is_integer():
            raise ValueError(f"{key} must be a whole percentage.")
    for sensor in ("temp", "humidity", "soil", "water"):
        if values[f"{sensor}_min"] >= values[f"{sensor}_max"]:
            raise ValueError(f"{sensor} minimum must be below maximum.")
    if not 15 <= values["temp_target"] <= 40 or not 20 <= values["humidity_target"] <= 95:
        raise ValueError("Targets must fit the control sliders (15–40 °C and 20–95% humidity).")
    return values


def capture_preset(settings):
    scale = settings["water_sensor_max"]
    return validate_preset({
        key: round(settings[key] * 100 / scale, 8) if key.startswith("water_") else settings[key]
        for key in PRESET_FIELDS
    })


def preset_for_device(values, scale):
    return {
        key: math.floor(value * scale / 100 + 0.5) if key.startswith("water_") else value
        for key, value in validate_preset(values).items()
    }


@app.get("/api/presets")
def api_presets():
    return jsonify(ok=True, data=db.list_presets())


@app.post("/api/presets")
@app.put("/api/presets/<int:preset_id>")
@app.delete("/api/presets/<int:preset_id>")
@app.post("/api/presets/<int:preset_id>/apply")
def api_change_preset(preset_id=None):
    missing = (jsonify(ok=False, error="Preset no longer exists."), 404)
    try:
        if request.method == "DELETE":
            return jsonify(ok=True) if db.delete_preset(preset_id) else missing

        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise ValueError("Expected a JSON object.")
        if preset_id is not None:
            preset = db.get_preset(preset_id)
            if not preset:
                return missing
            if "preview" in body and preset["settings"] != body["preview"]:
                return jsonify(ok=False, error="Preset changed. Reopen Presets to review it."), 409
        name = body.get("name")
        if preset_id is None:
            if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100 or "\x00" in name:
                raise ValueError("Enter a preset name of 1–100 characters.")
            name = name.strip()

        if preset_id is None and "settings" in body:
            values = validate_preset(body["settings"])
        else:
            device_id = body.get("device_id")
            if not any(s["device_id"] == device_id for s in db.list_sensor_sets()):
                raise ValueError("Select an existing device.")
            settings = db.get_settings(device_id)
            if preset_id is not None and request.method == "POST":
                changes = preset_for_device(preset["settings"], settings["water_sensor_max"])
                updated = db.update_settings(changes, device_id=device_id)
                snapshot = engine.apply_settings_in_cache(device_id, updated)
                return jsonify(ok=True, snapshot=snapshot)
            values = capture_preset(settings)

        saved = db.save_preset(name, values, preset_id)
        if saved:
            return jsonify(ok=True, data=saved), 201 if preset_id is None else 200
        if preset_id is None:
            return jsonify(ok=False, error="Name already exists. Choose a different name."), 409
        return missing
    except ValueError as exc:
        return jsonify(ok=False, error=str(exc)), 400


@app.route("/api/logs/actions", methods=["GET"])
def api_action_logs():
    try:
        limit = request.args.get("limit", default=40, type=int)
        parameter = request.args.get("parameter", default=None, type=str)
        req_dev = request.args.get("device_id", default=None, type=str)
        rows = engine.get_cached_action_logs(limit=limit, parameter=parameter, device_id=req_dev)
        return jsonify({"ok": True, "data": rows})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/api/logs/alerts", methods=["GET"])
def api_alert_logs():
    try:
        limit = request.args.get("limit", default=40, type=int)
        req_dev = request.args.get("device_id", default=None, type=str)
        rows = engine.get_cached_alert_logs(limit=limit, device_id=req_dev)
        return jsonify({"ok": True, "data": rows})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/api/alerts/<int:alert_id>/ack", methods=["POST"])
def api_ack_alert(alert_id):
    try:
        updated = db.acknowledge_alert(alert_id)
        engine.refresh_log_caches()
        return jsonify({"ok": True, "acknowledged": updated})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/api/alerts/ack-all", methods=["POST"])
def api_ack_all_alerts():
    try:
        payload = request.get_json(silent=True) or {}
        req_dev = payload.get("device_id") or request.args.get("device_id")
        dev_id = engine.resolve_device_id(req_dev) if req_dev else None
        count = db.acknowledge_all_alerts(device_id=dev_id)
        engine.refresh_log_caches()
        return jsonify({"ok": True, "count": count})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


def create_and_start():
    db.init_control_tables()
    engine.start()
    if db.CONFIG["MQTT_USERNAME"]:
        relay_client.username_pw_set(db.CONFIG["MQTT_USERNAME"], db.CONFIG["MQTT_PASSWORD"] or None)
    relay_client.connect_async(db.CONFIG["MQTT_BROKER"], db.CONFIG["MQTT_PORT"], 60)
    relay_client.loop_start()
    return app


if __name__ == "__main__":
    create_and_start()
    host = db.CONFIG["DASHBOARD_HOST"]
    port = int(os.environ.get("PORT") or db.CONFIG["DASHBOARD_PORT"])
    print(f"IoT Control Dashboard running at http://{host}:{port}")
    app.run(host=host, port=port, debug=False, use_reloader=False)
