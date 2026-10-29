# --------------------------------------------------------------------------
# Registro de la imagen del trabajador
# --------------------------------------------------------------------------
# Etiquetas inmutables: la etiqueta es la huella del Motor y del trabajador; una vez publicada no
# se puede reescribir con otro contenido.
resource "aws_ecr_repository" "trabajador" {
  name                 = "${local.p}-trabajador"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = false
  image_scanning_configuration {
    scan_on_push = true
  }
  encryption_configuration {
    encryption_type = "AES256"
  }
}

resource "aws_ecr_lifecycle_policy" "trabajador" {
  repository = aws_ecr_repository.trabajador.name
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "Conservar las 20 imágenes más recientes"
      selection = {
        tagStatus   = "any"
        countType   = "imageCountMoreThan"
        countNumber = 20
      }
      action = { type = "expire" }
    }]
  })
}

# --------------------------------------------------------------------------
# Un bucket por cliente
#
#   paquetes/<lote>/<version>/manifiesto.json      lo que sube la oficina
#   paquetes/<lote>/<version>/referencias.tar.gz   plan, universo, registro...
#   paquetes/<lote>/pdf/<sha256>.pdf               PDF por contenido (no se resuben)
#   bedrock/entrada|jobs|salida/...                 lotes de Claude (temporales)
#   resultados/<lote>/<version>/...                 hallazgos y Excel oficial
# --------------------------------------------------------------------------
resource "aws_s3_bucket" "cliente" {
  for_each      = var.clientes
  bucket        = "${local.p}-${each.key}-${local.cuenta}"
  force_destroy = false
  tags          = { Cliente = each.key }
}

resource "aws_s3_bucket_ownership_controls" "cliente" {
  for_each = var.clientes
  bucket   = aws_s3_bucket.cliente[each.key].id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_public_access_block" "cliente" {
  for_each                = var.clientes
  bucket                  = aws_s3_bucket.cliente[each.key].id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "cliente" {
  for_each = var.clientes
  bucket   = aws_s3_bucket.cliente[each.key].id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "cliente" {
  for_each = var.clientes
  bucket   = aws_s3_bucket.cliente[each.key].id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
    bucket_key_enabled = true
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "cliente" {
  for_each = var.clientes
  bucket   = aws_s3_bucket.cliente[each.key].id

  rule {
    id     = "paquetes"
    status = "Enabled"
    filter {
      prefix = "paquetes/"
    }
    expiration {
      days = var.retencion_paquetes_dias
    }
    noncurrent_version_expiration {
      noncurrent_days = 3
    }
  }

  rule {
    id     = "bedrock-temporal"
    status = "Enabled"
    filter {
      prefix = "bedrock/"
    }
    expiration {
      days = 7
    }
    noncurrent_version_expiration {
      noncurrent_days = 1
    }
  }

  rule {
    id     = "resultados"
    status = "Enabled"
    filter {
      prefix = "resultados/"
    }
    expiration {
      days = var.retencion_resultados_dias
    }
    noncurrent_version_expiration {
      noncurrent_days = 30
    }
  }

  rule {
    id     = "subidas-incompletas"
    status = "Enabled"
    filter {}
    abort_incomplete_multipart_upload {
      days_after_initiation = 2
    }
  }
}

resource "aws_s3_bucket_policy" "cliente" {
  for_each = var.clientes
  bucket   = aws_s3_bucket.cliente[each.key].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "SoloTLS"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource = [
        aws_s3_bucket.cliente[each.key].arn,
        "${aws_s3_bucket.cliente[each.key].arn}/*",
      ]
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }]
  })
  depends_on = [aws_s3_bucket_public_access_block.cliente]
}
