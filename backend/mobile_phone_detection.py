#!/usr/bin/env python
"""Mobile phone usage detection for drivers.

Detects a mobile phone in the driver's hand/head region and associates it with
the tracked vehicle. A dedicated phone-use model may be supplied via
``model_path``; otherwise the COCO 'cell phone' class (id 67) of the standard
YOLOv8n model is used. The normal vehicle detector is not misused: only its
phone class is queried.

Rules:
- A phone must be located inside the driver region to count as driver usage.
- A phone elsewhere (passenger side) is reported as 'passenger_phone' and is
  NOT a violation.
- If the driver area / phone is not clearly visible the result is 'uncertain'
  and is never auto-classified as a violation.
"""
from pathlib import Path
import cv2
import numpy as np

BASE_DIR = Path(__file__).resolve().parent.parent
MODELS_DIR = BASE_DIR / "models"
DEFAULT_PHONE_MODEL = MODELS_DIR / "phone_detection.pt"
DEFAULT_VEHICLE_MODEL = BASE_DIR / "models" / "yolov8n.pt"

DRIVER_REGION_LHD = (0.0, 0.05, 0.6, 0.75)
DRIVER_REGION_RHD = (0.4, 0.05, 1.0, 0.75)

CONFIRMATION_FRAMES = 4
MIN_CONFIDENCE = 0.40
UNCERTAIN_THRESHOLD = 0.25

SUPPORTED_VEHICLE_CLASSES = {"car", "truck", "bus", "van"}


def _is_phone_label(label, cls_id):
    low = (label or "").lower()
    if "phone" in low or "cell" in low or "mobile" in low:
        return True
    return cls_id == 67  # COCO cell phone


class MobilePhoneDetector:
    def __init__(self, model_path=None, confidence=MIN_CONFIDENCE,
                 driver_side="left", vehicle_model_path=None):
        self.confidence = float(confidence)
        self.driver_side = driver_side
        self.uncertain_threshold = UNCERTAIN_THRESHOLD
        self.model = None
        self.available = False
        self.using_coco = False
        self.phone_class_ids = None  # None => all detections are phones
        self._load_error = None

        # Dedicated model takes priority.
        mp = Path(model_path) if model_path else DEFAULT_PHONE_MODEL
        if mp.exists():
            try:
                from ultralytics import YOLO
                self.model = YOLO(str(mp))
                self.available = True
                self.using_coco = False
                self.phone_class_ids = None
                return
            except Exception as exc:
                self._load_error = str(exc)

        # Fallback: COCO cell-phone class from the standard YOLO model.
        vmp = Path(vehicle_model_path) if vehicle_model_path else DEFAULT_VEHICLE_MODEL
        if not vmp.exists() and (BASE_DIR / "yolov8n.pt").exists():
            vmp = BASE_DIR / "yolov8n.pt"
        if vmp.exists():
            try:
                from ultralytics import YOLO
                self.model = YOLO(str(vmp))
                self.available = True
                self.using_coco = True
                self.phone_class_ids = {67}
                self._load_error = None
                return
            except Exception as exc:
                self._load_error = str(exc)

        self.model = None
        self.available = False
        if self._load_error is None:
            self._load_error = "no phone model and no base YOLO model found"

    @property
    def load_error(self):
        return self._load_error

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

    def _run_model(self, frame):
        if self.model is None:
            return []
        try:
            if self.using_coco:
                preds = self.model.predict(frame, classes=[67], conf=self.uncertain_threshold, verbose=False)
            else:
                preds = self.model.predict(frame, conf=self.uncertain_threshold, verbose=False)
        except Exception:
            return []
        if not preds or preds[0].boxes is None or len(preds[0].boxes) == 0:
            return []
        out = []
        for box in preds[0].boxes:
            cls_id = int(box.cls[0].item())
            score = float(box.conf[0].item())
            raw = box.xyxy[0].cpu().numpy().astype(int).tolist()
            name = ""
            try:
                name = self.model.names.get(cls_id, f"cls{cls_id}")
            except Exception:
                name = f"cls{cls_id}"
            if self.phone_class_ids is not None and cls_id not in self.phone_class_ids:
                continue
            if not self.using_coco and not _is_phone_label(name, cls_id):
                continue
            out.append({"cls_id": cls_id, "label": name, "conf": round(score, 3), "box": raw})
        return out

    def detect(self, frame, vehicle_box):
        """Detect phone usage for one vehicle.

        Returns dict: status in {'phone_usage','no_phone','passenger_phone',
        'uncertain','unavailable','not_applicable'}, conf, driver_box,
        phone_box, detections, available, reason.
        """
        if vehicle_box is None:
            return {"status": "uncertain", "conf": 0.0, "driver_box": None,
                    "phone_box": None, "detections": [], "available": self.available,
                    "reason": "no vehicle box"}

        class_name = None
        if isinstance(vehicle_box, dict):
            class_name = (vehicle_box.get("class_name") or "").lower()
            vehicle_box = vehicle_box.get("box", vehicle_box)

        if class_name and class_name not in SUPPORTED_VEHICLE_CLASSES:
            return {"status": "not_applicable", "conf": 0.0, "driver_box": None,
                    "phone_box": None, "detections": [], "available": self.available,
                    "reason": f"unsupported vehicle type: {class_name}"}

        if not self.available or self.model is None:
            return {"status": "unavailable", "conf": 0.0, "driver_box": None,
                    "phone_box": None, "detections": [], "available": False,
                    "reason": self.load_error or "phone model not found"}

        driver_box = self.driver_region_box(vehicle_box, frame.shape, self.driver_side)
        if driver_box is None:
            return {"status": "uncertain", "conf": 0.0, "driver_box": None,
                    "phone_box": None, "detections": [], "available": True,
                    "reason": "driver region not visible"}

        phones = self._run_model(frame)
        # find a phone whose centre is inside the driver region
        dx1, dy1, dx2, dy2 = driver_box
        driver_phone = None
        passenger_phone = None
        for ph in phones:
            px = (ph["box"][0] + ph["box"][2]) / 2.0
            py = (ph["box"][1] + ph["box"][3]) / 2.0
            if ph["conf"] < 0.01:
                continue
            if dx1 <= px <= dx2 and dy1 <= py <= dy2:
                if driver_phone is None or ph["conf"] > driver_phone["conf"]:
                    driver_phone = ph
            else:
                if passenger_phone is None or ph["conf"] > passenger_phone["conf"]:
                    passenger_phone = ph

        if driver_phone is not None:
            conf = driver_phone["conf"]
            if conf < self.uncertain_threshold or conf < self.confidence:
                return {"status": "uncertain", "conf": conf, "driver_box": driver_box,
                        "phone_box": driver_phone["box"], "detections": phones,
                        "available": True, "reason": "low confidence / unclear"}
            return {"status": "phone_usage", "conf": conf, "driver_box": driver_box,
                    "phone_box": driver_phone["box"], "detections": phones,
                    "available": True, "reason": "phone in driver region"}

        if passenger_phone is not None:
            return {"status": "passenger_phone", "conf": passenger_phone["conf"],
                    "driver_box": driver_box, "phone_box": passenger_phone["box"],
                    "detections": phones, "available": True,
                    "reason": "phone on passenger side only"}

        # No phone detected anywhere -> no usage (but could be uncertain if model low conf)
        return {"status": "no_phone", "conf": 0.0, "driver_box": driver_box,
                "phone_box": None, "detections": phones, "available": True,
                "reason": "no phone detected"}


def save_evidence(frame, box, track_id, violation_id, result_dir, timestamp_str="",
                  confidence=0.0):
    from pathlib import Path
    result_dir = Path(result_dir)
    vdir = result_dir / "violations"
    vdir.mkdir(parents=True, exist_ok=True)
    if frame is None:
        return f"violations/mobile_phone_violation_{violation_id}_{track_id}.jpg"
    x1, y1, x2, y2 = [int(v) for v in box]
    h, w = frame.shape[:2]
    cx1, cy1 = max(0, x1 - 10), max(0, y1 - 10)
    cx2, cy2 = min(w, x2 + 10), min(h, y2 + 10)
    crop = frame[cy1:cy2, cx1:cx2]
    if crop is None or getattr(crop, "size", 0) == 0:
        crop = frame
    crop = crop.copy()
    lines = [
        "MOBILE PHONE USAGE (possible)",
        f"Time: {timestamp_str or '--:--'}  Track: #{track_id}",
        f"Confidence: {confidence:.2f}",
    ]
    yy = 16
    for ln in lines:
        cv2.putText(crop, ln, (6, yy), cv2.FONT_HERSHEY_SIMPLEX, 0.45,
                    (0, 0, 230), 1, cv2.LINE_AA)
        yy += 16
    fname = f"mobile_phone_violation_{violation_id}_{track_id}.jpg"
    cv2.imwrite(str(vdir / fname), crop)
    return f"violations/{fname}"
