# Read by the installer (stratactl) after apply: where this module's external blocks are
# published. A bundle that ships blocks/ must declare both.
output "stratabi_system_bucket" {
  description = "The StrataBI system bucket: blocks go to external-blocks/<module_id>/<block>/<version>/ in it."
  value       = local.system_bucket
}

output "external_block_registry_table" {
  description = "The deployment's external block registry (one row per installed block version)."
  value       = local.block_registry
}

output "module_id" {
  value = local.module_id
}
