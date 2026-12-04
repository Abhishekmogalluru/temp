import sqlite3
import json
import os
from pathlib import Path
from datetime import datetime, timedelta

DB_PATH = Path(os.environ.get("DATABASE_URL", Path(__file__).resolve().parent / "traffic.db"))


def connect():
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection


def init_db():
    conn = connect()
    try:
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
        conn.execute("""
            CREATE TABLE IF NOT EXISTS challans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                challan_no TEXT NOT NULL UNIQUE,
                session_id INTEGER,
                violation_id INTEGER,
                source_name TEXT NOT NULL,
                track_id INTEGER NOT NULL,
                vehicle_type TEXT NOT NULL,
                license_plate TEXT NOT NULL DEFAULT 'UNVERIFIED',
                violation_type TEXT NOT NULL,
                rule_section TEXT NOT NULL,
                fine_amount INTEGER NOT NULL DEFAULT 1000,
                status TEXT NOT NULL DEFAULT 'Pending',
                evidence_snapshot TEXT NOT NULL,
                plate_snapshot TEXT,
                created_at TEXT NOT NULL,
                due_date TEXT NOT NULL,
                location TEXT NOT NULL DEFAULT 'Junction Cam-01, Sector 4',
                FOREIGN KEY (violation_id) REFERENCES traffic_violations(id),
                FOREIGN KEY (session_id) REFERENCES processing_sessions(id),
                UNIQUE(violation_id, status)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                violation_type TEXT NOT NULL,
                severity TEXT NOT NULL DEFAULT 'LOW',
                status TEXT NOT NULL DEFAULT 'unread',
                timestamp_str TEXT NOT NULL,
                track_id INTEGER,
                session_id INTEGER,
                evidence_path TEXT,
                alert_id TEXT UNIQUE,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        try:
            conn.execute("CREATE INDEX idx_alerts_alert_id ON alerts(alert_id)")
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute("ALTER TABLE challans ADD COLUMN violation_id INTEGER")
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute("UPDATE challans SET status = 'Pending' WHERE status IN ('Unpaid', 'Pending Review')")
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute("CREATE INDEX idx_challans_violation_id ON challans(violation_id)")
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute("CREATE INDEX idx_challans_status ON challans(status)")
        except sqlite3.OperationalError:
            pass
        conn.execute("""
            CREATE TABLE IF NOT EXISTS traffic_density_config (
                id INTEGER PRIMARY KEY DEFAULT 1,
                low_threshold INTEGER DEFAULT 30,
                medium_threshold INTEGER DEFAULT 70,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        try:
            conn.execute("INSERT INTO traffic_density_config (low_threshold, medium_threshold) VALUES (30, 70)")
        except sqlite3.IntegrityError:
            pass
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'monitor',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                account_status TEXT DEFAULT 'active'
            )
        """)
        try:
            conn.execute("CREATE UNIQUE INDEX idx_users_username ON users(username)")
        except sqlite3.OperationalError:
            pass
        # Wrong-Way Violation Table (Phase 13)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS wrong_way_violations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tracking_id INTEGER NOT NULL,
                vehicle_type TEXT NOT NULL,
                confidence REAL NOT NULL,
                detected_direction TEXT NOT NULL,
                expected_direction TEXT NOT NULL,
                camera_id TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                evidence_image_path TEXT,
                review_status TEXT NOT NULL DEFAULT 'PENDING',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
    finally:
        conn.close()


def save_session(source_name, total, counts, output_name, status, message="",
                 total_helmets=0, total_violations=0, violations=None, total_plates=0, plates=None):
    if violations is None:
        violations = []
    if plates is None:
        plates = []
    created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = connect()
    try:
        cursor = conn.execute(
            "INSERT INTO processing_sessions (source_name, created_at, total_vehicles, counts_json, output_name, status, message, total_helmets, total_violations, violations_json, total_plates, plates_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (source_name, created_at, int(total), json.dumps(counts), output_name, status, message,
             int(total_helmets), int(total_violations), json.dumps(violations), int(total_plates), json.dumps(plates)))
        session_id = cursor.lastrowid
        for p in plates:
            conn.execute("INSERT INTO number_plates (session_id, source_name, track_id, vehicle_type, plate_text, confidence, status, snapshot_path, created_at) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (session_id, source_name, p.get("track_id"), p.get("vehicle_type", "Vehicle"),
                          p.get("plate_text", "UNVERIFIED"), float(p.get("confidence", 0.0)),
                          p.get("status", "UNVERIFIED"), p.get("snapshot_path"), created_at))
        for v in violations:
            v_type = v.get("violation_type", "No Helmet Violation")
            rule = "Section 129 MVA" if "Helmet" in v_type else ("Section 128 MVA (Safety Rule)" if "Triple" in v_type else "Section 119/177 MVA (Signal Rule)")
            try:
                conn.execute("INSERT OR IGNORE INTO traffic_violations "
                             "(session_id, source_name, track_id, vehicle_type, license_plate, plate_snapshot, violation_type, rule_section, confidence, status, evidence_snapshot, timestamp_str, frame_number, created_at, notes, fine_amount) "
                             "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                             (session_id, source_name, int(v.get("track_id", 0)), v.get("vehicle_type", "Vehicle"),
                              v.get("license_plate", "UNVERIFIED"), v.get("plate_snapshot"), v_type, rule,
                              float(v.get("conf", 0.75)), v.get("status", "Pending Review"),
                              v.get("snapshot") or "", v.get("time_str", "00:00"), int(v.get("frame", 0)), created_at,
                              v.get("notes", ""), int(v.get("fine_amount", 1000))))
                # Also insert into helmet_violations table if this is a helmet violation
                if "Helmet" in v_type:
                    conn.execute("INSERT INTO helmet_violations "
                                 "(track_id, session_id, vehicle_type, violation_type, confidence, timestamp_str, frame_number, evidence_snapshot, status, created_at) "
                                 "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                 (int(v.get("track_id", 0)), session_id, v.get("vehicle_type", "Vehicle"),
                                  v.get("violation_type", "No Helmet Violation"),
                                  float(v.get("conf", 0.75)), v.get("time_str", "00:00"), int(v.get("frame", 0)),
                                  v.get("snapshot") or "", v.get("status", "Pending Review"), created_at))
            except sqlite3.IntegrityError as e:
                raise
            except Exception as e:
                raise
        conn.commit()
        return session_id
    finally:
        conn.close()


def get_dashboard_stats():
    conn = connect()
    try:
        rows = conn.execute("SELECT * FROM processing_sessions WHERE status='completed'").fetchall()
        plate_count = conn.execute("SELECT COUNT(*) as count FROM number_plates").fetchone()["count"]
        violation_count = conn.execute("SELECT COUNT(*) as count FROM traffic_violations").fetchone()["count"]
        pending_review_count = conn.execute("SELECT COUNT(*) as count FROM traffic_violations WHERE status = 'Pending Review'").fetchone()["count"]
        lane_violation_count = conn.execute("SELECT COUNT(*) as count FROM lane_violations").fetchone()["count"]
        pending_lane_violations = conn.execute("SELECT COUNT(*) as count FROM lane_violations WHERE status = 'Pending Review'").fetchone()["count"]
        try:
            parking_violation_count = conn.execute("SELECT COUNT(*) as count FROM parking_violations").fetchone()["count"]
            pending_parking_violations = conn.execute("SELECT COUNT(*) as count FROM parking_violations WHERE status = 'Pending Review'").fetchone()["count"]
            parking_zone_count = conn.execute("SELECT COUNT(*) as count FROM parking_zones").fetchone()["count"]
        except sqlite3.OperationalError:
            parking_violation_count = 0
            pending_parking_violations = 0
            parking_zone_count = 0
        try:
            seatbelt_violation_count = conn.execute("SELECT COUNT(*) as count FROM seatbelt_violations").fetchone()["count"]
            pending_seatbelt_violations = conn.execute("SELECT COUNT(*) as count FROM seatbelt_violations WHERE status = 'Pending Review'").fetchone()["count"]
        except sqlite3.OperationalError:
            seatbelt_violation_count = 0
            pending_seatbelt_violations = 0
        try:
            mobile_phone_violation_count = conn.execute("SELECT COUNT(*) as count FROM mobile_phone_violations").fetchone()["count"]
            pending_mobile_phone_violations = conn.execute("SELECT COUNT(*) as count FROM mobile_phone_violations WHERE status = 'Pending Review'").fetchone()["count"]
        except sqlite3.OperationalError:
            mobile_phone_violation_count = 0
            pending_mobile_phone_violations = 0
    finally:
        conn.close()
    totals = {"vehicles": 0, "car": 0, "motorcycle": 0, "bus": 0, "truck": 0, "bicycle": 0,
              "helmets": 0, "violations": violation_count, "pending_violations": pending_review_count, "plates": plate_count,
              "lane_violations": lane_violation_count, "pending_lane_violations": pending_lane_violations,
              "parking_violations": parking_violation_count,
              "pending_parking_violations": pending_parking_violations,
              "parking_zones": parking_zone_count,
              "seatbelt_violations": seatbelt_violation_count,
              "pending_seatbelt_violations": pending_seatbelt_violations,
              "mobile_phone_violations": mobile_phone_violation_count,
              "pending_mobile_phone_violations": pending_mobile_phone_violations}
    for row in rows:
        totals["vehicles"] += int(row["total_vehicles"] or 0)
        counts = json.loads(row["counts_json"] or "{}")
        for key in ["car", "motorcycle", "bus", "truck", "bicycle"]:
            totals[key] += int(counts.get(key, 0))
        if "total_helmets" in row and row["total_helmets"] is not None:
            totals["helmets"] += int(row["total_helmets"])
        elif "with_helmet" in counts:
            totals["helmets"] += int(counts["with_helmet"])
    return totals


def get_session(session_id):
    """Return a single processing session row by id, or None."""
    conn = connect()
    try:
        row = conn.execute(
            "SELECT * FROM processing_sessions WHERE id = ?", (int(session_id),)
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def get_session_by_id(session_id):
    return get_session(session_id)


def get_recent_sessions(limit=8):
    conn = connect()
    try:
        rows = conn.execute("SELECT * FROM processing_sessions ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    finally:
        conn.close()
    output = []
    for row in rows:
        item = dict(row)
        item["counts"] = json.loads(item.pop("counts_json") or "{}")
        item["violations"] = json.loads(item.pop("violations_json") or "[]")
        item["plates"] = json.loads(item.pop("plates_json") or "[]")
        item["total_helmets"] = item.get("total_helmets", 0) or 0
        item["total_violations"] = item.get("total_violations", 0) or 0
        item["total_plates"] = item.get("total_plates", 0) or 0
        output.append(item)
    return output


def get_all_plates(limit=100):
    conn = connect()
    try:
        rows = conn.execute("SELECT * FROM number_plates ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def get_traffic_violations(violation_type=None, status=None, date_from=None, date_to=None, limit=100):
    conn = connect()
    try:
        query = "SELECT * FROM traffic_violations WHERE 1=1"
        params = []
        if violation_type and violation_type != "ALL":
            query += " AND violation_type = ?"
            params.append(violation_type)
        if status and status != "ALL":
            query += " AND status = ?"
            params.append(status)
        if date_from:
            query += " AND created_at >= ?"
            params.append(date_from)
        if date_to:
            query += " AND created_at <= ?"
            params.append(date_to)
        query += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        rows = conn.execute(query, tuple(params)).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def get_violation_counts_by_category():
    conn = connect()
    try:
        rows = conn.execute("SELECT violation_type, COUNT(*) as cnt FROM traffic_violations GROUP BY violation_type").fetchall()
        status_rows = conn.execute("SELECT status, COUNT(*) as cnt FROM traffic_violations GROUP BY status").fetchall()
        lane_rows = conn.execute("SELECT violation_type, COUNT(*) as cnt FROM lane_violations GROUP BY violation_type").fetchall()
    finally:
        conn.close()
    category_counts = {"No Helmet Violation": 0, "Triple Riding Violation": 0, "Red Light Violation": 0}
    for r in rows:
        category_counts[r["violation_type"]] = r["cnt"]
    # Add lane violation category if not already present
    if "Lane Violation" not in category_counts:
        category_counts["Lane Violation"] = 0
    status_counts = {"Pending Review": 0, "Confirmed": 0, "Dismissed": 0}
    for r in status_rows:
        status_counts[r["status"]] = r["cnt"]
    # Add lane violation statuses
    for r in lane_rows:
        if r["violation_type"] not in status_counts:
            status_counts[r["violation_type"]] = r["cnt"]
        else:
            status_counts[r["violation_type"]] = status_counts.get(r["violation_type"], 0) + r["cnt"]
    total = sum(category_counts.values())
    return {"categories": category_counts, "statuses": status_counts, "total": total}


def update_violation_status(violation_id, new_status, notes=""):
    conn = connect()
    try:
        conn.execute("UPDATE traffic_violations SET status = ?, notes = ? WHERE id = ?", (new_status, notes, violation_id))
        conn.commit()
    finally:
        conn.close()


def get_processing_sessions(limit=50, violation_type=None, status=None, date_from=None, date_to=None):
    conn = connect()
    try:
        query = """SELECT ps.*, json_extract(ps.counts_json, '$.car') as car_count,
                       json_extract(ps.counts_json, '$.motorcycle') as motorcycle_count,
                       json_extract(ps.counts_json, '$.bus') as bus_count,
                       json_extract(ps.counts_json, '$.truck') as truck_count
                FROM processing_sessions ps WHERE 1=1"""
        params = []
        if violation_type and violation_type != "ALL":
            # Sessions do not store per-type counts queryably; filter to sessions
            # that recorded at least one violation. (No extra binding.)
            query += " AND ps.total_violations > 0"
        if status:
            query += " AND ps.status = ?"
            params.append(status)
        if date_from:
            query += " AND ps.created_at >= ?"
            params.append(date_from)
        if date_to:
            query += " AND ps.created_at <= ?"
            params.append(date_to)
        query += " ORDER BY ps.id DESC LIMIT ?"
        params.append(limit)
        rows = conn.execute(query, params).fetchall()
    finally:
        conn.close()
    sessions = []
    for row in rows:
        counts = json.loads(row["counts_json"] or "{}")
        session_data = dict(row)
        session_data["counts"] = {"car": int(counts.get("car", 0)), "motorcycle": int(counts.get("motorcycle", 0)),
                                  "bus": int(counts.get("bus", 0)), "truck": int(counts.get("truck", 0))}
        session_data["total_vehicles"] = int(row["total_vehicles"] or 0)
        session_data["total_helmets"] = int(row["total_helmets"] or 0)
        session_data["total_violations"] = int(row["total_violations"] or 0)
        session_data["violations"] = json.loads(row["violations_json"] or "[]")
        sessions.append(session_data)
    return sessions


def get_vehicle_category_counts():
    conn = connect()
    try:
        plate_counts = conn.execute("SELECT vehicle_type, COUNT(*) as count FROM number_plates WHERE vehicle_type IS NOT NULL GROUP BY vehicle_type").fetchall()
        counts = {"car": 0, "motorcycle": 0, "bus": 0, "truck": 0}
        for row in plate_counts:
            vt = row["vehicle_type"].lower().strip()
            if vt in counts:
                counts[vt] = row["count"]
        sessions = conn.execute("SELECT counts_json FROM processing_sessions WHERE status='completed'").fetchall()
        for row in sessions:
            try:
                counts_data = json.loads(row["counts_json"] or "{}")
                for k in counts:
                    if k in counts_data:
                        counts[k] += int(counts_data[k])
            except (json.JSONDecodeError, ValueError, TypeError):
                continue
    finally:
        conn.close()
    return counts


def get_violation_category_counts():
    conn = connect()
    try:
        vio_rows = conn.execute("SELECT violation_type, COUNT(*) as count FROM traffic_violations WHERE violation_type IS NOT NULL GROUP BY violation_type").fetchall()
        counts = {"No Helmet Violation": 0, "Triple Riding Violation": 0, "Red Light Violation": 0}
        for row in vio_rows:
            vt = row["violation_type"]
            if vt in counts:
                counts[vt] += row["count"]
        chan_rows = conn.execute("SELECT violation_type, COUNT(*) as count FROM challans WHERE violation_type IS NOT NULL GROUP BY violation_type").fetchall()
        for row in chan_rows:
            vt = row["violation_type"]
            if vt in counts:
                counts[vt] += row["count"]
    finally:
        conn.close()
    return counts


def get_challans(violation_type=None, status=None, limit=100):
    conn = connect()
    try:
        query = "SELECT * FROM challans WHERE 1=1"
        params = []
        if violation_type and violation_type != 'ALL':
            query += ' AND violation_type = ?'
            params.append(violation_type)
        if status and status != 'ALL':
            query += ' AND status = ?'
            params.append(status)
        query += ' ORDER BY id DESC LIMIT ?'
        params.append(limit)
        rows = conn.execute(query, tuple(params)).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def get_hourly_traffic_data(date_from=None, date_to=None):
    conn = connect()
    try:
        query = """SELECT DATE(created_at) as the_date, STRFTIME('%H', created_at) as hour, COUNT(*) as session_count
                   FROM processing_sessions WHERE status='completed'"""
        params = []
        if date_from:
            query += " AND created_at >= ?"
            params.append(date_from)
        if date_to:
            query += " AND created_at <= ?"
            params.append(date_to)
        query += " GROUP BY the_date, hour ORDER BY the_date, hour"
        rows = conn.execute(query, params).fetchall()
    finally:
        conn.close()
    result = [{"hour": row["hour"], "date": row["the_date"], "count": row["session_count"]} for row in rows]
    return result


def get_daily_traffic_data(date_from=None, date_to=None):
    conn = connect()
    try:
        query = """SELECT DATE(created_at) as the_date, COUNT(*) as session_count, SUM(total_vehicles) as total_vehicles
                   FROM processing_sessions WHERE status='completed'"""
        params = []
        if date_from:
            query += " AND created_at >= ?"
            params.append(date_from)
        if date_to:
            query += " AND created_at <= ?"
            params.append(date_to)
        query += " GROUP BY the_date ORDER BY the_date"
        rows = conn.execute(query, params).fetchall()
    finally:
        conn.close()
    result = [{"date": row["the_date"], "session_count": row["session_count"], "total_vehicles": row["total_vehicles"] or 0} for row in rows]
    return result


def get_traffic_density(vehicle_count, config=None):
    if config is None:
        conn = connect()
        try:
            try:
                row = conn.execute("SELECT low_threshold, medium_threshold FROM traffic_density_config WHERE id=1").fetchone()
            except sqlite3.OperationalError:
                row = None
            if row:
                config = {"low": row["low_threshold"], "medium": row["medium_threshold"]}
            else:
                config = {"low": 30, "medium": 70}
        finally:
            conn.close()
    if vehicle_count <= config["low"]:
        return "LOW", f"Light traffic ({vehicle_count} vehicles) - Good flow"
    elif vehicle_count <= config["medium"]:
        return "MEDIUM", f"Moderate traffic ({vehicle_count} vehicles) - Monitor"
    else:
        return "HIGH", f"Heavy traffic ({vehicle_count} vehicles) - Congestion detected"


def get_session_traffic_density(session_id):
    conn = connect()
    try:
        session = conn.execute("SELECT * FROM processing_sessions WHERE id=?", (session_id,)).fetchone()
        if not session:
            return "UNKNOWN", "Session not found", 0
        total_vehicles = int(session["total_vehicles"] or 0)
    finally:
        conn.close()
    return get_traffic_density(total_vehicles)


def export_analytics_csv(date_from=None, date_to=None, violation_type=None):
    import csv
    import io
    conn = connect()
    try:
        output = io.StringIO()
        writer = csv.writer(output)
        sessions = get_processing_sessions(limit=10000, violation_type=violation_type, date_from=date_from, date_to=date_to)
        writer.writerow(["Session ID", "Source Name", "Date", "Total Vehicles", "Cars", "Motorcycles", "Buses", "Trucks", "Helmet Violations", "Total Violations", "Status"])
        for s in sessions:
            writer.writerow([s["id"], s["source_name"], s["created_at"], s["total_vehicles"],
                             s["counts"].get("car", 0), s["counts"].get("motorcycle", 0), s["counts"].get("bus", 0),
                             s["counts"].get("truck", 0), s["total_helmets"], s["total_violations"], s["status"]])
        return output.getvalue()
    finally:
        conn.close()


def export_violations_csv(date_from=None, date_to=None, violation_type=None):
    import csv
    import io
    conn = connect()
    try:
        output = io.StringIO()
        writer = csv.writer(output)
        violations = get_traffic_violations(date_from=date_from, date_to=date_to, limit=10000)
        writer.writerow(["Violation ID", "Session ID", "Track ID", "Vehicle Type", "License Plate", "Violation Type", "Status", "Confidence", "Timestamp", "Frame", "Created At"])
        for v in violations:
            writer.writerow([v["id"], v["session_id"], v["track_id"], v["vehicle_type"], v["license_plate"],
                             v["violation_type"], v["status"], v["confidence"], v["timestamp_str"], v["frame_number"], v["created_at"]])
        return output.getvalue()
    finally:
        conn.close()


def get_all_users():
    conn = connect()
    try:
        rows = conn.execute("SELECT user_id, username, role, account_status, created_at FROM users ORDER BY username").fetchall()
    finally:
        conn.close()
    users = [dict(r) for r in rows]
    return users

def get_all_emergency_vehicles():
    """Get all emergency vehicle detections from the database."""
    conn = connect()
    try:
        cursor = conn.execute("SELECT * FROM emergency_vehicles ORDER BY id DESC")
        rows = cursor.fetchall()
    finally:
        conn.close()
    results = []
    for row in rows:
        results.append(dict(row))
    return results

def get_user_by_username(username):
    """Get a user by username from the database."""
    conn = connect()
    try:
        cursor = conn.execute("SELECT user_id, username, password_hash, role, account_status, created_at, last_login, full_name, email FROM users WHERE username = ?", (username,))
        row = cursor.fetchone()
    finally:
        conn.close()
    if row:
        return dict(row)
    return None


def create_user(full_name, username, email, password_hash, role="monitor", account_status="active"):
    """Create a new user in the database."""
    conn = connect()
    try:
        # Check for duplicate username
        existing = get_user_by_username(username)
        if existing:
            return False, "Username already exists"
        
        # Check for duplicate email
        # Note: email uniqueness not enforced in current schema, but we check
        cursor = conn.execute(
            "INSERT INTO users (full_name, username, email, password_hash, role, account_status, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (full_name, username, email, password_hash, role, account_status, datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        )
        conn.commit()
        return True, None
    finally:
        conn.close()


def update_last_login(username):
    """Update the last login timestamp for a user."""
    conn = connect()
    try:
        conn.execute(
            "UPDATE users SET last_login = ? WHERE username = ?",
            (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), username)
        )
        conn.commit()
    finally:
        conn.close()


def get_all_users():
    """Get all users from the database."""
    conn = connect()
    try:
        rows = conn.execute("SELECT user_id, username, role, account_status, created_at FROM users ORDER BY username").fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def delete_user(username):
    """Delete a user from the database."""
    conn = connect()
    try:
        conn.execute("DELETE FROM users WHERE username = ?", (username,))
        conn.commit()
        return True
    finally:
        conn.close()


def validate_password_strength(password):
    """Validate password strength."""
    errors = []
    if len(password) < 8:
        errors.append("Password must be at least 8 characters long")
    if not any(c.isupper() for c in password):
        errors.append("Password must contain at least one uppercase letter")
    if not any(c.islower() for c in password):
        errors.append("Password must contain at least one lowercase letter")
    if not any(c.isdigit() for c in password):
        errors.append("Password must contain at least one digit")
    if not any(c in '!@#$%^&*()' for c in password):
        errors.append("Password must contain at least one special character")
    return errors if errors else None


def is_account_active(username):
    """Check if an account is active."""
    user = get_user_by_username(username)
    if user:
        return user.get("account_status") == "active"
    return False


# ===========================================================================
# Phase 6: Illegal parking detection helpers
# ===========================================================================
def ensure_parking_tables():
    """Ensure the Phase 6 parking tables exist (idempotent)."""
    conn = connect()
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS parking_zones (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                zone_name TEXT NOT NULL,
                polygon_points TEXT NOT NULL,
                waiting_duration INTEGER NOT NULL DEFAULT 180,
                zone_name_en TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS parking_violations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER,
                track_id INTEGER NOT NULL,
                vehicle_type TEXT NOT NULL,
                zone_id INTEGER NOT NULL,
                parking_duration REAL NOT NULL,
                timestamp_str TEXT NOT NULL,
                frame_number INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'Pending Review',
                confidence REAL NOT NULL DEFAULT 0.0,
                evidence_snapshot TEXT,
                notes TEXT DEFAULT '',
                fine_amount INTEGER NOT NULL DEFAULT 1000,
                UNIQUE(session_id, track_id, zone_id)
            )
        """)
        try:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_parking_violations_track_id ON parking_violations(track_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_parking_violations_status ON parking_violations(status)")
        except sqlite3.OperationalError:
            pass
        conn.commit()
    finally:
        conn.close()


def get_parking_zones():
    """Return all configured parking-prohibited zones."""
    ensure_parking_tables()
    conn = connect()
    try:
        rows = conn.execute("SELECT * FROM parking_zones ORDER BY id").fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def add_parking_zone(zone_name, polygon_points, waiting_duration=180, zone_name_en=""):
    """Insert or update a parking zone. Returns the zone id."""
    ensure_parking_tables()
    conn = connect()
    try:
        existing = conn.execute(
            "SELECT id FROM parking_zones WHERE zone_name = ?", (zone_name,)
        ).fetchone()
        if existing:
            conn.execute(
                "UPDATE parking_zones SET polygon_points = ?, waiting_duration = ?, zone_name_en = ? WHERE id = ?",
                (polygon_points, int(waiting_duration), zone_name_en, existing["id"]),
            )
            zone_id = existing["id"]
        else:
            cursor = conn.execute(
                "INSERT INTO parking_zones (zone_name, polygon_points, waiting_duration, zone_name_en) VALUES (?, ?, ?, ?)",
                (zone_name, polygon_points, int(waiting_duration), zone_name_en),
            )
            zone_id = cursor.lastrowid
        conn.commit()
        return zone_id
    finally:
        conn.close()


def delete_parking_zone(zone_id):
    """Delete a parking zone by id (historical violations are preserved)."""
    ensure_parking_tables()
    conn = connect()
    try:
        conn.execute("DELETE FROM parking_zones WHERE id = ?", (int(zone_id),))
        conn.commit()
        return conn.total_changes > 0
    finally:
        conn.close()


def get_parking_violations(status=None, zone_id=None, date_from=None, date_to=None, limit=200):
    """Return parking violations joined with their zone names."""
    ensure_parking_tables()
    conn = connect()
    try:
        query = ("SELECT pv.*, COALESCE(pz.zone_name, CAST(pv.zone_id AS TEXT)) AS zone_name "
                 "FROM parking_violations pv LEFT JOIN parking_zones pz ON pz.id = pv.zone_id WHERE 1=1")
        params = []
        if status and status != "ALL":
            query += " AND pv.status = ?"
            params.append(status)
        if zone_id not in (None, "", "ALL"):
            query += " AND pv.zone_id = ?"
            params.append(int(zone_id))
        if date_from:
            query += " AND DATE(pv.timestamp_str) >= ?"
            params.append(date_from)
        if date_to:
            query += " AND DATE(pv.timestamp_str) <= ?"
            params.append(date_to)
        query += " ORDER BY pv.id DESC LIMIT ?"
        params.append(int(limit))
        rows = conn.execute(query, tuple(params)).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def get_parking_violation(violation_id):
    """Return one parking violation (with zone name) or None."""
    ensure_parking_tables()
    conn = connect()
    try:
        row = conn.execute(
            "SELECT pv.*, COALESCE(pz.zone_name, CAST(pv.zone_id AS TEXT)) AS zone_name "
            "FROM parking_violations pv LEFT JOIN parking_zones pz ON pz.id = pv.zone_id "
            "WHERE pv.id = ?",
            (int(violation_id),),
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def get_parking_violation_counts():
    """Counts of parking violations grouped by status."""
    ensure_parking_tables()
    counts = {"Pending Review": 0, "Confirmed": 0, "Dismissed": 0, "Total": 0}
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM parking_violations GROUP BY status"
        ).fetchall()
    finally:
        conn.close()
    for row in rows:
        counts[row["status"]] = int(row["cnt"])
        counts["Total"] += int(row["cnt"])
    return counts


def update_parking_violation_status(violation_id, status, reviewed_by=None):
    """Update the review status of a parking violation (admin action)."""
    ensure_parking_tables()
    note = f" | Reviewed by {reviewed_by}" if reviewed_by else ""
    conn = connect()
    try:
        conn.execute(
            "UPDATE parking_violations SET status = ?, notes = COALESCE(notes, '') || ? WHERE id = ?",
            (status, note, int(violation_id)),
        )
        conn.commit()
        return conn.total_changes > 0
    finally:
        conn.close()


def get_no_entry_violation_counts():
    """Counts of no-entry violations grouped by status."""
    counts = {"Pending Review": 0, "Confirmed": 0, "Dismissed": 0, "Total": 0}
    conn = connect()
    try:
        try:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM no_entry_violations GROUP BY status"
            ).fetchall()
        except sqlite3.OperationalError:
            rows = []
    finally:
        conn.close()
    for row in rows:
        counts[row["status"]] = int(row["cnt"])
        counts["Total"] += int(row["cnt"])
    return counts


def create_parking_challan(violation_id, location="Junction Cam-01, Sector 4"):
    """Create a SIMULATED challan for a confirmed parking violation.

    Challans are stored locally for academic demonstration only; nothing is
    sent to any government or payment system.
    """
    ensure_parking_tables()
    violation = get_parking_violation(violation_id)
    if not violation:
        return None, "Violation not found"

    conn = connect()
    try:
        already = conn.execute(
            "SELECT challan_no FROM challans WHERE source_name = ?",
            (f"illegal_parking:{violation_id}",),
        ).fetchone()
        if already:
            return already["challan_no"], None

        now = datetime.now()
        challan_no = f"PARK-{now.strftime('%Y%m%d')}-{int(violation_id):05d}"
        created_at = now.strftime("%Y-%m-%d %H:%M:%S")
        due_date = (now + timedelta(days=30)).strftime("%Y-%m-%d")
        conn.execute(
            "INSERT INTO challans (challan_no, session_id, violation_id, source_name, track_id, "
            "vehicle_type, license_plate, violation_type, rule_section, fine_amount, status, "
            "evidence_snapshot, plate_snapshot, created_at, due_date, location) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                challan_no,
                violation.get("session_id"),
                None,
                f"illegal_parking:{violation_id}",
                int(violation.get("track_id", 0) or 0),
                violation.get("vehicle_type", "Vehicle"),
                "UNVERIFIED",
                "Illegal Parking",
                "Section 122/177 MVA (Parking Restriction)",
                int(violation.get("fine_amount", 1000) or 1000),
                "Pending",
                violation.get("evidence_snapshot") or "",
                None,
                created_at,
                due_date,
                location,
            ),
        )
        conn.commit()
        return challan_no, None
    finally:
        conn.close()


def get_parking_challans(limit=100):
    """Return simulated illegal-parking challans."""
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT * FROM challans WHERE violation_type = 'Illegal Parking' ORDER BY id DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


# ===========================================================================
# Seat-belt violation detection helpers
# ===========================================================================
def ensure_seatbelt_table():
    conn = connect()
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS seatbelt_violations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER,
                track_id INTEGER NOT NULL,
                vehicle_type TEXT NOT NULL,
                timestamp_str TEXT NOT NULL,
                frame_number INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'Pending Review',
                confidence REAL NOT NULL DEFAULT 0.0,
                evidence_snapshot TEXT,
                notes TEXT DEFAULT '',
                fine_amount INTEGER NOT NULL DEFAULT 1000,
                UNIQUE(session_id, track_id)
            )
        """)
        try:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_seatbelt_violations_track_id ON seatbelt_violations(track_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_seatbelt_violations_status ON seatbelt_violations(status)")
        except sqlite3.OperationalError:
            pass
        conn.commit()
    finally:
        conn.close()


def get_seatbelt_violations(status=None, limit=200):
    ensure_seatbelt_table()
    conn = connect()
    try:
        query = "SELECT * FROM seatbelt_violations WHERE 1=1"
        params = []
        if status and status != "ALL":
            query += " AND status = ?"
            params.append(status)
        query += " ORDER BY id DESC LIMIT ?"
        params.append(int(limit))
        rows = conn.execute(query, tuple(params)).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def get_seatbelt_violation(violation_id):
    ensure_seatbelt_table()
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM seatbelt_violations WHERE id = ?", (int(violation_id),)).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def get_seatbelt_violation_counts():
    ensure_seatbelt_table()
    counts = {"Pending Review": 0, "Confirmed": 0, "Dismissed": 0, "Total": 0}
    conn = connect()
    try:
        rows = conn.execute("SELECT status, COUNT(*) AS cnt FROM seatbelt_violations GROUP BY status").fetchall()
    finally:
        conn.close()
    for row in rows:
        counts[row["status"]] = int(row["cnt"])
        counts["Total"] += int(row["cnt"])
    return counts


def update_seatbelt_violation_status(violation_id, status, reviewed_by=None):
    ensure_seatbelt_table()
    note = f" | Reviewed by {reviewed_by}" if reviewed_by else ""
    conn = connect()
    try:
        conn.execute("UPDATE seatbelt_violations SET status = ?, notes = COALESCE(notes, '') || ? WHERE id = ?",
                     (status, note, int(violation_id)))
        conn.commit()
        return conn.total_changes > 0
    finally:
        conn.close()


def persist_seatbelt_violations(records, session_id=None):
    if not records:
        return []
    ensure_seatbelt_table()
    inserted = []
    conn = connect()
    try:
        for rec in records:
            sid = session_id if session_id is not None else rec.get("session_id", 0)
            if sid is None:
                sid = 0
            try:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO seatbelt_violations "
                    "(session_id, track_id, vehicle_type, timestamp_str, frame_number, status, "
                    "confidence, evidence_snapshot, notes, fine_amount) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (int(sid), int(rec["track_id"]), rec.get("vehicle_type", "Vehicle"),
                     rec.get("timestamp_str", "00:00"), int(rec.get("frame", 0)),
                     rec.get("status", "Pending Review"), float(rec.get("confidence", 0.0)),
                     rec.get("evidence_snapshot"), rec.get("notes", ""),
                     int(rec.get("fine_amount", 1000))),
                )
                if cur.rowcount:
                    inserted.append(cur.lastrowid)
            except sqlite3.Error:
                pass
        conn.commit()
    finally:
        conn.close()
    return inserted


def create_seatbelt_challan(violation_id, location="Junction Cam-01, Sector 4"):
    ensure_seatbelt_table()
    violation = get_seatbelt_violation(violation_id)
    if not violation:
        return None, "Violation not found"
    conn = connect()
    try:
        already = conn.execute(
            "SELECT challan_no FROM challans WHERE source_name = ?", (f"seatbelt:{violation_id}",)
        ).fetchone()
        if already:
            return already["challan_no"], None
        now = datetime.now() if False else None
        from datetime import datetime, timedelta
        now = datetime.now()
        challan_no = f"SB-{now.strftime('%Y%m%d')}-{int(violation_id):05d}"
        created_at = now.strftime("%Y-%m-%d %H:%M:%S")
        due_date = (now + timedelta(days=30)).strftime("%Y-%m-%d")
        conn.execute(
            "INSERT INTO challans (challan_no, session_id, violation_id, source_name, track_id, "
            "vehicle_type, license_plate, violation_type, rule_section, fine_amount, status, "
            "evidence_snapshot, plate_snapshot, created_at, due_date, location) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (challan_no, violation.get("session_id"), None, f"seatbelt:{violation_id}",
             int(violation.get("track_id", 0) or 0), violation.get("vehicle_type", "Vehicle"),
             "UNVERIFIED", "Seat Belt Violation", "Section 138(3) MVA (Seat Belt)",
             int(violation.get("fine_amount", 1000) or 1000), "Pending",
             violation.get("evidence_snapshot") or "", None, created_at, due_date, location),
        )
        conn.commit()
        return challan_no, None
    finally:
        conn.close()


def get_seatbelt_challans(limit=100):
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT * FROM challans WHERE violation_type = 'Seat Belt Violation' ORDER BY id DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


# ===========================================================================
# Mobile phone usage violation helpers
# ===========================================================================
def ensure_mobile_phone_table():
    conn = connect()
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS mobile_phone_violations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER,
                track_id INTEGER NOT NULL,
                vehicle_type TEXT NOT NULL,
                timestamp_str TEXT NOT NULL,
                frame_number INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'Pending Review',
                confidence REAL NOT NULL DEFAULT 0.0,
                evidence_snapshot TEXT,
                notes TEXT DEFAULT '',
                fine_amount INTEGER NOT NULL DEFAULT 1000,
                UNIQUE(session_id, track_id)
            )
        """)
        try:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_mobile_phone_violations_track_id ON mobile_phone_violations(track_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_mobile_phone_violations_status ON mobile_phone_violations(status)")
        except sqlite3.OperationalError:
            pass
        conn.commit()
    finally:
        conn.close()


def get_mobile_phone_violations(status=None, limit=200):
    ensure_mobile_phone_table()
    conn = connect()
    try:
        query = "SELECT * FROM mobile_phone_violations WHERE 1=1"
        params = []
        if status and status != "ALL":
            query += " AND status = ?"
            params.append(status)
        query += " ORDER BY id DESC LIMIT ?"
        params.append(int(limit))
        rows = conn.execute(query, tuple(params)).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def get_mobile_phone_violation(violation_id):
    ensure_mobile_phone_table()
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM mobile_phone_violations WHERE id = ?", (int(violation_id),)).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def get_mobile_phone_violation_counts():
    ensure_mobile_phone_table()
    counts = {"Pending Review": 0, "Confirmed": 0, "Dismissed": 0, "Total": 0}
    conn = connect()
    try:
        rows = conn.execute("SELECT status, COUNT(*) AS cnt FROM mobile_phone_violations GROUP BY status").fetchall()
    finally:
        conn.close()
    for row in rows:
        counts[row["status"]] = int(row["cnt"])
        counts["Total"] += int(row["cnt"])
    return counts


def update_mobile_phone_violation_status(violation_id, status, reviewed_by=None):
    ensure_mobile_phone_table()
    note = f" | Reviewed by {reviewed_by}" if reviewed_by else ""
    conn = connect()
    try:
        conn.execute("UPDATE mobile_phone_violations SET status = ?, notes = COALESCE(notes, '') || ? WHERE id = ?",
                     (status, note, int(violation_id)))
        conn.commit()
        return conn.total_changes > 0
    finally:
        conn.close()


def update_no_entry_violation_status(violation_id, status, reviewed_by=None):
    """Update the review status of a no-entry violation (admin action)."""
    conn = connect()
    try:
        conn.execute(
            "UPDATE no_entry_violations SET status = ?, notes = COALESCE(notes, '') || ? WHERE id = ?",
            (status, f" | Reviewed by {reviewed_by}" if reviewed_by else "", int(violation_id)),
        )
        conn.commit()
        return conn.total_changes > 0
    finally:
        conn.close()


def persist_mobile_phone_violations(records, session_id=None):
    if not records:
        return []
    ensure_mobile_phone_table()
    inserted = []
    conn = connect()
    try:
        for rec in records:
            sid = session_id if session_id is not None else rec.get("session_id", 0)
            if sid is None:
                sid = 0
            try:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO mobile_phone_violations "
                    "(session_id, track_id, vehicle_type, timestamp_str, frame_number, status, "
                    "confidence, evidence_snapshot, notes, fine_amount) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (int(sid), int(rec["track_id"]), rec.get("vehicle_type", "Vehicle"),
                     rec.get("timestamp_str", "00:00"), int(rec.get("frame", 0)),
                     rec.get("status", "Pending Review"), float(rec.get("confidence", 0.0)),
                     rec.get("evidence_snapshot"), rec.get("notes", ""),
                     int(rec.get("fine_amount", 1000))),
                )
                if cur.rowcount:
                    inserted.append(cur.lastrowid)
            except sqlite3.Error:
                pass
        conn.commit()
    finally:
        conn.close()
    return inserted


def create_mobile_phone_challan(violation_id, location="Junction Cam-01, Sector 4"):
    ensure_mobile_phone_table()
    violation = get_mobile_phone_violation(violation_id)
    if not violation:
        return None, "Violation not found"
    conn = connect()
    try:
        already = conn.execute(
            "SELECT challan_no FROM challans WHERE source_name = ?", (f"mobile_phone:{violation_id}",)
        ).fetchone()
        if already:
            return already["challan_no"], None
        from datetime import datetime, timedelta
        now = datetime.now()
        challan_no = f"MP-{now.strftime('%Y%m%d')}-{int(violation_id):05d}"
        created_at = now.strftime("%Y-%m-%d %H:%M:%S")
        due_date = (now + timedelta(days=30)).strftime("%Y-%m-%d")
        conn.execute(
            "INSERT INTO challans (challan_no, session_id, violation_id, source_name, track_id, "
            "vehicle_type, license_plate, violation_type, rule_section, fine_amount, status, "
            "evidence_snapshot, plate_snapshot, created_at, due_date, location) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (challan_no, violation.get("session_id"), None, f"mobile_phone:{violation_id}",
             int(violation.get("track_id", 0) or 0), violation.get("vehicle_type", "Vehicle"),
             "UNVERIFIED", "Mobile Phone Usage", "Section 184 (e) MVA (Mobile Phone)",
             int(violation.get("fine_amount", 1000) or 1000), "Pending",
             violation.get("evidence_snapshot") or "", None, created_at, due_date, location),
        )
        conn.commit()
        return challan_no, None
    finally:
        conn.close()


def get_mobile_phone_challans(limit=100):
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT * FROM challans WHERE violation_type = 'Mobile Phone Usage' ORDER BY id DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


# ===========================================================================
# Wrong-way violation helpers
# ===========================================================================
def ensure_wrong_way_table():
    conn = connect()
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS wrong_way_violations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tracking_id INTEGER NOT NULL,
                vehicle_type TEXT NOT NULL,
                confidence REAL NOT NULL,
                detected_direction TEXT NOT NULL,
                expected_direction TEXT NOT NULL,
                camera_id TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                evidence_image_path TEXT,
                review_status TEXT NOT NULL DEFAULT 'PENDING',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.commit()
    finally:
        conn.close()


def get_wrong_way_violations(limit=200):
    ensure_wrong_way_table()
    conn = connect()
    try:
        rows = conn.execute("SELECT * FROM wrong_way_violations ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def get_wrong_way_violation_counts():
    ensure_wrong_way_table()
    counts = {"PENDING": 0, "CONFIRMED": 0, "DISMISSED": 0, "Total": 0}
    conn = connect()
    try:
        rows = conn.execute("SELECT review_status, COUNT(*) AS cnt FROM wrong_way_violations GROUP BY review_status").fetchall()
    finally:
        conn.close()
    for row in rows:
        counts[row["review_status"]] = int(row["cnt"])
        counts["Total"] += int(row["cnt"])
    return counts


def persist_wrong_way_violations(records):
    if not records:
        return []
    ensure_wrong_way_table()
    inserted = []
    conn = connect()
    try:
        for rec in records:
            try:
                cur = conn.execute(
                    "INSERT INTO wrong_way_violations "
                    "(tracking_id, vehicle_type, confidence, detected_direction, expected_direction, "
                    "camera_id, timestamp, evidence_image_path, review_status) VALUES (?,?,?,?,?,?,?,?,?)",
                    (int(rec["track_id"]), rec.get("vehicle_type", "Vehicle"),
                     float(rec.get("confidence", 0.0)), rec.get("detected_direction", ""),
                     rec.get("expected_direction", ""), rec.get("camera_id", "cam_0"),
                     rec.get("timestamp", ""), rec.get("evidence_image_path"),
                     rec.get("review_status", "PENDING")),
                )
                inserted.append(cur.lastrowid)
            except sqlite3.Error:
                pass
        conn.commit()
    finally:
        conn.close()
    return inserted


def update_wrong_way_violation_status(violation_id, status):
    ensure_wrong_way_table()
    conn = connect()
    try:
        conn.execute("UPDATE wrong_way_violations SET review_status = ? WHERE id = ?", (status, int(violation_id)))
        conn.commit()
        return conn.total_changes > 0
    finally:
        conn.close()


def create_wrong_way_challan(violation_id, location="Junction Cam-01, Sector 4"):
    ensure_wrong_way_table()
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM wrong_way_violations WHERE id = ?", (int(violation_id),)).fetchone()
        if not row:
            return None, "Violation not found"
        rec = dict(row)
        already = conn.execute("SELECT challan_no FROM challans WHERE source_name = ?", (f"wrong_way:{violation_id}",)).fetchone()
        if already:
            return already["challan_no"], None
        from datetime import datetime, timedelta
        now = datetime.now()
        challan_no = f"WW-{now.strftime('%Y%m%d')}-{int(violation_id):05d}"
        created_at = now.strftime("%Y-%m-%d %H:%M:%S")
        due_date = (now + timedelta(days=30)).strftime("%Y-%m-%d")
        conn.execute(
            "INSERT INTO challans (challan_no, session_id, violation_id, source_name, track_id, "
            "vehicle_type, license_plate, violation_type, rule_section, fine_amount, status, "
            "evidence_snapshot, plate_snapshot, created_at, due_date, location) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (challan_no, None, None, f"wrong_way:{violation_id}",
             int(rec.get("tracking_id", 0) or 0), rec.get("vehicle_type", "Vehicle"),
             "UNVERIFIED", "Wrong-Way Violation", "Section 119/177 MVA (Wrong Way)",
             1000, "Pending", rec.get("evidence_image_path") or "", None,
             created_at, due_date, location),
        )
        conn.commit()
        return challan_no, None
    finally:
        conn.close()


# ===========================================================================
# Emergency vehicle detection helpers
# ===========================================================================
def get_emergency_vehicle_counts():
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT priority_status, COUNT(*) AS cnt FROM emergency_vehicles GROUP BY priority_status"
        ).fetchall()
    except sqlite3.OperationalError:
        rows = []
    finally:
        conn.close()
    counts = {"Total": 0}
    for row in rows:
        counts[row["priority_status"]] = int(row["cnt"])
        counts["Total"] += int(row["cnt"])
    return counts


def persist_emergency_vehicles(records, session_id=None):
    if not records:
        return []
    inserted = []
    conn = connect()
    try:
        for rec in records:
            try:
                cur = conn.execute(
                    "INSERT INTO emergency_vehicles "
                    "(tracking_id, vehicle_type, confidence, detection_timestamp, camera_source, "
                    "movement_direction, priority_status, recommended_priority_direction, evidence_image_path) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (int(rec.get("track_id", 0)), rec.get("vehicle_type", "Vehicle"),
                     float(rec.get("confidence", 0.0)), rec.get("timestamp_str", ""),
                     rec.get("camera_source", "unknown"), rec.get("movement_direction"),
                     rec.get("status", "SIMULATED"), rec.get("recommended_priority_direction"),
                     rec.get("evidence_snapshot")),
                )
                inserted.append(cur.lastrowid)
            except sqlite3.Error:
                pass
        conn.commit()
    finally:
        conn.close()
    return inserted


def update_emergency_vehicle_status(vehicle_id, status):
    conn = connect()
    try:
        conn.execute("UPDATE emergency_vehicles SET priority_status = ? WHERE id = ?", (status, int(vehicle_id)))
        conn.commit()
        return conn.total_changes > 0
    finally:
        conn.close()
\
def get_helmet_violations(filter_type=None):
    """Get helmet violations from database, optionally filtered by type.
    
    Args:
        filter_type: Optional violation type filter (e.g., 'No Helmet Violation')
    
    Returns:
        List of dicts with helmet violation records
    """
    conn = connect()
    cursor = conn.cursor()
    if filter_type:
        cursor.execute(
            'SELECT id, track_id, session_id, vehicle_type, violation_type, confidence, '
            'timestamp_str, frame_number, evidence_snapshot, status, created_at '
            'FROM helmet_violations WHERE violation_type = ?',
            (filter_type,)
        )
    else:
        cursor.execute(
            'SELECT id, track_id, session_id, vehicle_type, violation_type, confidence, '
            'timestamp_str, frame_number, evidence_snapshot, status, created_at '
            'FROM helmet_violations'
        )
    rows = cursor.fetchall()
    conn.close()
    
    results = []
    for row in rows:
        results.append({
            'id': row[0],
            'track_id': row[1],
            'session_id': row[2],
            'vehicle_type': row[3],
            'violation_type': row[4],
            'confidence': row[5],
            'timestamp_str': row[6],
            'frame_number': row[7],
            'evidence_snapshot': row[8],
            'status': row[9],
            'created_at': row[10]
        })
    return results
