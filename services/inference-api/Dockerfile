FROM python:3.15-slim

# Don't write .pyc files, and stream logs straight out instead of buffering them
# (so `docker logs` shows output in real time).
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Copy requirements first: Docker caches this layer, so changing application
# code doesn't force a full dependency reinstall on every build.
COPY requirements.txt .
# Generous timeout and retries: the default 15s read timeout makes builds fail
# on slow or unreliable networks with a misleading "no matching distribution".
RUN pip install --no-cache-dir --timeout 120 --retries 10 -r requirements.txt

COPY app ./app

# Run as an unprivileged user rather than root.
# A high, fixed UID: it cannot collide with a user on the node, and the
# Kubernetes securityContext can assert the same number.
RUN useradd --create-home --uid 10001 appuser && chown -R appuser:appuser /app
USER 10001

EXPOSE 8000

# Bind to 0.0.0.0, not localhost: inside a container, localhost is the container
# itself and would be unreachable from outside.
# No access log: Kubernetes probes and Prometheus scrapes would make up most
# of it, and every line is ingested and billed by CloudWatch. Requests that
# matter are logged by the application with their request ID.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
