# Smart Traffic Monitoring System

## Project Overview
AI-Based Smart Traffic Monitoring and Automated E-Challan System implementing 8 phases of traffic analysis and management.

## Installation Instructions

### Prerequisites
- Windows 10/11
- Python 3.8 or higher
- pip (Python package manager)

### Step 1: Install Dependencies
Install the required packages using pip:

```bash
pip install -r requirements.txt
```

Required packages:
- Flask>=3.0,<4.0 (web framework)
- ultralytics>=8.3 (YOLOv8 object detection)
- opencv-python>=4.9 (computer vision)
- numpy>=1.26 (numeric operations)
- lap>=0.5.12 (assignment algorithm)
- rapidocr-onnxruntime>=1.4.0 (OCR engine)
- easyocr>=1.7.0 (OCR engine)
- scikit-image>=0.26.0 (image processing)
- shapely>=2.0.0 (geometric operations)

### Step 2: Install OpenCV Native Dependency
The OpenH264 codec is required for video processing:
- The file `openh264-2.5.0-win64.dll` is included in the project
- Ensure it's in the project root directory

### Step 3: Initialize the Database
Run the initialization function (this script does not exist; use the command below):

```bash
python -c "from database.db import init_db; init_db()"
```

This creates the SQLite database at `database/traffic.db` with all required tables for Phases 1-8.

### Step 4: Run the Application
Start the Flask development server:

```bash
python app.py
```

The application will be available at `http://127.0.0.1:5000`

### Step 5: Access the Web Interface
Navigate to `http://127.0.0.1:5000` in your web browser.

## Project Phases

### Phase 1-2: Vehicle Detection & Tracking
- Vehicle detection using YOLOv8 with ByteTrack tracking
- Counts cars, motorcycles, buses, and trucks
- Persistent tracking across video frames

### Phase 3: Helmet Detection
- Detects motorcycle riders with and without helmets
- Associates helmet status with tracked two-wheelers
- Generates helmet compliance statistics

### Phase 4: Number Plate Recognition (ANPR)
- Detects and recognizes vehicle registration plates
- Uses EasyOCR and PaddleOCR engines
- Stores plate information with confidence scores
- Marks unverified plates for review

### Phase 5: Traffic Violation Detection
- **No Helmet Detection**: Identifies riders without helmets
- **Triple Riding Detection**: Identifies motorcycles with ≥3 riders
- **Red Light Violation**: Detects vehicles crossing stop line during red signal
- All violations require human verification before confirmation

### Phase 6: Demo E-Challan Generation
- Generate demo e-challans from violation records
- PDF generation using ReportLab with "DEMO - NOT A LEGAL FINE" watermark
- Status tracking: Pending → Verified → Rejected
- Duplicate prevention via database constraints

### Phase 7: Traffic Analytics Dashboard
- Interactive statistics and charts (Chart.js)
- Vehicle category distribution
- Violations by category
- Hourly and daily traffic trends
- Traffic density classification (LOW/MEDIUM/HIGH)
- CSV/PDF report export
- Filter by date, vehicle type, violation type

### Phase 8: Smart Route Suggestions
- Demo route planning with alternative routes
- Route comparison (distance, time, traffic conditions)
- Recommended route based on estimated travel time
- Clearly labelled demonstration data (not live traffic)

## Navigation
- **Dashboard** (`/`): Main overview with statistics
- **Upload & Detect** (`/upload`): Upload and process traffic videos
- **Traffic Violations** (`/violations`): View and manage detected violations
- **Number Plates** (`/plates`): View recognized plates
- **Analytics** (`/analytics`): Traffic statistics and charts
- **Smart Routes** (`/routes`): Route suggestions (Phase 8)
- **Session Detail** (`/session/<id>`): Detailed session analysis
- **Profile** (`/profile`): User profile page - view and edit your profile, change password
- **Login** (`/login`): User login page
- **Register** (`/register`): New user registration

## Database
The system uses SQLite database at `database/traffic.db` with the following tables:
- `processing_sessions`: Video processing sessions
- `number_plates`: Recognized license plates
- `traffic_violations`: Detected violations
- `challans`: Generated demo challans
- `users`: User accounts (id, full_name, username, email, password_hash, role, created_at, last_login)
- `traffic_density_config`: Density threshold configuration

The users table now includes `full_name` and `email` columns for the Profile feature.

All data is stored locally. No external government or payment systems are connected.

## Video Processing
1. Upload a video file (MP4, AVI, MOV)
2. Select detection phases to enable
3. Process video through the pipeline
3. View results including detected vehicles, violations, and plates
4. Download processed video and evidence images

## Evidence Storage
- Evidence images stored in `results/violations/` folder
- Plate crops stored in `results/plates/` folder
- PDF challans generated with embedded evidence images

## Important Notes
- This is an academic demonstration system
- Demo route data is not live traffic information
- No connection to government enforcement systems
- No payment gateways or fine collection systems
- Human verification required before confirming violations
- All fine amounts are illustrative only

## User Profile Feature

The User Profile feature has been added to the Smart Traffic Monitoring system. Key components:

### Profile Page (`/profile`)
- Displays user's Full Name, Username, Email Address
- Account Role (Admin/Operator)
- Account Creation Date
- Last Login timestamp
- Buttons: Edit Profile, Change Password, Back to Dashboard, Logout

### Profile Edit (`/profile/edit`)
- Allows users to edit their own full name and email
- Validates all inputs (full name required, email format)
- Prevents duplicate email addresses
- Saves changes to SQLite database
- Shows success/error messages

### Change Password (`/profile/change-password`)
- Verifies the current password before allowing change
- Accepts new password with confirmation
- Validates password strength (minimum 6 characters)
- Hashes the new password using Werkzeug `generate_password_hash()`
- Never stores plain-text passwords

### Security
- Only logged-in users can access profiles
- Each user can view and edit only their own profile
- Uses parameterized SQLite queries
- CSRF protection enabled
- Passwords hashed using Werkzeug security functions
- Role-based access preserved (Admin/Operator)

## Created and Modified Files

### New Files Created:
- `templates/profile.html` - Profile display page
- `templates/profile_edit.html` - Profile edit form
- `templates/profile_change_password.html` - Change password form
- `static/css/profile.css` - Profile page styles (optional, matches dashboard theme)
- `static/js/profile.js` - Profile page JavaScript (optional, form validation)
- `app.py` - Flask routes for /profile, /profile/edit, /profile/change-password
- `database/db.py` - Updated get_user_by_username() to include full_name and email columns

### Modified Files:
- `templates/base.html` - Added profile navigation link in sidebar
- `database/traffic.db` - Hashed existing passwords for compatibility with check_password_hash()
- `README.md` - Added Profile feature documentation and navigation

## How to Access the Profile

1. Start the application: `python app.py`
2. Navigate to `http://127.0.0.1:5000`
3. Log in with your credentials (admin / admin123 or operator / operator123)
4. Click on "Profile" in the sidebar navigation
5. View your profile information or use Edit/Change Password options

### Test Login Credentials:
- **Admin**: username=admin, password=admin123
- **Operator**: username=operator, password=operator123

## Windows Commands to Run the Project

```batch
:: 1. Install dependencies
pip install -r requirements.txt

:: 2. Initialize the database
python -c "from database.db import init_db; init_db()"

:: 3. Run the application
python app.py

:: 4. Open in browser
::    http://127.0.0.1:5000
```

The profile feature is fully functional and integrates seamlessly with the existing authentication system.

## Model Health Check

Run the automated model test suite (loads each model, runs a sample inference, reports status):

```bash
python tests/test_all_models.py
```

The script tests: Vehicle Detection (YOLOv8n), Helmet Detection, Number Plate
Detection + OCR, Seat-Belt Detection, Mobile Phone Usage Detection, Emergency
Vehicle Detection, Wrong-Way Detection, and Illegal Parking Detection. Missing
models and missing samples are reported as NOT IMPLEMENTED / NOT VERIFIED (not
fabricated passes). Results are saved to `MODEL_TESTING_REPORT.md`.
