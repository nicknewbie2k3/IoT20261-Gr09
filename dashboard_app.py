import os
from flask import Flask, jsonify, render_template, request

import db
from controller import ControlEngine

app = Flask(__name__)
engine = ControlEngine(poll_interval=2.0)


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/state", methods=["GET"])
def api_state():
    try:
        snapshot = engine.latest_snapshot or engine.evaluate_once(force_log=False)
        unack_alerts = engine.get_cached_unack_alerts()
        return jsonify({"ok": True, "data": snapshot, "unacknowledged_alerts": unack_alerts})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/api/history", methods=["GET"])
def api_history():
    try:
        limit = request.args.get("limit", default=60, type=int)
        history = engine.get_history(limit=limit)
        return jsonify({"ok": True, "data": history})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/api/settings", methods=["GET", "POST"])
def api_settings():
    if request.method == "GET":
        try:
            return jsonify({"ok": True, "data": db.get_settings()})
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 500

    try:
        payload = request.get_json(force=True) or {}
        updated = db.update_settings(payload)
        snapshot = engine.evaluate_once(force_log=True)
        return jsonify({"ok": True, "settings": updated, "snapshot": snapshot})
    except ValueError as ve:
        return jsonify({"ok": False, "error": str(ve)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/api/logs/actions", methods=["GET"])
def api_action_logs():
    try:
        limit = request.args.get("limit", default=40, type=int)
        parameter = request.args.get("parameter", default=None, type=str)
        rows = engine.get_cached_action_logs(limit=limit, parameter=parameter)
        return jsonify({"ok": True, "data": rows})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/api/logs/alerts", methods=["GET"])
def api_alert_logs():
    try:
        limit = request.args.get("limit", default=40, type=int)
        rows = engine.get_cached_alert_logs(limit=limit)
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
        count = db.acknowledge_all_alerts()
        engine.refresh_log_caches()
        return jsonify({"ok": True, "count": count})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/api/simulator/toggle", methods=["POST"])
def api_simulator_toggle():
    return jsonify({"ok": False, "error": "Simulator is disabled; Live DB mode only."}), 403


@app.route("/api/simulator/reset", methods=["POST"])
def api_simulator_reset():
    return jsonify({"ok": False, "error": "Simulator is disabled; Live DB mode only."}), 403


def create_and_start():
    db.init_control_tables()
    engine.start()
    return app


if __name__ == "__main__":
    create_and_start()
    port = int(os.environ.get("PORT", "5000"))
    print(f"IoT Control Dashboard running at http://127.0.0.1:{port}")
    app.run(host="127.0.0.1", port=port, debug=False, use_reloader=False)
