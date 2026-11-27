# Smart Traffic Monitoring - Deployment Guide

## Overview
This guide explains how to deploy the Smart Traffic Monitoring project as an online website using Render.com (or similar Flask-compatible hosting platforms).

## Prerequisites
- GitHub account
- Render.com account (free tier available)
- Python 3.8+ installed locally (for testing)

## Step 1: Prepare the Project for GitHub

### 1.1 Initialize Git Repository
```bash
cd smart-traffic-project
git init
git add .
git commit -m "Initial commit: Smart Traffic Monitoring with Profile feature"
```

### 1.2 Create a GitHub Repository
1. Go to github.com and create a new repository (e.g., `smart-traffic-monitoring`)
2. Follow the instructions to push your local repository:
```bash
git remote add origin https://github.com/your-username/smart-traffic-monitoring.git
git branch -M main
git push -u origin main
```

## Step 2: Deploy to Render.com

### 2.1 Create a New Web Service
1. Log in to Render.com and click "New +" → "Web Service"
2. Connect your GitHub repository (`smart-traffic-monitoring`)
3. Render will auto-detect your Flask app

### 2.2 Configuration Settings
Render will auto-detect these, but verify:

**Build Command:**
```
pip install -r requirements.txt
```

**Start Command:**
```
gunicorn app:app --config gunicorn.conf.py
```

**Environment Variables** - Add these in the Render dashboard:

| Variable | Value | Description |
|----------|-------|-------------|
| `SECRET_KEY` | `your-secure-random-key` | Flask session secret. Generate with: `python -c "import secrets; print(secrets.token_hex(32))"` |
| `PORT` | *(auto-set by Render)* | Render provides this automatically |
| `DATABASE_URL` | *(optional)* | If using PostgreSQL. If empty, SQLite will be used. |

### 2.3 Important Notes for Render.com Free Tier

**Database Limitations:**
- The free tier uses ephemeral file storage - files written to disk are lost on dyno restart
- SQLite will work, but data may not persist across restarts
- For persistent data, consider Render's PostgreSQL add-on or upgrade to a paid plan

**File Storage (Uploads/Evidence):**
- Uploaded videos and evidence images are stored in the `results/` directory
- On the free tier, these are also ephemeral
- For production use, consider cloud storage (AWS S3, etc.) or upgrade plans

**Port Configuration:**
- Render automatically sets the `PORT` environment variable
- The `gunicorn.conf.py` and `app.py` are configured to read this variable
- The app will listen on `0.0.0.0:${PORT}`

## Step 3: Local Testing Before Deployment

### 3.1 Test Locally with Environment Variables
```bash
# Set environment variables
export SECRET_KEY="my-super-secret-key-12345"
export PORT="5000"

# Run the app
python app.py
```

Or with Gunicorn:
```bash
export SECRET_KEY="my-super-secret-key-12345"
gunicorn app:app --config gunicorn.conf.py
```

### 3.2 Test All Features Locally
1. Open `http://127.0.0.1:5000` in your browser
2. Test login/register with admin/operator credentials
3. Test profile page, edit, and change password
4. Test video upload (note: may be limited by local storage)
5. Test wrong-way detection and traffic violation features

## Step 4: Verify Deployed Website

After deployment, verify these features work:

### 4.1 Basic Functionality
- [ ] Website opens using the public URL
- [ ] Login and logout work correctly
- [ ] Admin and operator roles function properly
- [ ] Profile page displays user information
- [ ] Profile edit form works
- [ ] Change password functionality

### 4.2 Traffic System Features
- [ ] Video upload functionality
- [ ] Vehicle detection operational
- [ ] Wrong-way detection active
- [ ] Traffic violation records saved to database
- [ ] Demo e-challan generation

### 4.2 Webcam Monitoring Note
⚠️ **Do not expect webcam monitoring to work online** unless:
- The hosting platform provides camera access
- You use a specialized deployment (e.g., Azure IoT, AWS Greengrass)
- The platform supports real-time device input

Standard web access cannot capture local camera input. The system's video detection features work with uploaded video files, not live webcam feeds.

## Step 5: Environment Variable Configuration

### 5.1 Required Variables
Create these in your hosting platform's dashboard:

```bash
# Generate a secure secret key
python -c "import secrets; key = secrets.token_hex(32); print(key)"
# Set: SECRET_KEY = the-generated-key

# PORT is usually auto-set by the platform
# If needed manually:
export PORT=10000
```

### 2. Optional Variables
```bash
# DATABASE_URL - for PostgreSQL or other database services
# If empty, the app uses SQLite at database/traffic.db
```

### 3. Sample .env File (for local development)
Create a `.env` file in the project root (add to `.gitignore`):

```
SECRET_KEY=your-secure-random-key-here
PORT=5000
DATABASE_URL=sqlite:///database/traffic.db
```

## Step 6: File Structure Summary

### Created/Modified Files:

**New Files:**
- `requirements.txt` - Includes Flask, Gunicorn, and all dependencies
- `gunicorn.conf.py` - Gunicorn production settings (workers, timeout, logging)
- `Procfile` - Render.com deployment configuration: `web: gunicorn app:app --config gunicorn.conf.py`
- `DEPLOYMENT_GUIDE.md` - This guide

**Modified Files:**
- `app.py` - Reads SECRET_KEY and PORT from environment variables; uses `os.environ.get()` with fallbacks
- `database/db.py` - DB_PATH configured to use DATABASE_URL env var with SQLite fallback; added `import os`
- `README.md` - Updated with deployment instructions and profile feature documentation

**New Templates (already existed, now complete):**
- `templates/profile.html` - Profile display page
- `templates/profile_edit.html` - Profile edit form
- `templates/profile_change_password.html` - Change password form

## Step 7: Post-Deployment Checklist

### 7.1 Functional Testing
- [ ] Visit the public URL and verify the site loads
- [ ] Login with admin credentials (admin/admin123)
- [ ] Login with operator credentials (operator/operator123)
- [ ] Navigate to profile page and verify information displays
- [ ] Test profile edit with valid data
- [ ] Test change password with current password
- [ ] Test logout functionality

### 7.2 Data Integrity
- [ ] Traffic violation records are saved (check database status)
- [ ] User accounts persist (note: SQLite free tier limitation)
- [ ] Profile updates are saved correctly

### 7.3 Performance
- [ ] Page load times are acceptable
- [ ] Gunicorn workers are configured appropriately
- [ ] No Python errors in the logs

### 7.4 Security
- [ ] SECRET_KEY is set (not the default development key)
- [ ] Debug mode is OFF in production
- [ ] Passwords are hashed (Werkzeug generate_password_hash)
- [ ] No credentials exposed in code or logs

## Known Limitations

1. **SQLite on Free Tier**: Data may not persist across dyno restarts on Render.com free tier
   - Solution: Upgrade to a paid plan or use Render's PostgreSQL add-on

2. **Ephemeral File Storage**: Uploaded videos and evidence images are lost on restart
   - Solution: Configure cloud storage (AWS S3, Google Cloud Storage) or use persistent disks

3. **Webcam Access**: Cannot access local webcams in a web deployment
   - Solution: Users must upload video files for analysis

4. **Resource Limits**: Free tier has limited CPU and memory
   - Large video processing may be slow or timeout
   - Consider processing shorter videos or upgrading plans

## Migration to PostgreSQL (Optional for Production)

For persistent data storage, consider migrating from SQLite to PostgreSQL:

1. Add `psycopg2-binary` to `requirements.txt`
2. Create a PostgreSQL database on Render.com
3. Set `DATABASE_URL` environment variable to the PostgreSQL connection string
4. The app will automatically switch to PostgreSQL when `DATABASE_URL` is set

The `database/db.py` is configured to use `DATABASE_URL` if provided, otherwise falls back to SQLite.

---
## Quick Deployment Commands

```bash
# 1. Add requirements update
echo "psycopg2-binary" >> requirements.txt  # If using PostgreSQL

# 2. Commit all changes
git add .
git commit -m "Prepare for deployment"

# 3. Push to GitHub
git push origin main

# 4. On Render.com:
#    - Create new Web Service
#    - Connect GitHub repo
#    - Set SECRET_KEY environment variable
#    - Deploy!

# 5. Test the public URL
#    Visit: https://your-app-name.onrender.com
```