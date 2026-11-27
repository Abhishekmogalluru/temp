#!/usr/bin/env python
"""Emergency vehicle detection module.

A dedicated emergency-vehicle model is required to reliably distinguish
ambulances, fire engines and police vehicles. The general YOLOv8n COCO model
does NOT contain emergency-vehicle classes, so it is never used to fabricate
emergency detections. When no dedicated model is present the detector reports
itself as unavailable and produces no violations.
"""
from pathlib import Path
import cv2
import numpy as np
from datetime import datetime

BASE_DIR = Path(__file__).resolve().parent.parent
MODELS_DIR = BASE_DIR / "models"
DEFAULT_EMERGENCY_MODEL = MODELS_DIR / "emergency_vehicle.pt"

EMERGENCY_CLASSES = {"ambulance", "fire_engine", "fire_truck", "police", "police_car"}
CONFIRMATION_FRAMES = 3
MIN_CONFIDENCE = 0.5
UNCERTAIN_THRESHOLD = 0.3


class EmergencyVehicleDetector:
    def __init__(self, model_path=None, confidence=MIN_CONFIDENCE):
        self.model_path = Path(model_path) if model_path else DEFAULT_EMERGENCY_MODEL
        self.confidence = float(confidence)
        self.uncertain_threshold = UNCERTAIN_THRESHOLD
        self.model = None
        self.available = False
        self.names = {}
        self._load_error = None
        if self.model_path.exists():
            try:
                from ultralytics import YOLO
                self.model = YOLO(str(self.model_path))
                self.names = getattr(self.model, "names", {}) or {}
                self.available = True
            except Exception as exc:
                self.model = None
                self.available = False
                self._load_error = str(exc)
        else:
            self._load_error = f"model file not found: {self.model_path}"

    @property
    def load_error(self):
        return self._load_error

    def _normalize_label(self, label):
        low = (label or "").lower().replace(" ", "_").replace("-", "_")
        if "ambulance" in low:
            return "ambulance"
        if "fire" in low:
            return "fire_engine"
        if "police" in low:
            return "police_car"
        if "emergency" in low:
            return "emergency_vehicle"
        return None

    def detect(self, frame, vehicle_box=None):
        """Detect emergency vehicle type for a frame (or a vehicle crop).

        Returns dict: status in {'emergency','not_emergency','uncertain',
        'unavailable','not_applicable'}, vehicle_type, conf, box, available, reason.
        """
        if not self.available or self.model is None:
            return {"status": "unavailable", "vehicle_type": None, "conf": 0.0,
                    "box": None, "available": False,
                    "reason": self.load_error or "emergency model not found"}

        target = frame
        offset = (0, 0)
        if vehicle_box is not None:
            x1, y1, x2, y2 = [int(v) for v in vehicle_box]
            h, w = frame.shape[:2]
            x1, y1 = max(0, x1), max(0, y1)
            x2, y2 = min(w, x2), min(h, y2)
            if x2 - x1 < 8 or y2 - y1 < 8:
                return {"status": "uncertain", "vehicle_type": None, "conf": 0.0,
                        "box": None, "available": True, "reason": "vehicle region not visible"}
            target = frame[y1:y2, x1:x2]
            offset = (x1, y1)

        try:
            preds = self.model.predict(target, conf=self.uncertain_threshold, verbose=False)
        except Exception as exc:
            return {"status": "uncertain", "vehicle_type": None, "conf": 0.0,
                    "box": None, "available": True, "reason": f"inference error: {exc}"}

        if not preds or preds[0].boxes is None or len(preds[0].boxes) == 0:
            return {"status": "not_emergency", "vehicle_type": None, "conf": 0.0,
                    "box": None, "available": True, "reason": "no emergency vehicle detected"}

        best = None
        for box in preds[0].boxes:
            cls_id = int(box.cls[0].item())
            score = float(box.conf[0].item())
            raw = box.xyxy[0].cpu().numpy().astype(int).tolist()
            label = self.names.get(cls_id, f"cls{cls_id}")
            vtype = self._normalize_label(label)
            if vtype is None:
                continue
            if score < self.uncertain_threshold:
                continue
            cand = {"vtype": vtype, "conf": score, "box": raw, "label": label}
            if best is None or score > best["conf"]:
                best = cand

        if best is None:
            return {"status": "not_emergency", "vehicle_type": None, "conf": 0.0,
                    "box": None, "available": True, "reason": "no emergency class detected"}

        if best["conf"] < self.confidence:
            return {"status": "uncertain", "vehicle_type": best["vtype"],
                    "conf": round(best["conf"], 3),
                    "box": [best["box"][0] + offset[0], best["box"][1] + offset[1],
                            best["box"][2] + offset[0], best["box"][3] + offset[1]],
                    "available": True, "reason": "low confidence"}

        box = [best["box"][0] + offset[0], best["box"][1] + offset[1],
               best["box"][2] + offset[0], best["box"][3] + offset[1]]
        return {"status": "emergency", "vehicle_type": best["vtype"],
                "conf": round(best["conf"], 3), "box": box,
                "available": True, "reason": "emergency vehicle detected"}


# Backwards-compatible helpers (kept, but no fabrication)
def detect_emergency_vehicles(frame, model=None, confidence=0.3):
    """Legacy helper. Returns [] unless a dedicated model is supplied.

    The general YOLO model is NOT used to fabricate emergency detections.
    """
    return []


def save_detection(db_path, vehicle_type, confidence, tracking_id=0,
                   camera_source="unknown", evidence_image_path=None):
    try:
        import sqlite3
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO emergency_vehicles (tracking_id, vehicle_type, confidence, "
            "detection_timestamp, camera_source, priority_status, evidence_image_path) "
            "VALUES (?,?,?,?,?,?,?)",
            (tracking_id, vehicle_type, confidence,
             datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
             camera_source, "SIMULATED", evidence_image_path),
        )
        conn.commit()
        conn.close()
        return True
    except Exception as e:
        print("Database error:", e)
        return False


def generate_alert(vehicle_type, tracking_id, confidence):
    alert = "{} DETECTED - HIGH PRIORITY (SIMULATED)".format(
        str(vehicle_type).upper().replace("_", " "))
    details = "Tracking ID: {} | Confidence: {} | Requires human verification".format(
        tracking_id, confidence)
    return alert, details


def get_all_emergency_vehicles():
    import sqlite3
    conn = sqlite3.connect("database/traffic.db")
    conn.row_factory = sqlite3.Row
    try:
        cursor = conn.execute("SELECT * FROM emergency_vehicles ORDER BY id DESC")
        rows = cursor.fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]
