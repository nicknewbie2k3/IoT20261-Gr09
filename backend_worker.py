import json
import time
import paho.mqtt.client as mqtt

import db

CONFIG = db.CONFIG
MQTT_BROKER = CONFIG["MQTT_BROKER"]
MQTT_PORT = CONFIG["MQTT_PORT"]
MQTT_USERNAME = CONFIG["MQTT_USERNAME"]
MQTT_PASSWORD = CONFIG["MQTT_PASSWORD"]
MQTT_LEGACY_TOPIC = CONFIG["MQTT_TOPIC"]
MQTT_DEVICES_TOPIC = CONFIG["MQTT_DEVICES_TOPIC"]

# Basic per-device write rate limit (seconds between inserts) to prevent DB flooding
MIN_WRITE_INTERVAL_SEC = 1.0
_last_write_by_device = {}


def extract_device_id(topic, data):
    """Resolve and validate unique ESP32 device_id from JSON payload or MQTT topic."""
    raw_id = None
    if isinstance(data, dict) and data.get("device_id"):
        raw_id = str(data["device_id"]).strip()
    else:
        parts = topic.strip("/").split("/")
        if len(parts) >= 4 and parts[-1] == "sensors" and parts[-3] == "devices":
            raw_id = parts[-2].strip()
    if not raw_id:
        return db.DEFAULT_DEVICE_ID
    return db.sanitize_device_id(raw_id)


def save_to_layerbase(device_id, temp, humidity, water_raw, soil_raw=None):
    """Inserts per-device sensor data into Layerbase without row trimming."""
    now = time.monotonic()
    last = _last_write_by_device.get(device_id, 0.0)
    if now - last < MIN_WRITE_INTERVAL_SEC:
        return
    _last_write_by_device[device_id] = now

    try:
        db.register_device(device_id)
        with db.get_db_connection() as conn:
            with conn.cursor() as cursor:
                if temp is not None and humidity is not None:
                    cursor.execute(
                        "INSERT INTO dht11_readings (device_id, temperature, humidity) VALUES (%s, %s, %s);",
                        (device_id, float(temp), float(humidity)),
                    )

                if water_raw is not None:
                    cursor.execute(
                        "INSERT INTO water_level_readings (device_id, water_level_raw) VALUES (%s, %s);",
                        (device_id, int(water_raw)),
                    )

                if soil_raw is not None:
                    cursor.execute(
                        "INSERT INTO soil_moisture_readings (device_id, soil_moisture_raw) VALUES (%s, %s);",
                        (device_id, int(soil_raw)),
                    )

        print(f"-> Saved readings for device '{device_id}'")
    except Exception as e:
        print(f"Database error during insert for '{device_id}': {e}")


def on_message(client, userdata, msg):
    payload_str = msg.payload.decode("utf-8", errors="replace")
    print(f"Received [{msg.topic}]: {payload_str}")

    try:
        data = json.loads(payload_str)
        device_id = extract_device_id(msg.topic, data)
        temp = float(data["temperature_c"]) if data.get("temperature_c") is not None else None
        humidity = float(data["humidity_percent"]) if data.get("humidity_percent") is not None else None
        water_raw = int(data["water_level_raw"]) if data.get("water_level_raw") is not None else None
        soil_raw = int(data["soil_moisture_raw"]) if data.get("soil_moisture_raw") is not None else None

        save_to_layerbase(device_id, temp, humidity, water_raw, soil_raw)
    except Exception as e:
        print(f"Rejected or failed payload: {e}")


if __name__ == "__main__":
    db.init_control_tables()

    client = mqtt.Client()
    client.on_message = on_message
    if MQTT_USERNAME:
        client.username_pw_set(MQTT_USERNAME, MQTT_PASSWORD or None)

    print(f"Connecting to MQTT broker at {MQTT_BROKER}:{MQTT_PORT}...")
    client.connect(MQTT_BROKER, MQTT_PORT, 60)
    client.subscribe(MQTT_DEVICES_TOPIC)
    client.subscribe(MQTT_LEGACY_TOPIC)
    print(f"Subscribed to '{MQTT_DEVICES_TOPIC}' and legacy '{MQTT_LEGACY_TOPIC}'")

    client.loop_start()
    print("Backend worker is listening for multi-ESP32 sensor packets...")

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        client.loop_stop()
