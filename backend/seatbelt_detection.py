#!/usr/bin/env python
"""Seat-belt violation detection module.

A *dedicated* seat-belt model is required. The normal vehicle-detection YOLO
model is deliberately NOT used as a seat-belt detector. When no model file is
present the detector reports itself as unavailable and produces no violations,
so the rest of the pipeline keeps working without fabricating results.

Public API:
    SeatBeltDetector(model_path=None, confidence=0.5, driver_side="left")
        .available            -> bool
        .driver_region_box(vehicle_box, frame_shape, driver_side=None) -> [x1,y1,x2,y2] | None
        .detect(frame, vehicle_box) -> dict(status, conf, driver_box, detections, available, reason)
        .detect_on_crop(crop) -> list of detection dicts
    multi-frame confirmation is handled by the caller using CONFIRMATION_FRAMES.
"""
from pathlib import Path
import cv2
import numpy as np

BASE_DIR = Path(__file__).resolve().parent.parent
MODELS_DIR = BASE_DIR / "models"
DEFAULT_SEATBELT_MODEL = MODELS_DIR / "seatbelt_yolov8n.pt"

# Driver region relative to the vehicle box (x0, y0, x1, y1 fractions).
DRIVER_REGION_LHD = (0.05, 0.05, 0.55, 0.65)   # driver on the left  (default)
DRIVER_REGION_RHD = (0.45, 0.05, 0.95, 0.65)   # driver on the right

CONFIRMATION_FRAMES = 5          # consecutive "no belt" frames before flagging
MIN_CONFIDENCE = 0.50            # minimum confidence to call a violation
UNCERTAIN_THRESHOLD = 0.30        # anything below this is "uncertain"

SUPPORTED_VEHICLE_CLASSES = {"car", "truck", "bus", "van"}


def _label_matches(label, cls_id):
    low = (label or "").lower()
    if "no" in low or "absent" in low or "without" in low or "unbuckled" in low:
        return "no_seatbelt"
    if "belt" in low or "buckled" in low or "seat" in low:
        return "seatbelt"
    # Common two-class convention: 0 = seatbelt present, 1 = absent.
    if cls_id == 1:
        return "no_seatbelt"
    if cls_id == 0:
        return "seatbelt"
    return "uncertain"


class SeatBeltDetector:
    def __init__(self, model_path=None, confidence=MIN_CONFIDENCE,
                 driver_side="left", uncertain_threshold=UNCERTAIN_THRESHOLD):
        self.model_path = Path(model_path) if model_path else DEFAULT_SEATBELT_MODEL
        self.confidence = float(confidence)
        self.driver_side = driver_side
        self.uncertain_threshold = float(uncertain_threshold)
        self.model = None
        self.available = False
        self.names = {}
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
        return getattr(self, "_load_error", None)

    @staticmethod
    def driver_region_box(vehicle_box, frame_shape, driver_side="left"):
        if vehicle_box is None:
            return None
        x1, y1, x2, y2 = [int(v) for v in vehicle_box]
        h, w = frame_shape[:2]
        rx0, ry0, rx1, ry1 = (
            DRIVER_REGION_LHD if driver_side == "left" else DRIVER_REGION_RHD
        )
        bw = max(1, x2 - x1)
        bh = max(1, y2 - y1)
        cx1 = max(0, x1 + int(rx0 * bw))
        cy1 = max(0, y1 + int(ry0 * bh))
        cx2 = min(w, x1 + int(rx1 * bw))
        cy2 = min(h, y1 + int(ry1 * bh))
        if cx2 - cx1 < 8 or cy2 - cy1 < 8:
            return None
        return [cx1, cy1, cx2, cy2]

    def detect_on_crop(self, crop):
        """Run the model on a driver-region crop.

        Returns a list of dicts: {label, conf, box, status}.
        status in {'seatbelt', 'no_seatbelt', 'uncertain'}.
        An empty list means the model is unavailable or errored.
        A single 'uncertain' entry with conf 0.0 means the belt was not
        clearly visible.
        """
        if crop is None or getattr(crop, "size", 0) == 0:
            return [{"label": "unknown", "conf": 0.0,
                     "box": [0, 0, 1, 1], "status": "uncertain"}]
        if not self.available or self.model is None:
            return []   # unavailable -> caller reports "model not available"

        try:
            preds = self.model.predict(crop, conf=self.uncertain_threshold, verbose=False)
        except Exception:
            return [{"label": "unknown", "conf": 0.0,
                     "box": [0, 0, crop.shape[1], crop.shape[0]], "status": "uncertain"}]

        if not preds or preds[0].boxes is None or len(preds[0].boxes) == 0:
            return [{"label": "unknown", "conf": 0.0,
                     "box": [0, 0, crop.shape[1], crop.shape[0]], "status": "uncertain"}]

        out = []
        for box in preds[0].boxes:
            cls_id = int(box.cls[0].item())
            score = float(box.conf[0].item())
            raw = box.xyxy[0].cpu().numpy().astype(int).tolist()
            label = self.names.get(cls_id, f"cls{cls_id}")
            status = _label_matches(label, cls_id)
            if status in ("seatbelt", "no_seatbelt") and score < self.confidence:
                status = "uncertain"
            if score < self.uncertain_threshold:
                status = "uncertain"
            out.append({"label": label, "conf": round(score, 3),
                        "box": raw, "status": status})
        return out

    def detect(self, frame, vehicle_box):
        """Detect seat-belt status for a single vehicle.

        Returns dict:
            status: 'seatbelt' | 'no_seatbelt' | 'uncertain' | 'unavailable' | 'not_applicable'
            conf: float
            driver_box: [x1,y1,x2,y2] or None
            detections: list
            available: bool
            reason: str
        """
        if vehicle_box is None:
            return {"status": "uncertain", "conf": 0.0, "driver_box": None,
                    "detections": [], "available": self.available,
                    "reason": "no vehicle box"}

        class_name = None
        # vehicle_box may be a dict with class_name; otherwise caller passes it
        if isinstance(vehicle_box, dict):
            class_name = (vehicle_box.get("class_name") or "").lower()
            vehicle_box = vehicle_box.get("box", vehicle_box)

        if class_name and class_name not in SUPPORTED_VEHICLE_CLASSES:
            return {"status": "not_applicable", "conf": 0.0, "driver_box": None,
                    "detections": [], "available": self.available,
                    "reason": f"unsupported vehicle type: {class_name}"}

        driver_box = self.driver_region_box(vehicle_box, frame.shape, self.driver_side)
        if driver_box is None:
            return {"status": "uncertain", "conf": 0.0, "driver_box": None,
                    "detections": [], "available": self.available,
                    "reason": "driver region not visible"}

        x1, y1, x2, y2 = driver_box
        crop = frame[y1:y2, x1:x2]
        dets = self.detect_on_crop(crop)
        # remap crop boxes to frame coords
        for d in dets:
            bx = d["box"]
            d["box"] = [bx[0] + x1, bx[1] + y1, bx[2] + x1, bx[3] + y1]

        if not self.available:
            return {"status": "unavailable", "conf": 0.0, "driver_box": driver_box,
                    "detections": [], "available": False,
                    "reason": self.load_error or "seatbelt model not found"}

        if not dets:
            return {"status": "uncertain", "conf": 0.0, "driver_box": driver_box,
                    "detections": [], "available": True, "reason": "no detection"}

        no_sb = [d for d in dets if d["status"] == "no_seatbelt"]
        sb = [d for d in dets if d["status"] == "seatbelt"]
        if no_sb:
            best = max(no_sb, key=lambda d: d["conf"])
            return {"status": "no_seatbelt", "conf": best["conf"],
                    "driver_box": driver_box, "detections": dets,
                    "available": True, "reason": "seatbelt absent"}
        if sb:
            best = max(sb, key=lambda d: d["conf"])
            return {"status": "seatbelt", "conf": best["conf"],
                    "driver_box": driver_box, "detections": dets,
                    "available": True, "reason": "seatbelt present"}
        best_conf = max((d["conf"] for d in dets), default=0.0)
        return {"status": "uncertain", "conf": best_conf, "driver_box": driver_box,
                "detections": dets, "available": True,
                "reason": "low confidence / unclear"}


def save_evidence(frame, box, track_id, violation_id, result_dir, timestamp_str="",
                  confidence=0.0):
    """Crop the driver region and save an evidence image with overlay."""
    from pathlib import Path
    result_dir = Path(result_dir)
    vdir = result_dir / "violations"
    vdir.mkdir(parents=True, exist_ok=True)
    if frame is None:
        return f"violations/seatbelt_violation_{violation_id}_{track_id}.jpg"
    x1, y1, x2, y2 = [int(v) for v in box]
    h, w = frame.shape[:2]
    cx1, cy1 = max(0, x1 - 10), max(0, y1 - 10)
    cx2, cy2 = min(w, x2 + 10), min(h, y2 + 10)
    crop = frame[cy1:cy2, cx1:cx2]
    if crop is None or getattr(crop, "size", 0) == 0:
        crop = frame
    crop = crop.copy()
    lines = [
        "SEAT BELT: NOT DETECTED (possible)",
        f"Time: {timestamp_str or '--:--'}  Track: #{track_id}",
        f"Confidence: {confidence:.2f}",
    ]
    yy = 16
    for ln in lines:
        cv2.putText(crop, ln, (6, yy), cv2.FONT_HERSHEY_SIMPLEX, 0.45,
                    (0, 0, 230), 1, cv2.LINE_AA)
        yy += 16
    fname = f"seatbelt_violation_{violation_id}_{track_id}.jpg"
    cv2.imwrite(str(vdir / fname), crop)
    return f"violations/{fname}"
