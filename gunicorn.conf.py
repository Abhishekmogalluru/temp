# Gunicorn configuration for Smart Traffic Monitoring
import os

# Bind to 0.0.0.0 on the port provided by the hosting platform
port = int(os.environ.get("PORT", 5000))
bind = f"0.0.0.0:{port}"

# Number of worker processes
# Use 2x the number of CPU cores, or a minimum of 2
workers = os.environ.get("GUNICORN_WORKERS", "4")

# Time out for worker processes (seconds)
timeout = 120

# Logging
accesslog = "-"
errorlog = "-"

# Worker class
# Flask with async support
worker_class = "sync"

# Enable preloading apps for better performance
preload_app = True

# Set the user (uncomment if running as a non-root user)
# user = "nginx"

# Set the group (uncomment if running as a non-root user)
# group = "nginx"

# Disable buffering
sendfile = True

# Request line max size
limit_request_line = 4094

# Keep-alive timeout
keep_alive = 5