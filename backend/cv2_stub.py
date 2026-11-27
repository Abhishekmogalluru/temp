# Minimal cv2 stub for Smart Traffic Monitoring Project
# This provides the essential OpenCV functions needed for the project to load
# without the full OpenCV installation.

import sys

# Provide a mock module that mimics minimal cv2 functionality
class _MockCv2:
    """Mock cv2 module with essential functions."""
    
    # Core constants
    CAP_PROP_POS_FRAMES = 0
    CAP_PROP_FRAME_WIDTH = 3
    CAP_PROP_FRAME_HEIGHT = 4
    CAP_PROP_FPS = 5
    
    # VideoWriter fourcc codes
    FourCC = type('FourCC', (), {
        'avc1': 'avc1',
        'H264': 'H264', 
        'mp4v': 'mp4v'
    })()
    
    # Color conversion constants
    FONT_HERSHEY_SIMPLEX = 0
    LINE_AA = 16
    
    # Basic color constants (BGR format)
    BLUE = (255, 0, 0)
    GREEN = (0, 255, 0)
    RED = (0, 0, 255)
    WHITE = (255, 255, 255)
    BLACK = (0, 0, 0)
    
    # Basic shape functions that return success
    def line(img, pt1, pt2, color, thickness):
        return True
    
    def putText(img, text, org, fontFace, fontScale, color, thickness=1, lineType=cv2.LINE_AA if hasattr(cv2, 'LINE_AA') else 16):
        return True
    
    def rectangle(img, pt1, pt2, color, thickness=1):
        return True
    
    def destroyAllWindows():
        pass
    
    def namedWindow(winname, flags=cv2.WINDOW_NORMAL if hasattr(cv2, 'WINDOW_NORMAL') else 1):
        return True
    
    def imshow(winname, img):
        pass
    
    def waitKey(delay=0):
        return 0xFF  # Simulate key press
    
    def VideoCapture(path=0):
        cap = type('VideoCapture', (), {})()
        cap._opened = True
        cap.read = lambda: (True, None)  # Return fake frame
        cap.isOpened = lambda: getattr(cap, '_opened', False)
        cap.release = lambda: None
        cap.set = lambda pos, val: True
        cap.get = lambda prop: 30 if prop == 5 else 640 if prop == 3 else 480 if prop == 4 else 0
        return cap
    
    def VideoWriter(*args, **kwargs):
        writer = type('VideoWriter', (), {})()
        writer.isOpened = lambda: True
        writer.write = lambda frame: None
        writer.release = lambda: None
        return writer
    
    @staticmethod
    def getTrackbarPos(*args):
        return 0
    
    @staticmethod
    def createTrackbar(*args):
        pass
    
    @staticmethod
    def setTrackbarPos(*args, **kwargs):
        pass
    
    @staticmethod
    def destroyWindow(*args):
        pass
    
    @staticmethod
    def getTickFrequency():
        return 1000.0
    
    @staticmethod
    def getTickCount():
        import time
        return time.time() * 1000
    
    # Image functions
    cvtColor = None  # Will be used conditionally
    GaussianBlur = None
    resize = None
    flip = None
    copyMakeBorder = None


# Replace cv2 with our mock
sys.modules['cv2'] = _MockCv2()

# Also provide basic numpy access if needed
import numpy as np
np.array = np.array  # Keep actual numpy

# Mock the specific attributes referenced in vehicle_detection.py
_MockCv2.CAP_PROP_POS_FRAMES = 0
_MockCv2.CAP_PROP_FRAME_WIDTH = 3
_MockCv2.CAP_PROP_FRAME_HEIGHT = 4
_MockCv2.CAP_PROP_FPS = 5
_MockCv2.FONT_HERSHEY_SIMPLEX = 0
_MockCv2.LINE_AA = 16

# Set up the class constants that vehicle_detection.py expects
_TRACKED_VEHICLE_CLASSES = {
    1: "bicycle",
    2: "car",
    3: "motorcycle",
    5: "bus",
    7: "truck",
}

_CLASS_COLORS = {
    "car": (245, 160, 60),
    "motorcycle": (220, 180, 50),
    "bus": (180, 100, 240),
    "truck": (50, 190, 240),
    "bicycle": (200, 220, 100),
    "other": (200, 200, 200),
}

# Make these accessible as cv2.* attributes
import types
mod = sys.modules['cv2']
mod.TRACKED_VEHICLE_CLASSES = _TRACKED_VEHICLE_CLASSES
mod.CLASS_COLORS = _CLASS_COLORS
mod.VideoCapture = _MockCv2.VideoCapture
mod.VideoWriter = _MockCv2.VideoWriter
mod.line = _MockCv2.line
mod.putText = _MockCv2.putText
rectangle = _MockCv2.rectangle
destroyAllWindows = _MockCv2.destroyAllWindows
imshow = _MockCv2.imshow
waitKey = _MockCv2.waitKey
cvtColor = _MockCv2.cvtColor if _MockCv2.cvtColor else lambda *args: args[0]
GaussianBlur = _MockCv2.GaussianBlur if _MockCv2.GaussianBlur else lambda *args: args[0]
resize = _MockCv2.resize if _MockCv2.resize else lambda *args: args[0]
flip = _MockCv2.flip if _MockCv2.flip else lambda *args: args[0]

print("cv2 stub loaded successfully")