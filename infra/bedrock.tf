# Rol que Bedrock asume para leer el JSONL de entrada y escribir la salida de
# los trabajos por lotes. Uno por cliente: solo ve la carpeta bedrock/ de su
# bucket.
#
# Antes del primer uso hay que habilitar el acceso a los modelos de Anthropic
# en la consola de Bedrock (Model access) de la región var.bedrock_region.

data "aws_iam_policy_document" "confianza_bedrock" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["bedrock.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.cuenta]
    }
    condition {
      test     = "ArnLike"
      variable = "aws:SourceArn"
      values   = ["arn:${data.aws_partition.actual.partition}:bedrock:*:${local.cuenta}:model-invocation-job/*"]
    }
  }
}

resource "aws_iam_role" "bedrock_lotes" {
  for_each           = var.clientes
  name               = "${local.p}-${each.key}-bedrock-lotes"
  assume_role_policy = data.aws_iam_policy_document.confianza_bedrock.json
  tags               = { Cliente = each.key }
}

data "aws_iam_policy_document" "bedrock_lotes" {
  for_each = var.clientes
  statement {
    sid       = "LeerEntrada"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.cliente[each.key].arn}/bedrock/*"]
  }
  statement {
    sid       = "EscribirSalida"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.cliente[each.key].arn}/bedrock/salida/*"]
  }
  statement {
    sid       = "Listar"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.cliente[each.key].arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["bedrock/*"]
    }
  }
}

resource "aws_iam_role_policy" "bedrock_lotes" {
  for_each = var.clientes
  name     = "s3-bedrock"
  role     = aws_iam_role.bedrock_lotes[each.key].id
  policy   = data.aws_iam_policy_document.bedrock_lotes[each.key].json
}

# Política de corte: se adjunta automáticamente al rol del trabajador cuando
# el presupuesto mensual del cliente llega al 100% (presupuestos.tf), o a mano
# con `oficina.py corte --cliente X --activar`.
resource "aws_iam_policy" "denegar_modelo" {
  name        = "${local.p}-denegar-modelo"
  description = "Corte de gasto: niega llamadas a Claude en Bedrock"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid      = "CorteDeGasto"
      Effect   = "Deny"
      Action   = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream", "bedrock:CreateModelInvocationJob"]
      Resource = "*"
    }]
  })
}
