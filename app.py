import os
from pathlib import Path
from datetime import datetime, timedelta

from flask import Flask, render_template, request, redirect, url_for, flash, send_from_directory, send_file, session
from werkzeug.utils import secure_filename
from werkzeug.security import generate_password_hash, check_password_hash

from database.db import (
    init_db,
    get_dashboard_stats,
    get_user_by_username,
    get_all_users,
    create_user,
    update_last_login,
    validate_password_strength,
    is_account_active,
    get_recent_sessions,
    save_session,
    get_all_plates,
    get_traffic_violations,
    get_violation_counts_by_category,
    update_violation_status,
    get_processing_sessions,
    get_vehicle_category_counts,
    get_violation_category_counts,
    get_hourly_traffic_data,
    get_daily_traffic_data,
    get_traffic_density,
    get_session_traffic_density,
    export_analytics_csv,
    export_violations_csv,
    get_all_users as get_all_users_db,
)

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "change-this-development-secret")

import warnings
warnings.warn("SECRET_KEY not set. Set it via environment variable for production deployment." if os.environ.get("SECRET_KEY") is None else "", UserWarning)

# Authentication decorators
from functools import wraps

def login_required(f):
    """Decorator to require login."""
    @wraps(f)
    def wrapped_function(*args, **kwargs):
        if "username" not in session:
            flash("Please log in to access this page.", "error")
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return wrapped_function

def role_required(allowed_roles):
    """Decorator to restrict access based on user role."""
    def decorator(f):
        @wraps(f)
        def wrapped_function(*args, **kwargs):
            user_role = session.get("role", "guest")
            if user_role not in allowed_roles:
                flash("Unauthorized access. Please log in as an administrator or monitoring operator.", "error")
                return redirect(url_for("login"))
            return f(*args, **kwargs)
        return wrapped_function
    return decorator

@app.route("/")
@login_required
def dashboard():
    """AI Traffic Analyzer - main landing page."""
    return render_template("analyzer.html")


@app.route("/system-dashboard")
@login_required
def system_dashboard():
    """Legacy monitoring statistics dashboard."""
    from database.db import get_dashboard_stats
    stats = get_dashboard_stats()
    return render_template("dashboard.html", stats=stats)

@app.route("/login", methods=["GET", "POST"])
def login():
    """Login page."""
    if "username" in session:
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        username = request.form.get("username", "")
        password = request.form.get("password", "")
        user = get_user_by_username(username)
        if user and check_password_hash(user["password_hash"], password):
            session["username"] = username
            session["role"] = user["role"]
            session["logged_in"] = True
            flash(f"Welcome, {user['full_name']}!", "success")
            return redirect(url_for("dashboard"))
        else:
            flash("Invalid username or password.", "error")
    return render_template("login.html", error="")

@app.route("/logout", methods=["GET", "POST"])
def logout():
    """Logout page."""
    session.pop("username", None)
    session.pop("role", None)
    session.pop("logged_in", None)
    flash("You have been logged out.", "success")
    return redirect(url_for("dashboard"))

@app.route("/register", methods=["GET", "POST"])
def register():
    """Registration page."""
    if request.method == "POST":
        full_name = request.form.get("full_name", "")
        username = request.form.get("username", "")
        email = request.form.get("email", "")
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")
        
        # Validate all fields
        if not full_name or not username or not email or not password:
            flash("All fields are required.", "error")
            return render_template("register.html")
        
        # Validate password strength
        errors = validate_password_strength(password)
        if errors:
            for error in errors:
                flash(error, "error")
            return render_template("register.html")
        
        # Check if passwords match
        if password != confirm_password:
            flash("Passwords do not match.", "error")
            return render_template("register.html")
        
        # Check if username already exists
        existing = get_user_by_username(username)
        if existing:
            flash("Username already exists.", "error")
            return render_template("register.html")
        
        # Create user
        success, error = create_user(full_name, username, email, generate_password_hash(password), role="monitor")
        if success:
            flash("Registration successful! You can now log in.", "success")
            return redirect(url_for("login"))
        else:
            flash(error or "Registration failed.", "error")
    
    return render_template("register.html")

@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    """Forgot password page."""
    if request.method == "POST":
        username = request.form.get("username", "")
        user = get_user_by_username(username)
        if user:
            flash("Password reset link has been sent to your email.", "info")
            flash("Contact administrator for password reset.", "info")
        else:
            flash("Username not found.", "error")
    return render_template("forgot_password.html")

@app.route("/profile")
@login_required
def profile():
    """Profile page."""
    from database.db import get_user_by_username
    user = get_user_by_username(session["username"])
    if not user:
        flash("User not found.", "error")
        return redirect(url_for("dashboard"))
    return render_template("profile.html", user=user)

@app.route("/profile/edit", methods=["GET", "POST"])
@login_required
def profile_edit():
    """Profile edit page."""
    from database.db import get_user_by_username
    user = get_user_by_username(session["username"])
    if request.method == "POST":
        new_full_name = request.form.get("full_name", "").strip()
        new_email = request.form.get("email", "").strip()
        
        # Validate inputs
        if not new_full_name:
            flash("Full name is required.", "error")
            return render_template("profile_edit.html", user=user, error="Full name is required.")
        
        # Check for duplicate email (excluding current user)
        existing = get_user_by_username(new_email)
        if existing and existing.username != session["username"]:
            flash("Email already taken.", "error")
            return render_template("profile_edit.html", user=user, error="Email already taken.")
        
        # Save changes to database
        import sqlite3
        from pathlib import Path
        DB_PATH = Path(__file__).resolve().parent / "database" / "traffic.db"
        conn = sqlite3.connect(str(DB_PATH))
        try:
            cursor = conn.execute(
                "UPDATE users SET full_name = ?, email = ? WHERE username = ?",
                (new_full_name, new_email, session["username"])
            )
            conn.commit()
            flash("Profile updated successfully.", "success")
        except Exception as e:
            flash(f"Database error: {e}", "error")
        finally:
            conn.close()
    
    return render_template("profile_edit.html", user=user, error="")

@app.route("/profile/change-password", methods=["GET", "POST"])
@login_required
def profile_change_password():
    """Change password page."""
    from database.db import get_user_by_username
    user = get_user_by_username(session["username"])
    if request.method == "POST":
        current_password = request.form.get("current_password", "")
        new_password = request.form.get("new_password", "")
        confirm_password = request.form.get("confirm_password", "")
        
        # Verify current password
        if not user or not check_password_hash(user["password_hash"], current_password):
            flash("Current password is incorrect.", "error")
            return render_template("profile_change_password.html", user=user)
        
        # Validate new password
        if not new_password or new_password != confirm_password:
            flash("New passwords do not match or are empty.", "error")
            return render_template("profile_change_password.html", user=user)
        
        # Validate password strength
        errors = validate_password_strength(new_password)
        if errors:
            for error in errors:
                flash(error, "error")
            return render_template("profile_change_password.html", user=user)
        
        # Hash and save new password
        import sqlite3
        from pathlib import Path
        from werkzeug.security import generate_password_hash
        DB_PATH = Path(__file__).resolve().parent / "database" / "traffic.db"
        try:
            conn = sqlite3.connect(str(DB_PATH))
            cursor = conn.execute(
                "UPDATE users SET password_hash = ? WHERE username = ?",
                (generate_password_hash(new_password), session["username"])
            )
            conn.commit()
            flash("Password changed successfully.", "success")
        except Exception as e:
            flash(f"Database error: {e}", "error")
        finally:
            conn.close()
    
    return render_template("profile_change_password.html", user=user)

@app.route("/violations")
def traffic_violations():
    """Traffic violations page."""
    from database.db import get_violation_counts_by_category
    summary = get_violation_counts_by_category()
    return render_template("violations.html", summary=summary)

@app.route("/plates")
def number_plates():
    """Number plates page."""
    return render_template("plates.html")

@app.route("/upload", methods=["GET", "POST"])
def upload_video():
    """Upload video page."""
    return render_template("upload.html")

@app.route("/results/<path:filename>")
def result_file(filename):
    """Results page."""
    from flask import send_from_directory
    return send_from_directory("results", filename)

@app.route("/health")
def health():
    """Health check."""
    return {"status": "ok"}

@app.route("/analytics")
@login_required
def analytics():
    """Traffic analytics page with charts and filters."""
    import json
    from database.db import (get_dashboard_stats, get_processing_sessions,
                            get_vehicle_category_counts, get_violation_category_counts,
                            get_hourly_traffic_data, get_daily_traffic_data,
                            get_session_traffic_density)
    date_from = request.args.get("date_from") or None
    date_to = request.args.get("date_to") or None
    vehicle_cat = request.args.get("vehicle_cat", "ALL")
    violation_cat = request.args.get("violation_cat", "ALL")

    stats = get_dashboard_stats()
    sessions = get_processing_sessions(limit=50, violation_type=None if violation_cat == "ALL" else violation_cat,
                                      status=None, date_from=date_from, date_to=date_to)
    if vehicle_cat and vehicle_cat != "ALL":
        filtered = []
        for sess in sessions:
            counts = sess.get("counts", {}) if isinstance(sess.get("counts"), dict) else {}
            if int(counts.get(vehicle_cat, 0) or 0) > 0:
                filtered.append(sess)
        sessions = filtered

    density_info = None
    if sessions:
        level, desc = get_session_traffic_density(sessions[0]["id"])
        density_info = {"level": level, "description": desc,
                        "total_vehicles": sessions[0].get("total_vehicles", 0)}

    vehicle_counts = get_vehicle_category_counts()
    if vehicle_cat and vehicle_cat != "ALL":
        vehicle_counts = {k: (v if k == vehicle_cat else 0) for k, v in vehicle_counts.items()}

    violation_counts = get_violation_category_counts()
    try:
        from database.db import (get_parking_violation_counts, get_seatbelt_violation_counts,
                                 get_mobile_phone_violation_counts, get_wrong_way_violation_counts)
        for extra in (get_parking_violation_counts(), get_seatbelt_violation_counts(),
                      get_mobile_phone_violation_counts(), get_wrong_way_violation_counts()):
            for k, v in extra.items():
                if k == "Total":
                    continue
                violation_counts[k] = violation_counts.get(k, 0) + int(v or 0)
    except Exception:
        pass
    if violation_cat and violation_cat != "ALL":
        violation_counts = {k: (v if k == violation_cat else 0) for k, v in violation_counts.items()}

    vehicle_labels = list(vehicle_counts.keys())
    vehicle_data = [int(vehicle_counts[k]) for k in vehicle_labels]
    violation_labels = list(violation_counts.keys())
    violation_data = [int(violation_counts[k]) for k in violation_labels]

    hourly_data = get_hourly_traffic_data(date_from=date_from, date_to=date_to)
    daily_data = get_daily_traffic_data(date_from=date_from, date_to=date_to)

    return render_template(
        "analytics.html",
        stats=stats,
        density_info=density_info,
        sessions=sessions,
        date_from=date_from or "",
        date_to=date_to or "",
        vehicle_cat=vehicle_cat,
        violation_cat=violation_cat,
        vehicle_labels=vehicle_labels,
        vehicle_data=vehicle_data,
        violation_labels=violation_labels,
        violation_data=violation_data,
        hourly_data=hourly_data,
        daily_data=daily_data,
    )


@app.route("/analytics/export/pdf")
@login_required
def analytics_export_pdf():
    """Generate a downloadable PDF analytics report."""
    from database.db import (get_dashboard_stats, get_processing_sessions,
                            get_vehicle_category_counts, get_violation_category_counts,
                            get_daily_traffic_data)
    from reportlab.lib.pagesizes import letter
    from reportlab.lib import colors
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
    from reportlab.lib.styles import getSampleStyleSheet
    from io import BytesIO
    from flask import send_file

    date_from = request.args.get("date_from") or None
    date_to = request.args.get("date_to") or None

    stats = get_dashboard_stats()
    sessions = get_processing_sessions(limit=1000, date_from=date_from, date_to=date_to)
    vehicle_counts = get_vehicle_category_counts()
    violation_counts = get_violation_category_counts()
    daily_data = get_daily_traffic_data(date_from=date_from, date_to=date_to)

    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=letter)
    styles = getSampleStyleSheet()
    story = []
    story.append(Paragraph("Traffic Analytics Report", styles["Title"]))
    story.append(Paragraph("Date range: %s to %s" % (date_from or "all", date_to or "all"), styles["Normal"]))
    story.append(Spacer(1, 12))

    story.append(Paragraph("Vehicle Summary", styles["Heading2"]))
    vrows = [["Metric", "Count"]] + [[k.title(), str(v)] for k, v in vehicle_counts.items()]
    vrows.append(["Total vehicles", str(stats.get("vehicles", 0))])
    t = Table(vrows, hAlign="LEFT")
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.grey),
                           ("TEXTCOLOR", (0, 0), (-1, 0), colors.whitesmoke),
                           ("GRID", (0, 0), (-1, -1), 0.5, colors.grey)]))
    story.append(t)
    story.append(Spacer(1, 12))

    story.append(Paragraph("Violation Summary", styles["Heading2"]))
    vio_rows = [["Violation Type", "Count"]] + [[k, str(v)] for k, v in violation_counts.items()]
    t2 = Table(vio_rows, hAlign="LEFT")
    t2.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.grey),
                            ("TEXTCOLOR", (0, 0), (-1, 0), colors.whitesmoke),
                            ("GRID", (0, 0), (-1, -1), 0.5, colors.grey)]))
    story.append(t2)
    story.append(Spacer(1, 12))

    total_v = stats.get("vehicles", 0)
    level = "LOW" if total_v <= 30 else ("MEDIUM" if total_v <= 70 else "HIGH")
    desc = "Light traffic" if total_v <= 30 else ("Moderate traffic" if total_v <= 70 else "Heavy traffic")
    story.append(Paragraph("Traffic Density", styles["Heading2"]))
    story.append(Paragraph("Overall: %s - %s (%d vehicles)" % (level, desc, total_v), styles["Normal"]))
    story.append(Spacer(1, 12))

    story.append(Paragraph("Daily Traffic", styles["Heading2"]))
    drows = [["Date", "Sessions", "Vehicles"]] + [[d["date"], str(d["session_count"]), str(d["total_vehicles"])] for d in get_daily_traffic_data(date_from=date_from, date_to=date_to)]
    t3 = Table(drows, hAlign="LEFT")
    t3.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.grey),
                            ("TEXTCOLOR", (0, 0), (-1, 0), colors.whitesmoke),
                            ("GRID", (0, 0), (-1, -1), 0.5, colors.grey)]))
    story.append(t3)
    story.append(Spacer(1, 12))

    story.append(Paragraph("Sessions", styles["Heading2"]))
    story.append(Paragraph("Total completed sessions: %d" % len(sessions), styles["Normal"]))

    doc.build(story)
    buffer.seek(0)
    return send_file(buffer, mimetype="application/pdf",
                     as_attachment=True, download_name="traffic_analytics_report.pdf")

@app.route("/analytics/export/csv")
def analytics_export_csv():
    """Analytics CSV export."""
    from database.db import export_analytics_csv
    return export_analytics_csv()

@app.route("/analytics/export/violations-csv")
def violations_export_csv():
    """Violations CSV export."""
    from database.db import export_violations_csv
    return export_violations_csv()

@app.route("/session/<int:session_id>")
def session_detail(session_id):
    """Session detail."""
    from database.db import get_processing_sessions
    sessions = get_processing_sessions(limit=1, violation_type=None, status=None, date_from=None, date_to=None)
    return render_template("session_detail.html", sessions=sessions)

@app.route("/routes")
def smart_routes():
    """Smart routes page."""
    return render_template("smart_routes.html")

@app.route("/realtime-monitoring", methods=["GET", "POST"])
def realtime_monitoring():
    """Real-time monitoring page."""
    return render_template("realtime_monitoring.html")

@app.route("/start-monitoring", methods=["POST"])
def start_monitoring():
    """Start monitoring."""
    from database.db import init_db
    init_db()
    return {"status": "started"}

@app.route("/stop-monitoring", methods=["POST"])
def stop_monitoring():
    """Stop monitoring."""
    return {"status": "stopped"}

@app.route("/reset-stats", methods=["POST"])
def reset_stats():
    """Reset statistics."""
    return {"status": "reset"}

@app.route("/notifications")
def notifications():
    """Notifications page."""
    return render_template("notifications.html")

@app.route("/alert/<int:alert_id>/toggle", methods=["POST"])
def alert_toggle(alert_id):
    """Alert toggle."""
    from database.db import update_violation_status
    update_violation_status(alert_id, "Approved")
    return {"status": "approved"}

@app.route("/alerts/clear", methods=["POST"])
def alerts_clear():
    """Clear alerts."""
    return {"status": "cleared"}

@app.route("/wrong-way")
@login_required
def wrong_way_dashboard():
    """Wrong-Way Vehicle Detection Dashboard."""
    from database.db import get_dashboard_stats
    stats = get_dashboard_stats()
    return render_template("wrong_way.html", stats=stats)

# No-Entry zone configuration page for administrators.
@app.route("/no-entry")
@login_required
def no_entry_dashboard():
    """No-Entry Vehicle Detection Dashboard."""
    from database.db import get_dashboard_stats
    stats = get_dashboard_stats()
    from backend.vehicle_detection import get_no_entry_zones
    no_entry_zones = get_no_entry_zones()
    return render_template("no_entry_dashboard.html", stats=stats, no_entry_zones=no_entry_zones)


@app.route("/no-entry/configure", methods=["GET", "POST"])
@login_required
@role_required(["admin"])
def no_entry_configure():
    """No-Entry zone configuration page for administrators."""
    from flask import request, flash, redirect, url_for
    
    if request.method == "POST":
        zone_data = request.form.get("zone_data")
        try:
            import json
            zones = json.loads(zone_data) if zone_data else []
            from backend.vehicle_detection import set_no_entry_zone
            # Zones are set individually; here we just validate and store
            if isinstance(zones, list):
                for zone in zones:
                    if isinstance(zone, dict) and "zone_name" in zone and "polygon_points" in zone:
                        set_no_entry_zone(
                            zone_name=zone.get("zone_name", "zone"),
                            polygon_points=zone.get("polygon_points", ""),
                            permitted_direction=zone.get("permitted_direction", "exit"),
                            zone_name_en=zone.get("zone_name_en", "")
                        )
            flash("No-entry zone configuration updated successfully.", "success")
        except Exception as e:
            flash(f"Error updating no-entry zone configuration: {e}", "error")
        
        return redirect(url_for("no_entry_configure"))
    
    from backend.vehicle_detection import get_no_entry_zones
    no_entry_zones = get_no_entry_zones()
    return render_template("no_entry_configure.html", no_entry_zones=no_entry_zones)


@app.route("/no-entry/violations")
@login_required
def no_entry_violations():
    """No-entry violations history page."""
    from database.db import get_no_entry_violation_counts
    from backend.vehicle_detection import get_no_entry_zones
    import sqlite3
    
    # Get no-entry violations from database
    conn = sqlite3.connect('database/traffic.db')
    conn.row_factory = sqlite3.Row  # <-- ADD THIS LINE
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT * FROM no_entry_violations ORDER BY id DESC")
        violations = [dict(row) for row in cursor.fetchall()]
    except Exception as e:
        violations = []
    conn.close()
    
    # Get counts by status
    counts = get_no_entry_violation_counts()
    
    return render_template("no_entry_violations_history.html", 
                           violations=violations, 
                           counts=counts,
                           no_entry_zones=get_no_entry_zones())


@app.route("/no-entry-violation/<int:violation_id>/status", methods=["POST"])
@login_required
@role_required(["admin"])
def update_status(violation_id):
    """Update the review status of a no-entry violation."""
    from database.db import update_no_entry_violation_status
    status = request.form.get("status", "Pending Review")
    if status not in ("Pending Review", "Confirmed", "Dismissed"):
        return {"status": "error", "message": "Invalid review status."}, 400
    updated = update_no_entry_violation_status(violation_id, status, session.get("username"))
    if updated:
        return {"status": "approved", "message": f"No-entry violation #{violation_id} marked '{status}'."}
    return {"status": "error", "message": "Violation not found."}, 404


@app.route("/lane-violation")
@login_required
def lane_violation_dashboard():
    """Lane Violation Detection Dashboard."""
    from database.db import get_dashboard_stats
    stats = get_dashboard_stats()
    from backend.vehicle_detection import get_lane_config
    lane_config = get_lane_config()
    return render_template("lane_violation.html", stats=stats, lane_config=lane_config)


@app.route("/lane-violation/configure", methods=["GET", "POST"])
@login_required
@role_required(["admin"])
def lane_configure():
    """Lane configuration page for administrators."""
    from database.db import init_db, get_dashboard_stats, get_all_users
    from flask import request, flash, redirect, url_for
    
    if request.method == "POST":
        lane_data = request.form.get("lane_data")
        try:
            import json
            lanes = json.loads(lane_data) if lane_data else []
            from backend.vehicle_detection import set_lane_config
            set_lane_config(lanes)
            flash("Lane configuration updated successfully.", "success")
        except Exception as e:
            flash(f"Error updating lane configuration: {e}", "error")
        
        return redirect(url_for("lane_configure"))
    
    from backend.vehicle_detection import get_lane_config
    lane_config = get_lane_config()
    return render_template("lane_configure.html", lane_config=lane_config)


@app.route("/lane-violations")
@login_required
def lane_violations():
    """Lane violations history page."""
    from database.db import get_traffic_violations, get_violation_counts_by_category
    violations = get_traffic_violations(violation_type="Lane Violation")
    summary = get_violation_counts_by_category()
    # Add lane violation counts
    import sqlite3
    conn = sqlite3.connect('database/traffic.db')
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT violation_type, COUNT(*) as cnt FROM lane_violations GROUP BY violation_type")
        lane_cats = {row[0]: row[1] for row in cursor.fetchall()}
    except Exception as e:
        lane_cats = {}
    conn.close()
    summary["lane_violations"] = lane_cats
    return render_template("lane_violations_history.html", violations=violations, summary=summary)

@app.route("/emergency-vehicle-priority")
@login_required
def emergency_vehicle_priority():
    """Emergency Vehicle Priority Dashboard."""
    from database.db import get_all_emergency_vehicles
    from backend.emergency_detection import get_all_emergency_vehicles as get_ev_from_db
    
    emergency_vehicles = get_all_emergency_vehicles()
    
    ambulance_count = sum(1 for v in emergency_vehicles if v.get("vehicle_type") == "ambulance")
    fire_engine_count = sum(1 for v in emergency_vehicles if v.get("vehicle_type") == "fire_engine")
    police_count = sum(1 for v in emergency_vehicles if v.get("vehicle_type") == "police_car")
    total_ev = len(emergency_vehicles)
    
    priority_counts = {}
    for v in emergency_vehicles:
        pv = v.get("priority_status", "SIMULATED")
        priority_counts[pv] = priority_counts.get(pv, 0) + 1
    
    recent_alerts = emergency_vehicles[-5:] if emergency_vehicles else []
    
    return render_template(
        "emergency_vehicle_priority.html",
        emergency_vehicles=emergency_vehicles,
        total_emergency_vehicles=total_ev,
        ambulance_count=ambulance_count,
        fire_engine_count=fire_engine_count,
        police_count=police_count,
        priority_counts=priority_counts,
        recent_alerts=recent_alerts,
    )

# ---------------------------------------------------------------------------
# Phase 6: Illegal parking detection
# ---------------------------------------------------------------------------
@app.route("/illegal-parking")
@login_required
def illegal_parking_dashboard():
    """Illegal parking monitoring dashboard."""
    from database.db import (
        get_dashboard_stats, get_parking_zones, get_parking_violations,
        get_parking_violation_counts, get_parking_challans,
    )
    try:
        from backend.vehicle_detection import load_parking_zones
        load_parking_zones()
    except Exception as exc:
        flash(f"Parking module warning: {exc}", "error")

    zones = get_parking_zones()
    counts = get_parking_violation_counts()
    recent = get_parking_violations(limit=6)
    challans = get_parking_challans(limit=5)
    stats = get_dashboard_stats()
    return render_template(
        "illegal_parking_dashboard.html",
        zones=zones, counts=counts, recent=recent, challans=challans, stats=stats,
    )


@app.route("/illegal-parking/configure", methods=["GET", "POST"])
@login_required
@role_required(["admin"])
def illegal_parking_configure():
    """Create/delete parking-prohibited zones (administrator only)."""
    import json
    from database.db import (
        get_parking_zones, add_parking_zone, delete_parking_zone,
    )

    if request.method == "POST":
        action = request.form.get("action", "save")

        if action == "delete":
            try:
                delete_parking_zone(int(request.form.get("zone_id")))
                try:
                    from backend.vehicle_detection import load_parking_zones
                    load_parking_zones()
                except Exception:
                    pass
                flash("Parking zone deleted. Historical violations were preserved.", "success")
            except (TypeError, ValueError):
                flash("Invalid zone id.", "error")
            return redirect(url_for("illegal_parking_configure"))

        zone_name = (request.form.get("zone_name") or "").strip()
        zone_name_en = (request.form.get("zone_name_en") or "").strip()
        polygon_raw = (request.form.get("polygon_points") or "").strip()
        try:
            waiting_duration = int(request.form.get("waiting_duration") or 180)
        except ValueError:
            waiting_duration = 180

        if not zone_name:
            flash("Zone name is required.", "error")
            return redirect(url_for("illegal_parking_configure"))
        if waiting_duration < 1 or waiting_duration > 86400:
            flash("Waiting duration must be between 1 and 86400 seconds.", "error")
            return redirect(url_for("illegal_parking_configure"))

        # Validate the polygon instead of trusting free-form input.
        try:
            polygon = json.loads(polygon_raw)
            if not isinstance(polygon, list) or len(polygon) < 3:
                raise ValueError("polygon needs at least 3 points")
            for point in polygon:
                if not (isinstance(point, (list, tuple)) and len(point) == 2):
                    raise ValueError("each point needs [x, y]")
                float(point[0]); float(point[1])
        except (ValueError, TypeError):
            flash("Polygon must be JSON like [[100,200],[300,200],[300,400],[100,400]] "
                  "with at least 3 valid [x, y] points.", "error")
            return redirect(url_for("illegal_parking_configure"))

        add_parking_zone(zone_name, json.dumps(polygon), waiting_duration, zone_name_en)
        try:
            # Keep the in-memory detection configuration in sync immediately.
            from backend.vehicle_detection import set_parking_zone
            set_parking_zone(zone_name, json.dumps(polygon), waiting_duration, zone_name_en)
        except Exception:
            pass
        flash(f"Parking zone '{zone_name}' saved (minimum wait {waiting_duration}s).", "success")
        return redirect(url_for("illegal_parking_configure"))

    try:
        from backend.vehicle_detection import load_parking_zones
        load_parking_zones()
    except Exception:
        pass

    reference_frame = request.args.get("frame", "")
    if reference_frame:
        reference_frame = secure_filename(reference_frame)
        if not (Path(app.root_path) / "static" / "reference_frames" / reference_frame).exists():
            reference_frame = ""
    return render_template(
        "illegal_parking_configure.html",
        zones=get_parking_zones(),
        reference_frame=reference_frame,
    )


@app.route("/illegal-parking/reference-frame", methods=["POST"])
@login_required
@role_required(["admin"])
def illegal_parking_reference_frame():
    """Extract a reference frame from an uploaded image/video for zone drawing."""
    import cv2
    from werkzeug.utils import secure_filename as _secure

    upload = request.files.get("reference")
    if not upload or not upload.filename:
        flash("Choose an image or video to use as the reference frame.", "error")
        return redirect(url_for("illegal_parking_configure"))

    filename = _secure(upload.filename)
    suffix = Path(filename).suffix.lower()
    ref_dir = Path(app.root_path) / "static" / "reference_frames"
    ref_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    temp_path = ref_dir / f"_tmp_{stamp}{suffix}"
    upload.save(str(temp_path))

    frame = None
    if suffix in {".jpg", ".jpeg", ".png", ".bmp", ".webp"}:
        frame = cv2.imread(str(temp_path))
    else:
        cap = cv2.VideoCapture(str(temp_path))
        ok, first = cap.read()
        cap.release()
        frame = first if ok else None

    try:
        temp_path.unlink()
    except OSError:
        pass

    if frame is None:
        flash("Could not read a frame from that file. Try a different image or video.", "error")
        return redirect(url_for("illegal_parking_configure"))

    out_name = f"reference_{stamp}.jpg"
    cv2.imwrite(str(ref_dir / out_name), frame)
    flash("Reference frame loaded. Click on it to draw the restricted zone polygon.", "success")
    return redirect(url_for("illegal_parking_configure", frame=out_name))


@app.route("/illegal-parking/process", methods=["POST"])
@login_required
def illegal_parking_process():
    """Upload a video and run the Phase 6 parking analysis pipeline."""
    from database.db import save_session
    from backend.vehicle_detection import process_video, persist_parking_violations

    video = request.files.get("video")
    if not video or not video.filename:
        flash("Please choose a video file to analyze.", "error")
        return redirect(url_for("illegal_parking_dashboard"))

    filename = secure_filename(video.filename)
    uploads_dir = Path(app.root_path) / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    video_path = uploads_dir / f"{stamp}_{filename}"
    video.save(str(video_path))

    result_dir = Path(app.root_path) / "results"
    try:
        result = process_video(
            str(video_path),
            str(result_dir),
            enable_helmet_detection=request.form.get("helmet_detection") == "1",
            enable_plate_recognition=request.form.get("plate_recognition") == "1",
            enable_triple_riding=request.form.get("triple_riding") == "1",
            enable_red_light=request.form.get("red_light") == "1",
            enable_lane_detection=False,
            enable_no_entry_detection=False,
            enable_zebra_crossing_detection=False,
            enable_speed_detection=False,
            enable_parking_detection=True,
            persist_parking=False,
        )
    except Exception as exc:
        flash(f"Video processing failed: {exc}", "error")
        return redirect(url_for("illegal_parking_dashboard"))

    session_id = save_session(
        source_name=filename,
        total=result.get("total", 0),
        counts=result.get("counts", {}),
        output_name=result.get("output_name"),
        status="completed",
        message=result.get("message", ""),
        total_helmets=result.get("helmet_stats", {}).get("with_helmet", 0),
        total_violations=len(result.get("violations", [])),
        violations=result.get("violations", []),
        total_plates=result.get("plate_stats", {}).get("total_plates", 0),
        plates=result.get("plates", []),
    )

    parking = result.get("parking_violations", [])
    persisted = persist_parking_violations(parking, session_id=session_id)
    try:
        from database.db import persist_wrong_way_violations
        persist_wrong_way_violations(result.get("wrong_way_violations", []))
    except Exception:
        pass
    try:
        from database.db import persist_emergency_vehicles
        persist_emergency_vehicles(result.get("emergency_vehicles", []))
    except Exception:
        pass
    flash(
        f"Analysis complete. {len(persisted)} possible illegal parking violation(s) recorded "
        f"from {len(parking)} detection(s). These are unverified flags pending admin review.",
        "success",
    )
    return redirect(url_for("illegal_parking_history"))


@app.route("/illegal-parking/history")
@login_required
def illegal_parking_history():
    """Illegal parking violation history with evidence and review state."""
    from database.db import (
        get_parking_violations, get_parking_violation_counts,
        get_parking_zones, get_parking_challans,
    )
    status = request.args.get("status", "ALL")
    zone_id = request.args.get("zone", "ALL")
    violations = get_parking_violations(status=status, zone_id=zone_id, limit=200)
    return render_template(
        "illegal_parking_history.html",
        violations=violations,
        counts=get_parking_violation_counts(),
        zones=get_parking_zones(),
        challans=get_parking_challans(limit=200),
        current_status=status,
        current_zone=zone_id,
    )


@app.route("/illegal-parking/<int:violation_id>/review", methods=["POST"])
@login_required
@role_required(["admin"])
def illegal_parking_review(violation_id):
    """Approve or dismiss a possible illegal-parking violation."""
    from database.db import update_parking_violation_status
    status = request.form.get("status", "Pending Review")
    if status not in ("Pending Review", "Confirmed", "Dismissed"):
        flash("Invalid review status.", "error")
    else:
        update_parking_violation_status(violation_id, status, session.get("username"))
        flash(f"Parking violation #{violation_id} marked '{status}'.", "success")
    return redirect(request.referrer or url_for("illegal_parking_history"))


@app.route("/illegal-parking/<int:violation_id>/challan", methods=["POST"])
@login_required
@role_required(["admin"])
def illegal_parking_challan(violation_id):
    """Generate a SIMULATED challan for a confirmed parking violation."""
    from database.db import get_parking_violation, create_parking_challan
    violation = get_parking_violation(violation_id)
    if not violation:
        flash("Parking violation not found.", "error")
    elif violation.get("status") != "Confirmed":
        flash("Confirm the violation before generating a simulated challan.", "error")
    else:
        challan_no, error = create_parking_challan(violation_id)
        if error:
            flash(f"Could not create challan: {error}", "error")
        else:
            flash(
                f"Simulated challan {challan_no} created locally. "
                f"No external authority has been contacted.",
                "success",
            )
    return redirect(request.referrer or url_for("illegal_parking_history"))


# ---------------------------------------------------------------------------
# AI Traffic Analyzer - image & video analysis
# ---------------------------------------------------------------------------
@app.route("/uploads/<path:filename>")
@login_required
def upload_file(filename):
    """Serve an uploaded source file."""
    from flask import send_from_directory
    return send_from_directory("uploads", filename)


@app.route("/analyze/image", methods=["POST"])
@login_required
def analyze_image():
    """Analyze a single uploaded traffic image."""
    import json
    from database.db import save_session
    from backend.image_detection import process_image

    image = request.files.get("image")
    if not image or not image.filename:
        flash("Please choose an image file.", "error")
        return redirect(url_for("dashboard"))

    filename = secure_filename(image.filename)
    if not filename.lower().endswith((".jpg", ".jpeg", ".png")):
        flash("Only JPG, JPEG and PNG images are supported.", "error")
        return redirect(url_for("dashboard"))

    image.seek(0, 2)
    size = image.tell()
    image.seek(0)
    if size > 20 * 1024 * 1024:
        flash("Image exceeds the 20 MB limit.", "error")
        return redirect(url_for("dashboard"))

    uploads_dir = Path(app.root_path) / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    saved_name = f"{stamp}_{filename}"
    image_path = uploads_dir / saved_name
    image.save(str(image_path))

    result_dir = Path(app.root_path) / "results"
    try:
        result = process_image(
            str(image_path),
            str(result_dir),
            model_path="yolov8n.pt",
            enable_helmet_detection=request.form.get("helmet_detection") == "1",
            enable_plate_recognition=request.form.get("plate_recognition") == "1",
            enable_triple_riding=request.form.get("triple_riding") == "1",
            enable_red_light=request.form.get("red_light") == "1",
            enable_parking_detection=request.form.get("parking_detection") == "1",
            enable_seatbelt_detection=request.form.get("seatbelt_detection") == "1",
            enable_mobile_phone_detection=request.form.get("mobile_phone_detection") == "1",
            enable_emergency_vehicle_detection=request.form.get("emergency_vehicle_detection") == "1",
        )
    except Exception as exc:
        flash(f"Image analysis failed: {exc}", "error")
        return redirect(url_for("dashboard"))

    violations = result.get("violations", [])
    plates = result.get("plates", [])
    session_id = save_session(
        source_name=saved_name,
        total=result.get("total", 0),
        counts=result.get("counts", {}),
        output_name=result.get("output_name"),
        status="completed",
        message=result.get("message", ""),
        total_helmets=result.get("helmet_stats", {}).get("with_helmet", 0),
        total_violations=len(violations),
        violations=violations,
        total_plates=result.get("plate_stats", {}).get("total_plates", 0),
        plates=plates,
    )

    sidecar = dict(result)
    sidecar["session_id"] = session_id
    sidecar["source_name"] = saved_name
    sidecar["media_type"] = "image"
    (Path(app.root_path) / "results" / f"analysis_{session_id}.json").write_text(
        json.dumps(sidecar, default=str), encoding="utf-8")

    flash(result.get("message", "Image analysis complete."), "success")
    return redirect(url_for("analysis_results", session_id=session_id))


@app.route("/analyze/video", methods=["POST"])
@login_required
def analyze_video():
    """Analyze an uploaded or browser-recorded video."""
    import json
    from database.db import save_session
    from backend.vehicle_detection import process_video, persist_parking_violations

    video = request.files.get("video")
    if not video or not video.filename:
        flash("Please choose or record a video first.", "error")
        return redirect(url_for("dashboard"))

    filename = secure_filename(video.filename)
    if not filename.lower().endswith((".mp4", ".avi", ".mov", ".webm", ".mkv")):
        flash("Supported video formats: MP4, AVI, MOV, WebM.", "error")
        return redirect(url_for("dashboard"))

    video.seek(0, 2)
    size = video.tell()
    video.seek(0)
    if size > 500 * 1024 * 1024:
        flash("Video exceeds the 500 MB limit.", "error")
        return redirect(url_for("dashboard"))

    uploads_dir = Path(app.root_path) / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    saved_name = f"{stamp}_{filename}"
    video_path = uploads_dir / saved_name
    video.save(str(video_path))

    result_dir = Path(app.root_path) / "results"
    try:
        result = process_video(
            str(video_path),
            str(result_dir),
            model_path="yolov8n.pt",
            enable_helmet_detection=request.form.get("helmet_detection") == "1",
            enable_plate_recognition=request.form.get("plate_recognition") == "1",
            enable_triple_riding=request.form.get("triple_riding") == "1",
            enable_red_light=request.form.get("red_light") == "1",
            enable_lane_detection=False,
            enable_no_entry_detection=False,
            enable_zebra_crossing_detection=False,
            enable_speed_detection=False,
            enable_parking_detection=request.form.get("parking_detection") == "1",
            enable_seatbelt_detection=request.form.get("seatbelt_detection") == "1",
            enable_mobile_phone_detection=request.form.get("mobile_phone_detection") == "1",
            enable_emergency_vehicle_detection=request.form.get("emergency_vehicle_detection") == "1",
            persist_parking=False,
        )
    except Exception as exc:
        flash(f"Video analysis failed: {exc}", "error")
        return redirect(url_for("dashboard"))

    violations = list(result.get("violations", []))
    parking = list(result.get("parking_violations", []))
    for rec in parking:
        rec.setdefault("violation_type", "Illegal Parking (possible)")
    all_violations = violations + parking

    plates = result.get("plates", [])
    session_id = save_session(
        source_name=saved_name,
        total=result.get("total", 0),
        counts=result.get("counts", {}),
        output_name=result.get("output_name"),
        status="completed",
        message=result.get("message", ""),
        total_helmets=result.get("helmet_stats", {}).get("with_helmet", 0),
        total_violations=len(all_violations),
        violations=all_violations,
        total_plates=result.get("plate_stats", {}).get("total_plates", 0),
        plates=plates,
    )

    persisted = persist_parking_violations(parking, session_id=session_id)

    sidecar = dict(result)
    sidecar["session_id"] = session_id
    sidecar["source_name"] = saved_name
    sidecar["media_type"] = "video"
    sidecar["parking_persisted_ids"] = persisted
    (Path(app.root_path) / "results" / f"analysis_{session_id}.json").write_text(
        json.dumps(sidecar, default=str), encoding="utf-8")

    flash(result.get("message", "Video analysis complete."), "success")
    return redirect(url_for("analysis_results", session_id=session_id))


@app.route("/analysis/<int:session_id>")
@login_required
def analysis_results(session_id):
    """Show the results of an image or video analysis."""
    import json
    from database.db import get_session
    session = get_session(session_id)
    if not session:
        flash("Analysis session not found.", "error")
        return redirect(url_for("dashboard"))

    counts = {}
    try:
        counts = json.loads(session.get("counts_json") or "{}")
    except (ValueError, TypeError):
        counts = {}

    violations = []
    plates = []
    try:
        violations = json.loads(session.get("violations_json") or "[]")
    except (ValueError, TypeError):
        violations = []
    try:
        plates = json.loads(session.get("plates_json") or "[]")
    except (ValueError, TypeError):
        plates = []

    parking = [v for v in violations if "Illegal Parking" in (v.get("violation_type") or "")]
    other_violations = [v for v in violations if "Illegal Parking" not in (v.get("violation_type") or "")]

    sidecar = {}
    sidecar_path = Path(app.root_path) / "results" / f"analysis_{session_id}.json"
    if sidecar_path.exists():
        try:
            sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
        except (ValueError, TypeError):
            sidecar = {}

    output_name = session.get("output_name") or ""
    media_type = "image" if output_name.lower().endswith((".jpg", ".jpeg", ".png")) else "video"

    vehicles = sidecar.get("vehicles", [])
    helmet_stats = sidecar.get("helmet_stats", {})
    plate_stats = sidecar.get("plate_stats", {})
    message = sidecar.get("message", session.get("message", ""))
    signal_state = sidecar.get("signal_state")
    evidence_list = sidecar.get("parking_violations", parking)
    emergency_vehicles = sidecar.get("emergency_vehicles", [])

    return render_template(
        "analysis_results.html",
        session=session,
        counts=counts,
        violations=other_violations,
        parking=parking,
        evidence_list=evidence_list,
        plates=plates,
        vehicles=vehicles,
        helmet_stats=helmet_stats,
        plate_stats=plate_stats,
        message=message,
        media_type=media_type,
        sidecar=sidecar,
        signal_state=signal_state,
        emergency_vehicles=emergency_vehicles,
    )

# ---------------------------------------------------------------------------
# Seat-belt violation detection
# ---------------------------------------------------------------------------
@app.route("/seatbelt-violations")
@login_required
def seatbelt_violations_page():
    """Seat-belt violation history and review."""
    from database.db import (get_seatbelt_violations, get_seatbelt_violation_counts,
                             get_seatbelt_challans)
    status = request.args.get("status", "ALL")
    violations = get_seatbelt_violations(status=status, limit=200)
    return render_template(
        "seatbelt_violations_history.html",
        violations=violations,
        counts=get_seatbelt_violation_counts(),
        challans=get_seatbelt_challans(limit=200),
        current_status=status,
    )


@app.route("/seatbelt-violations/<int:violation_id>/review", methods=["POST"])
@login_required
@role_required(["admin"])
def seatbelt_violation_review(violation_id):
    from database.db import update_seatbelt_violation_status
    status = request.form.get("status", "Pending Review")
    if status not in ("Pending Review", "Confirmed", "Dismissed"):
        flash("Invalid review status.", "error")
    else:
        update_seatbelt_violation_status(violation_id, status, session.get("username"))
        flash(f"Seat-belt violation #{violation_id} marked '{status}'.", "success")
    return redirect(request.referrer or url_for("seatbelt_violations_page"))


@app.route("/seatbelt-violations/<int:violation_id>/challan", methods=["POST"])
@login_required
@role_required(["admin"])
def seatbelt_violation_challan(violation_id):
    from database.db import get_seatbelt_violation, create_seatbelt_challan
    violation = get_seatbelt_violation(violation_id)
    if not violation:
        flash("Violation not found.", "error")
    elif violation.get("status") != "Confirmed":
        flash("Confirm the violation before generating a simulated challan.", "error")
    else:
        challan_no, error = create_seatbelt_challan(violation_id)
        if error:
            flash(f"Could not create challan: {error}", "error")
        else:
            flash(f"Simulated challan {challan_no} created locally (not sent to any authority).", "success")
    return redirect(request.referrer or url_for("seatbelt_violations_page"))

# ---------------------------------------------------------------------------
# Mobile phone usage violation detection
# ---------------------------------------------------------------------------
@app.route("/mobile-phone-violations")
@login_required
def mobile_phone_violations_page():
    """Mobile phone usage violation history and review."""
    from database.db import (get_mobile_phone_violations, get_mobile_phone_violation_counts,
                             get_mobile_phone_challans)
    status = request.args.get("status", "ALL")
    violations = get_mobile_phone_violations(status=status, limit=200)
    return render_template(
        "mobile_phone_violations_history.html",
        violations=violations,
        counts=get_mobile_phone_violation_counts(),
        challans=get_mobile_phone_challans(limit=200),
        current_status=status,
    )


@app.route("/mobile-phone-violations/<int:violation_id>/review", methods=["POST"])
@login_required
@role_required(["admin"])
def mobile_phone_violation_review(violation_id):
    from database.db import update_mobile_phone_violation_status
    status = request.form.get("status", "Pending Review")
    if status not in ("Pending Review", "Confirmed", "Dismissed"):
        flash("Invalid review status.", "error")
    else:
        update_mobile_phone_violation_status(violation_id, status, session.get("username"))
        flash(f"Mobile phone violation #{violation_id} marked '{status}'.", "success")
    return redirect(request.referrer or url_for("mobile_phone_violations_page"))


@app.route("/mobile-phone-violations/<int:violation_id>/challan", methods=["POST"])
@login_required
@role_required(["admin"])
def mobile_phone_violation_challan(violation_id):
    from database.db import get_mobile_phone_violation, create_mobile_phone_challan
    violation = get_mobile_phone_violation(violation_id)
    if not violation:
        flash("Violation not found.", "error")
    elif violation.get("status") != "Confirmed":
        flash("Confirm the violation before generating a simulated challan.", "error")
    else:
        challan_no, error = create_mobile_phone_challan(violation_id)
        if error:
            flash(f"Could not create challan: {error}", "error")
        else:
            flash(f"Simulated challan {challan_no} created locally (not sent to any authority).", "success")
    return redirect(request.referrer or url_for("mobile_phone_violations_page"))

# Initialize database on first run
init_db()

if __name__ == "__main__":
    # Use PORT environment variable for deployment, default to 5000 for local
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)