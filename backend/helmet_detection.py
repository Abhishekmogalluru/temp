"""
Helmet Detection Module (Phase 3)
Integrates a helmet-specific YOLO model for detecting riders with and without helmets,
associates helmet status with tracked two-wheelers, and records traffic safety violations.
"""
from pathlib import Path
import urllib.request
import cv2
import numpy as np

BASE_DIR = Path(__file__).resolve().parent.parent
MODELS_DIR = BASE_DIR / "models"
DEFAULT_HELMET_MODEL = MODELS_DIR / "helmet_yolov8n.pt"
HF_HELMET_URL = "https://huggingface.co/iam-tsr/yolov8n-helmet-detection/resolve/main/best.pt"


def ensure_helmet_model(model_path=None):
    """
    Ensure the helmet model file exists locally. If not found, downloads it
    from Hugging Face.
    """
    if model_path is not None and Path(model_path).exists():
        return Path(model_path)

    if DEFAULT_HELMET_MODEL.exists():
        return DEFAULT_HELMET_MODEL

    # Check project root fallback
    root_model = BASE_DIR / "helmet_yolov8n.pt"
    if root_model.exists():
        return root_model

    # Download to models directory
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    target = DEFAULT_HELMET_MODEL
    try:
        req = urllib.request.Request(HF_HELMET_URL, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=60) as resp, open(target, "wb") as f:
            f.write(resp.read())
        return target
    except Exception as exc:
        raise RuntimeError(
            f"Could not load or download helmet model from {HF_HELMET_URL}: {exc}"
        ) from exc


class HelmetDetector:
    """
    Wrapper around YOLO for helmet detection.
    Detects classes: 'With Helmet' (compliant) and 'Without Helmet' (violation).
    """

    def __init__(self, model_path=None, confidence=0.30):
        try:
            from ultralytics import YOLO
        except ImportError as exc:
            raise RuntimeError(
                "Ultralytics is not installed. Run: pip install ultralytics"
            ) from exc

        self.model_path = ensure_helmet_model(model_path)
        self.confidence = confidence
        self.model = YOLO(str(self.model_path))
        self.names = self.model.names

    def detect(self, frame, conf=None):
        """
        Run inference on a single frame.
        Returns a list of detection dictionaries.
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
            cls_id = int(box.cls[0].item())
            score = float(box.conf[0].item())
            raw_box = box.xyxy[0].cpu().numpy().astype(int).tolist()
            x1 = max(0, min(w_img - 1, raw_box[0]))
            y1 = max(0, min(h_img - 1, raw_box[1]))
            x2 = max(0, min(w_img - 1, raw_box[2]))
            y2 = max(0, min(h_img - 1, raw_box[3]))

            label = self.names.get(cls_id, f"Class {cls_id}")
            label_lower = label.lower()
            is_violation = (
                cls_id == 1
                or "without" in label_lower
                or "no" in label_lower
                or "none" in label_lower
            )

            detections.append({
                "box": [x1, y1, x2, y2],
                "class_id": cls_id,
                "label": label,
                "conf": score,
                "is_violation": is_violation,
            })

        return detections

    @staticmethod
    def associate_with_two_wheelers(helmet_detections, two_wheelers):
        """
        Associate helmet detections with tracked two-wheelers.
        """
        matches = {}
        assigned_helmet_indices = set()

        for tw in two_wheelers:
            vx1, vy1, vx2, vy2 = tw["box"]
            vw = max(1, vx2 - vx1)
            vh = max(1, vy2 - vy1)

            # Search region around the top of the two-wheeler
            roi_x1 = vx1 - 0.30 * vw
            roi_x2 = vx2 + 0.30 * vw
            roi_y1 = vy1 - 0.70 * vh
            roi_y2 = vy1 + 0.65 * vh

            best_match_idx = None
            best_overlap = -1.0

            for i, h_det in enumerate(helmet_detections):
                if i in assigned_helmet_indices:
                    continue
                hx1, hy1, hx2, hy2 = h_det["box"]
                hcx = (hx1 + hx2) / 2.0
                hcy = (hy1 + hy2) / 2.0

                if roi_x1 <= hcx <= roi_x2 and roi_y1 <= hcy <= roi_y2:
                    dist = ((hcx - (vx1 + vx2) / 2.0) ** 2 + (hcy - vy1) ** 2) ** 0.5
                    score = 1.0 / (dist + 1.0)
                    if score > best_overlap:
                        best_overlap = score
                        best_match_idx = i

            if best_match_idx is not None:
                matches[tw["track_id"]] = helmet_detections[best_match_idx]
                assigned_helmet_indices.add(best_match_idx)

        unmatched = [
            h_det for i, h_det in enumerate(helmet_detections)
            if i not in assigned_helmet_indices
        ]
        return matches, unmatched

    @staticmethod
    def save_violation_snapshot(frame, box, violation_id, result_dir):
        """
        Crop violation region from frame and save to result_dir/violations/.
        Returns relative path to the snapshot file.
        """
        result_dir = Path(result_dir)
        violations_dir = result_dir / "violations"
        violations_dir.mkdir(parents=True, exist_ok=True)

        h_img, w_img = frame.shape[:2]
        x1, y1, x2, y2 = box
        bw = x2 - x1
        bh = y2 - y1

        pad_x = int(bw * 0.4)
        pad_y = int(bh * 0.4)
        cx1 = max(0, x1 - pad_x)
        cy1 = max(0, y1 - pad_y)
        cx2 = min(w_img, x2 + pad_x)
        cy2 = min(h_img, y2 + pad_y)

        cropped = frame[cy1:cy2, cx1:cx2]
        if cropped.size == 0:
            cropped = frame

        filename = f"violation_{violation_id}.jpg"
        save_path = violations_dir / filename
        cv2.imwrite(str(save_path), cropped)
        return f"violations/{filename}"

    @staticmethod
    def draw_hud(frame, total_vehicles, total_helmets, total_violations, total_plates=0, active_violation=False):
        """
        Draw an on-screen semi-transparent HUD banner in the top-left corner.
        """
        overlay = frame.copy()
        hud_w, hud_h = 330, 134
        x, y = 16, 16

        # Draw rounded translucent rectangle
        cv2.rectangle(overlay, (x, y), (x + hud_w, y + hud_h), (15, 23, 42), -1)
        cv2.addWeighted(overlay, 0.80, frame, 0.20, 0, frame)
        cv2.rectangle(frame, (x, y), (x + hud_w, y + hud_h), (50, 75, 110), 1)

        # Header title
        cv2.putText(
            frame,
            "TRAFFIC AI · MULTI-PHASE MONITOR",
            (x + 12, y + 24),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.52,
            (100, 200, 255),
            2,
            cv2.LINE_AA,
        )

        # Vehicle count
        cv2.putText(
            frame,
            f"Vehicles Tracked: {total_vehicles}",
            (x + 12, y + 49),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.46,
            (220, 230, 245),
            1,
            cv2.LINE_AA,
        )

        # Helmets compliant
        cv2.putText(
            frame,
            f"Helmets Compliant: {total_helmets}",
            (x + 12, y + 70),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.46,
            (120, 240, 160),
            1,
            cv2.LINE_AA,
        )

        # Helmet violations
        violation_color = (80, 80, 255) if total_violations > 0 else (170, 185, 200)
        cv2.putText(
            frame,
            f"Helmet Violations: {total_violations}",
            (x + 12, y + 91),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.46,
            violation_color,
            2 if total_violations > 0 else 1,
            cv2.LINE_AA,
        )

        # Plates recognized (Phase 4 ANPR)
        cv2.putText(
            frame,
            f"Plates Scanned (ANPR): {total_plates}",
            (x + 12, y + 113),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.46,
            (255, 215, 0),
            1,
            cv2.LINE_AA,
        )

        # Flashing alert badge if active violation in current frame
        if active_violation:
            badge_x = x + hud_w + 14
            cv2.rectangle(
                frame,
                (badge_x, y),
                (badge_x + 190, y + 36),
                (0, 0, 200),
                -1,
            )
            cv2.rectangle(
                frame,
                (badge_x, y),
                (badge_x + 190, y + 36),
                (255, 255, 255),
                1,
            )
            cv2.putText(
                frame,
                "! VIOLATION DETECTED",
                (badge_x + 10, y + 24),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.46,
                (255, 255, 255),
                2,
                cv2.LINE_AA,
            )
