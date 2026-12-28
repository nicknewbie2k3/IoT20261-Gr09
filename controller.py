import datetime
import statistics
import threading
import time

import db


def _clamp(val, lo, hi):
    return max(lo, min(hi, val))


def compute_median_ewma(values, window=5, alpha=0.25):
    """Apply Rolling Median(window) to reject spikes, then EWMA(alpha) to smooth burst noise."""
    clean = [float(v) for v in values if v is not None]
    if not clean:
        return None, None
    medians = []
    for i in range(len(clean)):
        start = max(0, i - window + 1)
        medians.append(statistics.median(clean[start : i + 1]))
    ewma = medians[0]
    for m in medians[1:]:
        ewma = alpha * m + (1.0 - alpha) * ewma
    return round(medians[-1], 2), round(ewma, 2)


def hysteresis_step(filtered_value, target, tolerance, prev_active):
    """Schmitt-trigger hysteresis: ON below (target - tol), OFF at/above (target + tol), hold inside deadband."""
    low_thresh = float(target) - float(tolerance)
    high_thresh = float(target) + float(tolerance)
    if filtered_value < low_thresh:
        return True
    if filtered_value >= high_thresh:
        return False
    return bool(prev_active)


def _format_duration(seconds):
    if seconds is None:
        return "unknown time"
    s = int(round(seconds))
    if s < 60:
        return f"{s}s"
    m, rem = divmod(s, 60)
    if m < 60:
        return f"{m}m {rem}s"
    h, m = divmod(m, 60)
    return f"{h}h {m}m"


def _evaluate_alert(parameter, label, unit, current, min_val, max_val):
    """Evaluate whether a sensor reading violates configured min/max limits."""
    span = max(float(max_val - min_val), 1.0)
    if current < min_val:
        deficit = min_val - current
        severity = "CRITICAL" if deficit >= 0.25 * span else "WARNING"
        return {
            "active": True,
            "parameter": parameter,
            "severity": severity,
            "direction": "LOW",
            "message": f"{label} below min ({current:.1f}{unit} < {min_val:.1f}{unit}).",
            "threshold_min": float(min_val),
            "threshold_max": float(max_val),
        }
    if current > max_val:
        excess = current - max_val
        severity = "CRITICAL" if excess >= 0.25 * span else "WARNING"
        return {
            "active": True,
            "parameter": parameter,
            "severity": severity,
            "direction": "HIGH",
            "message": f"{label} above max ({current:.1f}{unit} > {max_val:.1f}{unit}).",
            "threshold_min": float(min_val),
            "threshold_max": float(max_val),
        }
    return {
        "active": False,
        "parameter": parameter,
        "severity": "NORMAL",
        "direction": "OK",
        "message": f"{label} within safe limits.",
        "threshold_min": float(min_val),
        "threshold_max": float(max_val),
    }


def raw_to_soil_moisture_pct(raw_val, settings):
    """Convert inverted capacitive soil sensor ADC value (higher=drier, lower=wetter) to 0-100%."""
    dry_raw = float(settings.get("soil_dry_raw") or 2500)
    wet_raw = float(settings.get("soil_wet_raw") or 1050)
    span = max(dry_raw - wet_raw, 1.0)
    pct = ((dry_raw - float(raw_val)) / span) * 100.0
    return round(_clamp(pct, 0.0, 100.0), 1)


def analyze_water(current_raw, settings, history_raw=None, prev_active=False):
    if current_raw is None:
        return None
    current = float(current_raw)
    target = float(settings["water_target"])
    min_val = float(settings["water_min"])
    max_val = float(settings["water_max"])
    tol = float(settings["water_tolerance"])
    sensor_max = max(float(settings["water_sensor_max"]), 1.0)
    auto_on = bool(settings["auto_control_enabled"])

    series = list(history_raw) if history_raw else [current]
    if not series or series[-1] != current:
        series.append(current)
    median5, ewma = compute_median_ewma(series, window=5, alpha=0.25)
    filtered = ewma if ewma is not None else current

    delta = target - filtered
    current_pct = round(_clamp((current / sensor_max) * 100.0, 0.0, 100.0), 1)
    filtered_pct = round(_clamp((filtered / sensor_max) * 100.0, 0.0, 100.0), 1)
    target_pct = round(_clamp((target / sensor_max) * 100.0, 0.0, 100.0), 1)
    alert = _evaluate_alert("water_level", "Water Level", " raw", filtered, min_val, max_val)
    span = max((max_val - min_val) * 0.5, 200.0)
    est_volume_ml = round(max(0.0, delta) * 0.5, 1)

    if not auto_on:
        should_add = False
        actuator = "add_water"
        action = "HOLD"
        intensity = 0
        status = "PAUSED"
        reason = "Auto Mode paused. Add Water OFF."
    else:
        should_add = hysteresis_step(filtered, target, tol, prev_active)
        if should_add:
            intensity = int(round(_clamp((max(abs(delta), tol) / span) * 100.0, 20.0, 100.0)))
            actuator = "add_water"
            action = "INCREASE"
            status = "ADD_WATER"
            reason = (
                f"Water EWMA {filtered_pct}% (med5 {int(median5)} raw) below target {target_pct}% (±{int(tol)} raw) "
                f"— Add Water ON ({intensity}%, est. +{est_volume_ml} ml)."
            )
        elif filtered > target + tol:
            intensity = 0
            actuator = "add_water"
            action = "HOLD"
            status = "ABOVE_TARGET"
            reason = f"Water EWMA {filtered_pct}% above target {target_pct}% — Add Water OFF."
        else:
            intensity = 0
            actuator = "add_water"
            action = "HOLD"
            status = "ON_TARGET"
            reason = f"Water EWMA {filtered_pct}% on target — Add Water OFF."

    return {
        "parameter": "water_level",
        "label": "Water Level",
        "unit": "raw",
        "current": round(current, 1),
        "filtered": round(filtered, 1),
        "median5": round(median5, 1) if median5 is not None else round(current, 1),
        "current_percent": current_pct,
        "filtered_percent": filtered_pct,
        "target": round(target, 1),
        "target_percent": target_pct,
        "min": min_val,
        "max": max_val,
        "tolerance": tol,
        "delta": round(delta, 1),
        "hysteresis_active": should_add,
        "status": status,
        "actuator": actuator,
        "action": action,
        "intensity_percent": intensity,
        "alert": alert,
        "reason": reason,
    }


# Physical ADC bounds for healthy Capacitive Soil Moisture v1.2 probe on 12-bit ESP32 ADC (0-4095)
# Values <= 150 indicate shorted probe/GND; >= 3900 indicate detached/open-circuit wire.
SOIL_FAULT_MIN_RAW = 150
SOIL_FAULT_MAX_RAW = 3900


def analyze_soil_moisture(current_raw, settings, history_pct=None, prev_active=False):
    if current_raw is None:
        return None
    raw_val = float(current_raw)
    target = float(settings["soil_target"])
    min_val = float(settings["soil_min"])
    max_val = float(settings["soil_max"])
    tol = float(settings["soil_tolerance"])
    auto_on = bool(settings["auto_control_enabled"])

    # FR4: Detect physical sensor hardware fault (shorted or detached wire) and halt irrigation
    if raw_val <= SOIL_FAULT_MIN_RAW or raw_val >= SOIL_FAULT_MAX_RAW:
        fault_kind = "shorted/low" if raw_val <= SOIL_FAULT_MIN_RAW else "disconnected/open"
        fault_msg = (
            f"Soil moisture sensor fault ({int(raw_val)} raw, {fault_kind}; valid range "
            f"{SOIL_FAULT_MIN_RAW}–{SOIL_FAULT_MAX_RAW}). Automatic irrigation stopped."
        )
        return {
            "parameter": "soil_moisture",
            "label": "Dirt Moisture",
            "unit": "%",
            "current": 0.0,
            "filtered": 0.0,
            "median5": 0.0,
            "current_raw": int(round(raw_val)),
            "target": round(target, 1),
            "min": min_val,
            "max": max_val,
            "tolerance": tol,
            "delta": 0.0,
            "hysteresis_active": False,
            "sensor_fault": True,
            "status": "SENSOR_FAULT",
            "actuator": "add_water",
            "action": "HOLD",
            "intensity_percent": 0,
            "alert": {
                "active": True,
                "parameter": "soil_moisture",
                "severity": "CRITICAL",
                "direction": "FAULT",
                "message": fault_msg,
                "threshold_min": min_val,
                "threshold_max": max_val,
            },
            "reason": fault_msg,
        }

    current = raw_to_soil_moisture_pct(raw_val, settings)
    series = list(history_pct) if history_pct else [current]
    if not series or series[-1] != current:
        series.append(current)
    median5, ewma = compute_median_ewma(series, window=5, alpha=0.25)
    filtered = ewma if ewma is not None else current

    delta = target - filtered
    alert = _evaluate_alert("soil_moisture", "Dirt Moisture", "%", filtered, min_val, max_val)
    span = max((max_val - min_val) * 0.5, 15.0)

    if not auto_on:
        should_add = False
        actuator = "add_water"
        action = "HOLD"
        intensity = 0
        status = "PAUSED"
        reason = "Auto Mode paused. Add Water OFF."
    else:
        should_add = hysteresis_step(filtered, target, tol, prev_active)
        if should_add:
            intensity = int(round(_clamp((max(abs(delta), tol) / span) * 100.0, 20.0, 100.0)))
            actuator = "add_water"
            action = "INCREASE"
            status = "ADD_WATER"
            reason = (
                f"Dirt EWMA {filtered:.1f}% (med5 {median5:.1f}%, raw {int(raw_val)}) below target "
                f"{target:.0f}% (±{tol:.0f}%) — Add Water ON ({intensity}%)."
            )
        elif filtered > target + tol:
            intensity = 0
            actuator = "add_water"
            action = "HOLD"
            status = "ABOVE_TARGET"
            reason = f"Dirt EWMA {filtered:.1f}% above target {target:.0f}% — Add Water OFF."
        else:
            intensity = 0
            actuator = "add_water"
            action = "HOLD"
            status = "ON_TARGET"
            reason = f"Dirt EWMA {filtered:.1f}% on target — Add Water OFF."

    return {
        "parameter": "soil_moisture",
        "label": "Dirt Moisture",
        "unit": "%",
        "current": current,
        "filtered": round(filtered, 1),
        "median5": round(median5, 1) if median5 is not None else current,
        "current_raw": int(round(raw_val)),
        "target": round(target, 1),
        "min": min_val,
        "max": max_val,
        "tolerance": tol,
        "delta": round(delta, 1),
        "hysteresis_active": should_add,
        "sensor_fault": False,
        "status": status,
        "actuator": actuator,
        "action": action,
        "intensity_percent": intensity,
        "alert": alert,
        "reason": reason,
    }


def analyze_temperature(current_c, settings):
    if current_c is None:
        return None
    current = float(current_c)
    target = float(settings["temp_target"])
    min_val = float(settings["temp_min"])
    max_val = float(settings["temp_max"])
    tol = float(settings["temp_tolerance"])
    delta = target - current
    alert = _evaluate_alert("temperature", "Temperature", "°C", current, min_val, max_val)
    status = "ON_TARGET" if abs(delta) <= tol else ("BELOW_TARGET" if delta > 0 else "ABOVE_TARGET")

    return {
        "parameter": "temperature",
        "label": "Temperature",
        "unit": "°C",
        "current": round(current, 1),
        "target": round(target, 1),
        "min": min_val,
        "max": max_val,
        "tolerance": tol,
        "delta": round(delta, 1),
        "status": status,
        "actuator": "monitor",
        "action": "HOLD",
        "intensity_percent": 0,
        "alert": alert,
        "reason": f"Temperature {current:.1f}°C (target {target:.1f}°C).",
    }


def analyze_humidity(current_pct, settings):
    if current_pct is None:
        return None
    current = float(current_pct)
    target = float(settings["humidity_target"])
    min_val = float(settings["humidity_min"])
    max_val = float(settings["humidity_max"])
    tol = float(settings["humidity_tolerance"])
    delta = target - current
    alert = _evaluate_alert("humidity", "Humidity", "%", current, min_val, max_val)
    status = "ON_TARGET" if abs(delta) <= tol else ("BELOW_TARGET" if delta > 0 else "ABOVE_TARGET")

    return {
        "parameter": "humidity",
        "label": "Humidity",
        "unit": "%",
        "current": round(current, 1),
        "target": round(target, 1),
        "min": min_val,
        "max": max_val,
        "tolerance": tol,
        "delta": round(delta, 1),
        "status": status,
        "actuator": "monitor",
        "action": "HOLD",
        "intensity_percent": 0,
        "alert": alert,
        "reason": f"Humidity {current:.1f}% (target {target:.1f}%).",
    }


def evaluate_sensor_health(readings, settings):
    """Determine whether this ESP32's sensors are actively reporting within sensor_timeout_seconds."""
    timeout = max(5, int(settings.get("sensor_timeout_seconds") or 30))
    ages = {
        "water_level": readings.get("water_age_seconds"),
        "soil_moisture": readings.get("soil_age_seconds"),
        "temperature": readings.get("dht_age_seconds"),
        "humidity": readings.get("dht_age_seconds"),
    }
    labels = {
        "water_level": "Water Level",
        "soil_moisture": "Dirt Moisture",
        "temperature": "Temperature",
        "humidity": "Humidity",
    }

    per_sensor = {}
    inactive_list = []
    valid_ages = []
    for key, age in ages.items():
        is_inactive = age is None or age > timeout
        per_sensor[key] = {"inactive": is_inactive, "age_seconds": age}
        if age is not None:
            valid_ages.append(age)
        if is_inactive:
            inactive_list.append(labels[key])

    any_inactive = len(inactive_list) > 0
    all_inactive = len(inactive_list) == len(ages)
    freshest_age = min(valid_ages) if valid_ages else None
    stalest_age = max(valid_ages) if valid_ages else None

    if all_inactive:
        age_txt = _format_duration(freshest_age)
        msg = f"Sensors inactive — no new data for {age_txt} (timeout: {timeout}s). Display paused."
    elif any_inactive:
        age_txt = _format_duration(stalest_age)
        msg = f"Inactive: {', '.join(inactive_list)} ({age_txt} ago > {timeout}s)."
    else:
        msg = f"Active ({_format_duration(freshest_age)} ago)."

    return {
        "timeout_seconds": timeout,
        "any_inactive": any_inactive,
        "all_inactive": all_inactive,
        "display_paused": any_inactive,
        "inactive_sensors": inactive_list,
        "last_seen_age_seconds": freshest_age,
        "last_seen_text": _format_duration(freshest_age),
        "message": msg,
        "per_sensor": per_sensor,
    }


def _apply_inactive_pause(analysis, health):
    timeout = health["timeout_seconds"]
    for param, item in analysis.items():
        if not item:
            continue
        p_health = health["per_sensor"].get(param, {})
        if not p_health.get("inactive"):
            item["inactive"] = False
            continue
        age_txt = _format_duration(p_health.get("age_seconds"))
        item["inactive"] = True
        item["status"] = "INACTIVE"
        item["action"] = "HOLD"
        item["intensity_percent"] = 0
        item["reason"] = f"{item['label']} inactive ({age_txt} ago > {timeout}s). Paused."
        item["alert"] = {
            "active": False,
            "parameter": param,
            "severity": "NORMAL",
            "direction": "OK",
            "message": f"{item['label']} paused.",
            "threshold_min": item["min"],
            "threshold_max": item["max"],
        }
    return analysis


def analyze_all(readings, settings, history=None, prev_hysteresis=None):
    hist = history or {}
    prev = prev_hysteresis or {}
    water_hist = [r["water_level_raw"] for r in hist.get("water_level", []) if r.get("water_level_raw") is not None]
    soil_hist = [
        r["soil_moisture_pct"]
        if r.get("soil_moisture_pct") is not None
        else raw_to_soil_moisture_pct(r["soil_moisture_raw"], settings)
        for r in hist.get("soil_moisture", [])
        if r.get("soil_moisture_raw") is not None or r.get("soil_moisture_pct") is not None
    ]
    return {
        "water_level": analyze_water(
            readings.get("water_level_raw"),
            settings,
            history_raw=water_hist,
            prev_active=prev.get("water_level", False),
        ),
        "soil_moisture": analyze_soil_moisture(
            readings.get("soil_moisture_raw"),
            settings,
            history_pct=soil_hist,
            prev_active=prev.get("soil_moisture", False),
        ),
        "temperature": analyze_temperature(readings.get("temperature"), settings),
        "humidity": analyze_humidity(readings.get("humidity"), settings),
    }


class ControlEngine:
    """Monitors all registered ESP32 sensor sets in Layerbase independently."""

    def __init__(self, poll_interval=3.0):
        self.poll_interval = poll_interval
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread = None

        # Per-device state trackers: keyed by (device_id, param)
        self._last_action_state = {}
        self._last_alert_state = {}
        self._last_inactive_state = {}
        self._hysteresis_state = {}

        # Cached sets, per-device snapshots, histories, and logs
        self.cached_sets = []
        self.snapshots = {}
        self.histories = {}
        self.cached_action_logs = []
        self.cached_alert_logs = []
        self._settings_version = {}
        self._last_discover_at = 0.0
        self._last_reading_ts = {}
        self._snapshot_fetched_at = {}

        # Optional FR3 callback: (device_id, auto_enabled, should_pump, reason) -> None
        self.on_relay_decision = None

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self.evaluate_all(force_log=False)
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop_event.set()

    def _loop(self):
        while not self._stop_event.is_set():
            try:
                self.evaluate_all(force_log=False)
            except Exception as exc:
                print(f"[ControlEngine] Background evaluation error: {exc}")
            self._stop_event.wait(self.poll_interval)

    def refresh_log_caches(self):
        self.cached_action_logs = db.get_control_action_logs(limit=100)
        self.cached_alert_logs = db.get_alert_logs(limit=100)

    def _record_inactivity_alert(self, device_id, set_label, health):
        prev = self._last_inactive_state.get(device_id)
        if health["any_inactive"]:
            sig = (True, tuple(health["inactive_sensors"]))
            if prev != sig:
                db.insert_alert_log(
                    parameter="sensors",
                    severity="WARNING",
                    current_value=float(health["last_seen_age_seconds"] or 0.0),
                    threshold_min=0.0,
                    threshold_max=float(health["timeout_seconds"]),
                    message=f"[{set_label}] {health['message']}",
                    device_id=device_id,
                )
            self._last_inactive_state[device_id] = sig
        else:
            if prev and prev[0] is True:
                db.insert_alert_log(
                    parameter="sensors",
                    severity="RESOLVED",
                    current_value=float(health["last_seen_age_seconds"] or 0.0),
                    threshold_min=0.0,
                    threshold_max=float(health["timeout_seconds"]),
                    message=f"[{set_label}] Sensors active again — display resumed.",
                    device_id=device_id,
                )
            self._last_inactive_state[device_id] = (False, ())

    def _record_transitions(self, device_id, set_label, analysis, force_log=False):
        for param, item in analysis.items():
            if not item:
                continue

            # Only log Add Water relay transitions (water_level / soil_moisture)
            if param in ("water_level", "soil_moisture"):
                key = (device_id, param)
                action_sig = (item["actuator"], item["action"])
                prev = self._last_action_state.get(key)
                should_log = (
                    force_log
                    or prev is None
                    or prev["sig"] != action_sig
                    or abs(prev["intensity"] - item["intensity_percent"]) >= 15
                )
                if should_log:
                    db.insert_control_action_log(
                        parameter=param,
                        actuator=item["actuator"],
                        action=item["action"],
                        intensity_percent=item["intensity_percent"],
                        current_value=item["current"],
                        target_value=item["target"],
                        delta=item["delta"],
                        reason=f"[{set_label}] {item['reason']}",
                        source="live_db",
                        device_id=device_id,
                    )
                    self._last_action_state[key] = {"sig": action_sig, "intensity": item["intensity_percent"]}

            alert = item["alert"]
            akey = (device_id, param)
            curr_sig = (alert["active"], alert["severity"], alert["direction"])
            prev_sig = self._last_alert_state.get(akey)
            if alert["active"] and prev_sig != curr_sig:
                db.insert_alert_log(
                    parameter=param,
                    severity=alert["severity"],
                    current_value=item["current"],
                    threshold_min=alert["threshold_min"],
                    threshold_max=alert["threshold_max"],
                    message=f"[{set_label}] {alert['message']}",
                    device_id=device_id,
                )
            elif not alert["active"] and prev_sig and prev_sig[0] is True:
                db.insert_alert_log(
                    parameter=param,
                    severity="RESOLVED",
                    current_value=item["current"],
                    threshold_min=alert["threshold_min"],
                    threshold_max=alert["threshold_max"],
                    message=f"[{set_label}] {item['label']} back in range ({item['current']}{item['unit']}).",
                    device_id=device_id,
                )
            self._last_alert_state[akey] = curr_sig

    def evaluate_device(self, set_row, force_log=False):
        device_id = set_row["device_id"]
        set_label = set_row.get("position_name") or device_id
        with self._lock:
            start_ver = self._settings_version.get(device_id, 0)
            prev_hyst = dict(self._hysteresis_state.get(device_id, {}))
            cached_hist = self.histories.get(device_id)
            prev_ts = self._last_reading_ts.get(device_id)

        settings = db.get_settings(device_id)
        readings = db.get_latest_sensor_readings(device_id)
        fetched_mono = time.monotonic()

        curr_ts = (
            readings.get("dht_recorded_at"),
            readings.get("water_recorded_at"),
            readings.get("soil_recorded_at"),
        )
        if cached_hist is None or curr_ts != prev_ts or force_log:
            raw_hist = db.get_sensor_history(device_id=device_id, limit=60)
            soil_with_pct = [
                {
                    "soil_moisture_raw": r["soil_moisture_raw"],
                    "soil_moisture_pct": raw_to_soil_moisture_pct(r["soil_moisture_raw"], settings),
                    "recorded_at": r["recorded_at"],
                }
                for r in raw_hist.get("soil_moisture", [])
            ]
            hist_obj = {
                "mode": "live_db",
                "device_id": device_id,
                "dht11": raw_hist.get("dht11", []),
                "water_level": raw_hist.get("water_level", []),
                "soil_moisture": soil_with_pct,
            }
        else:
            hist_obj = cached_hist

        sensor_health = evaluate_sensor_health(readings, settings)
        analysis = analyze_all(readings, settings, history=hist_obj, prev_hysteresis=prev_hyst)
        _apply_inactive_pause(analysis, sensor_health)

        new_hyst = {
            "water_level": bool(
                analysis.get("water_level")
                and not analysis["water_level"].get("inactive")
                and analysis["water_level"].get("hysteresis_active")
            ),
            "soil_moisture": bool(
                analysis.get("soil_moisture")
                and not analysis["soil_moisture"].get("inactive")
                and analysis["soil_moisture"].get("hysteresis_active")
            ),
        }

        self._record_inactivity_alert(device_id, set_label, sensor_health)
        self._record_transitions(device_id, set_label, analysis, force_log=force_log)

        w_item = analysis.get("water_level")
        s_item = analysis.get("soil_moisture")
        soil_fault = bool(s_item and s_item.get("sensor_fault"))
        water_needs_add = bool(w_item and not w_item.get("inactive") and w_item.get("action") == "INCREASE")
        soil_needs_add = bool(s_item and not s_item.get("inactive") and not soil_fault and s_item.get("action") == "INCREASE")
        # FR4 safety: never auto-pump if the soil sensor is faulted or sensors are inactive
        should_pump = (
            bool(settings.get("auto_control_enabled"))
            and not sensor_health["display_paused"]
            and not soil_fault
            and (water_needs_add or soil_needs_add)
        )
        blocked_reason = "soil_sensor_fault" if soil_fault else ("sensors_inactive" if sensor_health["display_paused"] else None)
        add_water_relay = {
            "active": should_pump,
            "blocked_reason": blocked_reason,
            "intensity_percent": max(
                w_item["intensity_percent"] if water_needs_add else 0,
                s_item["intensity_percent"] if soil_needs_add else 0,
            )
            if should_pump
            else 0,
            "method": "median5_ewma_hysteresis",
        }

        snapshot = {
            "mode": "live_db",
            "device_id": device_id,
            "set_info": set_row,
            "sensor_health": sensor_health,
            "add_water_relay": add_water_relay,
            "readings": readings,
            "settings": settings,
            "analysis": analysis,
            "server_time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

        with self._lock:
            self.histories[device_id] = hist_obj
            self._last_reading_ts[device_id] = curr_ts
            self._snapshot_fetched_at[device_id] = fetched_mono
            self._hysteresis_state[device_id] = new_hyst
            # Do not overwrite a newer user settings update that landed mid-poll
            if self._settings_version.get(device_id, 0) == start_ver:
                self.snapshots[device_id] = snapshot
            elif device_id in self.snapshots:
                newer_settings = self.snapshots[device_id]["settings"]
                self.snapshots[device_id] = self._rebuild_snapshot_in_memory(
                    device_id, set_row, readings, newer_settings
                )
            else:
                self.snapshots[device_id] = snapshot
            final_snap = self.snapshots[device_id]

        # FR3: Dispatch automatic relay decision to physical MQTT handler
        if self.on_relay_decision:
            try:
                self.on_relay_decision(
                    device_id,
                    bool(final_snap["settings"].get("auto_control_enabled")),
                    bool(final_snap["add_water_relay"]["active"]),
                    final_snap["add_water_relay"].get("blocked_reason") or "auto_control",
                )
            except Exception as exc:
                print(f"[ControlEngine] Relay callback error: {exc}")
        return final_snap

    def _rebuild_snapshot_in_memory(self, device_id, set_row, readings, settings):
        hist_obj = self.histories.get(device_id)
        prev_hyst = self._hysteresis_state.get(device_id, {})
        sensor_health = evaluate_sensor_health(readings, settings)
        analysis = analyze_all(readings, settings, history=hist_obj, prev_hysteresis=prev_hyst)
        _apply_inactive_pause(analysis, sensor_health)

        w_item = analysis.get("water_level")
        s_item = analysis.get("soil_moisture")
        soil_fault = bool(s_item and s_item.get("sensor_fault"))
        water_needs_add = bool(w_item and not w_item.get("inactive") and w_item.get("action") == "INCREASE")
        soil_needs_add = bool(s_item and not s_item.get("inactive") and not soil_fault and s_item.get("action") == "INCREASE")
        should_pump = (
            bool(settings.get("auto_control_enabled"))
            and not sensor_health["display_paused"]
            and not soil_fault
            and (water_needs_add or soil_needs_add)
        )
        blocked_reason = "soil_sensor_fault" if soil_fault else ("sensors_inactive" if sensor_health["display_paused"] else None)
        self._hysteresis_state[device_id] = {
            "water_level": water_needs_add and should_pump,
            "soil_moisture": soil_needs_add and should_pump,
        }
        add_water_relay = {
            "active": should_pump,
            "blocked_reason": blocked_reason,
            "intensity_percent": max(
                w_item["intensity_percent"] if water_needs_add else 0,
                s_item["intensity_percent"] if soil_needs_add else 0,
            )
            if should_pump
            else 0,
            "method": "median5_ewma_hysteresis",
        }
        return {
            "mode": "live_db",
            "device_id": device_id,
            "set_info": set_row,
            "sensor_health": sensor_health,
            "add_water_relay": add_water_relay,
            "readings": readings,
            "settings": settings,
            "analysis": analysis,
            "server_time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

    def apply_settings_in_cache(self, device_id, updated_settings):
        """Immediately recompute analysis & relay state in memory without blocking on extra DB queries."""
        with self._lock:
            self._settings_version[device_id] = self._settings_version.get(device_id, 0) + 1
            existing = self.snapshots.get(device_id)
            set_row = (
                existing["set_info"]
                if existing
                else next((s for s in self.cached_sets if s["device_id"] == device_id), {"device_id": device_id})
            )
            readings = existing["readings"] if existing else {}
            snap = self._rebuild_snapshot_in_memory(device_id, set_row, readings, updated_settings)
            self.snapshots[device_id] = snap

        if self.on_relay_decision:
            try:
                self.on_relay_decision(
                    device_id,
                    bool(updated_settings.get("auto_control_enabled")),
                    bool(snap["add_water_relay"]["active"]),
                    snap["add_water_relay"].get("blocked_reason") or "settings_update",
                )
            except Exception as exc:
                print(f"[ControlEngine] Relay callback error: {exc}")
        return snap

    def _with_live_ages(self, device_id, snap):
        """Advance cached DB reading ages by local monotonic elapsed time so timeout triggers on the exact second."""
        if not snap:
            return snap
        fetched_at = self._snapshot_fetched_at.get(device_id)
        if fetched_at is None:
            return snap
        elapsed = max(0.0, time.monotonic() - fetched_at)
        if elapsed < 1.0:
            return snap
        base_readings = snap.get("readings") or {}
        live_readings = dict(base_readings)
        for k in ("dht_age_seconds", "water_age_seconds", "soil_age_seconds"):
            if live_readings.get(k) is not None:
                live_readings[k] = round(float(live_readings[k]) + elapsed, 1)
        return self._rebuild_snapshot_in_memory(device_id, snap["set_info"], live_readings, snap["settings"])

    def evaluate_all(self, force_log=False):
        now = time.monotonic()
        if force_log or (now - self._last_discover_at >= 30.0):
            db.discover_new_devices()
            self._last_discover_at = now
        sets = db.list_sensor_sets()
        with self._lock:
            self.cached_sets = sets
        for s in sets:
            self.evaluate_device(s, force_log=force_log)
        self.refresh_log_caches()

    def update_set_in_cache(self, updated_set):
        """Update cached set position in memory immediately without re-querying sensor tables."""
        if not updated_set:
            return
        dev_id = updated_set["device_id"]
        with self._lock:
            replaced = False
            for idx, s in enumerate(self.cached_sets):
                if s["device_id"] == dev_id:
                    self.cached_sets[idx] = updated_set
                    replaced = True
                    break
            if not replaced:
                self.cached_sets.append(updated_set)
            if dev_id in self.snapshots:
                self.snapshots[dev_id]["set_info"] = updated_set

    def evaluate_single(self, device_id, force_log=True):
        with self._lock:
            sets = db.list_sensor_sets()
            self.cached_sets = sets
            match = next((s for s in sets if s["device_id"] == device_id), None)
            if not match:
                match = db.register_device(device_id)
                self.cached_sets = db.list_sensor_sets()
            snap = self.evaluate_device(match, force_log=force_log)
            self.refresh_log_caches()
            return snap

    def resolve_device_id(self, requested_id=None):
        sets = self.cached_sets or db.list_sensor_sets()
        if requested_id:
            # Allow passing either device_id or position_name (e.g. '0a')
            for s in sets:
                if s["device_id"] == requested_id or s.get("position_name") == requested_id:
                    return s["device_id"]
        if sets:
            return sets[0]["device_id"]
        return db.DEFAULT_DEVICE_ID

    def get_sets_overview(self):
        with self._lock:
            out = []
            for s in self.cached_sets:
                dev_id = s["device_id"]
                snap = self._with_live_ages(dev_id, self.snapshots.get(dev_id))
                summary = {
                    "device_id": dev_id,
                    "grid_row": s.get("grid_row"),
                    "grid_col": s.get("grid_col"),
                    "position_name": s.get("position_name"),
                    "assigned": s.get("position_name") is not None,
                    "created_at": s.get("created_at"),
                }
                if snap:
                    an = snap["analysis"]
                    is_inactive = bool(snap["sensor_health"]["display_paused"])
                    has_warning = (not is_inactive) and any(
                        bool(an.get(k) and an[k].get("alert") and an[k]["alert"].get("active"))
                        for k in ("temperature", "humidity", "soil_moisture", "water_level")
                    )
                    summary["inactive"] = is_inactive
                    summary["has_warning"] = has_warning
                    summary["grid_state"] = "inactive" if is_inactive else ("warning" if has_warning else "normal")
                    summary["last_seen_text"] = snap["sensor_health"]["last_seen_text"]
                    summary["add_water_active"] = snap["add_water_relay"]["active"]
                    summary["temperature"] = an["temperature"]["current"] if an.get("temperature") else None
                    summary["humidity"] = an["humidity"]["current"] if an.get("humidity") else None
                    summary["soil_moisture"] = an["soil_moisture"]["current"] if an.get("soil_moisture") else None
                    summary["water_level_pct"] = an["water_level"]["current_percent"] if an.get("water_level") else None
                out.append(summary)
            return out

    def get_snapshot(self, requested_id=None):
        dev_id = self.resolve_device_id(requested_id)
        with self._lock:
            snap = self._with_live_ages(dev_id, self.snapshots.get(dev_id))
        if snap is None:
            snap = self.evaluate_single(dev_id, force_log=False)
        return snap

    def get_history(self, requested_id=None, limit=60):
        dev_id = self.resolve_device_id(requested_id)
        hist = self.histories.get(dev_id)
        if not hist:
            self.evaluate_single(dev_id, force_log=False)
            hist = self.histories.get(dev_id, {"mode": "live_db", "dht11": [], "water_level": [], "soil_moisture": []})
        return {
            "mode": "live_db",
            "device_id": dev_id,
            "dht11": list(hist.get("dht11", [])[-limit:]),
            "water_level": list(hist.get("water_level", [])[-limit:]),
            "soil_moisture": list(hist.get("soil_moisture", [])[-limit:]),
        }

    def get_cached_action_logs(self, limit=40, parameter=None, device_id=None):
        rows = self.cached_action_logs
        if device_id:
            dev_id = self.resolve_device_id(device_id)
            rows = [r for r in rows if r.get("device_id") == dev_id]
        if parameter and parameter in ("water_level", "soil_moisture", "temperature", "humidity"):
            rows = [r for r in rows if r.get("parameter") == parameter]
        return rows[:limit]

    def get_cached_alert_logs(self, limit=40, device_id=None):
        rows = self.cached_alert_logs
        if device_id:
            dev_id = self.resolve_device_id(device_id)
            rows = [r for r in rows if r.get("device_id") == dev_id]
        return rows[:limit]

    def get_cached_unack_alerts(self, device_id=None):
        rows = self.cached_alert_logs
        if device_id:
            dev_id = self.resolve_device_id(device_id)
            rows = [r for r in rows if r.get("device_id") == dev_id]
        return [a for a in rows if not a.get("acknowledged")][:20]
