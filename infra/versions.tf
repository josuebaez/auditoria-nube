terraform {
  required_version = ">= 1.6"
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

  # Estado remoto recomendado: un bucket S3 con bloqueo. Descomentar y llenar
  # antes del primer `apply` de producción.
  # backend "s3" {
  #   bucket       = "<bucket-de-estado-terraform>"
  #   key          = "auditoria-nube/terraform.tfstate"
  #   region       = "us-east-1"
  #   use_lockfile = true
  # }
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
