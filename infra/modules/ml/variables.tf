variable "name" {
  description = "Name prefix for ML resources"
  type        = string
}

variable "model_package_group_name" {
  description = "Model Registry group the training pipeline registers candidate models into"
  type        = string
}

variable "tags" {
  type    = map(string)
  default = {}
}
