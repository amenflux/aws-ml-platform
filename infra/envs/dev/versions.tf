terraform {
  required_version = ">= 1.10"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.75"
    }
  }

  # Partial configuration: the bucket name contains the account ID, so it is
  # supplied at init time with `terraform init -backend-config=backend.hcl`.
  # S3-native locking (use_lockfile) replaces the DynamoDB lock table.
  backend "s3" {
    key          = "aws-ml-platform/dev/terraform.tfstate"
    use_lockfile = true
    encrypt      = true
  }
}

provider "aws" {
  region = var.region

  default_tags {
    tags = {
      Project     = "aws-ml-platform"
      Environment = "dev"
      ManagedBy   = "terraform"
      Repository  = var.github_repository
    }
  }
}
