import sqlite3
import json
from pathlib import Path
from datetime import datetime, timedelta

DB_PATH = Path(__file__).resolve().parent / "traffic.db"

def connect():
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection

def init_db():
    with connect() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS processing_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_name TEXT NOT NULL,
                created_at TEXT NOT NULL,
                total_vehicles INTEGER NOT NULL DEFAULT 0,
                counts_json TEXT NOT NULL DEFAULT '{}',
                output_name TEXT,
                status TEXT NOT NULL,
                message TEXT,
                total_helmets INTEGER DEFAULT 0,
                total_violations INTEGER DEFAULT 0,
                violations_json TEXT DEFAULT '[]',
                total_plates INTEGER DEFAULT 0,
                plates_json TEXT DEFAULT '[]'
            )
        """)

        # Migration: Ensure Phase 3 & 4 columns exist in processing_sessions
        cursor = conn.execute("PRAGMA table_info(processing_sessions)")
        existing_cols = {row["name"] for row in cursor.fetchall()}
        if "total_helmets" not in existing_cols:
            conn.execute("ALTER TABLE processing_sessions ADD COLUMN total_helmets INTEGER DEFAULT 0")
        if "total_violations" not in existing_cols:
            conn.execute("ALTER TABLE processing_sessions ADD COLUMN total_violations INTEGER DEFAULT 0")
        if "violations_json" not in existing_cols:
            conn.execute("ALTER TABLE processing_sessions ADD COLUMN violations_json TEXT DEFAULT '[]'")
        if "total_plates" not in existing_cols:
            conn.execute("ALTER TABLE processing_sessions ADD COLUMN total_plates INTEGER DEFAULT 0")
        if "plates_json" not in existing_cols:
            conn.execute("ALTER TABLE processing_sessions ADD COLUMN plates_json TEXT DEFAULT '[]'")

        # Phase 4 Table: Number Plate Records
        conn.execute("""
            CREATE TABLE IF NOT EXISTS number_plates (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER,
                source_name TEXT NOT NULL,
                track_id INTEGER,
                vehicle_type TEXT,
                plate_text TEXT NOT NULL,
                confidence REAL DEFAULT 0.0,
                status TEXT NOT NULL,
                snapshot_path TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (session_id) REFERENCES processing_sessions(id)
            )
        """)

        # Phase 5 Table: Dedicated Traffic Violations Table
        conn.execute("""
            CREATE TABLE IF NOT EXISTS traffic_violations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER,
                source_name TEXT NOT NULL,
                track_id INTEGER NOT NULL,
                vehicle_type TEXT NOT NULL,
                license_plate TEXT NOT NULL DEFAULT 'UNVERIFIED',
                plate_snapshot TEXT,
                violation_type TEXT NOT NULL,
                rule_section TEXT NOT NULL,
                confidence REAL NOT NULL DEFAULT 0.0,
                status TEXT NOT NULL DEFAULT 'Pending Review',
                evidence_snapshot TEXT NOT NULL,
                timestamp_str TEXT NOT NULL,
                frame_number INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                notes TEXT DEFAULT '',
                fine_amount INTEGER NOT NULL DEFAULT 1000,
                UNIQUE(session_id, track_id, violation_type),
                FOREIGN KEY (session_id) REFERENCES processing_sessions(id)
            )
        """)

def save_session(
    source_name,
    total,
    counts,
    output_name,
    status,
    message="",
    total_helmets=0,
    total_violations=0,
    violations=None,
    total_plates=0,
    plates=None
):
    if violations is None:
        violations = []
    if plates is None:
        plates = []

    created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    with connect() as conn:
        cursor = conn.execute("""
            INSERT INTO processing_sessions
            (source_name, created_at, total_vehicles, counts_json, output_name, status, message, total_helmets, total_violations, violations_json, total_plates, plates_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            source_name,
            created_at,
            int(total),
            json.dumps(counts),
            output_name,
            status,
            message,
            int(total_helmets),
            int(total_violations),
            json.dumps(violations),
            int(total_plates),
            json.dumps(plates)
        ))
        session_id = cursor.lastrowid

        # Insert individual plates into number_plates table
        for p in plates:
            conn.execute("""
                INSERT INTO number_plates
                (session_id, source_name, track_id, vehicle_type, plate_text, confidence, status, snapshot_path, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                session_id,
                source_name,
                p.get("track_id"),
                p.get("vehicle_type", "Vehicle"),
                p.get("plate_text", "UNVERIFIED"),
                float(p.get("confidence", 0.0)),
                p.get("status", "UNVERIFIED"),
                p.get("snapshot_path"),
                created_at
            ))

        # Insert violations into traffic_violations table (deduplicated by UNIQUE constraint)
        for v in violations:
            v_type = v.get("violation_type", "No Helmet Violation")
            rule = "Section 129 MVA" if "Helmet" in v_type else ("Section 128 MVA (Safety Rule)" if "Triple" in v_type else "Section 119/177 MVA (Signal Rule)")
            try:
                conn.execute("""
                    INSERT OR IGNORE INTO traffic_violations
                    (session_id, source_name, track_id, vehicle_type, license_plate, plate_snapshot, violation_type, rule_section, confidence, status, evidence_snapshot, timestamp_str, frame_number, created_at, notes, fine_amount)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    session_id,
                    source_name,
                    int(v.get("track_id", 0)),
                    v.get("vehicle_type", "Vehicle"),
                    v.get("license_plate", "UNVERIFIED"),
                    v.get("plate_snapshot"),
                    v_type,
                    rule,
                    float(v.get("conf", 0.75)),
                    v.get("status", "Pending Review"),
                    v.get("snapshot", ""),
                    v.get("time_str", "00:00"),
                    int(v.get("frame", 0)),
                    created_at,
                    v.get("notes", ""),
                    int(v.get("fine_amount", 1000))
                ))
            except Exception:
                pass

    return session_id

def get_dashboard_stats():
    with connect() as conn:
        rows = conn.execute("""
            SELECT *
            FROM processing_sessions WHERE status='completed'
        """).fetchall()

        plate_count = conn.execute("""
            SELECT COUNT(*) as count FROM number_plates
        """).fetchone()["count"]

        violation_count = conn.execute("""
            SELECT COUNT(*) as count FROM traffic_violations
        """).fetchone()["count"]

        pending_review_count = conn.execute("""
            SELECT COUNT(*) as count FROM traffic_violations WHERE status = 'Pending Review'
        """).fetchone()["count"]

    totals = {
        "vehicles": 0,
        "car": 0,
        "motorcycle": 0,
        "bus": 0,
        "truck": 0,
        "bicycle": 0,
        "helmets": 0,
        "violations": violation_count,
        "pending_violations": pending_review_count,
        "plates": plate_count
    }
    for row in rows:
        totals["vehicles"] += int(row["total_vehicles"] or 0)
        counts = json.loads(row["counts_json"] or "{}")
        for key in ["car", "motorcycle", "bus", "truck", "bicycle"]:
            totals[key] += int(counts.get(key, 0))

        col_keys = row.keys()
        if "total_helmets" in col_keys and row["total_helmets"] is not None:
            totals["helmets"] += int(row["total_helmets"])
        elif "with_helmet" in counts:
            totals["helmets"] += int(counts["with_helmet"])

    return totals

def get_recent_sessions(limit=8):
    with connect() as conn:
        rows = conn.execute("""
            SELECT * FROM processing_sessions
            ORDER BY id DESC LIMIT ?
        """, (limit,)).fetchall()
    output = []
    for row in rows:
        item = dict(row)
        item["counts"] = json.loads(item.pop("counts_json") or "{}")
        if "violations_json" in item:
            item["violations"] = json.loads(item.pop("violations_json") or "[]")
        else:
            item["violations"] = []
        if "plates_json" in item:
            item["plates"] = json.loads(item.pop("plates_json") or "[]")
        else:
            item["plates"] = []
        item["total_helmets"] = item.get("total_helmets", 0) or 0
        item["total_violations"] = item.get("total_violations", 0) or 0
        item["total_plates"] = item.get("total_plates", 0) or 0
        output.append(item)
    return output

def get_all_plates(limit=100):
    with connect() as conn:
        rows = conn.execute("""
            SELECT * FROM number_plates
            ORDER BY id DESC LIMIT ?
        """, (limit,)).fetchall()
    return [dict(r) for r in rows]

def get_traffic_violations(violation_type=None, status=None, date_query=None, limit=100):
    """
    Retrieve violations with optional filters for type, status, and date.
    """
    query = "SELECT * FROM traffic_violations WHERE 1=1"
    params = []

    if violation_type and violation_type != "ALL":
        query += " AND violation_type = ?"
        params.append(violation_type)

    if status and status != "ALL":
        query += " AND status = ?"
        params.append(status)

    if date_query:
        query += " AND created_at LIKE ?"
        params.append(f"{date_query}%")

    query += " ORDER BY id DESC LIMIT ?"
    params.append(limit)

    with connect() as conn:
        rows = conn.execute(query, tuple(params)).fetchall()
    return [dict(r) for r in rows]

def get_violation_counts_by_category():
    """
    Get aggregated violation counts grouped by category and status.
    """
    with connect() as conn:
        rows = conn.execute("""
            SELECT violation_type, COUNT(*) as cnt
            FROM traffic_violations
            GROUP BY violation_type
        """).fetchall()

        status_rows = conn.execute("""
            SELECT status, COUNT(*) as cnt
            FROM traffic_violations
            GROUP BY status
        """).fetchall()

    category_counts = {
        "No Helmet Violation": 0,
        "Triple Riding Violation": 0,
        "Red Light Violation": 0,
    }
    for r in rows:
        category_counts[r["violation_type"]] = r["cnt"]

    status_counts = {
        "Pending Review": 0,
        "Confirmed": 0,
        "Dismissed": 0,
    }
    for r in status_rows:
        status_counts[r["status"]] = r["cnt"]

    total = sum(category_counts.values())
    return {
        "categories": category_counts,
        "statuses": status_counts,
        "total": total
    }

def update_violation_status(violation_id, new_status, notes=""):
    """
    Update verification status (Pending Review -> Confirmed or Dismissed).
    """
    with connect() as conn:
        conn.execute("""
            UPDATE traffic_violations
            SET status = ?, notes = ?
            WHERE id = ?
        """, (new_status, notes, violation_id))
