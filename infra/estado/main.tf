# Bucket para el estado de Terraform de infra/ (se crea una sola vez, antes que todo lo demás).
#
#   cd infra/estado
#   terraform init && terraform apply
#   terraform output -raw backend_hcl > ../backend.hcl
#   cd .. && terraform init -backend-config=backend.hcl
#
# El estado describe toda la infraestructura: vive en la nube (cifrado, con historial y con
# bloqueo para que dos personas no apliquen a la vez), no en la PC ni en OneDrive.

terraform {
  required_version = ">= 1.10"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.70"
    }
  }
}

variable "region" {
  type    = string
  default = "us-east-1"
}

variable "proyecto" {
  type    = string
  default = "auditoria"
}

provider "aws" {
  region = var.region
  default_tags {
    tags = { Proyecto = var.proyecto, Administrado = "terraform" }
  }
}

data "aws_caller_identity" "actual" {}

resource "aws_s3_bucket" "estado" {
  bucket = "${var.proyecto}-tfstate-${data.aws_caller_identity.actual.account_id}"
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_versioning" "estado" {
  bucket = aws_s3_bucket.estado.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "estado" {
  bucket = aws_s3_bucket.estado.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_public_access_block" "estado" {
  bucket                  = aws_s3_bucket.estado.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "estado" {
  bucket = aws_s3_bucket.estado.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

output "backend_hcl" {
  description = "Configuración del backend de infra/: guardarla en infra/backend.hcl"
  value       = <<-EOT
    bucket       = "${aws_s3_bucket.estado.bucket}"
    key          = "auditoria-nube/terraform.tfstate"
    region       = "${var.region}"
    encrypt      = true
    use_lockfile = true
  EOT
}
