# IoT20261-Gr09 — Water, Temperature & Humidity Control System

This project connects ESP32-S3 DHT11 and water level sensors via MQTT to a **Layerbase PostgreSQL** database and provides a real-time web dashboard to set desired targets, configure min/max alert thresholds, log control actions, and run simulated actuators.

## Architecture

- **ESP32-S3 Firmware** ([test_sensors/test_sensors.ino](test_sensors/test_sensors.ino)): Reads DHT11 temperature/humidity and analog water level, publishes JSON to MQTT (`lab/group9/sensors`).
- **MQTT-to-Layerbase Worker** ([backend_worker.py](backend_worker.py)): Subscribes to MQTT (`lab/group9/devices/+/sensors` and legacy `lab/group9/sensors`) and stores per-device telemetry in `dht11_readings`, `water_level_readings`, and `soil_moisture_readings` with no row cap.
- **Database Layer** ([db.py](db.py)): Manages Layerbase PostgreSQL tables:
  - `dht11_readings` & `water_level_readings` (existing sensor telemetry)
  - `control_settings` (desired targets, min/max thresholds, tolerances, auto-control toggle)
  - `control_action_logs` (history of actuator decisions, power %, deltas, and reasoning)
  - `alert_logs` (out-of-range warnings, critical alerts, resolutions, and acknowledgements)
- **Target Analysis & Simulated Control Engine** ([controller.py](controller.py)): Computes proportional actuator output (Water Pump, Drain Valve, Cooling Fan, Heater, Mist Humidifier, Dehumidifier), estimated water volume/flow rate, ETA to reach target, and includes an optional **Closed-Loop Simulator** mode to watch simulated actuators reach your desired targets without modifying real sensor tables.
- **Web Dashboard** ([dashboard_app.py](dashboard_app.py)): Flask API + responsive UI at `http://127.0.0.1:5000`.

## Quick Start

1. Make sure `config.txt` contains your `DATABASE_URL` (already configured for Layerbase).
2. Start the web dashboard:

```powershell
D:\Anaconda\python.exe dashboard_app.py
```

3. Open **http://127.0.0.1:5000** in your browser.
4. (Optional) Check all tables in Layerbase at any time:

```powershell
D:\Anaconda\python.exe database_check.py
```
