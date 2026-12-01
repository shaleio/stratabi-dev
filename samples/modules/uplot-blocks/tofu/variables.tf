variable "aws_region" {
  type    = string
  default = "us-east-1"
}

variable "name_prefix" {
  type        = string
  description = "The StrataBI deployment's name prefix. The defaults below are derived from it."
  default     = "stratabi"
}

variable "stratabi_system_bucket" {
  type        = string
  description = "Existing StrataBI system bucket. Blank = <name_prefix>-system-<account id>."
  default     = ""
}

variable "module_registry_table" {
  type        = string
  description = "StrataBI module registry table. Blank = <name_prefix>_module_registry."
  default     = ""
}

variable "external_block_registry_table" {
  type        = string
  description = "StrataBI external block registry table. Blank = <name_prefix>_external_blocks."
  default     = ""
}

variable "module_prefix" {
  type    = string
  default = "analyst/modules"
}
