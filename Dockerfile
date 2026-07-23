# Base image: official Python 3.13 slim (Debian-based, no extra bloat)
# We use 3.13 since 3.14 has no official Docker image yet (still in beta)
FROM python:3.13-slim

# All subsequent commands run from /app inside the container
WORKDIR /app

# Copy dependency list first — so Docker can cache this layer separately.
# If your code changes but requirements.txt doesn't, pip install is skipped.
COPY requirements.txt .

# Install dependencies into the container.
# --no-cache-dir keeps the image smaller (no pip cache stored).
RUN pip install --no-cache-dir -r requirements.txt

# Copy the app source code into the container
COPY src/ ./src/

# Tell Flask where the app module lives
ENV FLASK_APP=src/app.py

# Flask checks this to disable the reloader and debugger in production
ENV FLASK_ENV=production

# Document that the app listens on 5000 (doesn't actually open the port)
EXPOSE 5000

# Start the app with gunicorn:
#   -w 2          = 2 worker processes (handles concurrent requests)
#   -b 0.0.0.0:5000 = bind to all interfaces on port 5000
#                     (0.0.0.0 is critical — without it, nothing outside
#                      the container can reach the app)
#   src.app:app   = module path : Flask instance name
CMD ["gunicorn", "-w", "1", "-b", "0.0.0.0:5000", "src.app:app"]
