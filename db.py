import os
import re
import threading
from contextlib import contextmanager
import psycopg2
from psycopg2 import pool
from psycopg2.extras import Json, RealDictCursor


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
    config["MQTT_PORT"] = int(os.environ.get("MQTT_PORT") or config.get("MQTT_PORT", "1883"))
    config["MQTT_USERNAME"] = os.environ.get("MQTT_USERNAME") or config.get("MQTT_USERNAME", "")
    config["MQTT_PASSWORD"] = os.environ.get("MQTT_PASSWORD") or config.get("MQTT_PASSWORD", "")
    config["MQTT_TOPIC"] = os.environ.get("MQTT_TOPIC") or config.get("MQTT_TOPIC", "lab/group9/sensors")
    config["MQTT_DEVICES_TOPIC"] = os.environ.get("MQTT_DEVICES_TOPIC") or config.get(
        "MQTT_DEVICES_TOPIC", "lab/group9/devices/+/sensors"
    )
    config["MQTT_CONTROL_TOPIC"] = os.environ.get("MQTT_CONTROL_TOPIC") or config.get(
        "MQTT_CONTROL_TOPIC", "lab/group9/control"
    )
    config["DASHBOARD_HOST"] = os.environ.get("DASHBOARD_HOST") or config.get("DASHBOARD_HOST", "127.0.0.1")
    config["DASHBOARD_PORT"] = int(os.environ.get("DASHBOARD_PORT") or config.get("DASHBOARD_PORT", "5000"))
    return config


DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


def sanitize_device_id(device_id):
    dev_id = str(device_id or "").strip()
    if not DEVICE_ID_RE.fullmatch(dev_id):
        raise ValueError("Invalid device_id format (allowed: 1-32 letters, digits, '_' or '-').")
    return dev_id


CONFIG = load_config()
DATABASE_URL = CONFIG["DATABASE_URL"]
DEFAULT_DEVICE_ID = "default"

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
                    connect_timeout=8,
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


def init_control_tables():
    """Ensure sensor tables, sensor_sets registry, and per-set control tables exist in Layerbase."""
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            # 1. Sensor telemetry tables (non-breaking DEFAULT 'default' for legacy single-board inserts)
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS dht11_readings (
                    device_id VARCHAR(64) NOT NULL DEFAULT 'default',
                    temperature FLOAT NOT NULL,
                    humidity FLOAT NOT NULL,
                    recorded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS water_level_readings (
                    device_id VARCHAR(64) NOT NULL DEFAULT 'default',
                    water_level_raw INT NOT NULL,
                    recorded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS soil_moisture_readings (
                    device_id VARCHAR(64) NOT NULL DEFAULT 'default',
                    soil_moisture_raw INT NOT NULL,
                    recorded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                """
            )

            for tbl in ("dht11_readings", "water_level_readings", "soil_moisture_readings"):
                cur.execute(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS device_id VARCHAR(64) NOT NULL DEFAULT 'default';")
                cur.execute(f"CREATE INDEX IF NOT EXISTS idx_{tbl}_device_time ON {tbl} (device_id, recorded_at DESC);")

            # 2. Sensor sets registry: maps ESP32 device_id (MAC) -> grid position (e.g. 0a, 0b, 1a)
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sensor_sets (
                    device_id VARCHAR(64) PRIMARY KEY,
                    grid_row INT,
                    grid_col VARCHAR(4),
                    position_name VARCHAR(16) UNIQUE,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                """
            )

            # 3. Control settings table (keyed by device_id; seamlessly migrates legacy id=1 schema)
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS control_settings (
                    device_id VARCHAR(64) PRIMARY KEY,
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

            # Check if control_settings still uses legacy `id` column and migrate in-place without data loss
            cur.execute(
                """
                SELECT column_name FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = 'control_settings';
                """
            )
            cs_cols = {r[0] for r in cur.fetchall()}
            if "device_id" not in cs_cols:
                cur.execute("ALTER TABLE control_settings ADD COLUMN device_id VARCHAR(64) NOT NULL DEFAULT 'default';")
                cur.execute(
                    """
                    SELECT conname FROM pg_constraint
                    WHERE conrelid = 'control_settings'::regclass AND contype IN ('p', 'c');
                    """
                )
                for (conname,) in cur.fetchall():
                    cur.execute(f'ALTER TABLE control_settings DROP CONSTRAINT IF EXISTS "{conname}";')
                if "id" in cs_cols:
                    cur.execute("ALTER TABLE control_settings DROP COLUMN IF EXISTS id;")
                cur.execute("ALTER TABLE control_settings ADD PRIMARY KEY (device_id);")

            # Ensure all settings columns exist and use 0-100% soil defaults (not legacy raw ADC 0-4095)
            for col_sql in (
                "ALTER TABLE control_settings ADD COLUMN IF NOT EXISTS soil_target INT NOT NULL DEFAULT 60;",
                "ALTER TABLE control_settings ADD COLUMN IF NOT EXISTS soil_min INT NOT NULL DEFAULT 30;",
                "ALTER TABLE control_settings ADD COLUMN IF NOT EXISTS soil_max INT NOT NULL DEFAULT 85;",
                "ALTER TABLE control_settings ADD COLUMN IF NOT EXISTS soil_tolerance INT NOT NULL DEFAULT 5;",
                "ALTER TABLE control_settings ADD COLUMN IF NOT EXISTS soil_sensor_max INT NOT NULL DEFAULT 4095;",
                "ALTER TABLE control_settings ADD COLUMN IF NOT EXISTS soil_dry_raw INT NOT NULL DEFAULT 2500;",
                "ALTER TABLE control_settings ADD COLUMN IF NOT EXISTS soil_wet_raw INT NOT NULL DEFAULT 1050;",
                "ALTER TABLE control_settings ADD COLUMN IF NOT EXISTS sensor_timeout_seconds INT NOT NULL DEFAULT 30;",
                "ALTER TABLE control_settings ALTER COLUMN soil_target SET DEFAULT 60;",
                "ALTER TABLE control_settings ALTER COLUMN soil_min SET DEFAULT 30;",
                "ALTER TABLE control_settings ALTER COLUMN soil_max SET DEFAULT 85;",
                "ALTER TABLE control_settings ALTER COLUMN soil_tolerance SET DEFAULT 5;",
                """
                UPDATE control_settings
                SET soil_target = 60, soil_min = 30, soil_max = 85, soil_tolerance = 5
                WHERE soil_target > 100 OR soil_min > 100 OR soil_max > 100 OR soil_tolerance > 100;
                """,
            ):
                cur.execute(col_sql)

            # 4. Action logs & Alert logs with device_id
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS control_action_logs (
                    id SERIAL PRIMARY KEY,
                    device_id VARCHAR(64) NOT NULL DEFAULT 'default',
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
            cur.execute(
                "ALTER TABLE control_action_logs ADD COLUMN IF NOT EXISTS device_id VARCHAR(64) NOT NULL DEFAULT 'default';"
            )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS alert_logs (
                    id SERIAL PRIMARY KEY,
                    device_id VARCHAR(64) NOT NULL DEFAULT 'default',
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
            cur.execute(
                "ALTER TABLE alert_logs ADD COLUMN IF NOT EXISTS device_id VARCHAR(64) NOT NULL DEFAULT 'default';"
            )

            cur.execute("""
                CREATE TABLE IF NOT EXISTS control_presets (
                    id SERIAL PRIMARY KEY,
                    name VARCHAR(100) UNIQUE NOT NULL,
                    settings JSONB NOT NULL
                )
            """)

            # 5. Seed existing 'default' board into sensor_sets as position '0a' if sensor_sets is empty
            cur.execute("SELECT COUNT(*) FROM sensor_sets;")
            if cur.fetchone()[0] == 0:
                cur.execute(
                    """
                    INSERT INTO sensor_sets (device_id, grid_row, grid_col, position_name)
                    VALUES ('default', 0, 'a', '0a')
                    ON CONFLICT (device_id) DO NOTHING;
                    """
                )
                cur.execute(
                    """
                    INSERT INTO control_settings (device_id)
                    VALUES ('default')
                    ON CONFLICT (device_id) DO NOTHING;
                    """
                )

    discover_new_devices()


def discover_new_devices():
    """Scan sensor tables for any new ESP32 device_ids and register them as unassigned (pending position)."""
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT DISTINCT device_id FROM (
                    SELECT device_id FROM dht11_readings
                    UNION
                    SELECT device_id FROM water_level_readings
                    UNION
                    SELECT device_id FROM soil_moisture_readings
                ) d
                WHERE device_id IS NOT NULL AND device_id <> '';
                """
            )
            found = [r[0] for r in cur.fetchall()]
            for dev_id in found:
                cur.execute(
                    """
                    INSERT INTO sensor_sets (device_id, grid_row, grid_col, position_name)
                    VALUES (%s, NULL, NULL, NULL)
                    ON CONFLICT (device_id) DO NOTHING;
                    """,
                    (dev_id,),
                )
                cur.execute(
                    """
                    INSERT INTO control_settings (device_id)
                    VALUES (%s)
                    ON CONFLICT (device_id) DO NOTHING;
                    """,
                    (dev_id,),
                )


def register_device(device_id):
    """Ensure a validated device_id exists in sensor_sets (initially unassigned) and control_settings."""
    dev_id = sanitize_device_id(device_id)
    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                INSERT INTO sensor_sets (device_id, grid_row, grid_col, position_name)
                VALUES (%s, NULL, NULL, NULL)
                ON CONFLICT (device_id) DO NOTHING;
                """,
                (dev_id,),
            )
            cur.execute(
                """
                INSERT INTO control_settings (device_id)
                VALUES (%s)
                ON CONFLICT (device_id) DO NOTHING;
                """,
                (dev_id,),
            )
            cur.execute("SELECT * FROM sensor_sets WHERE device_id = %s;", (dev_id,))
            return _serialize_row(cur.fetchone())


def list_sensor_sets():
    """Return all registered ESP32 sets ordered by grid position (unassigned last)."""
    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT * FROM sensor_sets
                ORDER BY
                    (position_name IS NULL) ASC,
                    grid_row ASC NULLS LAST,
                    grid_col ASC NULLS LAST,
                    created_at ASC;
                """
            )
            return [_serialize_row(r) for r in cur.fetchall()]


def assign_set_position(device_id, grid_row, grid_col):
    """Assign an ESP32 device_id to a grid position (e.g., row=0, col='a' -> '0a')."""
    dev_id = sanitize_device_id(device_id)

    try:
        row_num = int(grid_row)
    except (TypeError, ValueError):
        raise ValueError("Row must be an integer (0, 1, 2, ...).")
    if row_num < 0 or row_num > 99:
        raise ValueError("Row must be between 0 and 99.")

    col_str = str(grid_col or "").strip().lower()
    if not re.fullmatch(r"[a-z]{1,2}", col_str):
        raise ValueError("Column must be a letter (a-z).")

    pos_name = f"{row_num}{col_str}"

    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT device_id FROM sensor_sets WHERE position_name = %s AND device_id <> %s;",
                (pos_name, dev_id),
            )
            conflict = cur.fetchone()
            if conflict:
                raise ValueError(f"Position '{pos_name}' is already assigned to device '{conflict['device_id']}'.")

            cur.execute(
                """
                INSERT INTO sensor_sets (device_id, grid_row, grid_col, position_name, updated_at)
                VALUES (%s, %s, %s, %s, CURRENT_TIMESTAMP)
                ON CONFLICT (device_id) DO UPDATE
                SET grid_row = EXCLUDED.grid_row,
                    grid_col = EXCLUDED.grid_col,
                    position_name = EXCLUDED.position_name,
                    updated_at = CURRENT_TIMESTAMP
                RETURNING *;
                """,
                (dev_id, row_num, col_str, pos_name),
            )
            row = _serialize_row(cur.fetchone())
            cur.execute(
                "INSERT INTO control_settings (device_id) VALUES (%s) ON CONFLICT (device_id) DO NOTHING;",
                (dev_id,),
            )
            return row


def unassign_set_position(device_id):
    """Clear a board's grid position so it becomes unassigned again."""
    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                UPDATE sensor_sets
                SET grid_row = NULL, grid_col = NULL, position_name = NULL, updated_at = CURRENT_TIMESTAMP
                WHERE device_id = %s
                RETURNING *;
                """,
                (str(device_id).strip(),),
            )
            return _serialize_row(cur.fetchone())


def list_presets():
    with get_db_connection() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT id, name, settings FROM control_presets ORDER BY name")
        return cur.fetchall()


def get_preset(preset_id):
    with get_db_connection() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT id, name, settings FROM control_presets WHERE id = %s", (preset_id,))
        return cur.fetchone()


def save_preset(name, settings, preset_id=None):
    with get_db_connection() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        if preset_id is None:
            cur.execute("""
                INSERT INTO control_presets (name, settings) VALUES (%s, %s)
                ON CONFLICT (name) DO NOTHING RETURNING id, name, settings
            """, (name, Json(settings)))
        else:
            cur.execute("""
                UPDATE control_presets SET settings = %s WHERE id = %s
                RETURNING id, name, settings
            """, (Json(settings), preset_id))
        return cur.fetchone()


def delete_preset(preset_id):
    with get_db_connection() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM control_presets WHERE id = %s", (preset_id,))
        return cur.rowcount


def get_settings(device_id=DEFAULT_DEVICE_ID):
    dev_id = str(device_id or DEFAULT_DEVICE_ID).strip()
    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "INSERT INTO control_settings (device_id) VALUES (%s) ON CONFLICT (device_id) DO NOTHING;",
                (dev_id,),
            )
            cur.execute("SELECT * FROM control_settings WHERE device_id = %s;", (dev_id,))
            return _serialize_row(cur.fetchone())


def update_settings(payload, device_id=DEFAULT_DEVICE_ID):
    dev_id = str(device_id or DEFAULT_DEVICE_ID).strip()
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

    current = get_settings(dev_id)
    merged = dict(current)
    for key, cast in allowed.items():
        if key in payload and payload[key] is not None:
            if cast is bool:
                val = payload[key]
                merged[key] = val if isinstance(val, bool) else str(val).lower() in ("true", "1", "yes", "on")
            else:
                merged[key] = cast(payload[key])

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
                WHERE device_id = %s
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
                    dev_id,
                ),
            )
            return _serialize_row(cur.fetchone())


def get_latest_sensor_readings(device_id=DEFAULT_DEVICE_ID):
    """Fetch latest DHT11, water level, and dirt moisture readings + DB clock ages in a single SQL roundtrip."""
    dev_id = str(device_id or DEFAULT_DEVICE_ID).strip()
    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT
                    d.temperature,
                    d.humidity,
                    d.recorded_at AS dht_recorded_at,
                    EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - d.recorded_at))::FLOAT AS dht_age_seconds,
                    w.water_level_raw,
                    w.recorded_at AS water_recorded_at,
                    EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - w.recorded_at))::FLOAT AS water_age_seconds,
                    s.soil_moisture_raw,
                    s.recorded_at AS soil_recorded_at,
                    EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - s.recorded_at))::FLOAT AS soil_age_seconds
                FROM (SELECT 1) AS _one
                LEFT JOIN LATERAL (
                    SELECT temperature, humidity, recorded_at
                    FROM dht11_readings
                    WHERE device_id = %s
                    ORDER BY recorded_at DESC
                    LIMIT 1
                ) d ON TRUE
                LEFT JOIN LATERAL (
                    SELECT water_level_raw, recorded_at
                    FROM water_level_readings
                    WHERE device_id = %s
                    ORDER BY recorded_at DESC
                    LIMIT 1
                ) w ON TRUE
                LEFT JOIN LATERAL (
                    SELECT soil_moisture_raw, recorded_at
                    FROM soil_moisture_readings
                    WHERE device_id = %s
                    ORDER BY recorded_at DESC
                    LIMIT 1
                ) s ON TRUE;
                """,
                (dev_id, dev_id, dev_id),
            )
            row = _serialize_row(cur.fetchone()) or {}

    return {
        "device_id": dev_id,
        "temperature": row.get("temperature"),
        "humidity": row.get("humidity"),
        "dht_recorded_at": row.get("dht_recorded_at"),
        "dht_age_seconds": round(max(0.0, float(row["dht_age_seconds"])), 1)
        if row.get("dht_age_seconds") is not None
        else None,
        "water_level_raw": row.get("water_level_raw"),
        "water_recorded_at": row.get("water_recorded_at"),
        "water_age_seconds": round(max(0.0, float(row["water_age_seconds"])), 1)
        if row.get("water_age_seconds") is not None
        else None,
        "soil_moisture_raw": row.get("soil_moisture_raw"),
        "soil_recorded_at": row.get("soil_recorded_at"),
        "soil_age_seconds": round(max(0.0, float(row["soil_age_seconds"])), 1)
        if row.get("soil_age_seconds") is not None
        else None,
    }


def get_sensor_history(device_id=DEFAULT_DEVICE_ID, limit=60):
    """Fetch chronological recent sensor history for a specific device_id."""
    dev_id = str(device_id or DEFAULT_DEVICE_ID).strip()
    limit = max(5, min(int(limit), 2000))
    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT temperature, humidity, recorded_at
                FROM (
                    SELECT temperature, humidity, recorded_at
                    FROM dht11_readings
                    WHERE device_id = %s
                    ORDER BY recorded_at DESC
                    LIMIT %s
                ) sub
                ORDER BY recorded_at ASC;
                """,
                (dev_id, limit),
            )
            dht_rows = [_serialize_row(r) for r in cur.fetchall()]

            cur.execute(
                """
                SELECT water_level_raw, recorded_at
                FROM (
                    SELECT water_level_raw, recorded_at
                    FROM water_level_readings
                    WHERE device_id = %s
                    ORDER BY recorded_at DESC
                    LIMIT %s
                ) sub
                ORDER BY recorded_at ASC;
                """,
                (dev_id, limit),
            )
            water_rows = [_serialize_row(r) for r in cur.fetchall()]

            cur.execute(
                """
                SELECT soil_moisture_raw, recorded_at
                FROM (
                    SELECT soil_moisture_raw, recorded_at
                    FROM soil_moisture_readings
                    WHERE device_id = %s
                    ORDER BY recorded_at DESC
                    LIMIT %s
                ) sub
                ORDER BY recorded_at ASC;
                """,
                (dev_id, limit),
            )
            soil_rows = [_serialize_row(r) for r in cur.fetchall()]

    return {"device_id": dev_id, "dht11": dht_rows, "water_level": water_rows, "soil_moisture": soil_rows}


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
    device_id=DEFAULT_DEVICE_ID,
):
    dev_id = str(device_id or DEFAULT_DEVICE_ID).strip()
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO control_action_logs (
                    device_id, parameter, actuator, action, intensity_percent,
                    current_value, target_value, delta, reason, source
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s);
                """,
                (
                    dev_id,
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


def get_control_action_logs(limit=50, parameter=None, device_id=None):
    limit = max(1, min(int(limit), 200))
    clauses = []
    params = []
    if device_id:
        clauses.append("device_id = %s")
        params.append(str(device_id).strip())
    if parameter and parameter in ("water_level", "soil_moisture", "temperature", "humidity"):
        clauses.append("parameter = %s")
        params.append(parameter)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(limit)
    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                f"""
                SELECT * FROM control_action_logs
                {where_sql}
                ORDER BY id DESC
                LIMIT %s;
                """,
                tuple(params),
            )
            return [_serialize_row(r) for r in cur.fetchall()]


def insert_alert_log(
    parameter,
    severity,
    current_value,
    threshold_min,
    threshold_max,
    message,
    device_id=DEFAULT_DEVICE_ID,
):
    dev_id = str(device_id or DEFAULT_DEVICE_ID).strip()
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO alert_logs (
                    device_id, parameter, severity, current_value,
                    threshold_min, threshold_max, message
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s);
                """,
                (
                    dev_id,
                    parameter,
                    severity,
                    float(current_value),
                    float(threshold_min),
                    float(threshold_max),
                    message,
                ),
            )


def get_alert_logs(limit=50, unacknowledged_only=False, device_id=None):
    limit = max(1, min(int(limit), 200))
    clauses = []
    params = []
    if device_id:
        clauses.append("device_id = %s")
        params.append(str(device_id).strip())
    if unacknowledged_only:
        clauses.append("acknowledged = FALSE")

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(limit)
    with get_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                f"""
                SELECT * FROM alert_logs
                {where_sql}
                ORDER BY id DESC
                LIMIT %s;
                """,
                tuple(params),
            )
            return [_serialize_row(r) for r in cur.fetchall()]


def acknowledge_alert(alert_id):
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE alert_logs SET acknowledged = TRUE WHERE id = %s;", (int(alert_id),))
            return cur.rowcount > 0


def acknowledge_all_alerts(device_id=None):
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            if device_id:
                cur.execute(
                    "UPDATE alert_logs SET acknowledged = TRUE WHERE acknowledged = FALSE AND device_id = %s;",
                    (str(device_id).strip(),),
                )
            else:
                cur.execute("UPDATE alert_logs SET acknowledged = TRUE WHERE acknowledged = FALSE;")
            return cur.rowcount
