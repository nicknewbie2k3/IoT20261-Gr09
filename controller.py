import datetime
import threading
import time

import db


def _clamp(val, lo, hi):
    return max(lo, min(hi, val))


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


def evaluate_sensor_health(readings, settings, sim_enabled=False):
    """Determine whether sensors are actively reporting within sensor_timeout_seconds."""
    timeout = max(5, int(settings.get("sensor_timeout_seconds") or 30))

    if sim_enabled:
        return {
            "timeout_seconds": timeout,
            "any_inactive": False,
            "all_inactive": False,
            "display_paused": False,
            "inactive_sensors": [],
            "last_seen_age_seconds": 0.0,
            "last_seen_text": "live (simulator)",
            "message": "Simulator active.",
            "per_sensor": {
                "water_level": {"inactive": False, "age_seconds": 0.0},
                "soil_moisture": {"inactive": False, "age_seconds": 0.0},
                "temperature": {"inactive": False, "age_seconds": 0.0},
                "humidity": {"inactive": False, "age_seconds": 0.0},
            },
        }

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
        msg = (
            f"Sensors are inactive — no new database data for {age_txt} "
            f"(timeout: {timeout}s). Display and auto-control paused."
        )
    elif any_inactive:
        age_txt = _format_duration(stalest_age)
        msg = (
            f"Inactive sensor(s): {', '.join(inactive_list)} — no new data for {age_txt} "
            f"(timeout: {timeout}s). Affected displays paused."
        )
    else:
        msg = f"All sensors active (last reading {_format_duration(freshest_age)} ago)."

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
    """Freeze simulated actuators and mark affected parameters INACTIVE when sensor data goes stale."""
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
        for act in item.get("actuators", {}).values():
            act["active"] = False
            act["power"] = 0
        item["reason"] = (
            f"{item['label']} sensor is inactive (last database update {age_txt} ago > {timeout}s timeout). "
            f"Display & simulated actuator paused."
        )
        # Suppress stale threshold alerts while inactive
        item["alert"] = {
            "active": False,
            "parameter": param,
            "severity": "NORMAL",
            "direction": "OK",
            "message": f"{item['label']} paused (sensor inactive).",
            "threshold_min": item["min"],
            "threshold_max": item["max"],
        }
    return analysis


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
            "message": f"{label} is below minimum limit ({current:.1f}{unit} < {min_val:.1f}{unit}).",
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
            "message": f"{label} exceeds maximum limit ({current:.1f}{unit} > {max_val:.1f}{unit}).",
            "threshold_min": float(min_val),
            "threshold_max": float(max_val),
        }
    return {
        "active": False,
        "parameter": parameter,
        "severity": "NORMAL",
        "direction": "OK",
        "message": f"{label} is within safe limits ({min_val:.1f}–{max_val:.1f}{unit}).",
        "threshold_min": float(min_val),
        "threshold_max": float(max_val),
    }


def analyze_water(current_raw, settings):
    if current_raw is None:
        return None
    current = float(current_raw)
    target = float(settings["water_target"])
    min_val = float(settings["water_min"])
    max_val = float(settings["water_max"])
    tol = float(settings["water_tolerance"])
    sensor_max = max(float(settings["water_sensor_max"]), 1.0)
    auto_on = bool(settings["auto_control_enabled"])

    delta = target - current
    current_pct = round(_clamp((current / sensor_max) * 100.0, 0.0, 100.0), 1)
    target_pct = round(_clamp((target / sensor_max) * 100.0, 0.0, 100.0), 1)
    alert = _evaluate_alert("water_level", "Water Level", " raw", current, min_val, max_val)

    # Proportional gain band based on safe span
    span = max((max_val - min_val) * 0.5, 200.0)
    # Assume 100 raw ADC units ≈ 50 ml of water in a lab reservoir
    ml_per_raw = 0.5
    est_volume_ml = round(abs(delta) * ml_per_raw, 1)

    if not auto_on:
        actuator = "water_pump"
        action = "HOLD"
        intensity = 0
        flow_ml_min = 0.0
        eta_sec = None
        status = "PAUSED"
        reason = "Auto-control is paused. Simulated Water Pump and Drain Valve are idle."
    elif delta > tol:
        intensity = int(round(_clamp((abs(delta) / span) * 100.0, 20.0, 100.0)))
        flow_ml_min = round(intensity * 3.0, 1)  # Up to 300 ml/min simulated pump
        eta_sec = int(round((est_volume_ml / max(flow_ml_min, 1.0)) * 60.0))
        actuator = "water_pump"
        action = "INCREASE"
        status = "PUMPING"
        reason = (
            f"Water level ({int(current)} raw / {current_pct}%) is {int(abs(delta))} raw below target "
            f"({int(target)} raw / {target_pct}%). Activating simulated Water Pump at {intensity}% "
            f"(~{flow_ml_min} ml/min, est. +{est_volume_ml} ml, ETA ~{eta_sec}s)."
        )
    elif delta < -tol:
        intensity = int(round(_clamp((abs(delta) / span) * 100.0, 20.0, 100.0)))
        flow_ml_min = round(intensity * 2.5, 1)  # Up to 250 ml/min simulated drain
        eta_sec = int(round((est_volume_ml / max(flow_ml_min, 1.0)) * 60.0))
        actuator = "drain_valve"
        action = "DECREASE"
        status = "DRAINING"
        reason = (
            f"Water level ({int(current)} raw / {current_pct}%) is {int(abs(delta))} raw above target "
            f"({int(target)} raw / {target_pct}%). Opening simulated Drain Valve at {intensity}% "
            f"(~{flow_ml_min} ml/min, est. -{est_volume_ml} ml, ETA ~{eta_sec}s)."
        )
    else:
        actuator = "water_pump"
        action = "HOLD"
        intensity = 0
        flow_ml_min = 0.0
        eta_sec = 0
        status = "ON_TARGET"
        reason = (
            f"Water level ({int(current)} raw / {current_pct}%) is within ±{int(tol)} raw of target "
            f"({int(target)} raw). Pump & Drain Valve OFF."
        )

    return {
        "parameter": "water_level",
        "label": "Water Level",
        "unit": "raw",
        "current": round(current, 1),
        "current_percent": current_pct,
        "target": round(target, 1),
        "target_percent": target_pct,
        "min": min_val,
        "max": max_val,
        "tolerance": tol,
        "delta": round(delta, 1),
        "status": status,
        "actuator": actuator,
        "action": action,
        "intensity_percent": intensity,
        "metrics": {
            "flow_rate_ml_min": flow_ml_min,
            "estimated_volume_ml": est_volume_ml,
            "eta_seconds": eta_sec,
        },
        "actuators": {
            "water_pump": {"active": action == "INCREASE", "power": intensity if action == "INCREASE" else 0},
            "drain_valve": {"active": action == "DECREASE", "power": intensity if action == "DECREASE" else 0},
        },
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
    auto_on = bool(settings["auto_control_enabled"])

    delta = target - current
    alert = _evaluate_alert("temperature", "Temperature", "°C", current, min_val, max_val)
    span = max((max_val - min_val) * 0.5, 3.0)

    if not auto_on:
        actuator = "cooling_fan"
        action = "HOLD"
        intensity = 0
        rpm = 0
        eta_sec = None
        status = "PAUSED"
        reason = "Auto-control is paused. Simulated Cooling Fan and Heater are idle."
    elif delta < -tol:
        # Too hot -> cool down
        intensity = int(round(_clamp((abs(delta) / span) * 100.0, 20.0, 100.0)))
        rpm = int(round(600 + intensity * 24))
        rate_c_per_min = max(0.3, intensity * 0.04)  # Up to 4°C/min simulated cooling
        eta_sec = int(round((abs(delta) / rate_c_per_min) * 60.0))
        actuator = "cooling_fan"
        action = "DECREASE"
        status = "COOLING"
        reason = (
            f"Temperature ({current:.1f}°C) is {abs(delta):.1f}°C above target ({target:.1f}°C). "
            f"Running simulated Cooling Fan at {intensity}% ({rpm} RPM, ETA ~{eta_sec}s)."
        )
    elif delta > tol:
        # Too cold -> heat up
        intensity = int(round(_clamp((abs(delta) / span) * 100.0, 20.0, 100.0)))
        rpm = 0
        rate_c_per_min = max(0.3, intensity * 0.035)
        eta_sec = int(round((abs(delta) / rate_c_per_min) * 60.0))
        actuator = "heater"
        action = "INCREASE"
        status = "HEATING"
        reason = (
            f"Temperature ({current:.1f}°C) is {abs(delta):.1f}°C below target ({target:.1f}°C). "
            f"Activating simulated Heater at {intensity}% duty (ETA ~{eta_sec}s)."
        )
    else:
        actuator = "cooling_fan"
        action = "HOLD"
        intensity = 0
        rpm = 0
        eta_sec = 0
        status = "ON_TARGET"
        reason = (
            f"Temperature ({current:.1f}°C) is within ±{tol:.1f}°C of target ({target:.1f}°C). "
            f"Cooling Fan & Heater OFF."
        )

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
        "actuator": actuator,
        "action": action,
        "intensity_percent": intensity,
        "metrics": {
            "fan_rpm": rpm,
            "eta_seconds": eta_sec,
        },
        "actuators": {
            "cooling_fan": {"active": action == "DECREASE", "power": intensity if action == "DECREASE" else 0},
            "heater": {"active": action == "INCREASE", "power": intensity if action == "INCREASE" else 0},
        },
        "alert": alert,
        "reason": reason,
    }


def analyze_humidity(current_pct, settings):
    if current_pct is None:
        return None
    current = float(current_pct)
    target = float(settings["humidity_target"])
    min_val = float(settings["humidity_min"])
    max_val = float(settings["humidity_max"])
    tol = float(settings["humidity_tolerance"])
    auto_on = bool(settings["auto_control_enabled"])

    delta = target - current
    alert = _evaluate_alert("humidity", "Humidity", "%", current, min_val, max_val)
    span = max((max_val - min_val) * 0.5, 10.0)

    if not auto_on:
        actuator = "humidifier"
        action = "HOLD"
        intensity = 0
        eta_sec = None
        status = "PAUSED"
        reason = "Auto-control is paused. Simulated Mist Humidifier and Dehumidifier are idle."
    elif delta > tol:
        intensity = int(round(_clamp((abs(delta) / span) * 100.0, 20.0, 100.0)))
        rate_pct_min = max(1.0, intensity * 0.12)
        eta_sec = int(round((abs(delta) / rate_pct_min) * 60.0))
        actuator = "humidifier"
        action = "INCREASE"
        status = "HUMIDIFYING"
        reason = (
            f"Humidity ({current:.1f}%) is {abs(delta):.1f}% below target ({target:.1f}%). "
            f"Running simulated Mist Humidifier at {intensity}% output (ETA ~{eta_sec}s)."
        )
    elif delta < -tol:
        intensity = int(round(_clamp((abs(delta) / span) * 100.0, 20.0, 100.0)))
        rate_pct_min = max(1.0, intensity * 0.12)
        eta_sec = int(round((abs(delta) / rate_pct_min) * 60.0))
        actuator = "dehumidifier"
        action = "DECREASE"
        status = "DEHUMIDIFYING"
        reason = (
            f"Humidity ({current:.1f}%) is {abs(delta):.1f}% above target ({target:.1f}%). "
            f"Running simulated Dehumidifier/Ventilation at {intensity}% (ETA ~{eta_sec}s)."
        )
    else:
        actuator = "humidifier"
        action = "HOLD"
        intensity = 0
        eta_sec = 0
        status = "ON_TARGET"
        reason = (
            f"Humidity ({current:.1f}%) is within ±{tol:.1f}% of target ({target:.1f}%). "
            f"Humidifier & Dehumidifier OFF."
        )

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
        "actuator": actuator,
        "action": action,
        "intensity_percent": intensity,
        "metrics": {
            "eta_seconds": eta_sec,
        },
        "actuators": {
            "humidifier": {"active": action == "INCREASE", "power": intensity if action == "INCREASE" else 0},
            "dehumidifier": {"active": action == "DECREASE", "power": intensity if action == "DECREASE" else 0},
        },
        "alert": alert,
        "reason": reason,
    }


def raw_to_soil_moisture_pct(raw_val, settings):
    """Convert inverted capacitive soil sensor ADC value (higher=drier, lower=wetter) to 0-100%."""
    dry_raw = float(settings.get("soil_dry_raw") or 2500)
    wet_raw = float(settings.get("soil_wet_raw") or 1050)
    span = max(dry_raw - wet_raw, 1.0)
    pct = ((dry_raw - float(raw_val)) / span) * 100.0
    return round(_clamp(pct, 0.0, 100.0), 1)


def analyze_soil_moisture(current_raw, settings):
    if current_raw is None:
        return None
    raw_val = float(current_raw)
    current = raw_to_soil_moisture_pct(raw_val, settings)
    target = float(settings["soil_target"])
    min_val = float(settings["soil_min"])
    max_val = float(settings["soil_max"])
    tol = float(settings["soil_tolerance"])
    auto_on = bool(settings["auto_control_enabled"])

    delta = target - current
    alert = _evaluate_alert("soil_moisture", "Dirt Moisture", "%", current, min_val, max_val)
    span = max((max_val - min_val) * 0.5, 15.0)

    if not auto_on:
        actuator = "drip_irrigation"
        action = "HOLD"
        intensity = 0
        flow_ml_min = 0.0
        eta_sec = None
        status = "PAUSED"
        reason = "Auto-control is paused. Simulated Drip Irrigation and Soil Aeration are idle."
    elif delta > tol:
        intensity = int(round(_clamp((abs(delta) / span) * 100.0, 20.0, 100.0)))
        flow_ml_min = round(intensity * 1.8, 1)
        rate_pct_min = max(2.0, intensity * 0.15)
        eta_sec = int(round((abs(delta) / rate_pct_min) * 60.0))
        actuator = "drip_irrigation"
        action = "INCREASE"
        status = "WATERING"
        reason = (
            f"Dirt moisture is {current:.1f}% ({int(raw_val)} raw), which is {abs(delta):.1f}% below target "
            f"({target:.0f}%). Running simulated Drip Irrigation at {intensity}% (~{flow_ml_min} ml/min, ETA ~{eta_sec}s)."
        )
    elif delta < -tol:
        intensity = int(round(_clamp((abs(delta) / span) * 100.0, 20.0, 100.0)))
        flow_ml_min = 0.0
        rate_pct_min = max(1.5, intensity * 0.12)
        eta_sec = int(round((abs(delta) / rate_pct_min) * 60.0))
        actuator = "soil_aeration"
        action = "DECREASE"
        status = "DRYING"
        reason = (
            f"Dirt moisture is {current:.1f}% ({int(raw_val)} raw), which is {abs(delta):.1f}% above target "
            f"({target:.0f}%). Running simulated Soil Aeration/Drain at {intensity}% (ETA ~{eta_sec}s)."
        )
    else:
        actuator = "drip_irrigation"
        action = "HOLD"
        intensity = 0
        flow_ml_min = 0.0
        eta_sec = 0
        status = "ON_TARGET"
        reason = (
            f"Dirt moisture is {current:.1f}% ({int(raw_val)} raw), within ±{tol:.0f}% of target "
            f"({target:.0f}%). Irrigation Idle."
        )

    return {
        "parameter": "soil_moisture",
        "label": "Dirt Moisture",
        "unit": "%",
        "current": current,
        "current_raw": int(round(raw_val)),
        "target": round(target, 1),
        "min": min_val,
        "max": max_val,
        "tolerance": tol,
        "delta": round(delta, 1),
        "status": status,
        "actuator": actuator,
        "action": action,
        "intensity_percent": intensity,
        "metrics": {
            "flow_rate_ml_min": flow_ml_min,
            "eta_seconds": eta_sec,
        },
        "actuators": {
            "drip_irrigation": {"active": action == "INCREASE", "power": intensity if action == "INCREASE" else 0},
            "soil_aeration": {"active": action == "DECREASE", "power": intensity if action == "DECREASE" else 0},
        },
        "alert": alert,
        "reason": reason,
    }


def analyze_all(readings, settings):
    return {
        "water_level": analyze_water(readings.get("water_level_raw"), settings),
        "soil_moisture": analyze_soil_moisture(readings.get("soil_moisture_raw"), settings),
        "temperature": analyze_temperature(readings.get("temperature"), settings),
        "humidity": analyze_humidity(readings.get("humidity"), settings),
    }


class ControlEngine:
    """
    Continuously analyzes Layerbase sensor readings (or closed-loop simulated plant values)
    against saved targets/thresholds, logs state transitions and alerts to Layerbase.
    """

    def __init__(self, poll_interval=2.5):
        self.poll_interval = poll_interval
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread = None

        # Track last logged actuator, alert & sensor-inactivity states to avoid duplicate rows
        self._last_action_state = {}
        self._last_alert_state = {}
        self._last_inactive_state = None

        # Optional closed-loop physics simulator state (never pollutes real sensor tables)
        self.sim_enabled = False
        self.sim_readings = None
        self.sim_history = {"dht11": [], "water_level": [], "soil_moisture": []}

        # Latest cached snapshot & logs for instant UI polling
        self.latest_snapshot = None
        self.cached_db_history = {"dht11": [], "water_level": [], "soil_moisture": []}
        self.cached_action_logs = []
        self.cached_alert_logs = []
        self.cached_unack_alerts = []

    def refresh_log_caches(self):
        self.cached_action_logs = db.get_control_action_logs(limit=60)
        self.cached_alert_logs = db.get_alert_logs(limit=60)
        self.cached_unack_alerts = [a for a in self.cached_alert_logs if not a.get("acknowledged")][:20]

    def get_cached_action_logs(self, limit=40, parameter=None):
        rows = self.cached_action_logs
        if parameter and parameter in ("water_level", "soil_moisture", "temperature", "humidity"):
            rows = [r for r in rows if r.get("parameter") == parameter]
        return rows[:limit]

    def get_cached_alert_logs(self, limit=40):
        return self.cached_alert_logs[:limit]

    def get_cached_unack_alerts(self):
        return self.cached_unack_alerts

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self.evaluate_once(force_log=False)
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop_event.set()

    def _loop(self):
        while not self._stop_event.is_set():
            try:
                self.evaluate_once(force_log=False)
            except Exception as exc:
                print(f"[ControlEngine] Background evaluation error: {exc}")
            self._stop_event.wait(self.poll_interval)

    def _init_sim_from_db(self, db_readings):
        now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.sim_readings = {
            "temperature": float(db_readings["temperature"]) if db_readings.get("temperature") is not None else 28.0,
            "humidity": float(db_readings["humidity"]) if db_readings.get("humidity") is not None else 70.0,
            "water_level_raw": float(db_readings["water_level_raw"])
            if db_readings.get("water_level_raw") is not None
            else 900.0,
            "soil_moisture_raw": float(db_readings["soil_moisture_raw"])
            if db_readings.get("soil_moisture_raw") is not None
            else 2400.0,
            "dht_recorded_at": now_str,
            "water_recorded_at": now_str,
            "soil_recorded_at": now_str,
        }
        self.sim_history = {
            "dht11": [
                {
                    "temperature": round(self.sim_readings["temperature"], 1),
                    "humidity": round(self.sim_readings["humidity"], 1),
                    "recorded_at": now_str,
                }
            ],
            "water_level": [
                {
                    "water_level_raw": int(round(self.sim_readings["water_level_raw"])),
                    "recorded_at": now_str,
                }
            ],
            "soil_moisture": [
                {
                    "soil_moisture_raw": int(round(self.sim_readings["soil_moisture_raw"])),
                    "recorded_at": now_str,
                }
            ],
        }

    def set_simulation_mode(self, enabled):
        with self._lock:
            self.sim_enabled = bool(enabled)
            if self.sim_enabled and self.sim_readings is None:
                db_readings = db.get_latest_sensor_readings()
                self._init_sim_from_db(db_readings)
        return self.evaluate_once(force_log=True)

    def reset_simulation(self, custom_values=None):
        with self._lock:
            db_readings = db.get_latest_sensor_readings()
            self._init_sim_from_db(db_readings)
            if custom_values:
                if "water_level_raw" in custom_values and custom_values["water_level_raw"] is not None:
                    self.sim_readings["water_level_raw"] = float(custom_values["water_level_raw"])
                if "soil_moisture_raw" in custom_values and custom_values["soil_moisture_raw"] is not None:
                    self.sim_readings["soil_moisture_raw"] = float(custom_values["soil_moisture_raw"])
                if "temperature" in custom_values and custom_values["temperature"] is not None:
                    self.sim_readings["temperature"] = float(custom_values["temperature"])
                if "humidity" in custom_values and custom_values["humidity"] is not None:
                    self.sim_readings["humidity"] = float(custom_values["humidity"])
                now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                self.sim_readings["dht_recorded_at"] = now_str
                self.sim_readings["water_recorded_at"] = now_str
                self.sim_readings["soil_recorded_at"] = now_str
                self.sim_history["dht11"].append(
                    {
                        "temperature": round(self.sim_readings["temperature"], 1),
                        "humidity": round(self.sim_readings["humidity"], 1),
                        "recorded_at": now_str,
                    }
                )
                self.sim_history["water_level"].append(
                    {
                        "water_level_raw": int(round(self.sim_readings["water_level_raw"])),
                        "recorded_at": now_str,
                    }
                )
                self.sim_history["soil_moisture"].append(
                    {
                        "soil_moisture_raw": int(round(self.sim_readings["soil_moisture_raw"])),
                        "recorded_at": now_str,
                    }
                )
        return self.evaluate_once(force_log=True)

    def _step_simulator(self, analysis, settings):
        """Apply simulated actuator output to smoothly drive simulated plant toward targets."""
        if not settings.get("auto_control_enabled"):
            return

        dt = self.poll_interval

        # Water level response (pump adds water, drain removes water)
        w = analysis.get("water_level")
        if w and w["action"] in ("INCREASE", "DECREASE"):
            max_step = (w["intensity_percent"] / 100.0) * 65.0 * dt
            delta = w["delta"]
            step = min(abs(delta), max_step) * (1 if delta > 0 else -1)
            new_water = _clamp(
                self.sim_readings["water_level_raw"] + step,
                0.0,
                float(settings["water_sensor_max"]),
            )
            self.sim_readings["water_level_raw"] = round(new_water, 1)

        # Dirt moisture response (drip irrigation increases, aeration decreases)
        s = analysis.get("soil_moisture")
        if s and s["action"] in ("INCREASE", "DECREASE"):
            max_step = (s["intensity_percent"] / 100.0) * 85.0 * dt
            delta = s["delta"]
            step = min(abs(delta), max_step) * (1 if delta > 0 else -1)
            new_soil = _clamp(
                self.sim_readings["soil_moisture_raw"] + step,
                0.0,
                float(settings.get("soil_sensor_max") or 4095),
            )
            self.sim_readings["soil_moisture_raw"] = round(new_soil, 1)

        # Temperature response (cooling fan lowers temp, heater raises temp)
        t = analysis.get("temperature")
        if t and t["action"] in ("INCREASE", "DECREASE"):
            max_step = (t["intensity_percent"] / 100.0) * 0.45 * dt
            delta = t["delta"]
            step = min(abs(delta), max_step) * (1 if delta > 0 else -1)
            self.sim_readings["temperature"] = round(
                _clamp(self.sim_readings["temperature"] + step, 0.0, 60.0), 2
            )

        # Humidity response (mist humidifier raises humidity, dehumidifier lowers humidity)
        h = analysis.get("humidity")
        if h and h["action"] in ("INCREASE", "DECREASE"):
            max_step = (h["intensity_percent"] / 100.0) * 1.4 * dt
            delta = h["delta"]
            step = min(abs(delta), max_step) * (1 if delta > 0 else -1)
            self.sim_readings["humidity"] = round(
                _clamp(self.sim_readings["humidity"] + step, 0.0, 100.0), 2
            )

        now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.sim_readings["dht_recorded_at"] = now_str
        self.sim_readings["water_recorded_at"] = now_str
        self.sim_readings["soil_recorded_at"] = now_str

        self.sim_history["dht11"].append(
            {
                "temperature": round(self.sim_readings["temperature"], 1),
                "humidity": round(self.sim_readings["humidity"], 1),
                "recorded_at": now_str,
            }
        )
        self.sim_history["water_level"].append(
            {
                "water_level_raw": int(round(self.sim_readings["water_level_raw"])),
                "recorded_at": now_str,
            }
        )
        self.sim_history["soil_moisture"].append(
            {
                "soil_moisture_raw": int(round(self.sim_readings["soil_moisture_raw"])),
                "recorded_at": now_str,
            }
        )
        # Keep last 60 simulated points
        self.sim_history["dht11"] = self.sim_history["dht11"][-60:]
        self.sim_history["water_level"] = self.sim_history["water_level"][-60:]
        self.sim_history["soil_moisture"] = self.sim_history["soil_moisture"][-60:]

    def _record_transitions(self, analysis, source, force_log=False):
        for param, item in analysis.items():
            if not item:
                continue

            # 1. Control action logging on state change or significant intensity shift
            action_key = (item["actuator"], item["action"])
            prev_action = self._last_action_state.get(param)
            should_log_action = False

            if force_log:
                should_log_action = True
            elif prev_action is None:
                should_log_action = True
            elif prev_action["key"] != action_key:
                should_log_action = True
            elif abs(prev_action["intensity"] - item["intensity_percent"]) >= 15:
                should_log_action = True

            if should_log_action:
                db.insert_control_action_log(
                    parameter=param,
                    actuator=item["actuator"],
                    action=item["action"],
                    intensity_percent=item["intensity_percent"],
                    current_value=item["current"],
                    target_value=item["target"],
                    delta=item["delta"],
                    reason=item["reason"],
                    source=source,
                )
                self._last_action_state[param] = {
                    "key": action_key,
                    "intensity": item["intensity_percent"],
                }

            # 2. Alert logging on threshold transition
            alert = item["alert"]
            curr_alert_sig = (alert["active"], alert["severity"], alert["direction"])
            prev_alert_sig = self._last_alert_state.get(param)

            if alert["active"] and prev_alert_sig != curr_alert_sig:
                db.insert_alert_log(
                    parameter=param,
                    severity=alert["severity"],
                    current_value=item["current"],
                    threshold_min=alert["threshold_min"],
                    threshold_max=alert["threshold_max"],
                    message=alert["message"],
                )
            elif not alert["active"] and prev_alert_sig and prev_alert_sig[0] is True:
                db.insert_alert_log(
                    parameter=param,
                    severity="RESOLVED",
                    current_value=item["current"],
                    threshold_min=alert["threshold_min"],
                    threshold_max=alert["threshold_max"],
                    message=f"{item['label']} returned within safe range ({item['current']}{item['unit']}).",
                )

            self._last_alert_state[param] = curr_alert_sig

    def _record_inactivity_alert(self, health):
        if health["any_inactive"]:
            sig = (True, tuple(health["inactive_sensors"]))
            if self._last_inactive_state != sig:
                db.insert_alert_log(
                    parameter="sensors",
                    severity="WARNING",
                    current_value=float(health["last_seen_age_seconds"] or 0.0),
                    threshold_min=0.0,
                    threshold_max=float(health["timeout_seconds"]),
                    message=health["message"],
                )
            self._last_inactive_state = sig
        else:
            if self._last_inactive_state and self._last_inactive_state[0] is True:
                db.insert_alert_log(
                    parameter="sensors",
                    severity="RESOLVED",
                    current_value=float(health["last_seen_age_seconds"] or 0.0),
                    threshold_min=0.0,
                    threshold_max=float(health["timeout_seconds"]),
                    message="Sensors are active again — live display and control resumed.",
                )
            self._last_inactive_state = (False, ())

    def evaluate_once(self, force_log=False):
        with self._lock:
            settings = db.get_settings()
            db_readings = db.get_latest_sensor_readings()

            if self.sim_enabled:
                if self.sim_readings is None:
                    self._init_sim_from_db(db_readings)
                # Compute analysis first, then advance physics step if background tick
                if not force_log:
                    pre_analysis = analyze_all(self.sim_readings, settings)
                    self._step_simulator(pre_analysis, settings)
                active_readings = dict(self.sim_readings)
                source = "simulator"
            else:
                active_readings = db_readings
                source = "live_db"

            sensor_health = evaluate_sensor_health(active_readings, settings, sim_enabled=self.sim_enabled)
            analysis = analyze_all(active_readings, settings)
            _apply_inactive_pause(analysis, sensor_health)

            if not self.sim_enabled:
                self._record_inactivity_alert(sensor_health)
            self._record_transitions(analysis, source=source, force_log=force_log)
            if not self.sim_enabled or not self.cached_db_history["dht11"]:
                self.cached_db_history = db.get_sensor_history(limit=60)
            self.refresh_log_caches()

            snapshot = {
                "mode": source,
                "sim_enabled": self.sim_enabled,
                "sensor_health": sensor_health,
                "readings": active_readings,
                "db_readings": db_readings,
                "settings": settings,
                "analysis": analysis,
                "server_time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            }
            self.latest_snapshot = snapshot
            return snapshot

    def get_history(self, limit=60):
        with self._lock:
            settings = self.latest_snapshot["settings"] if self.latest_snapshot else db.get_settings()
            raw_soil = list(self.cached_db_history.get("soil_moisture", [])[-limit:])
            soil_with_pct = [
                {
                    "soil_moisture_raw": r["soil_moisture_raw"],
                    "soil_moisture_pct": raw_to_soil_moisture_pct(r["soil_moisture_raw"], settings),
                    "recorded_at": r["recorded_at"],
                }
                for r in raw_soil
            ]
            return {
                "mode": "live_db",
                "dht11": list(self.cached_db_history["dht11"][-limit:]),
                "water_level": list(self.cached_db_history["water_level"][-limit:]),
                "soil_moisture": soil_with_pct,
            }
