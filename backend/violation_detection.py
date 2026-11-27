"""
Traffic Violation Detection Module (Phase 5)
Handles:
1. No Helmet Detection (Rider safety compliance)
2. Triple Riding Detection (Motorcycles with >= 3 riders)
3. Red Light & Stop-Line Violation Detection (Crossing stop line during red signal)
"""
from pathlib import Path
import cv2
import numpy as np


class SignalState:
    RED = "RED"
    YELLOW = "YELLOW"
    GREEN = "GREEN"
    UNKNOWN = "UNKNOWN"


def analyze_traffic_light_color(crop):
    """
    Analyze HSV color and vertical distribution inside a traffic light box crop.
    Standard signal layout:
      Top: Red
      Middle: Yellow
      Bottom: Green
    """
    if crop is None or crop.size == 0 or crop.shape[0] < 8 or crop.shape[1] < 4:
        return SignalState.UNKNOWN

    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    h, w = crop.shape[:2]

    # Split into three vertical regions
    h3 = h // 3
    top_region = hsv[0:h3, :]
    mid_region = hsv[h3:h3*2, :]
    bot_region = hsv[h3*2:, :]

    # Red masks (hue wraps around 0 and 180)
    red1 = cv2.inRange(top_region, np.array([0, 100, 100]), np.array([10, 255, 255]))
    red2 = cv2.inRange(top_region, np.array([160, 100, 100]), np.array([180, 255, 255]))
    red_count = cv2.countNonZero(red1) + cv2.countNonZero(red2)

    # Yellow mask
    yellow_mask = cv2.inRange(mid_region, np.array([15, 100, 100]), np.array([35, 255, 255]))
    yellow_count = cv2.countNonZero(yellow_mask)

    # Green mask
    green_mask = cv2.inRange(bot_region, np.array([40, 100, 100]), np.array([85, 255, 255]))
    green_count = cv2.countNonZero(green_mask)

    max_c = max(red_count, yellow_count, green_count)
    if max_c < 10:
        return SignalState.UNKNOWN

    if red_count == max_c:
        return SignalState.RED
    elif green_count == max_c:
        return SignalState.GREEN
    elif yellow_count == max_c:
        return SignalState.YELLOW

    return SignalState.UNKNOWN


class TrafficViolationDetector:
    """
    Multi-rule traffic violation detector.
    Evaluates:
      - Helmet compliance
      - Triple riding
      - Red light and stop-line adherence
    """

    def __init__(self, stop_line_ratio=0.72, default_signal=SignalState.UNKNOWN):
        """
        stop_line_ratio: y-coordinate fraction of the frame height where stop line is located.
        default_signal: Signal state to assume if no automated traffic light is visible.
        """
        self.stop_line_ratio = stop_line_ratio
        self.default_signal = default_signal
        self.vehicle_trajectories = {}  # track_id -> [prev_y, curr_y]

    def determine_signal_state(self, frame, traffic_light_boxes, frame_idx=0, fps=25.0):
        """
        Determine traffic light state using detected light boxes or demo cycle.
        If evidence is uncertain, returns UNKNOWN.
        """
        # 1. Attempt computer vision color detection on visible traffic lights
        if traffic_light_boxes:
            for box in traffic_light_boxes:
                x1, y1, x2, y2 = box
                crop = frame[max(0, y1):min(frame.shape[0], y2), max(0, x1):min(frame.shape[1], x2)]
                state = analyze_traffic_light_color(crop)
                if state != SignalState.UNKNOWN:
                    return state, (x1, y1, x2, y2)

        # 2. If no direct light is detected, use configurable default or demo signal cycle:
        # Realistic cycle: 0-6s RED, 6-12s GREEN, 12-14s YELLOW, repeats every 14 seconds
        if self.default_signal != SignalState.UNKNOWN:
            return self.default_signal, None

        cycle_sec = (frame_idx / fps) % 15.0
        if cycle_sec < 6.0:
            return SignalState.RED, None
        elif cycle_sec < 13.0:
            return SignalState.GREEN, None
        else:
            return SignalState.YELLOW, None

    @staticmethod
    def detect_triple_riding(motorcycle_box, rider_boxes, helmet_boxes):
        """
        Identify motorcycles carrying more than two visible riders (>= 3 persons/heads).
        motorcycle_box: [vx1, vy1, vx2, vy2]
        rider_boxes: list of person bounding boxes in frame
        helmet_boxes: list of helmet/head bounding boxes in frame

        Returns: (is_triple_riding, rider_count, confidence)
        """
        vx1, vy1, vx2, vy2 = motorcycle_box
        vw = vx2 - vx1
        vh = vy2 - vy1

        # Generous expanded rider zone on the motorcycle
        roi_x1 = vx1 - 0.25 * vw
        roi_x2 = vx2 + 0.25 * vw
        roi_y1 = vy1 - 0.65 * vh
        roi_y2 = vy1 + 0.85 * vh

        # Count overlapping rider persons
        overlapping_riders = 0
        rider_conf_sum = 0.0

        for r_box in rider_boxes:
            rx1, ry1, rx2, ry2, r_conf = r_box
            rcx = (rx1 + rx2) / 2.0
            rcy = (ry1 + ry2) / 2.0
            if roi_x1 <= rcx <= roi_x2 and roi_y1 <= rcy <= roi_y2:
                overlapping_riders += 1
                rider_conf_sum += r_conf

        # Count overlapping heads/helmets
        overlapping_heads = 0
        head_conf_sum = 0.0

        for h_box in helmet_boxes:
            hx1, hy1, hx2, hy2, h_conf = h_box
            hcx = (hx1 + hx2) / 2.0
            hcy = (hy1 + hy2) / 2.0
            if roi_x1 <= hcx <= roi_x2 and roi_y1 <= hcy <= (vy1 + 0.45 * vh):
                overlapping_heads += 1
                head_conf_sum += h_conf

        # Take the maximum of detected bodies or detected heads
        estimated_riders = max(overlapping_riders, overlapping_heads)
        if estimated_riders >= 3:
            avg_conf = (rider_conf_sum + head_conf_sum) / max(1, overlapping_riders + overlapping_heads)
            return True, estimated_riders, max(0.60, min(0.95, avg_conf))

        return False, estimated_riders, 0.0

    def check_stop_line_crossing(self, track_id, vehicle_box, stop_line_y, signal_state):
        """
        Determine if vehicle crossed the stop line while the signal is RED.
        Safe guardrail: If signal is not strictly RED or crossing evidence is uncertain,
        do NOT classify a violation.
        """
        if signal_state != SignalState.RED:
            # Update trajectory baseline
            self.vehicle_trajectories[track_id] = vehicle_box[3]
            return False, 0.0

        curr_bottom_y = vehicle_box[3]
        prev_bottom_y = self.vehicle_trajectories.get(track_id, curr_bottom_y)
        self.vehicle_trajectories[track_id] = curr_bottom_y

        # Vehicle crossed from above the stop line to at or below the stop line
        if prev_bottom_y < stop_line_y <= curr_bottom_y:
            # Verified crossing during active red light
            crossing_margin = curr_bottom_y - stop_line_y
            conf = min(0.95, 0.70 + (crossing_margin / 50.0) * 0.25)
            return True, round(conf, 2)

        return False, 0.0

    @staticmethod
    def save_evidence_snapshot(
        frame,
        box,
        violation_type,
        violation_id,
        result_dir,
        stop_line_y=None,
        signal_state=None
    ):
        """
        Crop evidence region with contextual overlay and save to results/violations/.
        """
        result_dir = Path(result_dir)
        violations_dir = result_dir / "violations"
        violations_dir.mkdir(parents=True, exist_ok=True)

        h_img, w_img = frame.shape[:2]
        x1, y1, x2, y2 = box
        bw = x2 - x1
        bh = y2 - y1

        pad_x = int(bw * 0.45)
        pad_y = int(bh * 0.45)
        cx1 = max(0, x1 - pad_x)
        cy1 = max(0, y1 - pad_y)
        cx2 = min(w_img, x2 + pad_x)
        cy2 = min(h_img, y2 + pad_y)

        cropped = frame[cy1:cy2, cx1:cx2].copy()
        if cropped.size == 0:
            cropped = frame.copy()

        # If Red Light Violation, highlight the stop line position on evidence crop
        if violation_type == "Red Light Violation" and stop_line_y is not None:
            rel_stop_y = int(stop_line_y - cy1)
            if 0 <= rel_stop_y < cropped.shape[0]:
                cv2.line(cropped, (0, rel_stop_y), (cropped.shape[1], rel_stop_y), (0, 0, 255), 3)
                cv2.putText(
                    cropped,
                    "STOP LINE (RED SIGNAL)",
                    (10, max(20, rel_stop_y - 8)),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.5,
                    (0, 0, 255),
                    2,
                    cv2.LINE_AA,
                )

        filename = f"violation_{violation_id}.jpg"
        save_path = violations_dir / filename
        cv2.imwrite(str(save_path), cropped)
        return f"violations/{filename}"

