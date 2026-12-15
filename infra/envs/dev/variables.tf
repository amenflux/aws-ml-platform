variable "region" {
  type    = string
  default = "eu-central-1"
}

variable "github_repository" {
  description = "Repository whose workflows may deploy to this environment, as owner/name"
  type        = string
  default     = "amenflux/aws-ml-platform"
}

variable "api_allowed_cidrs" {
  description = "CIDRs allowed to reach the public Kubernetes API endpoint"
  type        = list(string)
}

variable "chat_model_id" {
  description = "Bedrock model for the assistant. An EU cross-region inference profile keeps processing inside the EU while spreading load across EU regions"
  type        = string
  default     = "eu.amazon.nova-lite-v1:0"
}

variable "embedding_model_id" {
  description = "Bedrock embedding model, invoked in-region"
  type        = string
  default     = "amazon.titan-embed-text-v2:0"
}

variable "alert_email" {
  type    = string
  default = ""
}
