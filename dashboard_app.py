import os
from flask import Flask, jsonify, render_template, request

import db
from controller import ControlEngine

app = Flask(__name__)
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
engine = ControlEngine(poll_interval=3.0)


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
    return app


if __name__ == "__main__":
    create_and_start()
    host = db.CONFIG["DASHBOARD_HOST"]
    port = int(os.environ.get("PORT") or db.CONFIG["DASHBOARD_PORT"])
    print(f"IoT Control Dashboard running at http://{host}:{port}")
    app.run(host=host, port=port, debug=False, use_reloader=False)
