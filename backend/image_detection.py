#!/usr/bin/env python
"""Single-image traffic analysis.

Reuses the existing YOLO vehicle model, helmet detector, ANPR pipeline and
traffic-violation heuristics to analyse one still photograph.  A single image
cannot establish parking duration, so any vehicle inside a configured
parking-prohibited zone is reported as a *possible* illegal-parking
observation only, and is always marked for human review.
"""
from pathlib import Path
import json

import cv2
import numpy as np

from backend.vehicle_detection import (
    BASE_DIR, RESULTS_DIR, TRACKED_VEHICLE_CLASSES, CLASS_COLORS,
    point_in_polygon, _box_center, _parse_polygon, _time_str,
)

TRACKED_CLASSES = TRACKED_VEHICLE_CLASSES


def _resolve_model_path(model_path):
    models_dir = BASE_DIR / "models"
    if Path(model_path).exists():
        return str(model_path)
    if (models_dir / model_path).exists():
        return str(models_dir / model_path)
    raise RuntimeError(
        f"Model file '{model_path}' was not found. Place it in the project "
        f"root or the models/ directory."
    )


def process_image(
    image_path,
    result_dir,
    model_path="yolov8n.pt",
    confidence=0.35,
    enable_helmet_detection=True,
    helmet_model_path=None,
    helmet_confidence=0.30,
    enable_plate_recognition=True,
    plate_model_path=None,
    plate_confidence=0.25,
    enable_triple_riding=True,
    enable_red_light=True,
    stop_line_ratio=0.72,
    default_signal="UNKNOWN",
    enable_parking_detection=True,
    enable_seatbelt_detection=False,
    seatbelt_model_path=None,
    seatbelt_confidence=0.5,
    seatbelt_driver_side="left",
    enable_mobile_phone_detection=False,
    mobile_phone_model_path=None,
    mobile_phone_confidence=0.4,
    mobile_phone_driver_side="left",
    enable_emergency_vehicle_detection=False,
    emergency_vehicle_model_path=None,
    emergency_vehicle_confidence=0.5,
):
    """Analyse a single image and return a results dict.

    The annotated image is written to ``result_dir`` as ``<stem>_analyzed.jpg``.
    """
    try:
        from ultralytics import YOLO
    except ImportError as exc:
        raise RuntimeError("Ultralytics is not installed. Run: pip install ultralytics") from exc

    image_path = Path(image_path)
    result_dir = Path(result_dir)
    result_dir.mkdir(parents=True, exist_ok=True)

    frame = cv2.imread(str(image_path))
    if frame is None:
        raise RuntimeError(f"Could not read image: {image_path}")
    height, width = frame.shape[:2]

    model_path = _resolve_model_path(model_path)
    vehicle_model = YOLO(model_path)

    helmet_detector = None
    if enable_helmet_detection:
        try:
            from backend.helmet_detection import HelmetDetector
            helmet_detector = HelmetDetector(model_path=helmet_model_path,
                                             confidence=helmet_confidence)
        except Exception as exc:
            print(f"Warning: Helmet detector init error ({exc}). Continuing.")

    plate_detector = None
    if enable_plate_recognition:
        try:
            from backend.plate_recognition import PlateDetector
            plate_detector = PlateDetector(model_path=plate_model_path,
                                           confidence=plate_confidence)
        except Exception as exc:
            print(f"Warning: Plate detector init error ({exc}). Continuing.")

    from backend.violation_detection import TrafficViolationDetector, SignalState
    violation_detector = TrafficViolationDetector(stop_line_ratio=stop_line_ratio,
                                                  default_signal=default_signal)

    seatbelt_detector = None
    if enable_seatbelt_detection:
        try:
            from backend.seatbelt_detection import SeatBeltDetector
            seatbelt_detector = SeatBeltDetector(model_path=seatbelt_model_path,
                                                 confidence=seatbelt_confidence,
                                                 driver_side=seatbelt_driver_side)
        except Exception as exc:
            print(f"Warning: Seat-belt detector init error ({exc}).")

    mobile_phone_detector = None
    if enable_mobile_phone_detection:
        try:
            from backend.mobile_phone_detection import MobilePhoneDetector
            mobile_phone_detector = MobilePhoneDetector(model_path=mobile_phone_model_path,
                                                       confidence=mobile_phone_confidence,
                                                       driver_side=mobile_phone_driver_side)
        except Exception as exc:
            print(f"Warning: Mobile-phone detector init error ({exc}).")

    emergency_vehicle_detector = None
    if enable_emergency_vehicle_detection:
        try:
            from backend.emergency_detection import EmergencyVehicleDetector
            emergency_vehicle_detector = EmergencyVehicleDetector(
                model_path=emergency_vehicle_model_path,
                confidence=emergency_vehicle_confidence)
        except Exception as exc:
            print(f"Warning: Emergency vehicle detector init error ({exc}).")

    stop_line_y = int(height * stop_line_ratio)

    # --- Detection -----------------------------------------------------------
    detection_classes = [0, 1, 2, 3, 5, 7, 9]
    results = vehicle_model.predict(frame, classes=detection_classes, conf=confidence, verbose=False)

    current_vehicles = []
    current_two_wheelers = []
    current_persons = []
    current_traffic_lights = []

    boxes = results[0].boxes if results and len(results) > 0 else None
    raw_detections = 0
    if boxes is not None and len(boxes) > 0:
        raw_detections = len(boxes)
        cls_values = boxes.cls.int().cpu().tolist()
        conf_values = boxes.conf.cpu().tolist()
        xyxy_values = boxes.xyxy.cpu().numpy().astype(int)
        for idx, (class_id, conf_val, box_coords) in enumerate(
                zip(cls_values, conf_values, xyxy_values), start=1):
            if class_id in TRACKED_VEHICLE_CLASSES:
                class_name = TRACKED_VEHICLE_CLASSES[class_id]
                vehicle_info = {
                    "id": idx,
                    "track_id": idx,
                    "class_id": class_id,
                    "class_name": class_name,
                    "box": box_coords.tolist(),
                    "conf": float(conf_val),
                }
                current_vehicles.append(vehicle_info)
                if class_name in ("motorcycle", "bicycle"):
                    current_two_wheelers.append(vehicle_info)
            elif class_id == 0:
                current_persons.append([box_coords[0], box_coords[1],
                                       box_coords[2], box_coords[3], float(conf_val)])
            elif class_id == 9:
                current_traffic_lights.append(box_coords.tolist())

    class_counts = {}
    for v in current_vehicles:
        class_counts[v["class_name"]] = class_counts.get(v["class_name"], 0) + 1

    # --- Traffic light state -------------------------------------------------
    signal_state, light_box = violation_detector.determine_signal_state(
        frame, current_traffic_lights, frame_idx=1, fps=1.0)

    # --- Helmet detection ----------------------------------------------------
    helmet_detections = []
    matched_helmets = {}
    if helmet_detector is not None:
        try:
            helmet_detections = helmet_detector.detect(frame, conf=helmet_confidence)
            matched_helmets, _ = helmet_detector.associate_with_two_wheelers(
                helmet_detections, current_two_wheelers)
        except Exception as exc:
            print(f"Warning: helmet detection error ({exc}).")

    # --- Plate recognition ---------------------------------------------------
    frame_plate_detections = []
    vehicle_plates = {}
    if plate_detector is not None:
        try:
            frame_plate_detections = plate_detector.detect_plates(frame, conf=plate_confidence)
        except Exception as exc:
            print(f"Warning: plate detection error ({exc}).")
            frame_plate_detections = []
        if frame_plate_detections and current_vehicles:
            try:
                matched_plates = plate_detector.associate_plates_with_vehicles(
                    frame_plate_detections, current_vehicles)
            except Exception:
                matched_plates = {}
            for tid, p_det in (matched_plates or {}).items():
                plate_text, ocr_conf, ocr_status, p_crop = plate_detector.read_plate(
                    frame, p_det["box"])
                v_type = next((v["class_name"] for v in current_vehicles
                               if v["track_id"] == tid), "Vehicle")
                if plate_text:
                    vehicle_plates[tid] = {
                        "track_id": tid,
                        "vehicle_type": v_type.title(),
                        "plate_text": plate_text,
                        "confidence": ocr_conf,
                        "status": ocr_status,
                        "box": p_det["box"],
                    }

    # --- Possible violations -------------------------------------------------
    possible_violations = []
    violation_id_counter = 1

    # No helmet
    no_helmet_count = 0
    for tw in current_two_wheelers:
        tid = tw["track_id"]
        h_det = matched_helmets.get(tid)
        if h_det is not None and h_det.get("is_violation"):
            no_helmet_count += 1
            possible_violations.append({
                "id": violation_id_counter,
                "track_id": tid,
                "vehicle_type": tw["class_name"].title(),
                "violation_type": "No Helmet (possible)",
                "status": "Pending Review",
                "confidence": round(float(h_det.get("conf", 0.0)), 2),
                "timestamp_str": "image",
                "frame": 1,
                "notes": "Rider detected without a helmet in a still image. Requires human verification.",
                "source": "image",
            })
            violation_id_counter += 1

    # Triple riding
    if enable_triple_riding and current_two_wheelers:
        helmet_boxes = [[h["box"][0], h["box"][1], h["box"][2], h["box"][3], h["conf"]]
                        for h in helmet_detections]
        for tw in current_two_wheelers:
            tid = tw["track_id"]
            is_triple, rider_cnt, tr_conf = violation_detector.detect_triple_riding(
                tw["box"], current_persons, helmet_boxes)
            if is_triple:
                possible_violations.append({
                    "id": violation_id_counter,
                    "track_id": tid,
                    "vehicle_type": tw["class_name"].title(),
                    "violation_type": "Triple Riding (possible)",
                    "status": "Pending Review",
                    "confidence": round(float(tr_conf), 2),
                    "timestamp_str": "image",
                    "frame": 1,
                    "notes": f"Detected {rider_cnt} visible riders on a two-wheeler in a still image.",
                    "source": "image",
                })
                violation_id_counter += 1

    # Red light (vehicle past stop line while signal is red)
    if (enable_red_light and current_vehicles and current_traffic_lights
            and signal_state == SignalState.RED):
        for veh in current_vehicles:
            tid = veh["track_id"]
            x1, y1, x2, y2 = veh["box"]
            if y2 > stop_line_y:
                possible_violations.append({
                    "id": violation_id_counter,
                    "track_id": tid,
                    "vehicle_type": veh["class_name"].title(),
                    "violation_type": "Red Light (possible)",
                    "status": "Pending Review",
                    "confidence": round(float(veh["conf"]), 2),
                    "timestamp_str": "image",
                    "frame": 1,
                    "notes": (f"Vehicle appears past the stop line (y={stop_line_y}) while the "
                              f"signal is RED. Single-image inference — verify against video."),
                    "source": "image",
                })
                violation_id_counter += 1

    # Possible illegal parking (image only — duration unverified)
    parking_possible = []
    if enable_parking_detection:
        try:
            from backend.vehicle_detection import load_parking_zones
            zones = load_parking_zones()
        except Exception:
            zones = []
        for zone in (zones or []):
            poly = _parse_polygon(zone.get("polygon_points"))
            if poly is None:
                continue
            for veh in current_vehicles:
                cx, cy = _box_center(veh["box"])
                if point_in_polygon(cx, cy, poly):
                    zone_name = zone.get("zone_name", str(zone.get("id")))
                    rec = {
                        "id": violation_id_counter,
                        "track_id": veh["track_id"],
                        "vehicle_type": veh["class_name"].title(),
                        "zone_id": zone.get("id"),
                        "zone_name": zone_name,
                        "violation_type": "Illegal Parking (possible, unverified duration)",
                        "status": "Pending Review",
                        "confidence": round(float(veh["conf"]), 2),
                        "timestamp_str": "image",
                        "frame": 1,
                        "parking_duration": None,
                        "duration_unverified": True,
                        "notes": (f"Vehicle centre is inside restricted zone '{zone_name}'. "
                                  f"A single image cannot establish parking duration — "
                                  f"confirm with video evidence before any enforcement."),
                        "source": "image",
                    }
                    parking_possible.append(rec)
                    possible_violations.append(rec)
                    violation_id_counter += 1

    # --- Possible seat-belt violations (image, unverified) --------------------
    seatbelt_possible = []
    if enable_seatbelt_detection and seatbelt_detector is not None and seatbelt_detector.available:
        for veh in current_vehicles:
            cls = (veh.get("class_name") or "").lower()
            if cls not in ("car", "truck", "bus", "van"):
                continue
            res = seatbelt_detector.detect(frame, veh)
            if res.get("status") == "no_seatbelt" and res.get("conf", 0) >= seatbelt_confidence:
                rec = {
                    "id": violation_id_counter,
                    "track_id": veh["track_id"],
                    "vehicle_type": veh["class_name"].title(),
                    "violation_type": "Seat Belt Violation (possible, image)",
                    "status": "Pending Review",
                    "confidence": round(float(res.get("conf", 0.0)), 3),
                    "timestamp_str": "image",
                    "frame": 1,
                    "notes": ("Driver appears not to be wearing a seat belt in this image. "
                              "Single-image inference - verify with video; requires human review."),
                    "source": "image",
                }
                seatbelt_possible.append(rec)
                possible_violations.append(rec)
                violation_id_counter += 1

    # --- Possible mobile phone usage (image, unverified) ----------------------
    mobile_phone_possible = []
    if enable_mobile_phone_detection and mobile_phone_detector is not None and mobile_phone_detector.available:
        for veh in current_vehicles:
            cls = (veh.get("class_name") or "").lower()
            if cls not in ("car", "truck", "bus", "van"):
                continue
            res = mobile_phone_detector.detect(frame, veh)
            if res.get("status") == "phone_usage" and res.get("conf", 0) >= mobile_phone_confidence:
                rec = {
                    "id": violation_id_counter,
                    "track_id": veh["track_id"],
                    "vehicle_type": veh["class_name"].title(),
                    "violation_type": "Mobile Phone Usage (possible, image)",
                    "status": "Pending Review",
                    "confidence": round(float(res.get("conf", 0.0)), 3),
                    "timestamp_str": "image",
                    "frame": 1,
                    "notes": ("Driver appears to be using a mobile phone in this image. "
                              "Single-image inference - verify with video; requires human review."),
                    "source": "image",
                }
                mobile_phone_possible.append(rec)
                possible_violations.append(rec)
                violation_id_counter += 1

    # --- Possible emergency vehicles (image, only if model available) -------
    emergency_possible = []
    if enable_emergency_vehicle_detection and emergency_vehicle_detector is not None and emergency_vehicle_detector.available:
        res = emergency_vehicle_detector.detect(frame)
        if res.get("status") == "emergency":
            rec = {
                "id": violation_id_counter,
                "track_id": 0,
                "vehicle_type": res.get("vehicle_type", "emergency").title(),
                "violation_type": "Emergency Vehicle (possible)",
                "status": "Pending Review",
                "confidence": round(float(res.get("conf", 0.0)), 3),
                "timestamp_str": "image",
                "frame": 1,
                "notes": ("Possible emergency vehicle detected in image. "
                          "Requires human verification; priority is SIMULATED."),
                "source": "image",
            }
            emergency_possible.append(rec)
            possible_violations.append(rec)
            violation_id_counter += 1

    # --- Annotated image -----------------------------------------------------
    annotated = frame.copy()

    # Parking zones
    if enable_parking_detection:
        try:
            from backend.vehicle_detection import get_parking_zones
            for zone in (get_parking_zones() or []):
                poly = _parse_polygon(zone.get("polygon_points"))
                if poly:
                    pts = np.array(poly, dtype=np.int32).reshape((-1, 1, 2))
                    cv2.polylines(annotated, [pts], True, (0, 140, 255), 2)
        except Exception:
            pass

    # Stop line
    stop_color = ((0, 0, 255) if signal_state == SignalState.RED
                  else ((0, 215, 255) if signal_state == SignalState.YELLOW
                        else (0, 220, 80)))
    cv2.line(annotated, (0, stop_line_y), (width, stop_line_y), stop_color, 2)
    cv2.putText(annotated, f"STOP LINE [SIGNAL: {signal_state}]",
                (16, max(16, stop_line_y - 8)), cv2.FONT_HERSHEY_SIMPLEX,
                0.48, stop_color, 1, cv2.LINE_AA)

    # Vehicles
    parking_ids = {r["track_id"] for r in parking_possible}
    viol_ids = {v["track_id"] for v in possible_violations
                if v["violation_type"].startswith(("No Helmet", "Triple", "Red Light"))}
    for veh in current_vehicles:
        vx1, vy1, vx2, vy2 = veh["box"]
        tid = veh["track_id"]
        c_name = veh["class_name"]
        color = CLASS_COLORS.get(c_name, (200, 200, 200))
        label = f"{c_name.title()} #{tid} ({veh['conf']:.2f})"
        if tid in parking_ids:
            color = (0, 140, 255)
            label = f"{c_name.title()} #{tid} [PARKING?]"
        elif tid in viol_ids:
            color = (0, 0, 230)
            label = f"{c_name.title()} #{tid} [VIOLATION]"
        plate_info = vehicle_plates.get(tid)
        if plate_info:
            label += f" | {plate_info['plate_text']}"
        cv2.rectangle(annotated, (vx1, vy1), (vx2, vy2), color, 2)
        (lw, lh), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.48, 1)
        tag_y1 = max(0, vy1 - lh - 8)
        cv2.rectangle(annotated, (vx1, tag_y1), (vx1 + lw + 8, vy1), color, -1)
        cv2.putText(annotated, label, (vx1 + 4, vy1 - 4),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.48, (255, 255, 255), 1, cv2.LINE_AA)

    # Helmet boxes
    for h_det in helmet_detections:
        hx1, hy1, hx2, hy2 = h_det["box"]
        h_color = (0, 0, 230) if h_det.get("is_violation") else (0, 215, 80)
        cv2.rectangle(annotated, (hx1, hy1), (hx2, hy2), h_color, 2)

    # Plate boxes
    for p_det in frame_plate_detections:
        px1, py1, px2, py2 = p_det["box"]
        cv2.rectangle(annotated, (px1, py1), (px2, py2), (0, 215, 255), 2)

    output_name = f"{image_path.stem}_analyzed.jpg"
    output_path = result_dir / output_name
    cv2.imwrite(str(output_path), annotated)

    # --- Plates list --------------------------------------------------------
    plates_list = []
    pid = 1
    for tid, p_info in vehicle_plates.items():
        plates_list.append({
            "id": pid,
            "track_id": tid,
            "vehicle_type": p_info["vehicle_type"],
            "plate_text": p_info["plate_text"],
            "confidence": p_info["confidence"],
            "status": p_info["status"],
            "box": p_info["box"],
        })
        pid += 1

    verified_plates = sum(1 for p in plates_list if p["status"] == "VERIFIED")
    unverified_plates = sum(1 for p in plates_list if p["status"] == "UNVERIFIED")

    viol_cat_counts = {}
    for v in possible_violations:
        vt = v["violation_type"]
        viol_cat_counts[vt] = viol_cat_counts.get(vt, 0) + 1

    message_parts = [
        f"Detected {len(current_vehicles)} vehicle(s) in the image.",
    ]
    if possible_violations:
        message_parts.append(
            f"{len(possible_violations)} possible violation(s) flagged for human review "
            f"(single-image inference — verify with video where possible).")
    if plates_list:
        message_parts.append(f"{len(plates_list)} number plate(s) extracted "
                            f"({verified_plates} verified).")
    if parking_possible:
        message_parts.append(
            f"{len(parking_possible)} vehicle(s) appear inside a configured restricted zone "
            f"(parking duration cannot be verified from a single image).")
    message = " ".join(message_parts)

    return {
        "media_type": "image",
        "total": len(current_vehicles),
        "counts": class_counts,
        "frames_processed": 1,
        "raw_detections": raw_detections,
        "output_name": output_name,
        "message": message,
        "helmet_stats": {
            "with_helmet": sum(1 for h in helmet_detections if not h.get("is_violation")),
            "without_helmet": sum(1 for h in helmet_detections if h.get("is_violation")),
            "total_violations": sum(1 for h in helmet_detections if h.get("is_violation")),
        },
        "plate_stats": {
            "total_plates": len(plates_list),
            "verified": verified_plates,
            "unverified": unverified_plates,
        },
        "violation_categories": viol_cat_counts,
        "plates": plates_list,
        "violations": possible_violations,
        "parking_violations": parking_possible,
        "seatbelt_violations": seatbelt_possible,
        "mobile_phone_violations": mobile_phone_possible,
        "emergency_vehicles": emergency_possible,
        "vehicles": current_vehicles,
        "signal_state": signal_state,
        "stop_line_y": stop_line_y,
        "helmet_detections": helmet_detections,
        "annotated_path": f"results/{output_name}",
    }
