"""The claims-triage feature contract.

Every component that touches claim data imports this module: data generation,
the SageMaker step scripts, the serving handler and the drift job. A feature
renamed or reordered in one place and not another would train on one layout
and score on another without raising an error, so the order is defined once.

Not called schema.py: the SageMaker SDK imports a third-party package of that
name, and a local module would shadow it.
"""

# Model input, in the column order used for training and inference.
FEATURES: list[str] = [
    "claim_amount",  # EUR
    "policy_tenure_months",
    "customer_age",
    "prior_claims_3y",
    "days_to_report",  # days between the incident and the claim being filed
    "vehicle_age_years",
    "incident_hour",  # 0-23, local time
    "has_police_report",  # 0/1
    "channel_online",  # 0/1 — filed online rather than by phone or broker
]

# 1 when a claims handler should review the claim before it is paid.
LABEL: str = "needs_review"

MODEL_PACKAGE_GROUP: str = "claims-triage"
PIPELINE_NAME: str = "claims-triage"
ENDPOINT_NAME: str = "claims-triage"
