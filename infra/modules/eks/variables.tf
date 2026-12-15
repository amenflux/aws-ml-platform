variable "cluster_name" {
  type = string
}

variable "kubernetes_version" {
  description = "Kubernetes minor version. Kept one behind the newest EKS release so add-ons and charts have caught up"
  type        = string
  default     = "1.36"
}

variable "vpc_id" {
  type = string
}

variable "private_subnet_ids" {
  description = "Subnets for nodes and the control plane's network interfaces"
  type        = list(string)
}

variable "api_allowed_cidrs" {
  description = "CIDRs allowed to reach the public Kubernetes API endpoint. Nodes use the private endpoint"
  type        = list(string)
}

variable "node_instance_types" {
  description = "Graviton instances: cheaper per vCPU than x86, and every image in the platform is multi-arch"
  type        = list(string)
  default     = ["m7g.large"]
}

variable "node_min_size" {
  type    = number
  default = 2
}

variable "node_desired_size" {
  type    = number
  default = 2
}

variable "node_max_size" {
  type    = number
  default = 5
}

variable "access_entries" {
  description = "Additional IAM principals granted access to the cluster (passed to the EKS module)"
  type        = any
  default     = {}
}

variable "tags" {
  type    = map(string)
  default = {}
}
