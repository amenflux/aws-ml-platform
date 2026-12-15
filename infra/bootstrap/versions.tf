terraform {
  required_version = ">= 1.10"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.75"
    }
  }

  # The bootstrap stack creates the bucket every other stack keeps its state
  # in, so it cannot store its own state there on the first apply. Apply once
  # with local state, then uncomment this block and run
  # `terraform init -migrate-state`.
  #
  # backend "s3" {
  #   key          = "aws-ml-platform/bootstrap/terraform.tfstate"
  #   use_lockfile = true
  #   encrypt      = true
  # }
}

provider "aws" {
  region = var.region

  default_tags {
    tags = {
      Project    = "aws-ml-platform"
      Stack      = "bootstrap"
      ManagedBy  = "terraform"
      Repository = var.github_repository
    }
  }
}
