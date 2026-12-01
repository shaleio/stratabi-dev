# uPlot Blocks — a sample external-block module.
#
# This OpenTofu does what every StrataBI module's does: it uploads the module's manifest and
# registers the module. It has no Lambdas. It does NOT upload the block itself: `stratactl`
# publishes blocks/* after this apply (files first, then the registry row), because published
# block versions are immutable and must outlive a module update — which state-managed objects
# would not. The two outputs at the bottom tell the installer where the blocks go.

data "aws_caller_identity" "current" {}

locals {
  module    = jsondecode(file("${path.module}/../module.json"))
  module_id = local.module.module_id

  system_bucket   = var.stratabi_system_bucket != "" ? var.stratabi_system_bucket : "${var.name_prefix}-system-${data.aws_caller_identity.current.account_id}"
  module_registry = var.module_registry_table != "" ? var.module_registry_table : "${var.name_prefix}_module_registry"
  block_registry  = var.external_block_registry_table != "" ? var.external_block_registry_table : "${var.name_prefix}_external_blocks"
  module_key      = "${trim(var.module_prefix, "/")}/${local.module_id}"
}

resource "aws_s3_object" "module_json" {
  bucket       = local.system_bucket
  key          = "${local.module_key}/module.json"
  source       = "${path.module}/../module.json"
  content_type = "application/json"
  etag         = filemd5("${path.module}/../module.json")
}

resource "aws_s3_object" "llm_context" {
  bucket       = local.system_bucket
  key          = "${local.module_key}/llm_context.txt"
  source       = "${path.module}/../llm_context.txt"
  content_type = "text/plain"
  etag         = filemd5("${path.module}/../llm_context.txt")
}

# Synthetic rows for the Demo page's second chart (a tile with exec.type = "cache").
resource "aws_s3_object" "sample_rows" {
  bucket       = local.system_bucket
  key          = "${local.module_key}/sample/wells.csv"
  source       = "${path.module}/../sample/wells.csv"
  content_type = "text/csv"
  etag         = filemd5("${path.module}/../sample/wells.csv")
}

resource "time_static" "registered_on" {}

resource "aws_dynamodb_table_item" "registry" {
  table_name = local.module_registry
  hash_key   = "module_id"
  item = jsonencode({
    module_id             = { S = local.module_id }
    version               = { S = local.module.version }
    label                 = { S = local.module.label }
    module_type           = { S = local.module.module_type }
    status                = { S = "active" }
    module_s3_uri         = { S = "s3://${local.system_bucket}/${aws_s3_object.module_json.key}" }
    module_s3_bucket      = { S = local.system_bucket }
    module_s3_key         = { S = aws_s3_object.module_json.key }
    registered_on         = { S = time_static.registered_on.rfc3339 }
    updated_on            = { S = timestamp() }
    lambda_function_names = { L = [] }
    lambda_arns           = { L = [] }
    module_json           = { S = file("${path.module}/../module.json") }
  })
}
