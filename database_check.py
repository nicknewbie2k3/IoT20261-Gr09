import datetime
import psycopg2
from psycopg2 import sql

import db

DATABASE_URL = db.CONFIG["DATABASE_URL"]
if not DATABASE_URL:
    raise SystemExit("DATABASE_URL is not configured. Copy config.example.txt to config.txt and set DATABASE_URL.")

try:
    conn = psycopg2.connect(DATABASE_URL)
    cursor = conn.cursor()

    cursor.execute(
        """
        SELECT table_name
        FROM information_schema.tables
        WHERE table_schema = 'public'
        ORDER BY table_name;
        """
    )
    tables = cursor.fetchall()

    if not tables:
        print("No tables found in the database yet.")
    else:
        print(f"\n--- FOUND {len(tables)} TABLES IN DATABASE ---")

        for (table_name,) in tables:
            print("\n==============================")
            print(f" TABLE: {table_name}")
            print("==============================")

            try:
                tbl = sql.Identifier(table_name)
                cursor.execute(sql.SQL("SELECT * FROM {} LIMIT 0;").format(tbl))
                col_names = [desc[0] for desc in cursor.description]
                print(f"Columns: {col_names}")

                cursor.execute(sql.SQL("SELECT * FROM {} LIMIT 5;").format(tbl))
                rows = cursor.fetchall()

                if not rows:
                    print(" (Table is currently empty)")
                else:
                    print(f" Latest {len(rows)} row(s):")
                    for row in rows:
                        cleaned_row = [
                            val.strftime("%Y-%m-%d %H:%M:%S") if isinstance(val, datetime.datetime) else val
                            for val in row
                        ]
                        print(f"   {tuple(cleaned_row)}")
            except Exception as table_err:
                print(f" Could not read table {table_name}: {table_err}")

    cursor.close()
    conn.close()

except Exception as e:
    print(f"Database Connection Error: {e}")
