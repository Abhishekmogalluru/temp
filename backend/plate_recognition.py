"""
Number Plate Recognition Module (Phase 4 - ANPR)
Detects vehicle registration plates in traffic videos, crops and preprocesses plate
images, and performs OCR with EasyOCR / PaddleOCR. Associates recognized plates
with vehicle tracking IDs and marks low-confidence readings as UNVERIFIED.
"""
from pathlib import Path
import re
import cv2
import numpy as np

BASE_DIR = Path(__file__).resolve().parent.parent
MODELS_DIR = BASE_DIR / "models"
DEFAULT_PLATE_MODEL = MODELS_DIR / "plate_yolov8n.pt"


def clean_plate_text(raw_text):
    """
    Sanitize raw OCR output into clean vehicle registration plate text.
    Handles standard formats (e.g. MH12AB1234 -> MH 12 AB 1234).
    """
    if not raw_text:
        return ""

    # Keep only alphanumeric characters and uppercase
    cleaned = re.sub(r"[^A-Za-z0-9]", "", raw_text).upper()

    if len(cleaned) < 4:
        return cleaned

    # Common Indian / Standard format: 2 letters (State) + 2 digits (RTO) + 1-3 letters + 4 digits
    match = re.match(r"^([A-Z]{2})(\d{2})([A-Z]{1,3})(\d{1,4})$", cleaned)
    if match:
        return f"{match.group(1)} {match.group(2)} {match.group(3)} {match.group(4)}"

    # Generic format: group into readable segments
    if len(cleaned) >= 8:
        return f"{cleaned[:2]} {cleaned[2:4]} {cleaned[4:-4]} {cleaned[-4:]}"
    elif len(cleaned) >= 6:
        return f"{cleaned[:2]} {cleaned[2:4]} {cleaned[4:]}"

    return cleaned


def is_valid_plate_structure(text):
    """
    Check if recognized plate text satisfies minimum plate structure criteria.
    Must have at least 4 alphanumeric characters and contain both letters and numbers.
    """
    raw = re.sub(r"[^A-Za-z0-9]", "", text)
    if len(raw) < 5:
        return False
    has_letters = any(c.isalpha() for c in raw)
    has_digits = any(c.isdigit() for c in raw)
    return has_letters and has_digits


class PlateDetector:
    """
    Automatic Number Plate Recognition (ANPR) pipeline.
    Combines YOLOv8 license plate detection, image preprocessing, and OCR
    using PaddleOCR / EasyOCR.
    """

    def __init__(self, model_path=None, confidence=0.25, ocr_engine="auto"):
        try:
            from ultralytics import YOLO
        except ImportError as exc:
            raise RuntimeError(
                "Ultralytics is not installed. Run: pip install ultralytics"
            ) from exc

        self.model_path = Path(model_path) if model_path else DEFAULT_PLATE_MODEL
        if not self.model_path.exists():
            root_model = BASE_DIR / "plate_yolov8n.pt"
            if root_model.exists():
                self.model_path = root_model
            else:
                raise FileNotFoundError(f"Plate model not found at {self.model_path}")

        self.confidence = confidence
        self.model = YOLO(str(self.model_path))

        # OCR Engines: RapidOCR (PaddleOCR) or EasyOCR
        self.ocr_engine_type = ocr_engine
        self.rapid_ocr = None
        self.easy_ocr = None

        # Initialize PaddleOCR (RapidOCR)
        try:
            from rapidocr_onnxruntime import RapidOCR
            self.rapid_ocr = RapidOCR()
        except Exception as e:
            self.rapid_ocr = None

        # Initialize EasyOCR
        try:
            import easyocr
            self.easy_ocr = easyocr.Reader(["en"], gpu=False, verbose=False)
        except Exception as e:
            self.easy_ocr = None

    def detect_plates(self, frame, conf=None):
        """
        Locate license plates in the video frame.
        Returns list of dicts: [{"box": [x1, y1, x2, y2], "conf": float}]
        """
        threshold = conf if conf is not None else self.confidence
        results = self.model.predict(frame, conf=threshold, verbose=False)
        detections = []

        if not results or len(results) == 0:
            return detections

        boxes = results[0].boxes
        if boxes is None or len(boxes) == 0:
            return detections

        h_img, w_img = frame.shape[:2]
        for box in boxes:
            score = float(box.conf[0].item())
            raw = box.xyxy[0].cpu().numpy().astype(int).tolist()
            x1 = max(0, min(w_img - 1, raw[0]))
            y1 = max(0, min(h_img - 1, raw[1]))
            x2 = max(0, min(w_img - 1, raw[2]))
            y2 = max(0, min(h_img - 1, raw[3]))

            # Discard boxes that are too small to contain legible plate text
            if (x2 - x1) < 18 or (y2 - y1) < 8:
                continue

            detections.append({
                "box": [x1, y1, x2, y2],
                "conf": score,
            })

        return detections

    def preprocess_plate(self, crop):
        """
        Apply image enhancement pipeline for optimal OCR text extraction:
        1. Upscale low-resolution crops with cubic interpolation.
        2. Convert to grayscale.
        3. CLAHE (Contrast Limited Adaptive Histogram Equalization) for light normalization.
        4. Bilateral filtering for edge-preserving denoising.
        5. Adaptive thresholding for high character contrast.
        """
        ch, cw = crop.shape[:2]
        if ch <= 0 or cw <= 0:
            return crop, crop

        # 1. Upscale to minimum height 80px
        target_h = max(80, ch * 2)
        scale = target_h / ch
        target_w = int(cw * scale)
        resized = cv2.resize(crop, (target_w, target_h), interpolation=cv2.INTER_CUBIC)

        # 2. Grayscale
        gray = cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY)

        # 3. CLAHE Contrast Enhancement
        clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8))
        contrast_boosted = clahe.apply(gray)

        # 4. Bilateral Filter (smoothes background noise, retains sharp character edges)
        denoised = cv2.bilateralFilter(contrast_boosted, 9, 75, 75)

        # 5. Otsu thresholding
        _, binarized = cv2.threshold(denoised, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)

        # Convert back to 3-channel for OCR consumption
        preprocessed_bgr = cv2.cvtColor(contrast_boosted, cv2.COLOR_GRAY2BGR)
        return resized, preprocessed_bgr

    def read_plate(self, frame, box):
        """
        Crop, preprocess, and run OCR on plate.
        Returns:
            (plate_text, confidence, status, raw_crop)
            status is either 'VERIFIED' or 'UNVERIFIED'
        """
        x1, y1, x2, y2 = box
        h_img, w_img = frame.shape[:2]
        pad_x = int((x2 - x1) * 0.08)
        pad_y = int((y2 - y1) * 0.08)
        cx1 = max(0, x1 - pad_x)
        cy1 = max(0, y1 - pad_y)
        cx2 = min(w_img, x2 + pad_x)
        cy2 = min(h_img, y2 + pad_y)

        crop = frame[cy1:cy2, cx1:cx2]
        if crop.size == 0:
            return "UNVERIFIED", 0.0, "UNVERIFIED", crop

        resized_crop, preprocessed = self.preprocess_plate(crop)

        # Try PaddleOCR (RapidOCR) first
        if self.rapid_ocr is not None:
            try:
                ocr_res, _ = self.rapid_ocr(preprocessed)
                if ocr_res and len(ocr_res) > 0:
                    text_parts = []
                    scores = []
                    for item in ocr_res:
                        txt = item[1].strip()
                        sc = float(item[2])
                        if len(txt) >= 2:
                            text_parts.append(txt)
                            scores.append(sc)

                    if text_parts:
                        combined = " ".join(text_parts)
                        cleaned = clean_plate_text(combined)
                        avg_conf = sum(scores) / len(scores)

                        if avg_conf >= 0.45 and is_valid_plate_structure(cleaned):
                            status = "VERIFIED"
                        else:
                            status = "UNVERIFIED"

                        return cleaned, round(avg_conf, 2), status, crop
            except Exception:
                pass

        # Fallback to EasyOCR
        if self.easy_ocr is not None:
            try:
                results = self.easy_ocr.readtext(preprocessed)
                if results and len(results) > 0:
                    text_parts = [r[1].strip() for r in results if len(r[1].strip()) >= 2]
                    scores = [float(r[2]) for r in results if len(r[1].strip()) >= 2]
                    if text_parts:
                        combined = " ".join(text_parts)
                        cleaned = clean_plate_text(combined)
                        avg_conf = sum(scores) / len(scores)
                        status = "VERIFIED" if (avg_conf >= 0.45 and is_valid_plate_structure(cleaned)) else "UNVERIFIED"
                        return cleaned, round(avg_conf, 2), status, crop
            except Exception:
                pass

        return "UNVERIFIED", 0.0, "UNVERIFIED", crop

    @staticmethod
    def associate_plates_with_vehicles(plate_detections, vehicles):
        """
        Associate each detected plate with its enclosing or nearest tracked vehicle.
        vehicles: [{"track_id": int, "box": [vx1, vy1, vx2, vy2], "class_name": str}]
        Returns dict: track_id -> plate_detection dict
        """
        associations = {}
        assigned_plates = set()

        for veh in vehicles:
            vx1, vy1, vx2, vy2 = veh["box"]
            tid = veh["track_id"]
            if tid is None:
                continue

            best_plate_idx = None
            best_score = -1.0

            for i, p in enumerate(plate_detections):
                if i in assigned_plates:
                    continue
                px1, py1, px2, py2 = p["box"]
                pcx = (px1 + px2) / 2.0
                pcy = (py1 + py2) / 2.0

                # Check if plate center is within or near the lower portion of vehicle box
                if (vx1 - 25) <= pcx <= (vx2 + 25) and (vy1 + (vy2 - vy1) * 0.20) <= pcy <= (vy2 + 35):
                    inter_x1 = max(vx1, px1)
                    inter_y1 = max(vy1, py1)
                    inter_x2 = min(vx2, px2)
                    inter_y2 = min(vy2, py2)
                    inter_area = max(0, inter_x2 - inter_x1) * max(0, inter_y2 - inter_y1)
                    p_area = max(1, (px2 - px1) * (py2 - py1))
                    score = inter_area / p_area
                    if score > best_score:
                        best_score = score
                        best_plate_idx = i

            if best_plate_idx is not None and best_score > 0.35:
                associations[tid] = plate_detections[best_plate_idx]
                assigned_plates.add(best_plate_idx)

        return associations

    @staticmethod
    def save_plate_snapshot(crop, plate_id, result_dir):
        """
        Save cropped plate image to result_dir/plates/plate_{plate_id}.jpg.
        Returns relative path.
        """
        result_dir = Path(result_dir)
        plates_dir = result_dir / "plates"
        plates_dir.mkdir(parents=True, exist_ok=True)

        filename = f"plate_{plate_id}.jpg"
        save_path = plates_dir / filename
        cv2.imwrite(str(save_path), crop)
        return f"plates/{filename}"
