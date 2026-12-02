#!/usr/bin/env python
"""Smart Traffic Monitoring - vehicle detection & tracking pipeline.

Phases covered:
- Phase 2: Vehicle detection & persistent ByteTrack tracking
- Phase 3: Helmet detection & safety compliance
- Phase 4: Automatic Number Plate Recognition (ANPR)
- Phase 5: Traffic violation detection (no helmet, triple riding, red light,
           over-speeding)
- Phase 6: Illegal parking detection (NEW)
- Phase 7: No-entry violation detection
- Phase 8: Zebra-crossing obstruction detection

The module keeps its historical public configuration API (set_lane_config,
set_no_entry_zone, set_zebra_crossing_zone, ...) so that existing Flask routes
keep working.  Phase 6 adds a parallel, database-backed parking zone API.
"""
from pathlib import Path
import os
from collections import defaultdict
import json
import sqlite3

import cv2
import numpy as np

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "database" / "traffic.db"
RESULTS_DIR = BASE_DIR / "results"

# COCO class IDs used by YOLOv8:
# 0: person, 1: bicycle, 2: car, 3: motorcycle, 5: bus, 7: truck, 9: traffic light
TRACKED_VEHICLE_CLASSES = {
    1: "bicycle",
    2: "car",
    3: "motorcycle",
    5: "bus",
    7: "truck",
}

CLASS_COLORS = {
    "car": (245, 160, 60),        # Sky blue / cyan
    "motorcycle": (220, 180, 50),  # Teal
    "bus": (180, 100, 240),       # Magenta / violet
    "truck": (50, 190, 240),      # Orange
    "bicycle": (200, 220, 100),   # Light green
    "other": (200, 200, 200),
}

# Default camera calibration: pixels per meter at a reference distance.
# These are PLACEHOLDER values - administrators should calibrate for their camera.
DEFAULT_CALIBRATION = {
    "pixels_per_meter": 10.0,
    "reference_height": 720.0,
    "road_length_meters": 100.0,
    "speed_limit": 50.0,
    "camera_id": "main",
    "is_calibrated": False,
}
calibration_settings = DEFAULT_CALIBRATION.copy()

# Lane configuration defaults - administrators configure these via set_lane_config()
DEFAULT_LANE_CONFIG = {
    "lanes": [],
    "camera_id": "main",
}
lane_config = DEFAULT_LANE_CONFIG.copy()

# Zone configuration (populated by admin helpers)
no_entry_zones = []
zebra_crossing_zones = []
parking_zones = []

# Tunable detection constants.  Movement below these thresholds is treated as
# tracking jitter, not as vehicle motion.
PARKING_MIN_MOVEMENT_PX = 10.0      # absolute floor
PARKING_MOVEMENT_RATIO = 0.015      # fraction of min(frame w, h)
ZEBRA_OBSTRUCTION_SECONDS = 3.0     # dwell before a zebra obstruction is flagged
DEFAULT_PARKING_WAIT_SECONDS = 180  # 3 minutes


# ---------------------------------------------------------------------------
# Small utilities
# ---------------------------------------------------------------------------
def create_video_writer(output_path, fps, width, height):
    """Open an H.264 writer when possible, falling back to mp4v."""
    codecs = ["avc1", "H264", "mp4v"]
    for codec in codecs:
        try:
            fourcc = cv2.VideoWriter_fourcc(*codec)
            writer = cv2.VideoWriter(str(output_path), fourcc, fps, (width, height))
            if writer.isOpened():
                return writer, codec
        except Exception:
            continue
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    return cv2.VideoWriter(str(output_path), fourcc, fps, (width, height)), "mp4v"


def _db_connect():
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def _parse_polygon(polygon_points):
    """Return a list of [x, y] pairs, or None when the value is unusable."""
    if not polygon_points:
        return None
    if isinstance(polygon_points, str):
        try:
            polygon_points = json.loads(polygon_points)
        except (ValueError, TypeError):
            return None
    try:
        poly = [[int(p[0]), int(p[1])] for p in polygon_points]
    except (TypeError, IndexError, ValueError):
        return None
    return poly if len(poly) >= 3 else None


def point_in_polygon(px, py, polygon):
    """Check if a point is inside a polygon using OpenCV pointPolygonTest."""
    poly = _parse_polygon(polygon)
    if not poly:
        return False
    poly_np = np.array(poly, dtype=np.int32)
    return cv2.pointPolygonTest(poly_np, (float(px), float(py)), measureDist=False) > 0


def _box_center(box):
    return ((float(box[0]) + float(box[2])) / 2.0, (float(box[1]) + float(box[3])) / 2.0)


def _center_distance(box_a, box_b):
    ax, ay = _box_center(box_a)
    bx, by = _box_center(box_b)
    return ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5


def _movement_threshold(width, height):
    if not width or not height:
        return PARKING_MIN_MOVEMENT_PX
    return max(PARKING_MIN_MOVEMENT_PX, PARKING_MOVEMENT_RATIO * min(width, height))


def _travel_direction(prev_box, box, min_px=8.0):
    """Classify travel as N/S/E/W, or None when the vehicle barely moved."""
    if prev_box is None:
        return None
    dx = _box_center(box)[0] - _box_center(prev_box)[0]
    dy = _box_center(box)[1] - _box_center(prev_box)[1]
    if abs(dx) < min_px and abs(dy) < min_px:
        return None
    if abs(dx) >= abs(dy):
        return "east" if dx > 0 else "west"
    return "south" if dy > 0 else "north"


def _time_str(frames_processed, fps):
    fps = fps if fps and fps > 0 else 25.0
    total = frames_processed / fps
    return f"{int(total // 60):02d}:{int(total % 60):02d}"


# ---------------------------------------------------------------------------
# Calibration & speed
# ---------------------------------------------------------------------------
def set_calibration(pixels_per_meter, reference_height=720.0, road_length_meters=100.0,
                    speed_limit=50.0, camera_id="main", is_calibrated=None):
    """Configure speed-detection calibration settings."""
    global calibration_settings
    # A calibration is "real" only when the admin explicitly confirms it.
    if is_calibrated is None:
        is_calibrated = pixels_per_meter is not None and pixels_per_meter > 10.0
    calibration_settings = {
        "pixels_per_meter": pixels_per_meter,
        "reference_height": reference_height,
        "road_length_meters": road_length_meters,
        "speed_limit": speed_limit,
        "camera_id": camera_id,
        "is_calibrated": bool(is_calibrated),
    }
    return calibration_settings.copy()


def get_calibration():
    """Return the current calibration settings."""
    return calibration_settings.copy()


def ratio(a, b=1):
    """Helper to compute a/b safely."""
    return a / b if b else 1


def estimate_speed(track_id, current_box, prev_box, frame_time, calibration=None):
    """Estimate vehicle speed between two frames.

    Returns (speed_kmh, confidence, is_calibrated); speed_kmh is None when it
    cannot be computed.
    """
    if calibration is None:
        calibration = calibration_settings

    pixels_per_meter = calibration.get("pixels_per_meter", 10.0)
    reference_height = calibration.get("reference_height", 720.0)
    is_calibrated = calibration.get("is_calibrated", False)

    if prev_box is None or current_box is None:
        return None, 0.0, is_calibrated

    cx1 = (current_box[0] + current_box[2]) / 2
    cy1 = (current_box[1] + current_box[3]) / 2
    cx2 = (prev_box[0] + prev_box[2]) / 2
    cy2 = (prev_box[1] + prev_box[3]) / 2

    pixel_displacement = ((cx1 - cx2) ** 2 + (cy1 - cy2) ** 2) ** 0.5
    height_ratio = current_box[3] / reference_height if reference_height > 0 else 1.0
    distance_meters = (pixel_displacement / max(pixels_per_meter, 0.1)) * ratio(height_ratio, 1.0)

    if frame_time and frame_time > 0:
        speed_mps = distance_meters / frame_time
    else:
        return None, 0.0, is_calibrated

    speed_kmh = speed_mps * 3.6
    confidence = min(1.0, pixel_displacement / 50.0) if pixel_displacement > 0 else 0.0
    return round(speed_kmh, 2), confidence, is_calibrated


# ---------------------------------------------------------------------------
# Lane configuration
# ---------------------------------------------------------------------------
def set_lane_config(lanes, camera_id="main"):
    """Configure lane boundaries and permitted directions."""
    global lane_config
    lane_config = {"lanes": lanes or [], "camera_id": camera_id}
    return lane_config.copy()


def get_lane_config():
    """Return the current lane configuration."""
    return lane_config.copy()


# ---------------------------------------------------------------------------
# No-entry zone configuration
# ---------------------------------------------------------------------------
def set_no_entry_zone(zone_name, polygon_points, permitted_direction="exit", zone_name_en=""):
    """Configure a no-entry zone for violation detection."""
    global no_entry_zones
    no_entry_zones.append({
        "zone_name": zone_name,
        "polygon_points": polygon_points,
        "permitted_direction": permitted_direction,
        "zone_name_en": zone_name_en,
    })
    return no_entry_zones[-1]


def get_no_entry_zones():
    """Return the current no-entry zone configuration."""
    return list(no_entry_zones)


# ---------------------------------------------------------------------------
# Zebra-crossing zone configuration
# ---------------------------------------------------------------------------
def set_zebra_crossing_zone(zone_name, polygon_points, zone_name_en=""):
    """Configure a zebra-crossing zone for obstruction detection."""
    global zebra_crossing_zones
    zebra_crossing_zones.append({
        "zone_name": zone_name,
        "polygon_points": polygon_points,
        "zone_name_en": zone_name_en,
    })
    return zebra_crossing_zones[-1]


def get_zebra_crossing_zones():
    """Return the current zebra-crossing zone configuration."""
    return list(zebra_crossing_zones)


# ---------------------------------------------------------------------------
# Phase 6: Parking-prohibited zones (database backed)
# ---------------------------------------------------------------------------
def load_parking_zones():
    """Load parking zones from SQLite into the in-memory list.

    Returns the list of zone dicts.
    """
    global parking_zones
    try:
        conn = _db_connect()
    except sqlite3.Error:
        return list(parking_zones)
    try:
        rows = conn.execute(
            "SELECT id, zone_name, polygon_points, waiting_duration, zone_name_en "
            "FROM parking_zones ORDER BY id"
        ).fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        conn.close()

    loaded = []
    for row in rows:
        loaded.append({
            "id": int(row["id"]),
            "zone_name": row["zone_name"],
            "polygon_points": row["polygon_points"],
            "waiting_duration": int(row["waiting_duration"] or DEFAULT_PARKING_WAIT_SECONDS),
            "zone_name_en": row["zone_name_en"] or "",
        })
    # Merge with any zones that were configured in-memory but not yet persisted.
    known_ids = {z["id"] for z in loaded if z.get("id") is not None}
    known_names = {z["zone_name"] for z in loaded}
    for zone in parking_zones:
        if zone.get("id") in known_ids or zone.get("zone_name") in known_names:
            continue
        loaded.append(zone)
    parking_zones = loaded
    return list(parking_zones)


def set_parking_zone(zone_name, polygon_points, waiting_duration=DEFAULT_PARKING_WAIT_SECONDS,
                     zone_name_en=""):
    """Create/configure a parking-prohibited zone.

    The zone is persisted to the ``parking_zones`` table and added to the
    in-memory list used by the detection pipeline.  Returns the zone dict
    (including its database ``id``).
    """
    global parking_zones

    waiting_duration = int(waiting_duration or DEFAULT_PARKING_WAIT_SECONDS)
    polygon_str = polygon_points
    if not isinstance(polygon_str, str):
        polygon_str = json.dumps(polygon_points)

    zone = {
        "id": None,
        "zone_name": zone_name,
        "polygon_points": polygon_str,
        "waiting_duration": waiting_duration,
        "zone_name_en": zone_name_en or "",
    }

    try:
        conn = _db_connect()
        try:
            existing = conn.execute(
                "SELECT id FROM parking_zones WHERE zone_name = ?", (zone_name,)
            ).fetchone()
            if existing:
                zone["id"] = int(existing["id"])
                conn.execute(
                    "UPDATE parking_zones SET polygon_points = ?, waiting_duration = ?, "
                    "zone_name_en = ? WHERE id = ?",
                    (polygon_str, waiting_duration, zone["zone_name_en"], zone["id"]),
                )
            else:
                cursor = conn.execute(
                    "INSERT INTO parking_zones (zone_name, polygon_points, waiting_duration, zone_name_en) "
                    "VALUES (?, ?, ?, ?)",
                    (zone_name, polygon_str, waiting_duration, zone["zone_name_en"]),
                )
                zone["id"] = int(cursor.lastrowid)
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        print(f"Warning: could not persist parking zone ({exc}). Using in-memory only.")

    # Replace an in-memory zone with the same name, otherwise append.
    parking_zones = [z for z in parking_zones if z.get("zone_name") != zone_name]
    parking_zones.append(zone)
    return zone


def get_parking_zones():
    """Return the current parking zone configuration."""
    if not parking_zones:
        return load_parking_zones()
    return list(parking_zones)


def delete_parking_zone(zone_id):
    """Delete a parking zone by database id. Returns True when removed."""
    global parking_zones
    removed = False
    try:
        conn = _db_connect()
        try:
            conn.execute("DELETE FROM parking_zones WHERE id = ?", (int(zone_id),))
            conn.commit()
            removed = conn.total_changes > 0
        finally:
            conn.close()
    except (sqlite3.Error, ValueError, TypeError) as exc:
        print(f"Warning: could not delete parking zone ({exc}).")
    parking_zones = [z for z in parking_zones if z.get("id") != zone_id]
    return removed


# ---------------------------------------------------------------------------
# Evidence snapshots
# ---------------------------------------------------------------------------
def _save_crop_evidence(frame, box, filename_prefix, violation_id, track_id, zone_id,
                        overlay_lines=None):
    """Crop a padded region around ``box`` and save it under results/violations."""
    if frame is None:
        return None
    violations_dir = RESULTS_DIR / "violations"
    violations_dir.mkdir(parents=True, exist_ok=True)

    h_img, w_img = frame.shape[:2]
    x1, y1, x2, y2 = [int(v) for v in box]
    bw, bh = x2 - x1, y2 - y1
    pad_x, pad_y = int(bw * 0.35), int(bh * 0.35)
    cx1, cy1 = max(0, x1 - pad_x), max(0, y1 - pad_y)
    cx2, cy2 = min(w_img, x2 + pad_x), min(h_img, y2 + pad_y)

    cropped = frame[cy1:cy2, cx1:cx2]
    if cropped is None or getattr(cropped, "size", 0) == 0:
        cropped = frame
    cropped = cropped.copy()

    if overlay_lines:
        y = 18
        for line in overlay_lines:
            cv2.putText(cropped, str(line), (8, y), cv2.FONT_HERSHEY_SIMPLEX, 0.48,
                        (0, 0, 255), 1, cv2.LINE_AA)
            y += 18

    filename = f"{filename_prefix}_{violation_id}_{track_id}_{zone_id}.jpg"
    save_path = str(violations_dir / filename)
    cv2.imwrite(save_path, cropped)
    return f"violations/{filename}"


def _save_parking_evidence(frame, box, track_id, zone_id, violation_id,
                           zone_name="", duration=0.0, timestamp_str=""):
    """Save evidence with timestamp, tracking ID, zone and parking duration."""
    overlay = [
        f"POSSIBLE ILLEGAL PARKING",
        f"Time: {timestamp_str or '--:--'}  Track: #{track_id}",
        f"Zone: {zone_name or zone_id}",
        f"Parked: {duration:.1f}s",
    ]
    return _save_crop_evidence(frame, box, "parking_violation", violation_id,
                               track_id, zone_id, overlay_lines=overlay)


def _save_zebra_crossing_evidence(frame, box, track_id, zone_id, violation_id):
    return _save_crop_evidence(frame, box, "zebra_crossing_obstruction",
                               violation_id, track_id, zone_id)


def _save_no_entry_evidence(frame, box, track_id, zone_id, violation_id):
    return _save_crop_evidence(frame, box, "no_entry_violation",
                               violation_id, track_id, zone_id)


# ---------------------------------------------------------------------------
# Violation checks
# ---------------------------------------------------------------------------
def check_parking_violation(vehicle_box, polygon_points, prev_box=None,
                            waiting_duration=DEFAULT_PARKING_WAIT_SECONDS,
                            stationary_duration=None, movement_threshold=None):
    """Evaluate whether a vehicle is potentially illegally parked.

    A violation requires BOTH:
      1. the vehicle centre lies inside the prohibited polygon, and
      2. the vehicle has been stationary for at least ``waiting_duration`` s.

    Args:
        vehicle_box: [x1, y1, x2, y2] in the current frame
        polygon_points: polygon vertices (list or JSON string)
        prev_box: previous-frame box (used only when stationary_duration is None)
        waiting_duration: minimum seconds before a stop counts as parking
        stationary_duration: pre-computed dwell time in seconds
        movement_threshold: pixel displacement above which the vehicle is moving

    Returns:
        (is_occupying, is_violation, inside_zone, parking_duration)
    """
    polygon = _parse_polygon(polygon_points)
    if polygon is None:
        return False, False, False, 0.0

    cx, cy = _box_center(vehicle_box)
    inside_zone = point_in_polygon(cx, cy, polygon)
    if not inside_zone:
        return False, False, False, 0.0

    if stationary_duration is None:
        # Fallback path: derive a rough dwell using consecutive boxes only.
        if prev_box is None:
            return True, False, True, 0.0
        threshold = movement_threshold if movement_threshold is not None else PARKING_MIN_MOVEMENT_PX
        if _center_distance(prev_box, vehicle_box) > threshold:
            return True, False, True, 0.0
        stationary_duration = 0.0

    parking_duration = float(max(0.0, stationary_duration))
    is_violation = parking_duration >= float(waiting_duration)
    return True, is_violation, True, parking_duration


def check_zebra_crossing_violation(vehicle_box, polygon_points, prev_box=None,
                                   dwell_seconds=None, threshold_seconds=ZEBRA_OBSTRUCTION_SECONDS):
    """Detect whether a vehicle is obstructing a zebra crossing.

    Returns (is_occupying, has_violation, inside_zone).
    """
    polygon = _parse_polygon(polygon_points)
    if polygon is None:
        return False, False, False
    cx, cy = _box_center(vehicle_box)
    inside = point_in_polygon(cx, cy, polygon)
    if not inside:
        return False, False, False
    has_violation = dwell_seconds is not None and dwell_seconds >= threshold_seconds
    return True, has_violation, True


def check_no_entry_violation(vehicle_box, polygon_points, prev_box=None,
                             permitted_direction="exit"):
    """Conservative no-entry check.

    Only a cardinal ``permitted_direction`` ("north"/"south"/"east"/"west") is
    enforced: a vehicle travelling in a different cardinal direction while
    inside the zone is flagged.  Values such as "exit"/"entry"/"both" never
    produce a violation, which avoids false positives from unknown geometry.

    Returns (inside_zone, has_violation, direction).
    """
    polygon = _parse_polygon(polygon_points)
    if polygon is None:
        return False, False, None
    cx, cy = _box_center(vehicle_box)
    inside = point_in_polygon(cx, cy, polygon)
    if not inside:
        return False, False, None

    direction = _travel_direction(prev_box, vehicle_box)
    cardinal = {"north", "south", "east", "west"}
    permitted = str(permitted_direction or "").strip().lower()
    if permitted in cardinal and direction in cardinal and direction != permitted:
        return True, True, direction
    return True, False, direction


def check_lane_violation(vehicle_box, prev_box, lane_points, permitted_direction):
    """Flag travel against a lane's permitted cardinal direction."""
    polygon = _parse_polygon(lane_points)
    if polygon is None:
        return False, None
    cx, cy = _box_center(vehicle_box)
    if not point_in_polygon(cx, cy, polygon):
        return False, None
    direction = _travel_direction(prev_box, vehicle_box)
    cardinal = {"north", "south", "east", "west"}
    permitted = str(permitted_direction or "").strip().lower()
    if permitted in cardinal and direction in cardinal and direction != permitted:
        return True, direction
    return False, direction


# ---------------------------------------------------------------------------
# Phase 6 processor: illegal parking
# ---------------------------------------------------------------------------
def _process_parking_violations(current_tracked_vehicles, parking_state, frames_processed, fps,
                                frame, width, height, zones, registered_violations,
                                violation_id_counter, session_id=None, min_movement_px=None):
    """Detect vehicles that remain stationary inside parking-prohibited zones.

    ``parking_state`` is a dict keyed by ``(track_id, zone_id)`` and holds:
        stationary_since_frame, last_box, last_seen_frame

    The dwell timer is reset whenever the vehicle moves more than the movement
    threshold, so passing traffic and brief stops are ignored.

    Returns (violation_id_counter, new_records) where new_records is a list of
    dicts ready for persistence in ``parking_violations``.
    """
    fps = fps if fps and fps > 0 else 25.0
    if min_movement_px is None:
        min_movement_px = _movement_threshold(width, height)

    new_records = []
    seen_keys = set()

    for vehicle in current_tracked_vehicles:
        track_id = vehicle.get("track_id")
        if track_id is None:
            continue
        box = vehicle.get("box")
        if box is None:
            continue
        class_name = vehicle.get("class_name", "vehicle")
        conf = float(vehicle.get("conf", 0.0) or 0.0)
        cx, cy = _box_center(box)

        for zone in zones:
            zone_id = zone.get("id")
            if zone_id is None:
                continue
            zone_name = zone.get("zone_name", str(zone_id))
            polygon = _parse_polygon(zone.get("polygon_points"))
            if polygon is None:
                # Incorrect zone configuration: skip safely, never guess.
                continue
            waiting_duration = float(zone.get("waiting_duration", DEFAULT_PARKING_WAIT_SECONDS))

            key = (track_id, zone_id)
            inside = point_in_polygon(cx, cy, polygon)

            if not inside:
                # Vehicle is not parked here; forget any partial dwell.
                parking_state.pop(key, None)
                continue

            seen_keys.add(key)
            state = parking_state.get(key)
            if state is None:
                state = {
                    "stationary_since_frame": frames_processed,
                    "last_box": list(box),
                    "last_seen_frame": frames_processed,
                }
                parking_state[key] = state
            else:
                displacement = _center_distance(state["last_box"], box)
                if displacement > min_movement_px:
                    # Moving vehicle: restart the stationary timer.
                    state["stationary_since_frame"] = frames_processed
                state["last_box"] = list(box)
                state["last_seen_frame"] = frames_processed

            stationary_duration = max(0.0, (frames_processed - state["stationary_since_frame"]) / fps)

            _, is_violation, _, note = check_parking_violation(
                vehicle_box=box,
                polygon_points=polygon,
                waiting_duration=waiting_duration,
                stationary_duration=stationary_duration,
                movement_threshold=min_movement_px,
            )

            registry_key = (track_id, "Illegal Parking", zone_id)
            if not is_violation or registry_key in registered_violations:
                continue

            violation_id_counter += 1
            timestamp_str = _time_str(frames_processed, fps)
            evidence_path = _save_parking_evidence(
                frame, box, track_id, zone_id, violation_id_counter,
                zone_name=zone_name, duration=stationary_duration,
                timestamp_str=timestamp_str,
            )

            record = {
                "id": violation_id_counter,
                "track_id": track_id,
                "vehicle_type": str(class_name).title(),
                "zone_id": int(zone_id),
                "zone_name": zone_name,
                "violation_type": "Illegal Parking",
                "parking_duration": round(stationary_duration, 1),
                "timestamp_str": timestamp_str,
                "frame": frames_processed,
                "confidence": round(conf, 2),
                "evidence_snapshot": evidence_path,
                "status": "Pending Review",
                "fine_amount": 1000,
                "notes": (
                    f"Vehicle remained stationary for {stationary_duration:.1f}s in "
                    f"parking-prohibited zone '{zone_name}' (threshold {waiting_duration:.0f}s)."
                ),
                "session_id": session_id if session_id is not None else 0,
            }
            registered_violations[registry_key] = record
            new_records.append(record)

    # Drop stale state for vehicles that disappeared for a long time.
    if frames_processed % 300 == 0:
        stale = [
            key for key, st in parking_state.items()
            if frames_processed - st.get("last_seen_frame", frames_processed) > 1500
        ]
        for key in stale:
            parking_state.pop(key, None)

    return violation_id_counter, new_records


def persist_parking_violations(records, session_id=None):
    """Insert parking violation records into SQLite. Returns inserted row ids."""
    if not records:
        return []
    inserted = []
    try:
        conn = _db_connect()
    except sqlite3.Error as exc:
        print(f"Warning: parking persistence unavailable ({exc}).")
        return []
    try:
        for rec in records:
            sid = session_id if session_id is not None else rec.get("session_id", 0)
            if sid is None:
                sid = 0
            try:
                cursor = conn.execute(
                    "INSERT OR IGNORE INTO parking_violations "
                    "(session_id, track_id, vehicle_type, zone_id, parking_duration, "
                    "timestamp_str, frame_number, status, confidence, evidence_snapshot, notes, fine_amount) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        int(sid), int(rec["track_id"]), rec.get("vehicle_type", "Vehicle"),
                        int(rec["zone_id"]), float(rec.get("parking_duration", 0.0)),
                        rec.get("timestamp_str", "00:00"), int(rec.get("frame", 0)),
                        rec.get("status", "Pending Review"), float(rec.get("confidence", 0.0)),
                        rec.get("evidence_snapshot"), rec.get("notes", ""),
                        int(rec.get("fine_amount", 1000)),
                    ),
                )
                if cursor.rowcount:
                    inserted.append(cursor.lastrowid)
            except sqlite3.Error as exc:
                print(f"Warning: could not insert parking violation ({exc}).")
        conn.commit()
    finally:
        conn.close()
    return inserted


def get_parking_violation_counts():
    """Get counts of parking violations by status from the database."""
    counts = {"Pending Review": 0, "Confirmed": 0, "Dismissed": 0, "Total": 0}
    try:
        conn = _db_connect()
        try:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM parking_violations GROUP BY status"
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return counts
    for row in rows:
        counts[row["status"]] = int(row["cnt"])
        counts["Total"] += int(row["cnt"])
    return counts


# ---------------------------------------------------------------------------
# Zebra-crossing processor
# ---------------------------------------------------------------------------
def _process_zebra_crossing_violations(current_tracked_vehicles, zebra_state, frames_processed,
                                       fps, frame, width, height, zones,
                                       registered_violations, violation_id_counter):
    """Flag vehicles that dwell on a zebra crossing beyond a short threshold."""
    fps = fps if fps and fps > 0 else 25.0
    for vehicle in current_tracked_vehicles:
        track_id = vehicle.get("track_id")
        if track_id is None:
            continue
        box = vehicle.get("box")
        for zone in zones:
            zone_key = zone.get("zone_name")
            polygon = _parse_polygon(zone.get("polygon_points"))
            if polygon is None:
                continue
            cx, cy = _box_center(box)
            inside = point_in_polygon(cx, cy, polygon)
            key = (track_id, zone_key)
            if not inside:
                zebra_state.pop(key, None)
                continue
            state = zebra_state.get(key)
            if state is None:
                zebra_state[key] = {"since": frames_processed}
                continue
            dwell = (frames_processed - state["since"]) / fps
            _, has_violation, _ = check_zebra_crossing_violation(
                box, polygon, dwell_seconds=dwell
            )
            registry_key = (track_id, "Zebra Crossing Obstruction", zone_key)
            if not has_violation or registry_key in registered_violations:
                continue
            violation_id_counter += 1
            evidence = _save_zebra_crossing_evidence(
                frame, box, track_id, zone_key, violation_id_counter
            )
            registered_violations[registry_key] = {
                "id": violation_id_counter,
                "track_id": track_id,
                "vehicle_type": str(vehicle.get("class_name", "vehicle")).title(),
                "zone_id": zone_key,
                "violation_type": "Zebra Crossing Obstruction",
                "status": "Pending Review",
                "confidence": round(float(vehicle.get("conf", 0.0) or 0.0), 2),
                "timestamp_str": _time_str(frames_processed, fps),
                "frame": frames_processed,
                "evidence_snapshot": evidence,
                "notes": f"Vehicle obstructed zebra crossing for {dwell:.1f}s.",
            }
    return violation_id_counter


# ---------------------------------------------------------------------------
# No-entry processor
# ---------------------------------------------------------------------------
def _process_no_entry_violations(current_tracked_vehicles, tracked_vehicles, frames_processed,
                                 fps, frame, width, height, zones,
                                 registered_violations, violation_id_counter):
    """Flag vehicles travelling against a cardinal no-entry direction."""
    fps = fps if fps and fps > 0 else 25.0
    for vehicle in current_tracked_vehicles:
        track_id = vehicle.get("track_id")
        if track_id is None:
            continue
        box = vehicle.get("box")
        prev_box = tracked_vehicles.get(track_id, {}).get("prev_box")
        for zone in zones:
            zone_key = zone.get("zone_name")
            inside, has_violation, direction = check_no_entry_violation(
                box, zone.get("polygon_points"), prev_box,
                zone.get("permitted_direction", "exit"),
            )
            if not has_violation:
                continue
            registry_key = (track_id, "No Entry Violation", zone_key)
            if registry_key in registered_violations:
                continue
            violation_id_counter += 1
            registered_violations[registry_key] = {
                "id": violation_id_counter,
                "track_id": track_id,
                "vehicle_type": str(vehicle.get("class_name", "vehicle")).title(),
                "zone_id": zone_key,
                "violation_type": "No Entry Violation",
                "status": "Pending Review",
                "confidence": round(float(vehicle.get("conf", 0.0) or 0.0), 2),
                "timestamp_str": _time_str(frames_processed, fps),
                "frame": frames_processed,
                "evidence_snapshot": _save_no_entry_evidence(
                    frame, box, track_id, zone_key, violation_id_counter
                ),
                "notes": f"Vehicle entered zone travelling {direction} against permitted direction.",
            }
    return violation_id_counter


# ---------------------------------------------------------------------------
# Lane processor
# ---------------------------------------------------------------------------
def _process_lane_violations(current_tracked_vehicles, tracked_vehicles, frames_processed,
                             fps, frame, width, height, lanes, registered_violations,
                             violation_id_counter):
    """Flag travel against a lane's permitted cardinal direction."""
    fps = fps if fps and fps > 0 else 25.0
    for vehicle in current_tracked_vehicles:
        track_id = vehicle.get("track_id")
        if track_id is None:
            continue
        box = vehicle.get("box")
        prev_box = tracked_vehicles.get(track_id, {}).get("prev_box")
        if prev_box is None:
            continue
        for lane in lanes:
            lane_id = lane.get("id", lane.get("lane_id"))
            is_violation, direction = check_lane_violation(
                box, prev_box, lane.get("points"), lane.get("direction")
            )
            if not is_violation:
                continue
            registry_key = (track_id, "Lane Violation", lane_id)
            if registry_key in registered_violations:
                continue
            violation_id_counter += 1
            registered_violations[registry_key] = {
                "id": violation_id_counter,
                "track_id": track_id,
                "vehicle_type": str(vehicle.get("class_name", "vehicle")).title(),
                "lane_id": lane_id,
                "violation_type": "Lane Violation",
                "status": "Pending Review",
                "confidence": round(float(vehicle.get("conf", 0.0) or 0.0), 2),
                "timestamp_str": _time_str(frames_processed, fps),
                "frame": frames_processed,
                "notes": f"Vehicle travelled {direction}; lane permits {lane.get('direction')}.",
            }
    return violation_id_counter


# ---------------------------------------------------------------------------
# Speed processor
# ---------------------------------------------------------------------------
def _process_speed_detection(current_tracked_vehicles, tracked_vehicles, frames_processed, fps,
                             speed_limit, registered_violations, violation_id_counter):
    """Estimate speed and flag over-speeding (only when calibrated)."""
    fps = fps if fps and fps > 0 else 25.0
    frame_time = 1.0 / fps
    for vehicle in current_tracked_vehicles:
        track_id = vehicle.get("track_id")
        if track_id is None:
            continue
        state = tracked_vehicles.setdefault(track_id, {"prev_box": None})
        prev_box = state.get("prev_box")
        speed, conf, is_calibrated = estimate_speed(
            track_id, vehicle.get("box"), prev_box, frame_time
        )
        state["prev_box"] = list(vehicle.get("box"))
        if speed is None or not is_calibrated:
            continue
        if speed <= float(speed_limit):
            continue
        registry_key = (track_id, "Over-Speeding", "speed")
        if registry_key in registered_violations:
            continue
        violation_id_counter += 1
        registered_violations[registry_key] = {
            "id": violation_id_counter,
            "track_id": track_id,
            "vehicle_type": str(vehicle.get("class_name", "vehicle")).title(),
            "violation_type": "Over-Speeding",
            "status": "Pending Review",
            "confidence": round(conf, 2),
            "speed_kmh": speed,
            "speed_limit": speed_limit,
            "timestamp_str": _time_str(frames_processed, fps),
            "frame": frames_processed,
            "notes": f"Estimated {speed} km/h against a {speed_limit} km/h limit.",
        }
    return violation_id_counter


# ---------------------------------------------------------------------------
# Main pipeline
# ---------------------------------------------------------------------------
def process_video(
    video_path,
    result_dir,
    model_path="yolov8n.pt",
    confidence=0.35,
    enable_helmet_detection=True,
    helmet_model_path=None,
    helmet_confidence=0.30,
    violation_threshold=3,
    enable_plate_recognition=True,
    plate_model_path=None,
    plate_confidence=0.25,
    enable_triple_riding=True,
    enable_red_light=True,
    speed_limit=50.0,
    enable_speed_detection=True,
    stop_line_ratio=0.72,
    default_signal="UNKNOWN",
    enable_lane_detection=True,
    enable_no_entry_detection=True,
    enable_zebra_crossing_detection=True,
    enable_parking_detection=True,
    session_id=None,
    parking_wait_override=None,
    persist_parking=True,
    enable_seatbelt_detection=False,
    seatbelt_model_path=None,
    seatbelt_confidence=0.5,
    seatbelt_driver_side="left",
    enable_mobile_phone_detection=False,
    mobile_phone_model_path=None,
    mobile_phone_confidence=0.4,
    mobile_phone_driver_side="left",
    enable_wrong_way_detection=False,
    wrong_way_expected_direction="RIGHT",
    wrong_way_camera_id="cam_0",
    wrong_way_min_confidence=0.3,
    enable_emergency_vehicle_detection=False,
    emergency_vehicle_model_path=None,
    emergency_vehicle_confidence=0.5,
):
    """Run the full multi-phase detection pipeline on a video file.

    Returns a dict with detection results. Phase 6 parking violations are also
    persisted to the ``parking_violations`` SQLite table.
    """
    try:
        from ultralytics import YOLO
    except ImportError as exc:
        raise RuntimeError("Ultralytics is not installed. Run: pip install ultralytics") from exc

    video_path = Path(video_path)
    result_dir = Path(result_dir)
    result_dir.mkdir(parents=True, exist_ok=True)

    # --- Models -----------------------------------------------------------
    models_dir = BASE_DIR / "models"
    resolved_model_path = model_path
    if not Path(resolved_model_path).exists() and (models_dir / model_path).exists():
        resolved_model_path = str(models_dir / model_path)
    if not Path(resolved_model_path).exists():
        raise RuntimeError(
            f"Model file '{model_path}' was not found. Place it in the project "
            f"root or the models/ directory."
        )
    vehicle_model = YOLO(resolved_model_path)

    helmet_detector = None
    if enable_helmet_detection:
        try:
            from backend.helmet_detection import HelmetDetector
            helmet_detector = HelmetDetector(model_path=helmet_model_path,
                                             confidence=helmet_confidence)
        except Exception as exc:
            print(f"Warning: Helmet detector init error ({exc}). Continuing.")
            helmet_detector = None

    plate_detector = None
    if enable_plate_recognition:
        try:
            from backend.plate_recognition import PlateDetector
            plate_detector = PlateDetector(model_path=plate_model_path,
                                           confidence=plate_confidence)
        except Exception as exc:
            print(f"Warning: Plate detector init error ({exc}). Continuing.")
            plate_detector = None

    from backend.violation_detection import TrafficViolationDetector, SignalState
    violation_detector = TrafficViolationDetector(stop_line_ratio=stop_line_ratio,
                                                  default_signal=default_signal)

    seatbelt_detector = None
    if enable_seatbelt_detection:
        try:
            from backend.seatbelt_detection import SeatBeltDetector
            seatbelt_detector = SeatBeltDetector(
                model_path=seatbelt_model_path, confidence=seatbelt_confidence,
                driver_side=seatbelt_driver_side)
            if not seatbelt_detector.available:
                print(f"Seat-belt model unavailable: {seatbelt_detector.load_error}. "
                      f"Skipping seat-belt detection (no fake results).")
        except Exception as exc:
            print(f"Warning: Seat-belt detector init error ({exc}). Continuing.")
            seatbelt_detector = None

    mobile_phone_detector = None
    if enable_mobile_phone_detection:
        try:
            from backend.mobile_phone_detection import MobilePhoneDetector
            mobile_phone_detector = MobilePhoneDetector(
                model_path=mobile_phone_model_path, confidence=mobile_phone_confidence,
                driver_side=mobile_phone_driver_side)
            if not mobile_phone_detector.available:
                print(f"Mobile-phone model unavailable: {mobile_phone_detector.load_error}. "
                      f"Skipping mobile phone detection (no fake results).")
        except Exception as exc:
            print(f"Warning: Mobile-phone detector init error ({exc}). Continuing.")
            mobile_phone_detector = None

    wrong_way_detector = None
    if enable_wrong_way_detection:
        try:
            from backend.wrong_way_detection import WrongWayDetector
            from ultralytics import YOLO
            ww_model_path = model_path
            if not Path(ww_model_path).exists() and (BASE_DIR / "models" / ww_model_path).exists():
                ww_model_path = str(BASE_DIR / "models" / ww_model_path)
            ww_model = YOLO(ww_model_path)
            wrong_way_detector = WrongWayDetector(
                expected_directions={wrong_way_camera_id: wrong_way_expected_direction},
                camera_id=wrong_way_camera_id,
                min_confidence=wrong_way_min_confidence,
            )
            wrong_way_detector.set_model(ww_model)
        except Exception as exc:
            print(f"Warning: Wrong-way detector init error ({exc}). Continuing.")
            wrong_way_detector = None

    emergency_vehicle_detector = None
    if enable_emergency_vehicle_detection:
        try:
            from backend.emergency_detection import EmergencyVehicleDetector
            emergency_vehicle_detector = EmergencyVehicleDetector(
                model_path=emergency_vehicle_model_path,
                confidence=emergency_vehicle_confidence)
            if not emergency_vehicle_detector.available:
                print(f"Emergency vehicle model unavailable: {emergency_vehicle_detector.load_error}. "
                      f"Skipping emergency vehicle detection (no fake results).")
        except Exception as exc:
            print(f"Warning: Emergency vehicle detector init error ({exc}). Continuing.")
            emergency_vehicle_detector = None

    # --- Video ------------------------------------------------------------
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError("Could not open the uploaded video. Check the file format.")

    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    if width <= 0 or height <= 0:
        cap.release()
        raise RuntimeError("The uploaded video has invalid dimensions.")

    stop_line_y = int(height * stop_line_ratio)

    output_name = f"{video_path.stem}_detected.mp4"
    output_path = result_dir / output_name
    writer, chosen_codec = create_video_writer(output_path, fps, width, height)
    if not writer.isOpened():
        cap.release()
        raise RuntimeError("Could not create the annotated output video.")

    # --- Active zones -----------------------------------------------------
    active_parking_zones = []
    if enable_parking_detection:
        active_parking_zones = load_parking_zones()
        if parking_wait_override is not None:
            for zone in active_parking_zones:
                zone["waiting_duration"] = int(parking_wait_override)
    active_lanes = list(lane_config.get("lanes", [])) if enable_lane_detection else []
    active_no_entry_zones = list(no_entry_zones) if enable_no_entry_detection else []
    active_zebra_zones = list(zebra_crossing_zones) if enable_zebra_crossing_detection else []

    # --- State ------------------------------------------------------------
    seen_ids = set()
    class_counts = defaultdict(int)
    frames_processed = 0
    detection_total = 0

    two_wheeler_helmet_history = defaultdict(lambda: {
        "_violation_threshold": 3,
        "with_helmet": 0,
        "without_helmet": 0,
        "consecutive_without_helmet": 0,
        "best_conf": 0.0,
        "best_frame": None,
        "best_box": None,
        "class_name": "motorcycle",
        "timestamp": "00:00",
        "frame_idx": 0,
        "license_plate": "",
        "plate_crop": None,
        "plate_conf": 0.0,
        "plate_status": "UNVERIFIED",
        "violation_recorded": False,
    })

    vehicle_plates = {}
    tracked_vehicles = {}          # track_id -> {"prev_box": [...], ...}
    registered_violations = {}     # (track_id, type[, zone]) -> dict
    violation_id_counter = 1

    parking_state = {}
    parking_records = []
    seatbelt_streaks = {}
    seatbelt_violations = []
    mobile_phone_streaks = {}
    mobile_phone_violations = []
    wrong_way_violations = []
    zebra_state = {}
    lane_violation_state = {}

    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break

            frames_processed += 1
            time_str = _time_str(frames_processed, fps)

            # Step 1: detect & track --------------------------------------
            detection_classes = [0, 1, 2, 3, 5, 7, 9]
            results = vehicle_model.track(
                frame,
                persist=True,
                tracker="bytetrack.yaml",
                classes=detection_classes,
                conf=confidence,
                verbose=False,
            )

            current_tracked_vehicles = []
            current_two_wheelers = []
            current_persons = []
            current_traffic_lights = []

            boxes = results[0].boxes
            if boxes is not None and len(boxes) > 0:
                detection_total += len(boxes)
                ids = boxes.id
                cls_values = boxes.cls
                conf_values = boxes.conf
                xyxy_values = boxes.xyxy.cpu().numpy().astype(int)

                ids_list = ids.int().cpu().tolist() if ids is not None else [None] * len(boxes)
                cls_list = cls_values.int().cpu().tolist()
                conf_list = conf_values.cpu().tolist()

                for track_id, class_id, conf_val, box_coords in zip(
                        ids_list, cls_list, conf_list, xyxy_values):
                    if class_id in TRACKED_VEHICLE_CLASSES:
                        class_name = TRACKED_VEHICLE_CLASSES[class_id]
                        if track_id is not None and track_id not in seen_ids:
                            seen_ids.add(track_id)
                            class_counts[class_name] += 1
                        vehicle_info = {
                            "track_id": track_id,
                            "class_id": class_id,
                            "class_name": class_name,
                            "box": box_coords.tolist(),
                            "conf": conf_val,
                        }
                        current_tracked_vehicles.append(vehicle_info)
                        if class_name in ("motorcycle", "bicycle"):
                            current_two_wheelers.append(vehicle_info)
                    elif class_id == 0:
                        current_persons.append([box_coords[0], box_coords[1],
                                                box_coords[2], box_coords[3], conf_val])
                    elif class_id == 9:
                        current_traffic_lights.append(box_coords.tolist())

            # Step 2: traffic light state ---------------------------------
            signal_state, light_box = violation_detector.determine_signal_state(
                frame, current_traffic_lights, frame_idx=frames_processed, fps=fps
            )

            # Step 3: helmet detection ------------------------------------
            active_frame_violation = False
            helmet_detections = []
            matched_helmets = {}

            if helmet_detector is not None:
                try:
                    helmet_detections = helmet_detector.detect(frame, conf=helmet_confidence)
                    matched_helmets, _ = helmet_detector.associate_with_two_wheelers(
                        helmet_detections, current_two_wheelers
                    )
                except Exception as exc:
                    print(f"Warning: helmet detection error ({exc}).")
                    helmet_detections, matched_helmets = [], {}

                for tw in current_two_wheelers:
                    tid = tw["track_id"]
                    if tid is not None and tid in matched_helmets:
                        h_det = matched_helmets[tid]
                        rec = two_wheeler_helmet_history[tid]
                        rec["class_name"] = tw["class_name"]
                        if h_det["is_violation"]:
                            # Track without-helmet frames for this rider
                            rec["consecutive_without_helmet"] += 1
                            rec["without_helmet"] += 1  # Keep running counter
                            # Check if we have enough consecutive frames to record a violation
                            if rec["consecutive_without_helmet"] >= rec.get("_violation_threshold", 3) and not rec.get("violation_recorded", False):
                                rec["violation_recorded"] = True
                                active_frame_violation = True
                            else:
                                active_frame_violation = False
                            if h_det["conf"] > rec["best_conf"]:
                                rec["best_conf"] = h_det["conf"]
                                rec["best_frame"] = frame.copy()
                                vx1, vy1, vx2, vy2 = tw["box"]
                                hx1, hy1, hx2, hy2 = h_det["box"]
                                rec["best_box"] = [
                                    min(vx1, hx1), min(vy1, hy1),
                                    max(vx2, hx2), max(vy2, hy2),
                                ]
                                rec["timestamp"] = time_str
                                rec["frame_idx"] = frames_processed
                        else:
                            # Helmet detected - if we had enough frames, mark as recorded
                            if rec["without_helmet"] >= rec.get("_violation_threshold", 3) and not rec.get("violation_recorded", False):
                                rec["violation_recorded"] = True
                            # Always update best confidence from helmet detection
                            if h_det["conf"] > rec["best_conf"]:
                                rec["best_conf"] = h_det["conf"]
                            # Helmet detected - reset consecutive and running counters
                            rec["consecutive_without_helmet"] = 0
                            rec["without_helmet"] = 0
                            if frames_processed <= 20 or frames_processed % 50 == 0:
                                print(f"  Frame {frames_processed}: Track {tid} counters RESET to 0 (helmet detected)")
                        rec["with_helmet"] += 1

            # Step 4: number plate recognition ----------------------------
            frame_plate_detections = []
            if plate_detector is not None:
                try:
                    frame_plate_detections = plate_detector.detect_plates(
                        frame, conf=plate_confidence)
                except Exception as exc:
                    print(f"Warning: plate detection error ({exc}).")
                    frame_plate_detections = []
                if frame_plate_detections and current_tracked_vehicles:
                    try:
                        matched_plates = plate_detector.associate_plates_with_vehicles(
                            frame_plate_detections, current_tracked_vehicles)
                    except Exception:
                        matched_plates = {}
                    for tid, p_det in matched_plates.items():
                        plate_text, ocr_conf, ocr_status, p_crop = plate_detector.read_plate(
                            frame, p_det["box"])
                        v_type = next((v["class_name"] for v in current_tracked_vehicles
                                       if v["track_id"] == tid), "Vehicle")
                        if plate_text:
                            curr_best = vehicle_plates.get(tid)
                            if (not curr_best or ocr_conf > curr_best.get("confidence", 0.0)
                                    or (ocr_status == "VERIFIED"
                                        and curr_best.get("status") == "UNVERIFIED")):
                                vehicle_plates[tid] = {
                                    "track_id": tid,
                                    "vehicle_type": v_type.title(),
                                    "plate_text": plate_text,
                                    "confidence": ocr_conf,
                                    "status": ocr_status,
                                    "crop": p_crop,
                                    "frame": frames_processed,
                                    "time_str": time_str,
                                }
                            if tid in two_wheeler_helmet_history:
                                rec = two_wheeler_helmet_history[tid]
                                if not rec["license_plate"] or ocr_conf > rec["plate_conf"]:
                                    rec["license_plate"] = plate_text
                                    rec["plate_crop"] = p_crop
                                    rec["plate_conf"] = ocr_conf
                                    rec["plate_status"] = ocr_status

            # Step 5: violations ------------------------------------------
            # A. Triple riding
            if enable_triple_riding and current_two_wheelers:
                helmet_boxes_for_riders = [
                    [h["box"][0], h["box"][1], h["box"][2], h["box"][3], h["conf"]]
                    for h in helmet_detections
                ]
                for tw in current_two_wheelers:
                    tid = tw["track_id"]
                    if tid is None:
                        continue
                    is_triple, rider_cnt, tr_conf = violation_detector.detect_triple_riding(
                        tw["box"], current_persons, helmet_boxes_for_riders)
                    if is_triple and (tid, "Triple Riding Violation") not in registered_violations:
                        active_frame_violation = True
                        snap_path = violation_detector.save_evidence_snapshot(
                            frame, tw["box"], "Triple Riding Violation",
                            violation_id_counter, result_dir)
                        registered_violations[(tid, "Triple Riding Violation")] = {
                            "id": violation_id_counter,
                            "track_id": tid,
                            "vehicle_type": tw["class_name"].title(),
                            "time_str": time_str,
                            "frame": frames_processed,
                            "conf": tr_conf,
                            "snapshot": snap_path,
                            "violation_type": "Triple Riding Violation",
                            "license_plate": vehicle_plates.get(tid, {}).get("plate_text", "UNVERIFIED"),
                            "plate_status": vehicle_plates.get(tid, {}).get("status", "UNVERIFIED"),
                            "plate_snapshot": None,
                            "fine_amount": 1000,
                            "status": "Pending Review",
                            "notes": f"Detected {rider_cnt} visible riders on motorcycle.",
                        }
                        violation_id_counter += 1

            # B. Red light crossing
            if enable_red_light and current_tracked_vehicles:
                for veh in current_tracked_vehicles:
                    tid = veh["track_id"]
                    if tid is None:
                        continue
                    crossed, rl_conf = violation_detector.check_stop_line_crossing(
                        tid, veh["box"], stop_line_y, signal_state)
                    if crossed and (tid, "Red Light Violation") not in registered_violations:
                        active_frame_violation = True
                        snap_path = violation_detector.save_evidence_snapshot(
                            frame, veh["box"], "Red Light Violation", violation_id_counter,
                            result_dir, stop_line_y=stop_line_y, signal_state=signal_state)
                        registered_violations[(tid, "Red Light Violation")] = {
                            "id": violation_id_counter,
                            "track_id": tid,
                            "vehicle_type": veh["class_name"].title(),
                            "time_str": time_str,
                            "frame": frames_processed,
                            "conf": rl_conf,
                            "snapshot": snap_path,
                            "violation_type": "Red Light Violation",
                            "license_plate": vehicle_plates.get(tid, {}).get("plate_text", "UNVERIFIED"),
                            "plate_status": vehicle_plates.get(tid, {}).get("status", "UNVERIFIED"),
                            "plate_snapshot": None,
                            "fine_amount": 1000,
                            "status": "Pending Review",
                            "notes": f"Crossed stop line (y={stop_line_y}) during active RED signal.",
                        }
                        violation_id_counter += 1

            # C. Lane violations
            if enable_lane_detection and active_lanes and current_tracked_vehicles:
                violation_id_counter = _process_lane_violations(
                    current_tracked_vehicles, tracked_vehicles, frames_processed, fps,
                    frame, width, height, active_lanes, registered_violations,
                    violation_id_counter)

            # D. No-entry violations
            if enable_no_entry_detection and active_no_entry_zones and current_tracked_vehicles:
                violation_id_counter = _process_no_entry_violations(
                    current_tracked_vehicles, tracked_vehicles, frames_processed, fps,
                    frame, width, height, active_no_entry_zones, registered_violations,
                    violation_id_counter)

            # E. Zebra-crossing obstruction
            if enable_zebra_crossing_detection and active_zebra_zones and current_tracked_vehicles:
                violation_id_counter = _process_zebra_crossing_violations(
                    current_tracked_vehicles, zebra_state, frames_processed, fps,
                    frame, width, height, active_zebra_zones, registered_violations,
                    violation_id_counter)

            # F. Phase 6: illegal parking
            if enable_parking_detection and active_parking_zones and current_tracked_vehicles:
                violation_id_counter, new_parking = _process_parking_violations(
                    current_tracked_vehicles, parking_state, frames_processed, fps,
                    frame, width, height, active_parking_zones, registered_violations,
                    violation_id_counter, session_id=session_id)
                parking_records.extend(new_parking)

            # F2. Seat-belt violation detection (possible violations only)
            if (enable_seatbelt_detection and seatbelt_detector is not None
                    and seatbelt_detector.available and current_tracked_vehicles):
                from backend.seatbelt_detection import (
                    save_evidence as _sb_save_evidence,
                    CONFIRMATION_FRAMES as _SB_CONFIRM,
                )
                for veh in current_tracked_vehicles:
                    tid = veh.get("track_id")
                    if tid is None:
                        continue
                    cls = (veh.get("class_name") or "").lower()
                    if cls not in ("car", "truck", "bus", "van"):
                        continue
                    res = seatbelt_detector.detect(frame, veh)
                    if res.get("status") == "no_seatbelt":
                        seatbelt_streaks[tid] = seatbelt_streaks.get(tid, 0) + 1
                    else:
                        seatbelt_streaks[tid] = 0

                    streak = seatbelt_streaks.get(tid, 0)
                    reg_key = (tid, "Seat Belt Violation")
                    if (streak >= _SB_CONFIRM and res.get("status") == "no_seatbelt"
                            and reg_key not in registered_violations):
                        violation_id_counter += 1
                        ts = _time_str(frames_processed, fps)
                        driver_box = res.get("driver_box") or veh["box"]
                        ev = _sb_save_evidence(
                            frame, driver_box, tid, violation_id_counter,
                            result_dir, timestamp_str=ts,
                            confidence=float(res.get("conf", 0.0)))
                        record = {
                            "id": violation_id_counter,
                            "track_id": tid,
                            "vehicle_type": str(veh.get("class_name", "vehicle")).title(),
                            "violation_type": "Seat Belt Violation (possible)",
                            "status": "Pending Review",
                            "confidence": round(float(res.get("conf", 0.0)), 3),
                            "timestamp_str": ts,
                            "frame": frames_processed,
                            "evidence_snapshot": ev,
                            "notes": ("Driver appears not to be wearing a seat belt across "
                                      f"{streak} consecutive frames (possible violation; "
                                      "requires human review)."),
                            "fine_amount": 1000,
                            "session_id": session_id if session_id is not None else 0,
                        }
                        registered_violations[reg_key] = record
                        seatbelt_violations.append(record)

            # F3. Mobile phone usage detection (possible violations only)
            if (enable_mobile_phone_detection and mobile_phone_detector is not None
                    and mobile_phone_detector.available and current_tracked_vehicles):
                from backend.mobile_phone_detection import (
                    save_evidence as _mp_save_evidence,
                )
                _MP_CONFIRM = 4
                for veh in current_tracked_vehicles:
                    tid = veh.get("track_id")
                    if tid is None:
                        continue
                    cls = (veh.get("class_name") or "").lower()
                    if cls not in ("car", "truck", "bus", "van"):
                        continue
                    res = mobile_phone_detector.detect(frame, veh)
                    if res.get("status") == "phone_usage":
                        mobile_phone_streaks[tid] = mobile_phone_streaks.get(tid, 0) + 1
                    else:
                        mobile_phone_streaks[tid] = 0

                    streak = mobile_phone_streaks.get(tid, 0)
                    reg_key = (tid, "Mobile Phone Usage")
                    if (streak >= _MP_CONFIRM and res.get("status") == "phone_usage"
                            and reg_key not in registered_violations):
                        violation_id_counter += 1
                        ts = _time_str(frames_processed, fps)
                        phone_box = res.get("phone_box") or veh["box"]
                        ev = _mp_save_evidence(
                            frame, phone_box, tid, violation_id_counter,
                            result_dir, timestamp_str=ts,
                            confidence=float(res.get("conf", 0.0)))
                        record = {
                            "id": violation_id_counter,
                            "track_id": tid,
                            "vehicle_type": str(veh.get("class_name", "vehicle")).title(),
                            "violation_type": "Mobile Phone Usage (possible)",
                            "status": "Pending Review",
                            "confidence": round(float(res.get("conf", 0.0)), 3),
                            "timestamp_str": ts,
                            "frame": frames_processed,
                            "evidence_snapshot": ev,
                            "notes": ("Driver appears to be using a mobile phone across "
                                      f"{streak} consecutive frames (possible violation; "
                                      "requires human review)."),
                            "fine_amount": 1000,
                            "session_id": session_id if session_id is not None else 0,
                        }
                        registered_violations[reg_key] = record
                        mobile_phone_violations.append(record)

            # F4. Wrong-way detection (possible violations only)
            if enable_wrong_way_detection and wrong_way_detector is not None and current_tracked_vehicles:
                try:
                    wrong_way_detector.set_model(vehicle_model)
                    wrong_way_detector.set_expected_direction(
                        wrong_way_expected_direction, camera_id=wrong_way_camera_id)
                    ww_vehicles, ww_summary = wrong_way_detector.detect_and_analyze(frame)
                except Exception as _e:
                    ww_vehicles, ww_summary = [], {"wrong_way_vehicles": []}
                for veh in ww_summary.get("wrong_way_vehicles", []):
                    tid = veh.get("track_id")
                    if tid is None:
                        continue
                    reg_key = (tid, "Wrong Way Violation")
                    if reg_key in registered_violations:
                        continue
                    # only confirmed (streak >= confirmation_frames) are in vehicle_violations
                    if tid not in wrong_way_detector.vehicle_violations:
                        continue
                    violation_id_counter += 1
                    ts = _time_str(frames_processed, fps)
                    box = veh.get("box")
                    ev = wrong_way_detector.save_evidence_image(
                        frame, tid, vehicle_box=box,
                        output_dir=str(result_dir / "violations"))
                    # save_evidence_image returns full path; convert to relative
                    if ev:
                        ev = os.path.relpath(ev, result_dir).replace(os.sep, "/")
                        if not ev.startswith("violations/"):
                            ev = "violations/" + os.path.basename(ev)
                    record = {
                        "id": violation_id_counter,
                        "track_id": tid,
                        "vehicle_type": str(veh.get("class_name", "vehicle")).title(),
                        "violation_type": "Wrong Way Violation",
                        "status": "Pending Review",
                        "confidence": round(float(veh.get("confidence", 0.0)), 3),
                        "detected_direction": veh.get("detected_direction"),
                        "expected_direction": veh.get("expected_direction"),
                        "timestamp_str": ts,
                        "frame": frames_processed,
                        "evidence_snapshot": ev,
                        "notes": ("Vehicle travelled against the permitted direction "
                                  f"({veh.get('detected_direction')} vs expected "
                                  f"{veh.get('expected_direction')})."),
                        "fine_amount": 1000,
                        "session_id": session_id if session_id is not None else 0,
                        "camera_id": wrong_way_camera_id,
                    }
                    registered_violations[reg_key] = record
                    wrong_way_violations.append(record)

            # F5. Emergency vehicle detection (possible, model-gated)
            if (enable_emergency_vehicle_detection and emergency_vehicle_detector is not None
                    and emergency_vehicle_detector.available and current_tracked_vehicles):
                _EV_CONFIRM = 2
                ev_streaks = getattr(process_video, "_ev_streaks", None)
                if ev_streaks is None:
                    ev_streaks = {}
                    process_video._ev_streaks = ev_streaks
                for veh in current_tracked_vehicles:
                    tid = veh.get("track_id")
                    if tid is None:
                        continue
                    res = emergency_vehicle_detector.detect(frame, veh.get("box"))
                    if res.get("status") == "emergency":
                        ev_streaks[tid] = ev_streaks.get(tid, 0) + 1
                    else:
                        ev_streaks[tid] = 0
                    streak = ev_streaks.get(tid, 0)
                    reg_key = (tid, "Emergency Vehicle")
                    if (streak >= _EV_CONFIRM and res.get("status") == "emergency"
                            and reg_key not in registered_violations):
                        violation_id_counter += 1
                        ts = _time_str(frames_processed, fps)
                        box = res.get("box") or veh.get("box")
                        from backend.emergency_detection import save_detection as _ev_save
                        _ev_save(str(DB_PATH),
                                 res.get("vehicle_type"), float(res.get("conf", 0.0)),
                                 tid, camera_source="video",
                                 evidence_image_path=None)
                        evdir = result_dir / "violations"
                        evdir.mkdir(parents=True, exist_ok=True)
                        import cv2 as _cv2
                        evname = f"emergency_vehicle_{violation_id_counter}_{tid}.jpg"
                        if box is not None:
                            x1, y1, x2, y2 = [int(v) for v in box]
                            crop = frame[max(0, y1 - 10):min(frame.shape[0], y2 + 10),
                                        max(0, x1 - 10):min(frame.shape[1], x2 + 10)]
                            if crop is None or getattr(crop, "size", 0) == 0:
                                crop = frame
                            _cv2.imwrite(str(evdir / evname), crop)
                        evpath = f"violations/{evname}"
                        record = {
                            "id": violation_id_counter,
                            "track_id": tid,
                            "vehicle_type": str(res.get("vehicle_type", "emergency")).title(),
                            "violation_type": "Emergency Vehicle (possible)",
                            "status": "Pending Review",
                            "confidence": round(float(res.get("conf", 0.0)), 3),
                            "timestamp_str": ts,
                            "frame": frames_processed,
                            "evidence_snapshot": evpath,
                            "notes": ("Possible emergency vehicle detected (model-based). "
                                      "Requires human verification; priority is SIMULATED."),
                            "fine_amount": 0,
                            "session_id": session_id if session_id is not None else 0,
                        }
                        registered_violations[reg_key] = record
                        emergency_vehicles_list.append(record)

            # G. Over-speeding
            if enable_speed_detection and current_tracked_vehicles:
                violation_id_counter = _process_speed_detection(
                    current_tracked_vehicles, tracked_vehicles, frames_processed, fps,
                    speed_limit, registered_violations, violation_id_counter)

            # Update tracking history for the next frame.
            for veh in current_tracked_vehicles:
                tid = veh["track_id"]
                if tid is None:
                    continue
                tracked_vehicles.setdefault(tid, {})["prev_box"] = list(veh["box"])

            # Step 6: annotations -----------------------------------------
            annotated_frame = frame.copy()

            # Draw configured zones.
            for zone in active_parking_zones:
                poly = _parse_polygon(zone.get("polygon_points"))
                if poly:
                    pts = np.array(poly, dtype=np.int32).reshape((-1, 1, 2))
                    cv2.polylines(annotated_frame, [pts], True, (0, 140, 255), 2)
                    cv2.putText(annotated_frame,
                                f"NO PARKING: {zone.get('zone_name')} "
                                f"({zone.get('waiting_duration')}s)",
                                (poly[0][0], max(14, poly[0][1] - 6)),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 140, 255), 1, cv2.LINE_AA)
            for zone in active_zebra_zones:
                poly = _parse_polygon(zone.get("polygon_points"))
                if poly:
                    pts = np.array(poly, dtype=np.int32).reshape((-1, 1, 2))
                    cv2.polylines(annotated_frame, [pts], True, (255, 200, 0), 2)
            for zone in active_no_entry_zones:
                poly = _parse_polygon(zone.get("polygon_points"))
                if poly:
                    pts = np.array(poly, dtype=np.int32).reshape((-1, 1, 2))
                    cv2.polylines(annotated_frame, [pts], True, (0, 0, 255), 1)

            # Stop line.
            stop_line_color = ((0, 0, 255) if signal_state == SignalState.RED
                               else ((0, 215, 255) if signal_state == SignalState.YELLOW
                                     else (0, 220, 80)))
            cv2.line(annotated_frame, (0, stop_line_y), (width, stop_line_y), stop_line_color, 2)
            cv2.putText(annotated_frame, f"STOP LINE [SIGNAL: {signal_state}]",
                        (16, max(16, stop_line_y - 8)), cv2.FONT_HERSHEY_SIMPLEX,
                        0.48, stop_line_color, 1, cv2.LINE_AA)

            # Tracked vehicles.
            for veh in current_tracked_vehicles:
                vx1, vy1, vx2, vy2 = veh["box"]
                tid = veh["track_id"]
                c_name = veh["class_name"]
                box_color = CLASS_COLORS.get(c_name, (200, 200, 200))
                label_text = f"{c_name.title()} #{tid}" if tid is not None else c_name.title()

                plate_info = vehicle_plates.get(tid)
                if plate_info:
                    label_text += f" [{plate_info['plate_text']}]"

                vehicle_viol_types = [
                    vtype for (vid, vtype, *rest) in registered_violations.keys()
                    if vid == tid and isinstance(vtype, str)
                ]
                if c_name in ("motorcycle", "bicycle") and tid in two_wheeler_helmet_history:
                    hist = two_wheeler_helmet_history[tid]
                    if hist["violation_recorded"]:
                        box_color = (0, 0, 230)
                        label_text = f"M/Cycle #{tid} [NO HELMET]"
                        if plate_info:
                            label_text += f" | {plate_info['plate_text']}"
                    elif hist["with_helmet"] > 0:
                        box_color = (0, 210, 80)
                        label_text = f"M/Cycle #{tid} [HELMET OK]"
                        if plate_info:
                            label_text += f" | {plate_info['plate_text']}"

                if vehicle_viol_types:
                    box_color = (0, 0, 230)
                    if "Illegal Parking" in vehicle_viol_types:
                        viol_short = "ILLEGAL PARKING"
                    elif "Triple Riding Violation" in vehicle_viol_types:
                        viol_short = "TRIPLE RIDER"
                    elif "Red Light Violation" in vehicle_viol_types:
                        viol_short = "RED LIGHT"
                    else:
                        viol_short = "VIOLATION"
                    label_text = f"{c_name.title()} #{tid} [{viol_short}]"
                    if plate_info:
                        label_text += f" | {plate_info['plate_text']}"

                cv2.rectangle(annotated_frame, (vx1, vy1), (vx2, vy2), box_color, 2)
                (lw, lh), _ = cv2.getTextSize(label_text, cv2.FONT_HERSHEY_SIMPLEX, 0.48, 1)
                tag_y1 = max(0, vy1 - lh - 8)
                cv2.rectangle(annotated_frame, (vx1, tag_y1), (vx1 + lw + 8, vy1), box_color, -1)
                cv2.putText(annotated_frame, label_text, (vx1 + 4, vy1 - 4),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.48,
                            (255, 255, 255) if box_color != (0, 210, 80) else (10, 25, 10),
                            1, cv2.LINE_AA)

            # Helmet boxes.
            for h_det in helmet_detections:
                hx1, hy1, hx2, hy2 = h_det["box"]
                h_color = (0, 0, 230) if h_det["is_violation"] else (0, 215, 80)
                cv2.rectangle(annotated_frame, (hx1, hy1), (hx2, hy2), h_color, 2)

            # Plate boxes.
            for p_det in frame_plate_detections:
                px1, py1, px2, py2 = p_det["box"]
                cv2.rectangle(annotated_frame, (px1, py1), (px2, py2), (0, 215, 255), 2)

            # HUD.
            if helmet_detector is not None:
                try:
                    current_helmets = sum(
                        1 for h in two_wheeler_helmet_history.values()
                        if h["with_helmet"] >= h["without_helmet"] and h["with_helmet"] > 0)
                    current_violations = len(registered_violations) + sum(
                        1 for h in two_wheeler_helmet_history.values() if h["without_helmet"] > 0)
                    helmet_detector.draw_hud(
                        annotated_frame,
                        total_vehicles=len(seen_ids),
                        total_helmets=current_helmets,
                        total_violations=current_violations,
                        total_plates=len(vehicle_plates),
                        active_violation=active_frame_violation,
                    )
                except Exception:
                    pass

            writer.write(annotated_frame)
    finally:
        cap.release()
        writer.release()

    if frames_processed == 0:
        raise RuntimeError("No readable frames were found in the uploaded video.")

    # --- Persist Phase 6 records -----------------------------------------
    if persist_parking:
        persisted_ids = persist_parking_violations(parking_records, session_id=session_id)
    else:
        persisted_ids = []

    # --- Compile results -------------------------------------------------
    total_unique = len(seen_ids)

    plates_list = []
    plate_id_counter = 1
    for tid, p_info in vehicle_plates.items():
        snap_path = None
        if p_info["crop"] is not None and plate_detector is not None:
            try:
                snap_path = plate_detector.save_plate_snapshot(
                    p_info["crop"], plate_id_counter, result_dir)
            except Exception:
                snap_path = None
        plates_list.append({
            "id": plate_id_counter,
            "track_id": tid,
            "vehicle_type": p_info["vehicle_type"],
            "plate_text": p_info["plate_text"],
            "confidence": p_info["confidence"],
            "status": p_info["status"],
            "snapshot_path": snap_path,
            "frame": p_info["frame"],
            "time_str": p_info["time_str"],
        })
        plate_id_counter += 1

    compliant_helmets_count = 0
    for tid, info in two_wheeler_helmet_history.items():
        if info.get("violation_recorded", False):
            if (tid, "No Helmet Violation") not in registered_violations:
                snap_path = None
                if (info["best_frame"] is not None and info["best_box"] is not None
                        and helmet_detector is not None):
                    try:
                        snap_path = helmet_detector.save_violation_snapshot(
                            info["best_frame"], info["best_box"], violation_id_counter, result_dir)
                    except Exception:
                        snap_path = None
                plate_snap = None
                if info["plate_crop"] is not None and plate_detector is not None:
                    try:
                        plate_snap = plate_detector.save_plate_snapshot(
                            info["plate_crop"], f"v_{violation_id_counter}", result_dir)
                    except Exception:
                        plate_snap = None
                registered_violations[(tid, "No Helmet Violation")] = {
                    "id": violation_id_counter,
                    "track_id": tid,
                    "vehicle_type": info["class_name"].title(),
                    "time_str": info["timestamp"],
                    "frame": info["frame_idx"],
                    "conf": round(info["best_conf"], 2),
                    "snapshot": snap_path,
                    "violation_type": "No Helmet Violation",
                    "license_plate": info["license_plate"] or "UNVERIFIED",
                    "plate_status": info.get("plate_status", "UNVERIFIED"),
                    "plate_snapshot": plate_snap,
                    "fine_amount": 1000,
                    "status": "Pending Review",
                    "notes": "Motorcycle rider detected without required protective helmet.",
                }
                violation_id_counter += 1
        elif info["with_helmet"] > 0:
            compliant_helmets_count += 1

    # Split legacy violations from zone-specific ones.
    legacy_keys = {"No Helmet Violation", "Triple Riding Violation", "Red Light Violation"}
    final_violations = []
    parking_violations = []
    seatbelt_violations = []
    mobile_phone_violations = []
    wrong_way_violations = []
    emergency_vehicles_list = []
    no_entry_violations = []
    zebra_violations = []
    lane_violations = []
    speed_violations = []

    for key, v in registered_violations.items():
        vtype = v.get("violation_type", "")
        if vtype in legacy_keys:
            final_violations.append(v)
        elif vtype == "Illegal Parking":
            parking_violations.append(v)
        elif vtype == "Seat Belt Violation (possible)" or vtype == "Seat Belt Violation":
            seatbelt_violations.append(v)
        elif vtype == "Mobile Phone Usage (possible)" or vtype == "Mobile Phone Usage":
            mobile_phone_violations.append(v)
        elif vtype == "Wrong Way Violation":
            wrong_way_violations.append(v)
        elif vtype == "Emergency Vehicle (possible)":
            emergency_vehicles_list.append(v)
        elif vtype == "No Entry Violation":
            no_entry_violations.append(v)
        elif vtype == "Zebra Crossing Obstruction":
            zebra_violations.append(v)
        elif vtype == "Lane Violation":
            lane_violations.append(v)
        elif vtype == "Over-Speeding":
            speed_violations.append(v)

    def _by_id(items):
        return sorted(items, key=lambda v: v["id"])

    final_violations = _by_id(final_violations)
    parking_violations = _by_id(parking_violations)
    seatbelt_violations = _by_id(seatbelt_violations)
    mobile_phone_violations = _by_id(mobile_phone_violations)
    wrong_way_violations = _by_id(wrong_way_violations)
    emergency_vehicles_list = _by_id(emergency_vehicles_list)
    no_entry_violations = _by_id(no_entry_violations)
    zebra_violations = _by_id(zebra_violations)
    lane_violations = _by_id(lane_violations)
    speed_violations = _by_id(speed_violations)

    # Attach plate crops to legacy violations if missing.
    for v in final_violations:
        tid = v["track_id"]
        if (not v.get("plate_snapshot") and tid in vehicle_plates
                and vehicle_plates[tid]["crop"] is not None and plate_detector is not None):
            try:
                v["plate_snapshot"] = plate_detector.save_plate_snapshot(
                    vehicle_plates[tid]["crop"], f"v_{v['id']}", result_dir)
                v["license_plate"] = vehicle_plates[tid]["plate_text"]
                v["plate_status"] = vehicle_plates[tid]["status"]
            except Exception:
                pass

    total_violations_count = len(final_violations)
    verified_plates = sum(1 for p in plates_list if p["status"] == "VERIFIED")
    unverified_plates = sum(1 for p in plates_list if p["status"] == "UNVERIFIED")

    viol_cat_counts = defaultdict(int)
    for v in final_violations:
        viol_cat_counts[v["violation_type"]] += 1

    parts = [
        f"Processed {frames_processed} frames ({total_unique} unique vehicles tracked).",
        f"Safety Violations: {total_violations_count} flagged "
        f"({viol_cat_counts['No Helmet Violation']} No Helmet, "
        f"{viol_cat_counts['Triple Riding Violation']} Triple Riding, "
        f"{viol_cat_counts['Red Light Violation']} Red Light).",
        f"ANPR: {len(plates_list)} plates recognized ({verified_plates} verified).",
    ]
    if enable_parking_detection:
        parts.append(
            f"Illegal Parking: {len(parking_violations)} possible violation(s) across "
            f"{len(active_parking_zones)} configured zone(s).")
    message = " ".join(parts)

    return {
        "total": total_unique,
        "counts": dict(class_counts),
        "frames_processed": frames_processed,
        "raw_detections": detection_total,
        "output_name": output_name,
        "message": message,
        "helmet_stats": {
            "with_helmet": compliant_helmets_count,
            "without_helmet": viol_cat_counts["No Helmet Violation"],
            "total_violations": viol_cat_counts["No Helmet Violation"],
        },
        "plate_stats": {
            "total_plates": len(plates_list),
            "verified": verified_plates,
            "unverified": unverified_plates,
        },
        "violation_categories": dict(viol_cat_counts),
        "plates": plates_list,
        "violations": final_violations,
        "parking_violations": parking_violations,
        "seatbelt_violations": seatbelt_violations,
        "mobile_phone_violations": mobile_phone_violations,
        "wrong_way_violations": wrong_way_violations,
        "emergency_vehicles": emergency_vehicles_list,
        "parking_zone_count": len(active_parking_zones),
        "parking_persisted_ids": persisted_ids,
        "no_entry_violations": no_entry_violations,
        "zebra_crossing_violations": zebra_violations,
        "lane_violations": lane_violations,
        "speed_violations": speed_violations,
    }
