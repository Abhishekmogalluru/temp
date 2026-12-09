from pathlib import Path
from collections import defaultdict
import cv2
import numpy as np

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


def create_video_writer(output_path, fps, width, height):
    """
    Attempt to initialize an H.264 (avc1) VideoWriter for HTML5 browser compatibility.
    Falls back to mp4v if H.264 is not supported in the current environment.
    """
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


def process_video(
    video_path,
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
):
    """
    Comprehensive Multi-Phase Traffic Monitoring System:
    - Phase 2: Vehicle detection & persistent ByteTrack tracking
    - Phase 3: Helmet detection & safety compliance
    - Phase 4: Automatic Number Plate Recognition (ANPR / OCR)
    - Phase 5: Traffic Violation Detection (No Helmet, Triple Riding, Red Light)
    """
    try:
        from ultralytics import YOLO
    except ImportError as exc:
        raise RuntimeError(
            "Ultralytics is not installed. Run: pip install ultralytics"
        ) from exc

    video_path = Path(video_path)
    result_dir = Path(result_dir)
    result_dir.mkdir(parents=True, exist_ok=True)

    # Initialize Vehicle Detection Model
    models_dir = Path(__file__).resolve().parent.parent / "models"
    resolved_model_path = model_path
    if not Path(resolved_model_path).exists() and (models_dir / model_path).exists():
        resolved_model_path = str(models_dir / model_path)

    vehicle_model = YOLO(resolved_model_path)

    # Initialize Helmet Detector (Phase 3)
    helmet_detector = None
    if enable_helmet_detection:
        try:
            from backend.helmet_detection import HelmetDetector
            helmet_detector = HelmetDetector(
                model_path=helmet_model_path,
                confidence=helmet_confidence
            )
        except Exception as exc:
            print(f"Warning: Helmet detector init error ({exc}). Continuing.")
            helmet_detector = None

    # Initialize Plate Detector (Phase 4 ANPR)
    plate_detector = None
    if enable_plate_recognition:
        try:
            from backend.plate_recognition import PlateDetector
            plate_detector = PlateDetector(
                model_path=plate_model_path,
                confidence=plate_confidence
            )
        except Exception as exc:
            print(f"Warning: Plate detector init error ({exc}). Continuing.")
            plate_detector = None

    # Initialize Violation Detector (Phase 5)
    from backend.violation_detection import TrafficViolationDetector, SignalState
    violation_detector = TrafficViolationDetector(
        stop_line_ratio=stop_line_ratio,
        default_signal=default_signal
    )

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

    seen_ids = set()
    class_counts = defaultdict(int)
    frames_processed = 0
    detection_total = 0

    # Two-wheeler history for helmet tracking
    two_wheeler_helmet_history = defaultdict(lambda: {
        "with_helmet": 0,
        "without_helmet": 0,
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
    })

    # Plates registry: track_id -> info
    vehicle_plates = {}

    # Violations registry: (track_id, violation_type) -> violation_dict
    registered_violations = {}
    violation_id_counter = 1

    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break

            frames_processed += 1
            current_sec = frames_processed / fps
            time_str = f"{int(current_sec // 60):02d}:{int(current_sec % 60):02d}"

            # Step 1: Detect & Track all relevant classes
            # 0: person, 1: bicycle, 2: car, 3: motorcycle, 5: bus, 7: truck, 9: traffic light
            detection_classes = [0, 1, 2, 3, 5, 7, 9]
            results = vehicle_model.track(
                frame,
                persist=True,
                tracker="bytetrack.yaml",
                classes=detection_classes,
                conf=confidence,
                verbose=False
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

                for track_id, class_id, conf_val, box_coords in zip(ids_list, cls_list, conf_list, xyxy_values):
                    # Vehicle classes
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

                    # Person class (for triple riding)
                    elif class_id == 0:
                        current_persons.append([box_coords[0], box_coords[1], box_coords[2], box_coords[3], conf_val])

                    # Traffic light class
                    elif class_id == 9:
                        current_traffic_lights.append(box_coords.tolist())

            # Step 2: Determine Traffic Light State
            signal_state, light_box = violation_detector.determine_signal_state(
                frame, current_traffic_lights, frame_idx=frames_processed, fps=fps
            )

            # Step 3: Helmet Detection (Phase 3)
            active_frame_violation = False
            helmet_detections = []
            matched_helmets = {}

            if helmet_detector is not None:
                helmet_detections = helmet_detector.detect(frame, conf=helmet_confidence)
                matched_helmets, _ = helmet_detector.associate_with_two_wheelers(
                    helmet_detections, current_two_wheelers
                )

                for tw in current_two_wheelers:
                    tid = tw["track_id"]
                    if tid is not None and tid in matched_helmets:
                        h_det = matched_helmets[tid]
                        rec = two_wheeler_helmet_history[tid]
                        rec["class_name"] = tw["class_name"]
                        if h_det["is_violation"]:
                            rec["without_helmet"] += 1
                            active_frame_violation = True
                            if h_det["conf"] > rec["best_conf"]:
                                rec["best_conf"] = h_det["conf"]
                                rec["best_frame"] = frame.copy()
                                vx1, vy1, vx2, vy2 = tw["box"]
                                hx1, hy1, hx2, hy2 = h_det["box"]
                                rec["best_box"] = [
                                    min(vx1, hx1),
                                    min(vy1, hx1, hy1),
                                    max(vx2, hx2),
                                    max(vy2, hy2)
                                ]
                                rec["timestamp"] = time_str
                                rec["frame_idx"] = frames_processed
                        else:
                            rec["with_helmet"] += 1

            # Step 4: Number Plate Recognition (Phase 4 ANPR)
            frame_plate_detections = []
            if plate_detector is not None:
                frame_plate_detections = plate_detector.detect_plates(frame, conf=plate_confidence)
                if frame_plate_detections and current_tracked_vehicles:
                    matched_plates = plate_detector.associate_plates_with_vehicles(
                        frame_plate_detections, current_tracked_vehicles
                    )

                    for tid, p_det in matched_plates.items():
                        plate_text, ocr_conf, ocr_status, p_crop = plate_detector.read_plate(frame, p_det["box"])
                        v_type = next((v["class_name"] for v in current_tracked_vehicles if v["track_id"] == tid), "Vehicle")

                        if plate_text:
                            curr_best = vehicle_plates.get(tid)
                            if not curr_best or ocr_conf > curr_best.get("confidence", 0.0) or (ocr_status == "VERIFIED" and curr_best.get("status") == "UNVERIFIED"):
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

            # Step 5: Phase 5 Violations (Triple Riding & Red Light Crossing)
            # A. Triple Riding Detection
            if enable_triple_riding and current_two_wheelers:
                helmet_boxes_for_riders = [[h["box"][0], h["box"][1], h["box"][2], h["box"][3], h["conf"]] for h in helmet_detections]
                for tw in current_two_wheelers:
                    tid = tw["track_id"]
                    if tid is None:
                        continue
                    is_triple, rider_cnt, tr_conf = violation_detector.detect_triple_riding(
                        tw["box"], current_persons, helmet_boxes_for_riders
                    )
                    if is_triple and (tid, "Triple Riding Violation") not in registered_violations:
                        active_frame_violation = True
                        snap_path = violation_detector.save_evidence_snapshot(
                            frame, tw["box"], "Triple Riding Violation", violation_id_counter, result_dir
                        )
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

            # B. Red Light Stop-Line Crossing
            if enable_red_light and current_tracked_vehicles:
                for veh in current_tracked_vehicles:
                    tid = veh["track_id"]
                    if tid is None:
                        continue
                    crossed, rl_conf = violation_detector.check_stop_line_crossing(
                        tid, veh["box"], stop_line_y, signal_state
                    )
                    if crossed and (tid, "Red Light Violation") not in registered_violations:
                        active_frame_violation = True
                        snap_path = violation_detector.save_evidence_snapshot(
                            frame, veh["box"], "Red Light Violation", violation_id_counter, result_dir,
                            stop_line_y=stop_line_y, signal_state=signal_state
                        )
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

            # Step 6: Visual Annotations on Output Video
            annotated_frame = frame.copy()

            # A. Draw Stop Line
            stop_line_color = (0, 0, 255) if signal_state == SignalState.RED else ((0, 215, 255) if signal_state == SignalState.YELLOW else (0, 220, 80))
            cv2.line(annotated_frame, (0, stop_line_y), (width, stop_line_y), stop_line_color, 2)
            cv2.putText(
                annotated_frame,
                f"STOP LINE [SIGNAL: {signal_state}]",
                (16, stop_line_y - 8),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.48,
                stop_line_color,
                1,
                cv2.LINE_AA,
            )

            # B. Draw Tracked Vehicles
            for veh in current_tracked_vehicles:
                vx1, vy1, vx2, vy2 = veh["box"]
                tid = veh["track_id"]
                c_name = veh["class_name"]

                box_color = CLASS_COLORS.get(c_name, (200, 200, 200))
                label_text = f"{c_name.title()} #{tid}" if tid is not None else c_name.title()

                plate_info = vehicle_plates.get(tid)
                if plate_info:
                    label_text += f" [{plate_info['plate_text']}]"

                # Check if this vehicle has an active violation
                vehicle_viol_types = [vtype for (vid, vtype) in registered_violations.keys() if vid == tid]
                if c_name in ("motorcycle", "bicycle") and tid in two_wheeler_helmet_history:
                    hist = two_wheeler_helmet_history[tid]
                    if hist["without_helmet"] > 0:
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
                    viol_short = "TRIPLE RIDER" if "Triple Riding Violation" in vehicle_viol_types else ("RED LIGHT" if "Red Light Violation" in vehicle_viol_types else "VIOLATION")
                    label_text = f"{c_name.title()} #{tid} [{viol_short}]"
                    if plate_info:
                        label_text += f" | {plate_info['plate_text']}"

                cv2.rectangle(annotated_frame, (vx1, vy1), (vx2, vy2), box_color, 2)
                (lw, lh), _ = cv2.getTextSize(label_text, cv2.FONT_HERSHEY_SIMPLEX, 0.48, 1)
                tag_y1 = max(0, vy1 - lh - 8)
                cv2.rectangle(annotated_frame, (vx1, tag_y1), (vx1 + lw + 8, vy1), box_color, -1)
                cv2.putText(
                    annotated_frame,
                    label_text,
                    (vx1 + 4, vy1 - 4),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.48,
                    (255, 255, 255) if box_color != (0, 210, 80) else (10, 25, 10),
                    1,
                    cv2.LINE_AA,
                )

            # C. Draw Helmet Boxes
            for h_det in helmet_detections:
                hx1, hy1, hx2, hy2 = h_det["box"]
                is_viol = h_det["is_violation"]
                h_color = (0, 0, 230) if is_viol else (0, 215, 80)
                h_label = f"NO HELMET {h_det['conf']:.2f}" if is_viol else f"Helmet {h_det['conf']:.2f}"
                cv2.rectangle(annotated_frame, (hx1, hy1), (hx2, hy2), h_color, 2)

            # D. Draw License Plate Boxes
            for p_det in frame_plate_detections:
                px1, py1, px2, py2 = p_det["box"]
                cv2.rectangle(annotated_frame, (px1, py1), (px2, py2), (0, 215, 255), 2)

            # E. Draw Multi-Phase Surveillance HUD
            if helmet_detector is not None:
                current_helmets = sum(
                    1 for h in two_wheeler_helmet_history.values()
                    if h["with_helmet"] >= h["without_helmet"] and h["with_helmet"] > 0
                )
                current_violations = len(registered_violations) + sum(
                    1 for h in two_wheeler_helmet_history.values() if h["without_helmet"] > 0
                )
                helmet_detector.draw_hud(
                    annotated_frame,
                    total_vehicles=len(seen_ids),
                    total_helmets=current_helmets,
                    total_violations=current_violations,
                    total_plates=len(vehicle_plates),
                    active_violation=active_frame_violation,
                )

            writer.write(annotated_frame)
    finally:
        cap.release()
        writer.release()

    if frames_processed == 0:
        raise RuntimeError("No readable frames were found in the uploaded video.")

    total_unique = len(seen_ids)

    # Compile Final Plates List
    plates_list = []
    plate_id_counter = 1
    for tid, p_info in vehicle_plates.items():
        snap_path = None
        if p_info["crop"] is not None and plate_detector is not None:
            snap_path = plate_detector.save_plate_snapshot(p_info["crop"], plate_id_counter, result_dir)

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

    # Compile No Helmet Violations
    compliant_helmets_count = 0
    for tid, info in two_wheeler_helmet_history.items():
        if info["without_helmet"] > 0:
            if (tid, "No Helmet Violation") not in registered_violations:
                snap_path = None
                if info["best_frame"] is not None and info["best_box"] is not None and helmet_detector is not None:
                    snap_path = helmet_detector.save_violation_snapshot(
                        info["best_frame"], info["best_box"], violation_id_counter, result_dir
                    )

                plate_snap = None
                if info["plate_crop"] is not None and plate_detector is not None:
                    plate_snap = plate_detector.save_plate_snapshot(
                        info["plate_crop"], f"v_{violation_id_counter}", result_dir
                    )

                registered_violations[(tid, "No Helmet Violation")] = {
                    "id": violation_id_counter,
                    "track_id": tid,
                    "vehicle_type": info["class_name"].title(),
                    "time_str": info["timestamp"],
                    "frame": info["frame_idx"],
                    "conf": round(info["best_conf"], 2),
                    "snapshot": snap_path,
                    "violation_type": "No Helmet Violation",
                    "license_plate": info["license_plate"] if info["license_plate"] else "UNVERIFIED",
                    "plate_status": info.get("plate_status", "UNVERIFIED"),
                    "plate_snapshot": plate_snap,
                    "fine_amount": 1000,
                    "status": "Pending Review",
                    "notes": "Motorcycle rider detected without required protective helmet.",
                }
                violation_id_counter += 1
        elif info["with_helmet"] > 0:
            compliant_helmets_count += 1

    # Convert registered violations dict to sorted list
    final_violations = sorted(registered_violations.values(), key=lambda v: v["id"])

    # Attach plate crops to violations if missing
    for v in final_violations:
        tid = v["track_id"]
        if not v.get("plate_snapshot") and tid in vehicle_plates and vehicle_plates[tid]["crop"] is not None and plate_detector is not None:
            v["plate_snapshot"] = plate_detector.save_plate_snapshot(
                vehicle_plates[tid]["crop"], f"v_{v['id']}", result_dir
            )
            v["license_plate"] = vehicle_plates[tid]["plate_text"]
            v["plate_status"] = vehicle_plates[tid]["status"]

    total_violations_count = len(final_violations)
    verified_plates = sum(1 for p in plates_list if p["status"] == "VERIFIED")
    unverified_plates = sum(1 for p in plates_list if p["status"] == "UNVERIFIED")

    # Violation breakdown by category
    viol_cat_counts = defaultdict(int)
    for v in final_violations:
        viol_cat_counts[v["violation_type"]] += 1

    parts = [
        f"Processed {frames_processed} frames ({total_unique} unique vehicles tracked).",
        f"Safety Violations: {total_violations_count} flagged ({viol_cat_counts['No Helmet Violation']} No Helmet, "
        f"{viol_cat_counts['Triple Riding Violation']} Triple Riding, {viol_cat_counts['Red Light Violation']} Red Light).",
        f"ANPR: {len(plates_list)} plates recognized ({verified_plates} verified)."
    ]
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
    }
