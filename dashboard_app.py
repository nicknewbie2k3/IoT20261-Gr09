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

RELAY_SET = "lab/group9/devices/esp32s3/relay/set"
RELAY_STATUS = "lab/group9/devices/esp32s3/relay/status"
relay_client = mqtt.Client()
relay_lock = threading.Lock()
relay_status = None
relay_seen = 0.0

def relay_connect(client, userdata, flags, rc, *args):
    if rc == 0:
        client.subscribe(RELAY_STATUS)

def relay_disconnect(client, userdata, *args):
    global relay_status
    with relay_lock:
        relay_status = None

def relay_receive(client, userdata, msg):
    global relay_status, relay_seen
    import json
    try:
        data = json.loads(msg.payload)
        if data.get("state") not in ("ON", "OFF") or not re.fullmatch(r"[0-9a-f]{8}", data.get("session", "")):
            return
        with relay_lock:
            relay_status = data
            relay_seen = time.monotonic()
    except (ValueError, TypeError, AttributeError):
        pass

relay_client.on_connect = relay_connect
relay_client.on_disconnect = relay_disconnect
relay_client.on_message = relay_receive

@app.route("/api/relay", methods=["GET", "POST"])
def api_relay():
    with relay_lock:
        status = dict(relay_status) if relay_status and time.monotonic() - relay_seen < 10 else None
    if request.method == "GET":
        return jsonify({"connected": relay_client.is_connected(), "state": status["state"] if status else None})
    if not request.is_json:
        return jsonify({"error": "JSON required"}), 400
    command = (request.get_json(silent=True) or {}).get("state")
    if command not in ("ON", "OFF"):
        return jsonify({"error": "Invalid state"}), 400
    if not relay_client.is_connected() or not status:
        return jsonify({"error": "Chưa nhận phản hồi từ ESP32"}), 503
    result = relay_client.publish(RELAY_SET, command + ":" + status["session"], qos=0, retain=False)
    if result.rc != mqtt.MQTT_ERR_SUCCESS:
        return jsonify({"error": "MQTT publish failed"}), 503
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
