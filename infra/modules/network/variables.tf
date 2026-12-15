variable "name" {
  description = "Name prefix for every network resource"
  type        = string
}

variable "cidr" {
  description = "VPC CIDR block. A /16 leaves room for pod IPs: with the VPC CNI every pod takes a VPC address"
  type        = string
  default     = "10.40.0.0/16"
}

variable "az_count" {
  description = "Availability zones to span. EKS needs at least two"
  type        = number
  default     = 3

  validation {
    condition     = var.az_count >= 2
    error_message = "EKS requires subnets in at least two availability zones."
  }
}

variable "single_nat_gateway" {
  description = "One shared NAT gateway instead of one per AZ: cheaper, at the cost of egress depending on a single AZ"
  type        = bool
  default     = true
}

variable "interface_endpoints" {
  description = "AWS services reached through interface endpoints, so their traffic stays off the NAT gateway and the internet"
  type        = list(string)
  default = [
    "ecr.api",
    "ecr.dkr",
    "sts",
    "logs",
    "monitoring",
    "bedrock-runtime",
    "sagemaker.runtime",
  ]
}

variable "interface_endpoint_az_count" {
  description = "AZs each interface endpoint is placed in. Endpoints bill per AZ per hour; one AZ matches the single-NAT trade-off in dev, and production sets this to az_count"
  type        = number
  default     = 1
}

variable "tags" {
  type    = map(string)
  default = {}
}
