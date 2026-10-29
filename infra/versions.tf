terraform {
  required_version = ">= 1.10"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.70"
    }
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.4"
    }
  }

  # Estado en la nube (bucket cifrado, con historial y bloqueo). Los datos del bucket van en
  # backend.hcl, que genera infra/estado/:  terraform init -backend-config=backend.hcl
  backend "s3" {}
}

provider "aws" {
  region = var.region
  default_tags {
    tags = {
      Proyecto     = var.proyecto
      Administrado = "terraform"
    }
  }
}
