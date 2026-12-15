# Infrastructure

```
infra/
├── bootstrap/            once per account: state bucket, GitHub OIDC, plan/apply roles
├── modules/
│   ├── network/          VPC, subnets, NAT, flow logs, VPC endpoints
│   ├── eks/              cluster, node group, add-ons, add-on identities
│   ├── ml/               artefact bucket, SageMaker role, Model Registry, Bedrock guardrail
│   └── observability/    alert topic, log groups, CloudWatch alarms
└── envs/dev/             composes the modules; workload identities, ECR, CI deploy role
```

Modules hold no provider or backend configuration, so the same module serves
any environment. An environment is a directory under `envs/` with its own
state.

## First-time setup

1. **Bootstrap** (admin credentials, local state):

   ```bash
   cd infra/bootstrap
   terraform init && terraform apply
   ```

   Then uncomment the `backend "s3"` block in `versions.tf` and run
   `terraform init -migrate-state -backend-config=../envs/dev/backend.hcl`, so
   the bootstrap state lives in the bucket it created.

2. **Environment:**

   ```bash
   cd infra/envs/dev
   cp backend.hcl.example backend.hcl            # bucket from the bootstrap output
   cp terraform.tfvars.example terraform.tfvars  # API allow-list, alert e-mail
   terraform init -backend-config=backend.hcl
   terraform apply
   ```

3. **Connect GitHub:** create two environments, each with a required
   reviewer. `dev-infra` is the only one that can assume the apply role;
   `dev` runs application deploys, training and promotion. Then set:

   | Variable | Where | Value |
   |---|---|---|
   | `AWS_REGION` | repository | `eu-central-1` |
   | `TF_STATE_BUCKET` | repository | bootstrap `state_bucket` |
   | `AWS_PLAN_ROLE_ARN` | repository | bootstrap `plan_role_arn` |
   | `API_ALLOWED_CIDRS` | repository | JSON list, e.g. `["203.0.113.10/32"]` |
   | `AWS_APPLY_ROLE_ARN` | `dev-infra` | bootstrap `apply_role_arn` |
   | `AWS_DEPLOY_ROLE_ARN` | `dev` | `github_deploy_role_arn` |

   That is all GitHub holds: role ARNs and no secrets. Everything else the
   workflows need (cluster, repositories, buckets, model IDs, guardrail
   version, network CIDR, log group) is published by Terraform to SSM under
   `/aws-ml-platform/dev/deploy/` (`deploy_config.tf`) and read at run time,
   so a value is defined once and cannot drift between layers.

4. **Secrets:** give the two Secrets Manager secrets their first value,
   before the first platform install (which waits for them):

   ```bash
   scripts/set-secret.sh qdrant-api-key
   scripts/set-secret.sh grafana-admin
   ```

   Terraform created the secrets and their KMS key but holds no value, so
   nothing secret is in state ([ADR 7](../docs/adr/0007-secrets-manager-with-external-secrets.md)).

5. **Bedrock model access:** confirm the account can invoke Amazon Nova Lite
   (through the `eu.` inference profile) and Titan Text Embeddings V2 in
   eu-central-1. Check the Bedrock console's model catalogue for any terms to
   accept on first use.

## Cost notes

The largest fixed costs are the EKS control plane, the NAT gateway and the
interface endpoints (each billed per hour, per AZ). `single_nat_gateway`,
`interface_endpoint_az_count` (one AZ in dev) and `az_count` trade resilience
for cost. Bedrock, the serverless endpoint and
training jobs are billed per use. `terraform destroy` in `envs/dev` removes
everything except the bootstrap stack, whose state bucket is protected by
`prevent_destroy`.
