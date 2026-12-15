# Drift job image. Build from ml/claims_triage so the shared feature contract
# is in the build context:
#
#   docker build -f ml/claims_triage/drift/Dockerfile -t claims-drift ml/claims_triage
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY drift/requirements.txt .
RUN pip install --no-cache-dir --timeout 120 --retries 10 -r requirements.txt

# Same layout as the source tree (claim_schema.py beside the drift package),
# so imports resolve identically in tests and in the cluster.
COPY claim_schema.py population_stability.py ./
COPY drift/__init__.py drift/drift_job.py ./drift/

RUN useradd --create-home --uid 10001 drift && chown -R drift:drift /app
USER 10001

CMD ["python", "-m", "drift.drift_job"]
