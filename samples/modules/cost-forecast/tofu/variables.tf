# --- the StrataBI deployment this module plugs into (the installer supplies these) ---------------
variable "aws_region" {
  type    = string
  default = ""
}

variable "aws_account_id" {
  type    = string
  default = ""
}

variable "name_prefix" {
  type        = string
  default     = "stratabi"
  description = "The StrataBI deployment's name prefix; every name here derives from it."
}

variable "stratabi_system_bucket" {
  type        = string
  default     = ""
  description = "StrataBI's system bucket (blank = <name_prefix>-system-<account id>)."
}

variable "module_registry_table" {
  type        = string
  default     = ""
  description = "StrataBI's module registry table (blank = <name_prefix>_module_registry)."
}

variable "external_block_registry_table" {
  type        = string
  default     = ""
  description = "StrataBI's external block registry, where the installer registers the app's front end (blocks/scenario_app). Blank = <name_prefix>_external_blocks."
}

variable "module_prefix" {
  type    = string
  default = "analyst/modules"
}

variable "runtime_result_prefix" {
  type        = string
  default     = "runtime/results"
  description = "Where StrataBI tells tiles to write results; the only prefix the functions may write."
}

variable "permissions_boundary" {
  type        = string
  default     = null
  description = "Permissions boundary for the roles (some accounts require one)."
}

variable "log_retention_days" {
  type    = number
  default = 30
}

variable "pandas_layer_arn" {
  type        = string
  default     = ""
  description = "Layer with pandas, numpy and pyarrow (blank = the deployment's own <name_prefix>-awswrangler-py313-arm64)."
}

variable "memory_mb" {
  type        = number
  default     = 1769
  description = "Memory of each function. The deployment's account may cap it."

  validation {
    condition     = var.memory_mb >= 512 && var.memory_mb <= 10240
    error_message = "memory_mb is between 512 and 10240."
  }
}
