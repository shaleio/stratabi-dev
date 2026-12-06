# cost_forecast: a fictional manufacturer's cost ledger, synthetic data. Two Lambda functions over numpy models
# (SARIMA, decomposition, a log-log driver regression), the app's front end (blocks/scenario_app, published by
# the installer) and the module's registration.
#
# What this creates, inside the StrataBI deployment it plugs into:
#   <name_prefix>-cost_forecast-forecast / -drivers   python3.13 arm64, one role each
#   two log groups, module.json and llm_context.txt in the system bucket, one module registry row.
#
# Each role may write its logs and tile results under runtime/results/, and nothing else. There is no
# data store, no network, no Athena and no secret. Run scripts/build.sh first.

terraform {
  required_version = ">= 1.6.0"
  backend "s3" {} # bucket/key/lock are supplied by the installer (stratactl) or your pipeline

  required_providers {
    aws     = { source = "hashicorp/aws", version = ">= 6.0" }
    archive = { source = "hashicorp/archive", version = ">= 2.4" }
  }
}

provider "aws" {
  region = var.aws_region != "" ? var.aws_region : null

  default_tags {
    tags = { module_id = "cost_forecast", version = local.version }
  }
}

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}
data "aws_partition" "current" {}

data "aws_lambda_layer_version" "pandas" {
  count      = var.pandas_layer_arn == "" ? 1 : 0
  layer_name = "${var.name_prefix}-awswrangler-py313-arm64"
}

locals {
  module_id      = "cost_forecast"
  manifest       = jsondecode(file("${path.module}/../module.json"))
  version        = try(local.manifest.version, "1.9.0")
  specs          = { for f in local.manifest.lambdas : f.function_id => f }
  function_ids   = [for f in local.manifest.lambdas : f.function_id] # lambda_index order
  partition      = data.aws_partition.current.partition
  region         = var.aws_region != "" ? var.aws_region : data.aws_region.current.region
  account_id     = var.aws_account_id != "" ? var.aws_account_id : data.aws_caller_identity.current.account_id
  system_bucket  = var.stratabi_system_bucket != "" ? var.stratabi_system_bucket : "${var.name_prefix}-system-${local.account_id}"
  registry_table = var.module_registry_table != "" ? var.module_registry_table : "${var.name_prefix}_module_registry"
  result_root    = trim(var.runtime_result_prefix, "/")
  pandas_layer   = var.pandas_layer_arn != "" ? var.pandas_layer_arn : data.aws_lambda_layer_version.pandas[0].arn
  name           = { for f in local.function_ids : f => "${var.name_prefix}-${local.module_id}-${f}" }
  published      = merge(local.manifest, { module_id = local.module_id })

  statements = { for f in local.function_ids : f => [
    {
      Sid      = "WriteOwnLogs"
      Effect   = "Allow"
      Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
      Resource = ["arn:${local.partition}:logs:${local.region}:${local.account_id}:log-group:/aws/lambda/${local.name[f]}:*"]
    },
    {
      Sid      = "WriteTileResults"
      Effect   = "Allow"
      Action   = ["s3:PutObject"]
      Resource = ["arn:${local.partition}:s3:::${local.system_bucket}/${local.result_root}/*"]
    },
  ] }
}

data "archive_file" "costfc" {
  type        = "zip"
  source_dir  = "${path.module}/pkg/costfc"
  output_path = "${path.module}/pkg/costfc.zip"
  excludes    = ["__pycache__"]
}

resource "aws_iam_role" "fn" {
  for_each             = toset(local.function_ids)
  name                 = local.name[each.key]
  permissions_boundary = var.permissions_boundary
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Principal = { Service = "lambda.amazonaws.com" }, Action = "sts:AssumeRole" }]
  })
}

resource "aws_iam_role_policy" "fn" {
  for_each = toset(local.function_ids)
  name     = local.name[each.key]
  role     = aws_iam_role.fn[each.key].id
  policy   = jsonencode({ Version = "2012-10-17", Statement = local.statements[each.key] })
}

resource "aws_cloudwatch_log_group" "fn" {
  for_each          = toset(local.function_ids)
  name              = "/aws/lambda/${local.name[each.key]}"
  retention_in_days = var.log_retention_days
}

resource "aws_lambda_function" "fn" {
  for_each         = toset(local.function_ids)
  depends_on       = [aws_cloudwatch_log_group.fn, aws_iam_role_policy.fn]
  function_name    = local.name[each.key]
  role             = aws_iam_role.fn[each.key].arn
  handler          = local.specs[each.key].handler
  runtime          = local.specs[each.key].runtime
  architectures    = ["arm64"]
  memory_size      = min(var.memory_mb, local.specs[each.key].memory_mb)
  timeout          = local.specs[each.key].timeout_seconds
  filename         = data.archive_file.costfc.output_path
  source_code_hash = data.archive_file.costfc.output_base64sha256
  layers           = [local.pandas_layer]

  environment {
    variables = {
      STRATABI_SYSTEM_BUCKET = local.system_bucket
      STRATABI_FUNCTION_ID   = each.key
      OPENBLAS_NUM_THREADS   = "1" # many small solves: one BLAS thread is faster (see src/costfc/handler.py)
    }
  }

  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.fn[each.key].name
  }
}

resource "aws_s3_object" "module_json" {
  bucket       = local.system_bucket
  key          = "${trim(var.module_prefix, "/")}/${local.module_id}/module.json"
  content      = jsonencode(local.published)
  content_type = "application/json"
}

resource "aws_s3_object" "llm_context" {
  bucket       = local.system_bucket
  key          = "${trim(var.module_prefix, "/")}/${local.module_id}/llm_context.txt"
  source       = "${path.module}/../llm_context.txt"
  content_type = "text/plain"
  etag         = filemd5("${path.module}/../llm_context.txt")
}

resource "aws_dynamodb_table_item" "registry" {
  table_name = local.registry_table
  hash_key   = "module_id"

  item = jsonencode(merge({
    module_id             = { S = local.module_id }
    label                 = { S = try(local.manifest.label, local.module_id) }
    description           = { S = try(local.manifest.description, "") }
    version               = { S = local.version }
    min_tier              = { S = try(local.manifest.min_tier, "") }
    docs_url              = { S = try(local.manifest.docs_url, "") }
    module_type           = { S = local.manifest.module_type }
    status                = { S = "active" }
    module_s3_key         = { S = aws_s3_object.module_json.key }
    lambda_function_names = { L = [for f in local.function_ids : { S = aws_lambda_function.fn[f].function_name }] }
    lambda_arns           = { L = [for f in local.function_ids : { S = aws_lambda_function.fn[f].arn }] }
    module_json           = { S = jsonencode(local.published) }
  }))
}

output "function_names" {
  value       = { for f in local.function_ids : f => aws_lambda_function.fn[f].function_name }
  description = "The two functions, by function_id."
}

# Read by the installer (stratactl) after apply: where the app's front end (blocks/scenario_app, an external
# block package of kind "app") is published.
output "stratabi_system_bucket" {
  value       = local.system_bucket
  description = "The StrataBI system bucket: the app package goes to external-blocks/cost_forecast/scenario_app/<version>/ in it."
}

output "external_block_registry_table" {
  value       = var.external_block_registry_table != "" ? var.external_block_registry_table : "${var.name_prefix}_external_blocks"
  description = "The deployment's external block registry (one row per installed block version)."
}
