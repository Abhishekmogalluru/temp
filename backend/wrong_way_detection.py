#!/usr/bin/env python
"""
Wrong-Way Vehicle Detection Module for Smart Traffic Monitoring Project.

Detects vehicles moving in the opposite direction of permitted traffic flow.
Uses YOLOv8 for detection, ByteTrack for tracking, and calculates movement
direction based on consecutive frame positions.

Features:
- Vehicle detection (car, motorcycle, bus, truck)
- Tracking with unique IDs
- Movement direction calculation (LEFT, RIGHT, UP, DOWN)
- Configurable road directions per camera zone
- Multi-frame confirmation to reduce false positives
- Duplicate violation prevention
- Evidence image saving
"""

import os
import cv2
import numpy as np
from pathlib import Path
from collections import defaultdict
import time
from datetime import datetime


# COCO class IDs used by YOLOv8:
# 0: person, 1: bicycle, 2: car, 3: motorcycle, 5: bus, 7: truck, 9: traffic light
TRACKED_VEHICLE_CLASSES = {
    2: "car",
    3: "motorcycle",
    5: "bus",
    7: "truck",
}

# Movement direction constants
DIRECTION_LEFT = "LEFT"
DIRECTION_RIGHT = "RIGHT"
DIRECTION_UP = "UP"
DIRECTION_DOWN = "DOWN"
DIRECTIONS = [DIRECTION_LEFT, DIRECTION_RIGHT, DIRECTION_UP, DIRECTION_DOWN]

# Default configurable road directions per camera zone
# Format: {"camera_id": "RIGHT", ...} - can be overridden per instance
DEFAULT_EXPECTED_DIRECTIONS = {
    "cam_0": "RIGHT",
    "cam_1": "RIGHT",
    "cam_2": "LEFT",
    "cam_3": "LEFT",
}


class WrongWayDetector:
    """
    Main class for wrong-way vehicle detection.
    
    Uses YOLOv8 for detection and ByteTrack for tracking.
    Calculates movement direction based on vehicle center point
    across consecutive frames.
    """
    
    def __init__(self, expected_directions=None, camera_id="cam_0", 
                 min_movement_distance=50, confirmation_frames=3,
                 min_confidence=0.3, min_frames_before_check=5):
        """
        Initialize the wrong-way detector.
        
        Args:
            expected_directions: Dict of camera_id -> expected direction (LEFT/RIGHT/UP/DOWN)
            camera_id: Current camera identifier
            min_movement_distance: Minimum pixels a vehicle must move to be considered
            confirmation_frames: Number of frames to confirm wrong-way behavior
            min_confidence: Minimum confidence for YOLO detections
            min_frames_before_check: Number of frames to track before checking direction
        """
        if isinstance(expected_directions, dict):
            self.expected_direction = expected_directions.get(camera_id, "RIGHT")
        elif expected_directions is None:
            self.expected_direction = DEFAULT_EXPECTED_DIRECTIONS.get(camera_id, "RIGHT")
        else:
            self.expected_direction = expected_directions
        self.camera_id = camera_id
        self.min_movement_distance = min_movement_distance
        self.confirmation_frames = confirmation_frames
        self.min_confidence = min_confidence
        self.min_frames_before_check = min_frames_before_check
        
        # Tracking state per tracking ID
        self.vehicle_positions = defaultdict(list)  # track_id -> [(x, y), ...]
        self.vehicle_first_position = {}  # track_id -> (x, y) first detected
        self.vehicle_first_frame = {}  # track_id -> frame count when first detected
        self.vehicle_wrongway_confirmation = defaultdict(int)  # track_id -> frame count of wrong-way confirmation
        self.vehicle_violations = {}  # track_id -> violation dict (once confirmed)
        self.active_tracks = set()  # Currently active tracking IDs
        
        # Model will be set when integrating with video processing
        self.model = None
        self.tracker_type = "bytetrack"
        self._frame_index = 0
    
    def set_model(self, model):
        """Set the YOLO model instance."""
        self.model = model
    
    def set_camera_id(self, camera_id):
        """Set the camera identifier."""
        self.camera_id = camera_id
    
    def set_expected_direction(self, direction, camera_id=None):
        """Set the expected traffic direction for this camera."""
        self.expected_direction = direction
        if camera_id is not None:
            self.camera_id = camera_id
    
    def set_expected_directions(self, directions_dict):
        """Set configurable road directions for multiple camera zones."""
        self.expected_directions = directions_dict
        # Set the current camera's expected direction if present
        if self.camera_id in directions_dict:
            self.expected_direction = directions_dict[self.camera_id]
    
    def calculate_movement_direction(self, prev_center, curr_center):
        """
        Calculate movement direction between two center points.
        
        Args:
            prev_center: (x, y) previous position
            curr_center: (x, y) current position
            
        Returns:
            One of: LEFT, RIGHT, UP, DOWN, or None if movement is too slight
        """
        prev_x, prev_y = prev_center
        curr_x, curr_y = curr_center
        
        delta_x = curr_x - prev_x
        delta_y = curr_y - prev_y
        
        # Determine primary direction based on largest delta
        abs_delta_x = abs(delta_x)
        abs_delta_y = abs(delta_y)
        
        # Threshold: require at least 15 pixels change to register direction
        direction_threshold = 15
        
        if abs_delta_x > direction_threshold and abs_delta_x >= abs_delta_y:
            # Horizontal movement is primary
            if delta_x > 0:
                return DIRECTION_RIGHT
            else:
                return DIRECTION_LEFT
        elif abs_delta_y > direction_threshold:
            # Vertical movement is primary
            if delta_y > 0:
                return DIRECTION_DOWN
            else:
                return DIRECTION_UP
        
        return None
    
    def is_stationary(self, center, position_history, threshold=20):
        """
        Check if a vehicle is stationary (minimal movement).
        
        Args:
            center: Current (x, y) center position
            position_history: List of previous center positions
            threshold: Maximum pixels to consider as stationary
            
        Returns:
            True if vehicle is considered stationary
        """
        if len(position_history) < 2:
            return False
        
        # Check movement from first to last position in history
        start_center = position_history[0]
        end_center = position_history[-1]
        
        distance = np.sqrt((center[0] - start_center[0])**2 + (center[1] - start_center[1])**2)
        
        # Also check recent movement
        if len(position_history) >= 3:
            recent_start = position_history[-3]
            recent_end = center
            recent_distance = np.sqrt((recent_end[0] - recent_start[0])**2 + (recent_end[1] - recent_start[1])**2)
            if recent_distance < threshold:
                return True
        
        return distance < threshold
    
    def detect(self, frame, model=None, conf=None):
        """
        Detect vehicles in a frame and track them.
        
        Args:
            frame: numpy array representing the video frame
            model: YOLO model instance (uses self.model if None)
            conf: Confidence threshold (uses self.min_confidence if None)
            
        Returns:
            List of vehicle dicts with track_id, class_name, box, confidence, center
        """
        if model is not None:
            self.model = model
        
        if self.model is None:
            raise RuntimeError("YOLO model not set. Call set_model() first.")
        
        conf = conf if conf is not None else self.min_confidence

        self._frame_index += 1

        # Run YOLO detection with tracking
        detection_classes = list(TRACKED_VEHICLE_CLASSES.keys())
        results = self.model.track(
            frame,
            persist=True,
            tracker="bytetrack.yaml",
            classes=detection_classes,
            conf=conf,
            verbose=False
        )
        
        vehicles = []
        
        if results[0].boxes is not None and len(results[0].boxes) > 0:
            boxes = results[0].boxes.xyxy.cpu().numpy().astype(int)
            ids = results[0].boxes.id.cpu().numpy().astype(int) if results[0].boxes.id is not None else None
            cls_values = results[0].boxes.cls.cpu().numpy().astype(int)
            conf_values = results[0].boxes.conf.cpu().numpy()
            
            for i, (box, track_id, cls_id, conf_val) in enumerate(zip(boxes, ids, cls_values, conf_values)):
                if track_id is None:
                    continue
                
                class_name = TRACKED_VEHICLE_CLASSES.get(cls_id, "unknown")
                x1, y1, x2, y2 = box
                
                # Calculate center point
                center_x = (x1 + x2) / 2
                center_y = (y1 + y2) / 2
                center = (center_x, center_y)
                
                # Store position history
                if track_id not in self.vehicle_positions:
                    self.vehicle_positions[track_id] = []
                self.vehicle_positions[track_id].append(center)
                
                # Keep only recent positions (last N frames)
                if len(self.vehicle_positions[track_id]) > self.confirmation_frames + 2:
                    self.vehicle_positions[track_id] = self.vehicle_positions[track_id][-self.confirmation_frames - 2:]
                
                # Store first position for direction calculation
                if track_id not in self.vehicle_first_position:
                    self.vehicle_first_position[track_id] = center
                    self.vehicle_first_frame[track_id] = self._frame_index
                
                # Update frame count
                if track_id in self.vehicle_first_frame:
                    # We can't easily track frame count here, but we use position history
                    pass
                
                self.active_tracks.add(track_id)
                
                vehicle_info = {
                    "track_id": int(track_id),
                    "class_name": class_name,
                    "box": box.tolist(),
                    "confidence": float(conf_val),
                    "center": center,
                    "is_wrong_way": False,
                    "detected_direction": None,
                    "expected_direction": self.expected_direction,
                }
                
                vehicles.append(vehicle_info)
        
        return vehicles
    
    def analyze_direction(self, vehicles):
        """
        Analyze movement direction for detected vehicles and identify wrong-way vehicles.
        
        Args:
            vehicles: List of vehicle dicts from detect()
            
        Returns:
            Updated vehicles list with direction analysis, plus summary stats
        """
        summary = {
            "total_vehicles": len(vehicles),
            "wrong_way_vehicles": [],
            "correct_direction_vehicles": [],
            "stationary_vehicles": [],
        }
        
        for vehicle in vehicles:
            track_id = vehicle["track_id"]
            class_name = vehicle["class_name"]
            center = vehicle["center"]
            confidence = vehicle["confidence"]
            box = vehicle["box"]
            
            positions = self.vehicle_positions.get(track_id, [])
            
            # Check if vehicle is stationary
            if len(positions) < 2:
                summary["stationary_vehicles"].append(vehicle)
                vehicle["detected_direction"] = None
                vehicle["is_wrong_way"] = False
                continue
            
            # Frames since first detection of this track
            first_frame = self.vehicle_first_frame.get(track_id, self._frame_index)
            frames_since_first = self._frame_index - first_frame + 1

            # Check if vehicle has moved enough to analyze direction
            if frames_since_first < self.min_frames_before_check:
                # Not enough data yet, mark direction as undetermined
                vehicle["detected_direction"] = "UNDETERMINED"
                vehicle["is_wrong_way"] = False
                summary["correct_direction_vehicles"].append(vehicle)
                continue
            
            # Check if vehicle is stationary
            if self.is_stationary(center, positions):
                summary["stationary_vehicles"].append(vehicle)
                vehicle["detected_direction"] = "STATIONARY"
                vehicle["is_wrong_way"] = False
                continue
            
            # Calculate movement direction from first to current position
            first_center = self.vehicle_first_position.get(track_id, center)
            detected_direction = self.calculate_movement_direction(first_center, center)
            vehicle["detected_direction"] = detected_direction
            
            if detected_direction is None:
                # Fallback: use last two positions
                if len(positions) >= 2:
                    last_center = positions[-1]
                    prev_center = positions[-2]
                    detected_direction = self.calculate_movement_direction(prev_center, last_center)
                    vehicle["detected_direction"] = detected_direction
                else:
                    summary["correct_direction_vehicles"].append(vehicle)
                    continue
            
            # Determine if this is a wrong-way vehicle
            expected = vehicle["expected_direction"]
            is_wrong_way = detected_direction != expected and detected_direction is not None
            
            vehicle["is_wrong_way"] = is_wrong_way
            vehicle["expected_direction"] = expected
            
            if is_wrong_way:
                # Increment wrong-way confirmation counter
                self.vehicle_wrongway_confirmation[track_id] += 1
                
                # Check if we have enough confirmation frames
                if self.vehicle_wrongway_confirmation[track_id] >= self.confirmation_frames:
                    # Confirm wrong-way violation - avoid duplicates
                    if track_id not in self.vehicle_violations:
                        self.vehicle_violations[track_id] = self._create_violation_vehicle(vehicle)
                        summary["wrong_way_vehicles"].append(vehicle)
                    # Keep in wrong-way list for this frame only once
                else:
                    summary["wrong_way_vehicles"].append(vehicle)
            else:
                # Reset confirmation counter if direction changes or vehicle moves correctly
                self.vehicle_wrongway_confirmation[track_id] = 0
                summary["correct_direction_vehicles"].append(vehicle)
        
        return vehicles, summary
    
    def detect_and_analyze(self, frame, vehicles=None, model=None, conf=None):
        """Run detection + direction analysis in one call.

        Returns (vehicles, summary). Uses self.model unless model is given.
        """
        if model is not None:
            self.set_model(model)
        if vehicles is None:
            vehicles = self.detect(frame, model=model, conf=conf)
        # detect() already populates vehicle_positions; ensure model set
        if self.model is None and model is not None:
            self.set_model(model)
        if vehicles is None:
            vehicles = []
        vehicles, summary = self.analyze_direction(vehicles)
        return vehicles, summary

    def _create_violation_vehicle(self, vehicle):
        """Create a violation record for a confirmed wrong-way vehicle."""
        return {
            "track_id": vehicle["track_id"],
            "vehicle_type": vehicle["class_name"],
            "confidence": vehicle["confidence"],
            "detected_direction": vehicle["detected_direction"],
            "expected_direction": vehicle["expected_direction"],
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "evidence_image_path": None,  # Will be set when saving evidence
        }
    
    def save_evidence_image(self, frame, track_id, vehicle_box=None, output_dir="results/violations"):
        """
        Save an annotated evidence image for a wrong-way vehicle detection.
        
        Args:
            frame: The video frame containing the vehicle
            track_id: The tracking ID of the wrong-way vehicle
            output_dir: Directory to save evidence images
            
        Returns:
            Path to the saved evidence image, or None if failed
        """
        try:
            os.makedirs(output_dir, exist_ok=True)
            
            # Create annotated frame with RED bounding box and WRONG WAY label
            annotated = frame.copy()
            
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            filename = f"wrong_way_{self.camera_id}_tid{track_id}_{timestamp}.jpg"
            filepath = os.path.join(output_dir, filename)

            if vehicle_box is not None:
                x1, y1, x2, y2 = [int(v) for v in vehicle_box]
                cv2.rectangle(annotated, (x1, y1), (x2, y2), (0, 0, 255), 3)
                cv2.putText(annotated, "WRONG WAY", (x1, max(15, y1 - 8)),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 255), 2, cv2.LINE_AA)

            # Add labels
            label = f"WRONG WAY - Track ID: {track_id} - {self.camera_id}"
            cv2.putText(annotated, label, (15, 35), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 255), 2)
            
            label2 = f"Expected: {self.expected_direction} | Detected: WRONG WAY"
            cv2.putText(annotated, label2, (15, 70), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 255), 1)
            
            cv2.imwrite(filepath, annotated)
            return filepath
            
        except Exception as e:
            print(f"Error saving evidence image: {e}")
            return None
    
    def check_duplicate_violation(self, track_id):
        """
        Check if a violation record already exists for this tracking ID.
        
        Args:
            track_id: The tracking ID to check
            
        Returns:
            True if a duplicate violation exists, False otherwise
        """
        # Check in-memory violations
        if track_id in self.vehicle_violations:
            return True
        
        # Check persistent database (will be checked by backend)
        return False
    
    def get_wrong_way_violations(self):
        """Get all confirmed wrong-way violations tracking state."""
        return dict(self.vehicle_violations)


# Convenience function for standalone usage
def analyze_frame_for_wrong_way(frame, model, expected_direction="RIGHT", 
                                 camera_id="cam_0", min_confidence=0.3):
    """
    Quick analysis of a single frame for wrong-way vehicles.
    
    Args:
        frame: numpy array video frame
        model: YOLO model instance
        expected_direction: Expected traffic direction (LEFT/RIGHT/UP/DOWN)
        camera_id: Camera identifier
        min_confidence: Minimum YOLO confidence threshold
        
    Returns:
        dict with detection results and wrong-way identifications
    """
    detector = WrongWayDetector(
        expected_directions={camera_id: expected_direction},
        camera_id=camera_id,
        min_confidence=min_confidence,
    )
    detector.set_model(model)
    
    # Detect vehicles
    vehicles = detector.detect(frame)
    
    # Analyze directions
    vehicles, summary = detector.analyze_direction(vehicles)
    
    return {
        "detected_vehicles": vehicles,
        "summary": summary,
        "detector": detector,
    }