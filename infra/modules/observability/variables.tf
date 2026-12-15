variable "name" {
  type = string
}

variable "cluster_name" {
  description = "Used to own the Container Insights log group, so retention and encryption are ours rather than the add-on's defaults"
  type        = string
}

variable "claims_endpoint_name" {
  description = "SageMaker endpoint the latency and error alarms watch"
  type        = string
}

variable "bedrock_model_id" {
  description = "Model (or inference profile) whose throttling is alarmed on"
  type        = string
}

variable "drift_metric_namespace" {
  description = "CloudWatch namespace the drift job publishes to"
  type        = string
}

variable "drift_psi_threshold" {
  description = "Population Stability Index above which a feature counts as drifted. 0.1-0.2 is a moderate shift, above 0.2 a significant one"
  type        = number
  default     = 0.2
}

variable "alert_email" {
  description = "Optional address subscribed to the alert topic"
  type        = string
  default     = ""
}

variable "log_retention_days" {
  type    = number
  default = 30
}

variable "tags" {
  type    = map(string)
  default = {}
}
