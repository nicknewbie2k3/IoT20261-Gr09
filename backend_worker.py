import json
import time
import threading
import paho.mqtt.client as mqtt

import db

CONFIG = db.CONFIG
MQTT_BROKER = CONFIG["MQTT_BROKER"]
MQTT_PORT = CONFIG["MQTT_PORT"]
MQTT_USERNAME = CONFIG["MQTT_USERNAME"]
MQTT_PASSWORD = CONFIG["MQTT_PASSWORD"]
MQTT_LEGACY_TOPIC = CONFIG["MQTT_TOPIC"]
MQTT_DEVICES_TOPIC = CONFIG["MQTT_DEVICES_TOPIC"]

# ESP32 samples every 2 seconds. Keep only the newest pending sample per device.
WRITE_INTERVAL_SEC = 2.0
_pending = {}
_last_write_by_device = {}
_condition = threading.Condition()
_stopping = False


def enqueue_reading(device_id, reading):
    with _condition:
        _pending[device_id] = reading
        _condition.notify()


def database_writer():
    """Run DB I/O outside the MQTT callback; coalesce samples during delays."""
    while True:
        with _condition:
            while True:
                if _stopping:
                    return
                now = time.monotonic()
                ready = [dev for dev in _pending
                         if now - _last_write_by_device.get(dev, float("-inf")) >= WRITE_INTERVAL_SEC]
                if ready:
                    device_id = ready[0]
                    reading = _pending.pop(device_id)
                    _last_write_by_device[device_id] = now
                    break
                wait = min((WRITE_INTERVAL_SEC - (now - _last_write_by_device.get(dev, now))
                            for dev in _pending), default=None)
                _condition.wait(timeout=wait)
        saved = save_to_layerbase(device_id, *reading)
        with _condition:
            # Retry only if no newer sample arrived during the failed write.
            if not saved and device_id not in _pending:
                _pending[device_id] = reading
            _condition.notify()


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
        return True
    except Exception as e:
        print(f"Database error during insert for '{device_id}': {e}")
        return False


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

        enqueue_reading(device_id, (temp, humidity, water_raw, soil_raw))
    except Exception as e:
        print(f"Rejected or failed payload: {e}")


def on_connect(client, userdata, flags, rc, *args):
    print(f"MQTT connection result: {rc}", flush=True)
    if rc == 0:
        for topic in (MQTT_DEVICES_TOPIC, MQTT_LEGACY_TOPIC):
            result, mid = client.subscribe(topic, qos=0)
            print(f"Subscribe requested: {topic}, result={result}, mid={mid}", flush=True)


def on_subscribe(client, userdata, mid, granted_qos, *args):
    print(f"Subscription response: mid={mid}, results={granted_qos}", flush=True)


if __name__ == "__main__":
    db.init_control_tables()

    client = mqtt.Client()
    client.on_connect = on_connect
    client.on_subscribe = on_subscribe
    client.on_message = on_message
    if MQTT_USERNAME:
        client.username_pw_set(MQTT_USERNAME, MQTT_PASSWORD or None)

    print(f"Connecting to MQTT broker at {MQTT_BROKER}:{MQTT_PORT}...")
    client.connect(MQTT_BROKER, MQTT_PORT, 60)

    writer = threading.Thread(target=database_writer, name="telemetry-db-writer", daemon=True)
    writer.start()
    client.loop_start()
    print("Backend worker is listening for multi-ESP32 sensor packets...")

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        client.disconnect()
        client.loop_stop()
        with _condition:
            _stopping = True
            _condition.notify_all()
        writer.join(timeout=12)
