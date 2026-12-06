# Offline check: plans the module against mocked providers (no AWS, no credentials).
#   bash ../scripts/build.sh && tofu init -backend=false && tofu test
mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = { account_id = "111111111111" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws" }
  }
  mock_data "aws_region" {
    defaults = { region = "us-east-1" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::111111111111:role/mock" }
  }
  mock_data "aws_lambda_layer_version" {
    defaults = { arn = "arn:aws:lambda:us-east-1:111111111111:layer:stratabi-awswrangler-py313-arm64:1" }
  }
}

mock_provider "archive" {
  mock_data "archive_file" {
    defaults = { output_base64sha256 = "bW9jaw==" }
  }
}

run "plan_defaults" {
  command = plan

  assert {
    condition     = length(aws_lambda_function.fn) == 1
    error_message = "one function per entry in module.json lambdas[]"
  }

  assert {
    condition     = alltrue([for f in aws_lambda_function.fn : f.architectures[0] == "arm64"])
    error_message = "functions run on arm64"
  }

  assert {
    condition     = output.stratabi_system_bucket == "stratabi-system-111111111111"
    error_message = "the system bucket derives from name_prefix and the account"
  }
}

run "least_privilege" {
  command = plan

  # Each role may write its own logs and tile results, and nothing else.
  assert {
    condition = alltrue([for f in aws_iam_role_policy.fn :
      length(jsondecode(f.policy).Statement) == 2])
    error_message = "two statements per role: own logs, tile results"
  }
}

run "layer_override" {
  command = plan
  variables {
    pandas_layer_arn = "arn:aws:lambda:eu-west-1:222222222222:layer:my-pandas:3"
  }

  assert {
    condition     = alltrue([for f in aws_lambda_function.fn : f.layers[0] == "arn:aws:lambda:eu-west-1:222222222222:layer:my-pandas:3"])
    error_message = "pandas_layer_arn replaces the default layer lookup"
  }
}
