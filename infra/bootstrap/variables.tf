variable "region" {
  description = "Region for the state bucket and every environment"
  type        = string
  default     = "eu-central-1"
}

variable "github_repository" {
  description = "GitHub repository allowed to assume the CI roles, as owner/name"
  type        = string
  default     = "amenflux/aws-ml-platform"
}
