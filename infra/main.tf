terraform {
  required_version = ">= 1.7.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }

    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.4"
    }
  }
}

# ============================================================================
# StrataBI SDK data plane
# ----------------------------------------------------------------------------
# This stack provisions ONLY the AWS data plane that the locally-run StrataBI
# app talks to: the async-Athena + status-writer Lambdas, the awswrangler layer,
# a Glue catalog database, Athena workgroups, the runtime DynamoDB tables, and
# the system S3 bucket (dashboards, modules, themes, results).
#
# It intentionally does NOT deploy any application hosting (no ECS, ALB, target
# groups, listeners, VPC subnets, NAT, EIP, or ECR). In the SDK you run the
# Primary Runtime locally (`python -m stratabi.app`) with your own AWS
# credentials. Managed/hosted deployment is a Platform pattern (see the
# ShaleIO Guild Community License, Section 5.6).
#
# Local permissions: instead of an ECS task role, this stack emits a managed
# IAM policy AND a matching assumable IAM role (see iam_local_runtime below) so
# your local credentials get exactly the runtime permissions they need.
# ============================================================================

data "archive_file" "status_writer_zip" {
  type        = "zip"
  source_dir  = "${path.module}/lambda/status_writer"
  output_path = "${path.module}/build/status_writer.zip"
}

data "archive_file" "athena_async_zip" {
  type        = "zip"
  source_dir  = "${path.module}/lambda/athena_async"
  output_path = "${path.module}/build/athena_async.zip"
}

data "aws_caller_identity" "current" {}

provider "aws" {
  region = var.region
}

locals {
  stratabi_bucket_name    = aws_s3_bucket.stratabi_system.bucket
  stratabi_bucket_arn     = "arn:aws:s3:::${aws_s3_bucket.stratabi_system.bucket}"
  stratabi_bucket_objects = "arn:aws:s3:::${aws_s3_bucket.stratabi_system.bucket}/*"

  stratabi_module_prefix        = "analyst/modules"
  stratabi_tmp_prefix           = "tmp"
  stratabi_result_prefix        = "runtime/results"
  stratabi_source_value_prefix  = "analyst/source_values"
  stratabi_runtime_table_prefix = "runtime/tables"

  wg_numbers  = toset([for i in range(var.athena_workgroup_count) : format("%02d", i + 1)])
  theme_files = fileset("${path.module}/../stratabi/themes", "*.css")

  # Principals allowed to assume the local-runtime role. Empty = the account
  # root (any IAM principal in this account that also has sts:AssumeRole).
  local_runtime_trust_principals = length(var.local_runtime_assume_principals) > 0 ? var.local_runtime_assume_principals : ["arn:aws:iam::${data.aws_caller_identity.current.account_id}:root"]
}

# ----------------------------------------------------------------------------
# Lambdas: async Athena runner + status writer
# ----------------------------------------------------------------------------
resource "aws_lambda_function" "stratabi_status_writer" {
  function_name = "${var.name_prefix}-status-writer"
  role          = aws_iam_role.stratabi_lambda_role.arn
  handler       = "status_writer.lambda_handler"
  runtime       = "python3.12"

  filename         = data.archive_file.status_writer_zip.output_path
  source_code_hash = data.archive_file.status_writer_zip.output_base64sha256

  timeout     = 10
  memory_size = 128

  environment {
    variables = {
      STRATABI_TILE_STATUS_TABLE  = aws_dynamodb_table.stratabi_tile_status.name
      STRATABI_STATUS_TTL_SECONDS = "86400"
    }
  }

  depends_on = [
    aws_iam_role_policy_attachment.lambda_basic,
    aws_iam_role_policy.lambda_stratabi_permissions
  ]
}

resource "aws_lambda_function" "stratabi_athena_async" {
  function_name = "${var.name_prefix}-athena-async"
  role          = aws_iam_role.stratabi_lambda_role.arn
  handler       = "athena_async.lambda_handler"
  runtime       = "python3.13"

  architectures = ["arm64"]

  layers = [
    aws_lambda_layer_version.awswrangler_py313_arm64.arn
  ]

  filename         = data.archive_file.athena_async_zip.output_path
  source_code_hash = data.archive_file.athena_async_zip.output_base64sha256

  timeout     = 900
  memory_size = 1024

  environment {
    variables = {
      STRATABI_TILE_STATUS_TABLE    = aws_dynamodb_table.stratabi_tile_status.name
      STRATABI_WORKGROUPS           = join(",", [for n in local.wg_numbers : "${var.name_prefix}-wg-${n}"])
      STRATABI_STATUS_TTL_SECONDS   = "86400"
      STRATABI_RESULT_PREFIX        = local.stratabi_result_prefix
      STRATABI_ATHENA_OUTPUT        = "s3://${local.stratabi_bucket_name}/athena/"
      STRATABI_CATALOG_DATABASE     = aws_glue_catalog_database.stratabi.name
      STRATABI_RUNTIME_TABLE_PREFIX = local.stratabi_runtime_table_prefix
    }
  }

  depends_on = [
    aws_iam_role_policy_attachment.lambda_basic,
    aws_iam_role_policy.lambda_stratabi_permissions,
    aws_lambda_layer_version.awswrangler_py313_arm64
  ]
}

# One attempt per invocation, and a failure Lambda cannot report itself (a timeout, a crash) goes to the
# status writer. A retry would run the same query again and could write over a newer run of the tile;
# the status writer writes the failure as TIMEOUT or FAILED for that execution only, never over its
# final status. The role already may invoke the status writer (lambda_invoke_status_writer).
resource "aws_lambda_function_event_invoke_config" "stratabi_athena_async" {
  function_name          = aws_lambda_function.stratabi_athena_async.function_name
  maximum_retry_attempts = 0

  destination_config {
    on_failure {
      destination = aws_lambda_function.stratabi_status_writer.arn
    }
  }

  depends_on = [aws_iam_role_policy.lambda_invoke_status_writer]
}

# The Python layer for athena-async and the module Lambdas that attach it (pandas, numpy, pyarrow, awswrangler).
# Built by infra/lambda/layer/build_layer.py from the hash-pinned requirements.lock beside it (it replaced the
# AWS SDK for pandas release zip). The zip is not in git: run
# `python infra/lambda/layer/build_layer.py` before plan. The layer name is unchanged because modules look the
# layer up by it (data "aws_lambda_layer_version" ... "<name_prefix>-awswrangler-py313-arm64", latest version).
locals {
  python_layer_zip = "${path.module}/lambda/pandas-layer-py3.13-arm64.zip"
}

resource "aws_lambda_layer_version" "awswrangler_py313_arm64" {
  layer_name = "${var.name_prefix}-awswrangler-py313-arm64"

  s3_bucket = aws_s3_object.awswrangler_layer_zip.bucket
  s3_key    = aws_s3_object.awswrangler_layer_zip.key

  source_code_hash = fileexists(local.python_layer_zip) ? filebase64sha256(local.python_layer_zip) : null

  compatible_runtimes      = ["python3.13"]
  compatible_architectures = ["arm64"]

  description = "pandas, numpy, pyarrow, awswrangler for StrataBI (infra/lambda/layer/requirements.lock ${substr(sha256(replace(file("${path.module}/lambda/layer/requirements.lock"), "\r", "")), 0, 12)})"

  depends_on = [
    aws_s3_object.awswrangler_layer_zip
  ]
}

# ----------------------------------------------------------------------------
# Glue catalog + Athena workgroups
# ----------------------------------------------------------------------------
resource "aws_glue_catalog_database" "stratabi" {
  name        = "stratabi"
  description = "StrataBI-managed runtime catalog database for temporary and managed query objects."
}

resource "aws_athena_workgroup" "stratabi" {
  count = var.enable_athena_workgroup ? 1 : 0

  name = "stratabi"

  configuration {
    enforce_workgroup_configuration    = true
    publish_cloudwatch_metrics_enabled = true

    result_configuration {
      output_location = "s3://${local.stratabi_bucket_name}/athena/"
    }
  }
}

resource "aws_athena_workgroup" "sharded" {
  for_each = local.wg_numbers

  name = "${var.name_prefix}-wg-${each.key}"

  configuration {
    enforce_workgroup_configuration    = true
    publish_cloudwatch_metrics_enabled = true

    result_configuration {
      output_location = "s3://${local.stratabi_bucket_name}/athena/${each.key}/"
    }
  }
}

# ----------------------------------------------------------------------------
# DynamoDB runtime tables
# ----------------------------------------------------------------------------
resource "aws_dynamodb_table" "stratabi_tile_status" {
  name         = "${var.name_prefix}_tile_status"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "runtime_tile_key"
  range_key    = "run_id"

  attribute {
    name = "runtime_tile_key"
    type = "S"
  }

  attribute {
    name = "run_id"
    type = "S"
  }

  attribute {
    name = "updated_at"
    type = "S"
  }

  attribute {
    name = "dashboard_tile_key"
    type = "S"
  }

  ttl {
    attribute_name = "ttl"
    enabled        = true
  }

  global_secondary_index {
    name            = "runtime-tile-updated-index"
    hash_key        = "runtime_tile_key"
    range_key       = "updated_at"
    projection_type = "ALL"
  }

  global_secondary_index {
    name            = "dashboard-tile-updated-index"
    hash_key        = "dashboard_tile_key"
    range_key       = "updated_at"
    projection_type = "ALL"
  }

  tags = {
    Project = "stratabi"
  }
}

# The dashboard git registry (dashboards-as-code) is a StrataBI Platform feature and is no
# longer part of the StrataBI SDK data plane. A data plane installed before this change
# keeps its table: it is only removed from OpenTofu's state here, never destroyed, so nothing in
# it is lost. Delete the "<name_prefix>-dashboard-git-registry" table yourself if you no longer
# want it. (`removed` blocks need OpenTofu 1.7+. Newer OpenTofu warns that this block has no
# `lifecycle { destroy = false }`; that form is not accepted before 1.9, and without it OpenTofu
# forgets the table rather than destroying it.)
removed {
  from = aws_dynamodb_table.stratabi_dashboard_git_registry
}

resource "aws_dynamodb_table" "stratabi_source_registry" {
  name         = "${var.name_prefix}_source_registry"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "source_id"

  attribute {
    name = "source_id"
    type = "S"
  }

  lifecycle {
    prevent_destroy = true
  }

  tags = {
    Project = "stratabi"
  }
}

resource "aws_dynamodb_table" "stratabi_module_registry" {
  name         = "${var.name_prefix}_module_registry"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "module_id"

  attribute {
    name = "module_id"
    type = "S"
  }

  lifecycle {
    prevent_destroy = true
  }

  tags = {
    Project = "stratabi"
  }
}

# ----------------------------------------------------------------------------
# External HTML block registry (dashboard schema 1.9.0)
#
# Which reusable HTML/JS visualizations ("external blocks") modules have installed in this data
# plane, and where their files are. A raw_html tile refers to one with config.extension =
# {module_id, block, version}; the app resolves it here (stratabi/core/external_blocks.py). One
# row per installed block VERSION, keyed module_id + "<block>#<version>", holding pointers and
# sha256 checksums only - never HTML, JavaScript, data or credentials. Rows are written by the
# module installer; the app only reads. Same table as the Platform runtime's, so a module's
# blocks install the same way here.
# ----------------------------------------------------------------------------
resource "aws_dynamodb_table" "stratabi_external_blocks" {
  name         = "${var.name_prefix}_external_blocks"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "module_id"
  range_key    = "block_version"

  attribute {
    name = "module_id"
    type = "S"
  }

  attribute {
    name = "block_version"
    type = "S"
  }

  lifecycle {
    prevent_destroy = true
  }

  tags = {
    Project = "stratabi"
  }
}

# ----------------------------------------------------------------------------
# System S3 bucket + lifecycle + bootstrap objects/prefixes
# ----------------------------------------------------------------------------
resource "aws_s3_bucket" "stratabi_system" {
  bucket = "${var.name_prefix}-system-${data.aws_caller_identity.current.account_id}"

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "stratabi_system_lifecycle" {
  bucket = aws_s3_bucket.stratabi_system.id

  rule {
    id     = "expire-tmp-after-1-day"
    status = "Enabled"

    filter {
      prefix = "${local.stratabi_tmp_prefix}/"
    }

    expiration {
      days = 1
    }
  }

  rule {
    id     = "expire-runtime-results-after-2-days"
    status = "Enabled"

    filter {
      prefix = "${local.stratabi_result_prefix}/"
    }

    expiration {
      days = 2
    }
  }

  # A multipart upload that was never completed (a connector streaming a big result, cut off by
  # its Lambda timeout or a crash) is not an object: no expiration rule removes it, and its parts
  # are billed until aborted. No upload runs longer than a day (Lambda stops at 15 minutes).
  rule {
    id     = "abort-incomplete-multipart-uploads-after-1-day"
    status = "Enabled"

    filter {}

    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }
}

resource "aws_s3_object" "awswrangler_layer_zip" {
  bucket = aws_s3_bucket.stratabi_system.bucket
  key    = "lambda-layers/python/pandas-layer-py3.13-arm64.zip"
  source = local.python_layer_zip
  etag   = fileexists(local.python_layer_zip) ? filemd5(local.python_layer_zip) : null

  lifecycle {
    precondition {
      condition     = fileexists(local.python_layer_zip)
      error_message = "The Lambda layer zip is missing: run `python infra/lambda/layer/build_layer.py` from the repository root (it writes infra/lambda/pandas-layer-py3.13-arm64.zip from infra/lambda/layer/requirements.lock), then plan again."
    }
  }
}

resource "aws_s3_object" "runtime_tables_prefix" {
  bucket  = aws_s3_bucket.stratabi_system.bucket
  key     = "${local.stratabi_runtime_table_prefix}/"
  content = ""
}

resource "aws_s3_object" "theme_files" {
  for_each = local.theme_files

  bucket       = aws_s3_bucket.stratabi_system.bucket
  key          = "analyst/themes/${each.value}"
  source       = "${path.module}/../stratabi/themes/${each.value}"
  content_type = "text/css"
  etag         = filemd5("${path.module}/../stratabi/themes/${each.value}")
}

resource "aws_s3_object" "themes_registry" {
  bucket       = aws_s3_bucket.stratabi_system.bucket
  key          = "analyst/themes/themes.json"
  source       = "${path.module}/../stratabi/themes/themes.json"
  content_type = "application/json"
  etag         = filemd5("${path.module}/../stratabi/themes/themes.json")
}

resource "aws_s3_object" "default_dashboard" {
  bucket       = aws_s3_bucket.stratabi_system.bucket
  key          = "analyst/dashboards/default.json"
  source       = "${path.module}/bootstrap/default.json"
  content_type = "application/json"
  etag         = filemd5("${path.module}/bootstrap/default.json")

  # Seed-once: the default dashboard is a starting point the user is expected to edit
  # in place. Without this, every `dev install` shows "will be updated in-place" and
  # clobbers their edits back to the bundled copy. Ignore post-create drift so the
  # object is created if missing but never overwritten on subsequent applies.
  lifecycle {
    ignore_changes = [source, etag, content, content_type]
  }
}

resource "aws_s3_object" "module_prefix" {
  bucket  = aws_s3_bucket.stratabi_system.bucket
  key     = "${local.stratabi_module_prefix}/"
  content = ""
}

resource "aws_s3_object" "runtime_results_prefix" {
  bucket  = aws_s3_bucket.stratabi_system.bucket
  key     = "${local.stratabi_result_prefix}/"
  content = ""
}

resource "aws_s3_object" "source_value_prefix" {
  bucket  = aws_s3_bucket.stratabi_system.bucket
  key     = "${local.stratabi_source_value_prefix}/"
  content = ""
}

resource "aws_s3_object" "tmp_prefix" {
  bucket  = aws_s3_bucket.stratabi_system.bucket
  key     = "${local.stratabi_tmp_prefix}/"
  content = ""
}

# ----------------------------------------------------------------------------
# Lambda execution role + policies
# ----------------------------------------------------------------------------
resource "aws_iam_role" "stratabi_lambda_role" {
  name = "${var.name_prefix}-lambda-role"

  assume_role_policy = jsonencode({
    Version = "2012-10-17",
    Statement = [
      {
        Effect    = "Allow"
        Principal = { Service = "lambda.amazonaws.com" }
        Action    = "sts:AssumeRole"
      }
    ]
  })
}

resource "aws_iam_role_policy_attachment" "lambda_basic" {
  role       = aws_iam_role.stratabi_lambda_role.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

resource "aws_iam_role_policy" "lambda_invoke_status_writer" {
  name = "${var.name_prefix}-lambda-invoke-status-writer-policy"
  role = aws_iam_role.stratabi_lambda_role.id

  policy = jsonencode({
    Version = "2012-10-17",
    Statement = [
      {
        Effect   = "Allow",
        Action   = ["lambda:InvokeFunction"],
        Resource = aws_lambda_function.stratabi_status_writer.arn
      }
    ]
  })
}

resource "aws_iam_role_policy" "lambda_stratabi_permissions" {
  name = "${var.name_prefix}-lambda-policy"
  role = aws_iam_role.stratabi_lambda_role.id

  policy = jsonencode({
    Version = "2012-10-17",
    Statement = [
      {
        Effect = "Allow",
        Action = [
          "dynamodb:PutItem",
          "dynamodb:UpdateItem",
          "dynamodb:GetItem"
        ],
        Resource = [
          aws_dynamodb_table.stratabi_tile_status.arn,
          "${aws_dynamodb_table.stratabi_tile_status.arn}/index/*",
          aws_dynamodb_table.stratabi_module_registry.arn,
          "${aws_dynamodb_table.stratabi_module_registry.arn}/index/*",
          aws_dynamodb_table.stratabi_source_registry.arn,
          "${aws_dynamodb_table.stratabi_source_registry.arn}/index/*"
        ]
      },
      {
        Effect = "Allow",
        Action = [
          "s3:ListBucket",
          "s3:GetBucketLocation",
          "s3:ListBucketMultipartUploads"
        ],
        Resource = [local.stratabi_bucket_arn]
      },
      {
        Effect = "Allow",
        Action = [
          "s3:PutObject",
          "s3:GetObject",
          "s3:DeleteObject",
          "s3:AbortMultipartUpload",
          "s3:ListMultipartUploadParts"
        ],
        Resource = [local.stratabi_bucket_objects]
      },
      {
        Effect = "Allow",
        Action = [
          "athena:StartQueryExecution",
          "athena:GetQueryExecution",
          "athena:GetQueryResults",
          "athena:GetWorkGroup",
          "athena:StopQueryExecution"
        ],
        Resource = "*"
      },
      {
        Effect = "Allow",
        Action = [
          "glue:GetDatabase",
          "glue:GetDatabases",
          "glue:GetTable",
          "glue:GetTables",
          "glue:GetPartition",
          "glue:GetPartitions",
          "glue:CreateDatabase",
          "glue:CreateTable",
          "glue:UpdateTable",
          "glue:DeleteTable",
          "glue:BatchCreatePartition",
          "glue:BatchDeletePartition",
          "glue:BatchGetPartition"
        ],
        Resource = "*"
      }
    ]
  })
}

# ----------------------------------------------------------------------------
# Local runtime IAM (replaces the ECS task role)
#
# The locally-run StrataBI app needs the runtime permissions the ECS task role
# used to provide. We emit BOTH:
#   * a managed policy you can attach directly to your own IAM user/role, and
#   * a dedicated assumable role (same permissions) for least-privilege / CI use.
# Bedrock is intentionally NOT included.
# ----------------------------------------------------------------------------
data "aws_iam_policy_document" "local_runtime" {
  statement {
    sid     = "S3Bucket"
    effect  = "Allow"
    actions = [
      "s3:ListBucket",
      "s3:GetBucketLocation",
      "s3:ListBucketMultipartUploads"
    ]
    resources = [local.stratabi_bucket_arn]
  }

  statement {
    sid     = "S3Objects"
    effect  = "Allow"
    actions = [
      "s3:GetObject",
      "s3:PutObject",
      "s3:DeleteObject",
      "s3:AbortMultipartUpload",
      "s3:ListMultipartUploadParts"
    ]
    resources = [local.stratabi_bucket_objects]
  }

  statement {
    sid     = "InvokeRuntimeAndModuleLambdas"
    effect  = "Allow"
    actions = ["lambda:InvokeFunction"]
    # Covers the async runner, the status writer, and customer-owned module
    # Lambdas (arbitrary names resolved from the module registry). Narrow to
    # specific ARNs or a name prefix if you prefer tighter scope.
    resources = ["*"]
  }

  statement {
    sid     = "DynamoDB"
    effect  = "Allow"
    actions = [
      "dynamodb:GetItem",
      "dynamodb:Query",
      "dynamodb:Scan",
      "dynamodb:PutItem",
      "dynamodb:UpdateItem",
      "dynamodb:DeleteItem"
    ]
    resources = [
      aws_dynamodb_table.stratabi_tile_status.arn,
      "${aws_dynamodb_table.stratabi_tile_status.arn}/index/*",
      aws_dynamodb_table.stratabi_module_registry.arn,
      "${aws_dynamodb_table.stratabi_module_registry.arn}/index/*",
      aws_dynamodb_table.stratabi_source_registry.arn,
      "${aws_dynamodb_table.stratabi_source_registry.arn}/index/*"
    ]
  }

  # The app only reads the block registry; the module installer writes it.
  statement {
    sid       = "ExternalBlockRegistryRead"
    effect    = "Allow"
    actions   = ["dynamodb:GetItem", "dynamodb:Query"]
    resources = [aws_dynamodb_table.stratabi_external_blocks.arn]
  }

  statement {
    sid     = "Glue"
    effect  = "Allow"
    actions = [
      "glue:GetDatabase",
      "glue:GetDatabases",
      "glue:GetTable",
      "glue:GetTables",
      "glue:GetPartition",
      "glue:GetPartitions",
      "glue:CreateTable",
      "glue:UpdateTable",
      "glue:DeleteTable",
      "glue:BatchCreatePartition",
      "glue:BatchDeletePartition",
      "glue:BatchGetPartition"
    ]
    resources = ["*"]
  }

  statement {
    sid     = "Athena"
    effect  = "Allow"
    actions = [
      "athena:StartQueryExecution",
      "athena:GetQueryExecution",
      "athena:GetQueryResults",
      "athena:GetWorkGroup",
      "athena:StopQueryExecution"
    ]
    resources = ["*"]
  }
}

resource "aws_iam_policy" "local_runtime" {
  name        = "${var.name_prefix}-local-runtime"
  # Keep this text, the old product name included: AWS cannot change a policy's description, so a new one
  # replaces the policy, and AWS refuses to delete a policy that is attached to your IAM user.
  description = "Runtime permissions for a locally-run StrataBI Developer Edition instance. Attach to your IAM user, or assume the companion role."
  policy      = data.aws_iam_policy_document.local_runtime.json
}

data "aws_iam_policy_document" "local_runtime_trust" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRole"]
    principals {
      type        = "AWS"
      identifiers = local.local_runtime_trust_principals
    }
  }
}

resource "aws_iam_role" "local_runtime" {
  name               = "${var.name_prefix}-local-runtime"
  description        = "Assumable role granting StrataBI SDK runtime permissions for local use."
  assume_role_policy = data.aws_iam_policy_document.local_runtime_trust.json
}

resource "aws_iam_role_policy_attachment" "local_runtime" {
  role       = aws_iam_role.local_runtime.name
  policy_arn = aws_iam_policy.local_runtime.arn
}
