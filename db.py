import os
import threading
from contextlib import contextmanager
import psycopg2
from psycopg2 import pool
from psycopg2.extras import RealDictCursor


def load_config(config_path="config.txt"):
    """Load key=value configuration from config.txt with environment fallbacks."""
    config = {}
    if os.path.exists(config_path):
        with open(config_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    config[key.strip()] = value.strip()

    config["DATABASE_URL"] = os.environ.get("DATABASE_URL") or config.get("DATABASE_URL")
    config["MQTT_BROKER"] = os.environ.get("MQTT_BROKER") or config.get("MQTT_BROKER", "localhost")
    config["MQTT_TOPIC"] = os.environ.get("MQTT_TOPIC") or config.get("MQTT_TOPIC", "lab/group9/sensors")
    config["MQTT_CONTROL_TOPIC"] = os.environ.get("MQTT_CONTROL_TOPIC") or config.get(
        "MQTT_CONTROL_TOPIC", "lab/group9/control"
    )
    return config


CONFIG = load_config()
DATABASE_URL = CONFIG["DATABASE_URL"]

_POOL = None
_POOL_LOCK = threading.Lock()


def _get_pool():
    global _POOL
    if _POOL is None:
        with _POOL_LOCK:
            if _POOL is None:
                if not DATABASE_URL:
                    raise RuntimeError("DATABASE_URL is missing. Check config.txt or environment variables.")
                _POOL = pool.ThreadedConnectionPool(
                    minconn=1,
                    maxconn=6,
                    dsn=DATABASE_URL,
                    connect_timeout=10,
                    keepalives=1,
                    keepalives_idle=30,
                    keepalives_interval=10,
                    keepalives_count=5,
                )
    return _POOL


@contextmanager
def get_db_connection():
    """Context manager yielding a pooled Layerbase PostgreSQL connection."""
    p = _get_pool()
    conn = p.getconn()
    if conn.closed:
        p.putconn(conn, close=True)
        conn = p.getconn()
    broken = False
    try:
        yield conn
        conn.commit()
    except (psycopg2.OperationalError, psycopg2.InterfaceError):
        broken = True
        try:
            if not conn.closed:
                conn.rollback()
        except Exception:
            pass
        raise
    except Exception:
        try:
            if not conn.closed:
                conn.rollback()
        except Exception:
            pass
        raise
    finally:
        p.putconn(conn, close=broken or bool(conn.closed))


def init_control_tables():
    """Ensure sensor tables and control system tables exist in Layerbase."""
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            # Keep existing sensor table definitions compatible with backend_worker.py
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS dht11_readings (
                    temperature FLOAT NOT NULL,
                    humidity FLOAT NOT NULL,
                    recorded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS water_level_readings (
                    water_level_raw INT NOT NULL,
                    recorded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS soil_moisture_readings (
                    soil_moisture_raw INT NOT NULL,
                    recorded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                """
            )

            # 1. Target setpoints & min/max threshold settings (single active profile row id=1)
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS control_settings (
                    id INT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
                    water_target INT NOT NULL DEFAULT 1200,
                    water_min INT NOT NULL DEFAULT 600,
                    water_max INT NOT NULL DEFAULT 1800,
                    water_tolerance INT NOT NULL DEFAULT 50,
                    water_sensor_max INT NOT NULL DEFAULT 2000,
                    soil_target INT NOT NULL DEFAULT 60,
                    soil_min INT NOT NULL DEFAULT 30,
                    soil_max INT NOT NULL DEFAULT 85,
                    soil_tolerance INT NOT NULL DEFAULT 5,
                    soil_sensor_max INT NOT NULL DEFAULT 4095,
                    soil_dry_raw INT NOT NULL DEFAULT 2500,
                    soil_wet_raw INT NOT NULL DEFAULT 1050,
                    temp_target FLOAT NOT NULL DEFAULT 26.0,
                    temp_min FLOAT NOT NULL DEFAULT 22.0,
                    temp_max FLOAT NOT NULL DEFAULT 30.0,
                    temp_tolerance FLOAT NOT NULL DEFAULT 0.5,
                    humidity_target FLOAT NOT NULL DEFAULT 65.0,
                    humidity_min FLOAT NOT NULL DEFAULT 50.0,
                    humidity_max FLOAT NOT NULL DEFAULT 75.0,
                    humidity_tolerance FLOAT NOT NULL DEFAULT 2.0,
                    sensor_timeout_seconds INT NOT NULL DEFAULT 30,
                    auto_control_enabled BOOLEAN NOT NULL DEFAULT TRUE,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                """
            )

            # Seamless migration for existing control_settings table
            for col_sql in (
                "ALTER TABLE control_settings ADD COLUMN IF NOT EXISTS soil_target INT NOT NULL DEFAULT 2400;",
                "ALTER TABLE control_settings ADD COLUMN IF NOT EXISTS soil_min INT NOT NULL DEFAULT 1500;",
                "ALTER TABLE control_settings ADD COLUMN IF NOT EXISTS soil_max INT NOT NULL DEFAULT 3200;",
                "ALTER TABLE control_settings ADD COLUMN IF NOT EXISTS soil_tolerance INT NOT NULL DEFAULT 100;",
                "ALTER TABLE control_settings ADD COLUMN IF NOT EXISTS soil_sensor_max INT NOT NULL DEFAULT 4095;",
                "ALTER TABLE control_settings ADD COLUMN IF NOT EXISTS soil_dry_raw INT NOT NULL DEFAULT 2500;",
                "ALTER TABLE control_settings ADD COLUMN IF NOT EXISTS soil_wet_raw INT NOT NULL DEFAULT 1050;",
                "ALTER TABLE control_settings ADD COLUMN IF NOT EXISTS sensor_timeout_seconds INT NOT NULL DEFAULT 30;",
            ):
                cur.execute(col_sql)

            # One-time migration if existing soil settings still hold raw ADC values (>100)
            cur.execute(
                """
                UPDATE control_settings
                SET soil_target = 60,
                    soil_min = 30,
                    soil_max = 85,
                    soil_tolerance = 5,
                    soil_dry_raw = 2500,
                    soil_wet_raw = 1050
                WHERE id = 1 AND (soil_target > 100 OR soil_max > 100);
                """
            )

            cur.execute(
                """
                INSERT INTO control_settings (id)
                VALUES (1)
                ON CONFLICT (id) DO NOTHING;
                """
            )

            # 2. Control action history log
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS control_action_logs (
                    id SERIAL PRIMARY KEY,
                    parameter VARCHAR(32) NOT NULL,
                    actuator VARCHAR(64) NOT NULL,
                    action VARCHAR(32) NOT NULL,
                    intensity_percent INT NOT NULL DEFAULT 0,
                    current_value FLOAT NOT NULL,
                    target_value FLOAT NOT NULL,
                    delta FLOAT NOT NULL,
                    reason TEXT NOT NULL,
                    source VARCHAR(32) NOT NULL DEFAULT 'live_db',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                """
            )

            # 3. Alert & warning history log
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS alert_logs (
                    id SERIAL PRIMARY KEY,
                    parameter VARCHAR(32) NOT NULL,
                    severity VARCHAR(16) NOT NULL,
                    current_value FLOAT NOT NULL,
                    threshold_min FLOAT NOT NULL,
                    threshold_max FLOAT NOT NULL,
                    message TEXT NOT NULL,
                    acknowledged BOOLEAN NOT NULL DEFAULT FALSE,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                """
            )


def _serialize_row(row):
    if row is None:
        return None
    out = {}
    for k, v in row.items():
        if hasattr(v, "isoformat"):
            out[k] = v.strftime("%Y-%m-%d %H:%M:%S")
        else:
            out[k] = v
    return out


def get_settings():
    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM control_settings WHERE id = 1;")
            return _serialize_row(cur.fetchone())


def update_settings(payload):
    allowed = {
        "water_target": int,
        "water_min": int,
        "water_max": int,
        "water_tolerance": int,
        "water_sensor_max": int,
        "soil_target": int,
        "soil_min": int,
        "soil_max": int,
        "soil_tolerance": int,
        "soil_sensor_max": int,
        "soil_dry_raw": int,
        "soil_wet_raw": int,
        "temp_target": float,
        "temp_min": float,
        "temp_max": float,
        "temp_tolerance": float,
        "humidity_target": float,
        "humidity_min": float,
        "humidity_max": float,
        "humidity_tolerance": float,
        "sensor_timeout_seconds": int,
        "auto_control_enabled": bool,
    }

    current = get_settings()
    merged = dict(current)
    for key, cast in allowed.items():
        if key in payload and payload[key] is not None:
            if cast is bool:
                val = payload[key]
                merged[key] = val if isinstance(val, bool) else str(val).lower() in ("true", "1", "yes", "on")
            else:
                merged[key] = cast(payload[key])

    # Validate logical bounds
    if merged["water_min"] >= merged["water_max"]:
        raise ValueError("Water Min must be less than Water Max.")
    if merged["soil_min"] >= merged["soil_max"]:
        raise ValueError("Dirt Moisture Min (%) must be less than Max (%).")
    if merged["soil_min"] < 0 or merged["soil_max"] > 100 or merged["soil_target"] < 0 or merged["soil_target"] > 100:
        raise ValueError("Dirt Moisture target and limits must be between 0% and 100%.")
    if merged["soil_dry_raw"] <= merged["soil_wet_raw"]:
        raise ValueError("Dirt Dry Raw (0%) must be greater than Wet Raw (100%).")
    if merged["temp_min"] >= merged["temp_max"]:
        raise ValueError("Temperature Min must be less than Temperature Max.")
    if merged["humidity_min"] >= merged["humidity_max"]:
        raise ValueError("Humidity Min must be less than Humidity Max.")
    if merged["water_sensor_max"] <= 0 or merged["soil_sensor_max"] <= 0:
        raise ValueError("Sensor max calibration must be positive.")
    if (
        merged["water_tolerance"] < 0
        or merged["soil_tolerance"] < 0
        or merged["temp_tolerance"] < 0
        or merged["humidity_tolerance"] < 0
    ):
        raise ValueError("Tolerances cannot be negative.")
    if merged["sensor_timeout_seconds"] < 5:
        raise ValueError("Sensor inactivity timeout must be at least 5 seconds.")

    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                UPDATE control_settings
                SET
                    water_target = %s,
                    water_min = %s,
                    water_max = %s,
                    water_tolerance = %s,
                    water_sensor_max = %s,
                    soil_target = %s,
                    soil_min = %s,
                    soil_max = %s,
                    soil_tolerance = %s,
                    soil_sensor_max = %s,
                    soil_dry_raw = %s,
                    soil_wet_raw = %s,
                    temp_target = %s,
                    temp_min = %s,
                    temp_max = %s,
                    temp_tolerance = %s,
                    humidity_target = %s,
                    humidity_min = %s,
                    humidity_max = %s,
                    humidity_tolerance = %s,
                    sensor_timeout_seconds = %s,
                    auto_control_enabled = %s,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = 1
                RETURNING *;
                """,
                (
                    merged["water_target"],
                    merged["water_min"],
                    merged["water_max"],
                    merged["water_tolerance"],
                    merged["water_sensor_max"],
                    merged["soil_target"],
                    merged["soil_min"],
                    merged["soil_max"],
                    merged["soil_tolerance"],
                    merged["soil_sensor_max"],
                    merged["soil_dry_raw"],
                    merged["soil_wet_raw"],
                    merged["temp_target"],
                    merged["temp_min"],
                    merged["temp_max"],
                    merged["temp_tolerance"],
                    merged["humidity_target"],
                    merged["humidity_min"],
                    merged["humidity_max"],
                    merged["humidity_tolerance"],
                    merged["sensor_timeout_seconds"],
                    merged["auto_control_enabled"],
                ),
            )
            return _serialize_row(cur.fetchone())


def get_latest_sensor_readings():
    """Fetch the most recent DHT11, water level, and dirt moisture readings + DB clock ages."""
    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT
                    temperature,
                    humidity,
                    recorded_at,
                    EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - recorded_at))::FLOAT AS age_seconds
                FROM dht11_readings
                ORDER BY recorded_at DESC
                LIMIT 1;
                """
            )
            dht = _serialize_row(cur.fetchone())

            cur.execute(
                """
                SELECT
                    water_level_raw,
                    recorded_at,
                    EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - recorded_at))::FLOAT AS age_seconds
                FROM water_level_readings
                ORDER BY recorded_at DESC
                LIMIT 1;
                """
            )
            water = _serialize_row(cur.fetchone())

            cur.execute(
                """
                SELECT
                    soil_moisture_raw,
                    recorded_at,
                    EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - recorded_at))::FLOAT AS age_seconds
                FROM soil_moisture_readings
                ORDER BY recorded_at DESC
                LIMIT 1;
                """
            )
            soil = _serialize_row(cur.fetchone())

    return {
        "temperature": dht["temperature"] if dht else None,
        "humidity": dht["humidity"] if dht else None,
        "dht_recorded_at": dht["recorded_at"] if dht else None,
        "dht_age_seconds": round(max(0.0, float(dht["age_seconds"])), 1) if dht and dht.get("age_seconds") is not None else None,
        "water_level_raw": water["water_level_raw"] if water else None,
        "water_recorded_at": water["recorded_at"] if water else None,
        "water_age_seconds": round(max(0.0, float(water["age_seconds"])), 1) if water and water.get("age_seconds") is not None else None,
        "soil_moisture_raw": soil["soil_moisture_raw"] if soil else None,
        "soil_recorded_at": soil["recorded_at"] if soil else None,
        "soil_age_seconds": round(max(0.0, float(soil["age_seconds"])), 1) if soil and soil.get("age_seconds") is not None else None,
    }


def get_sensor_history(limit=60):
    """Fetch chronological recent sensor history from Layerbase."""
    limit = max(5, min(int(limit), 100))
    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT temperature, humidity, recorded_at
                FROM (
                    SELECT temperature, humidity, recorded_at
                    FROM dht11_readings
                    ORDER BY recorded_at DESC
                    LIMIT %s
                ) sub
                ORDER BY recorded_at ASC;
                """,
                (limit,),
            )
            dht_rows = [_serialize_row(r) for r in cur.fetchall()]

            cur.execute(
                """
                SELECT water_level_raw, recorded_at
                FROM (
                    SELECT water_level_raw, recorded_at
                    FROM water_level_readings
                    ORDER BY recorded_at DESC
                    LIMIT %s
                ) sub
                ORDER BY recorded_at ASC;
                """,
                (limit,),
            )
            water_rows = [_serialize_row(r) for r in cur.fetchall()]

            cur.execute(
                """
                SELECT soil_moisture_raw, recorded_at
                FROM (
                    SELECT soil_moisture_raw, recorded_at
                    FROM soil_moisture_readings
                    ORDER BY recorded_at DESC
                    LIMIT %s
                ) sub
                ORDER BY recorded_at ASC;
                """,
                (limit,),
            )
            soil_rows = [_serialize_row(r) for r in cur.fetchall()]

    return {"dht11": dht_rows, "water_level": water_rows, "soil_moisture": soil_rows}


def insert_control_action_log(
    parameter,
    actuator,
    action,
    intensity_percent,
    current_value,
    target_value,
    delta,
    reason,
    source="live_db",
    max_rows=500,
):
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO control_action_logs (
                    parameter, actuator, action, intensity_percent,
                    current_value, target_value, delta, reason, source
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s);
                """,
                (
                    parameter,
                    actuator,
                    action,
                    int(intensity_percent),
                    float(current_value),
                    float(target_value),
                    float(delta),
                    reason,
                    source,
                ),
            )
            cur.execute(
                """
                DELETE FROM control_action_logs
                WHERE id NOT IN (
                    SELECT id FROM control_action_logs
                    ORDER BY id DESC
                    LIMIT %s
                );
                """,
                (max_rows,),
            )


def get_control_action_logs(limit=50, parameter=None):
    limit = max(1, min(int(limit), 200))
    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            if parameter and parameter in ("water_level", "soil_moisture", "temperature", "humidity"):
                cur.execute(
                    """
                    SELECT * FROM control_action_logs
                    WHERE parameter = %s
                    ORDER BY id DESC
                    LIMIT %s;
                    """,
                    (parameter, limit),
                )
            else:
                cur.execute(
                    """
                    SELECT * FROM control_action_logs
                    ORDER BY id DESC
                    LIMIT %s;
                    """,
                    (limit,),
                )
            return [_serialize_row(r) for r in cur.fetchall()]


def insert_alert_log(
    parameter,
    severity,
    current_value,
    threshold_min,
    threshold_max,
    message,
    max_rows=300,
):
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO alert_logs (
                    parameter, severity, current_value,
                    threshold_min, threshold_max, message
                )
                VALUES (%s, %s, %s, %s, %s, %s);
                """,
                (
                    parameter,
                    severity,
                    float(current_value),
                    float(threshold_min),
                    float(threshold_max),
                    message,
                ),
            )
            cur.execute(
                """
                DELETE FROM alert_logs
                WHERE id NOT IN (
                    SELECT id FROM alert_logs
                    ORDER BY id DESC
                    LIMIT %s
                );
                """,
                (max_rows,),
            )


def get_alert_logs(limit=50, unacknowledged_only=False):
    limit = max(1, min(int(limit), 200))
    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            if unacknowledged_only:
                cur.execute(
                    """
                    SELECT * FROM alert_logs
                    WHERE acknowledged = FALSE
                    ORDER BY id DESC
                    LIMIT %s;
                    """,
                    (limit,),
                )
            else:
                cur.execute(
                    """
                    SELECT * FROM alert_logs
                    ORDER BY id DESC
                    LIMIT %s;
                    """,
                    (limit,),
                )
            return [_serialize_row(r) for r in cur.fetchall()]


def acknowledge_alert(alert_id):
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE alert_logs SET acknowledged = TRUE WHERE id = %s;",
                (int(alert_id),),
            )
            return cur.rowcount > 0


def acknowledge_all_alerts():
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE alert_logs SET acknowledged = TRUE WHERE acknowledged = FALSE;")
            return cur.rowcount
