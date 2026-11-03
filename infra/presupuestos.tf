# --------------------------------------------------------------------------
# Tema de alertas
# Los correos reciben un mensaje de confirmación de AWS: hay que aceptarlo.
# --------------------------------------------------------------------------
resource "aws_sns_topic" "alertas" {
  name = "${local.p}-alertas"
}

resource "aws_sns_topic_policy" "alertas" {
  arn = aws_sns_topic.alertas.arn
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "PresupuestosYAlarmas"
        Effect    = "Allow"
        Principal = { Service = ["budgets.amazonaws.com", "cloudwatch.amazonaws.com"] }
        Action    = "SNS:Publish"
        Resource  = aws_sns_topic.alertas.arn
        Condition = { StringEquals = { "aws:SourceAccount" = local.cuenta } }
      },
      {
        Sid       = "Cuenta"
        Effect    = "Allow"
        Principal = { AWS = "arn:${data.aws_partition.actual.partition}:iam::${local.cuenta}:root" }
        Action    = ["SNS:Publish", "SNS:Subscribe", "SNS:GetTopicAttributes"]
        Resource  = aws_sns_topic.alertas.arn
      },
    ]
  })
}

locals {
  correos_todos = distinct(concat(var.correos_operacion, flatten([for c in values(var.clientes) : c.correos_alerta])))
}

resource "aws_sns_topic_subscription" "correo" {
  for_each  = toset(local.correos_todos)
  topic_arn = aws_sns_topic.alertas.arn
  protocol  = "email"
  endpoint  = each.value
}

# --------------------------------------------------------------------------
# Presupuesto por cliente (por etiqueta Cliente)
#
# IMPORTANTE: la etiqueta "Cliente" debe activarse como etiqueta de asignación
# de costos en Billing > Cost allocation tags; si no, el presupuesto ve 0.
# Los costos de Claude en Bedrock se facturan como producto de Marketplace y
# pueden no llevar la etiqueta; por eso el corte en tiempo real lo hace el
# propio sistema (tabla de control) y este presupuesto es la segunda capa.
# --------------------------------------------------------------------------
resource "aws_budgets_budget" "cliente" {
  for_each     = var.clientes
  name         = "${local.p}-${each.key}"
  budget_type  = "COST"
  limit_amount = tostring(each.value.limite_mensual_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  cost_filter {
    name   = "TagKeyValue"
    values = [format("user:Cliente$%s", each.key)] # formato de Budgets: user:<etiqueta>$<valor>
  }

  notification {
    comparison_operator       = "GREATER_THAN"
    threshold                 = 80
    threshold_type            = "PERCENTAGE"
    notification_type         = "FORECASTED"
    subscriber_sns_topic_arns = [aws_sns_topic.alertas.arn]
  }

  notification {
    comparison_operator       = "GREATER_THAN"
    threshold                 = 100
    threshold_type            = "PERCENTAGE"
    notification_type         = "ACTUAL"
    subscriber_sns_topic_arns = [aws_sns_topic.alertas.arn]
  }
}

# Presupuesto de toda la cuenta: suma de los límites de los clientes + 10%.
# Este sí incluye Claude, aunque venga por Marketplace.
resource "aws_budgets_budget" "cuenta" {
  name         = "${local.p}-cuenta"
  budget_type  = "COST"
  limit_amount = tostring(ceil(sum([for c in values(var.clientes) : c.limite_mensual_usd]) * 1.1))
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  notification {
    comparison_operator       = "GREATER_THAN"
    threshold                 = 50
    threshold_type            = "PERCENTAGE"
    notification_type         = "ACTUAL"
    subscriber_sns_topic_arns = [aws_sns_topic.alertas.arn]
  }
  notification {
    comparison_operator       = "GREATER_THAN"
    threshold                 = 90
    threshold_type            = "PERCENTAGE"
    notification_type         = "FORECASTED"
    subscriber_sns_topic_arns = [aws_sns_topic.alertas.arn]
  }
  notification {
    comparison_operator       = "GREATER_THAN"
    threshold                 = 100
    threshold_type            = "PERCENTAGE"
    notification_type         = "ACTUAL"
    subscriber_sns_topic_arns = [aws_sns_topic.alertas.arn]
  }
}

# --------------------------------------------------------------------------
# Corte automático: al 100% real del presupuesto del cliente, AWS adjunta la
# política de denegación a su rol de trabajo. Para reanudar: quitar la
# política (oficina.py corte --cliente X --desactivar) o subir el límite.
# --------------------------------------------------------------------------
data "aws_iam_policy_document" "confianza_budgets" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["budgets.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "budgets_acciones" {
  count              = var.habilitar_corte_presupuesto ? 1 : 0
  name               = "${local.p}-budgets-acciones"
  assume_role_policy = data.aws_iam_policy_document.confianza_budgets.json
}

resource "aws_iam_role_policy" "budgets_acciones" {
  count = var.habilitar_corte_presupuesto ? 1 : 0
  name  = "adjuntar-corte"
  role  = aws_iam_role.budgets_acciones[0].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["iam:AttachRolePolicy", "iam:DetachRolePolicy"]
      Resource = [for r in aws_iam_role.trabajo : r.arn]
      Condition = {
        ArnEquals = { "iam:PolicyARN" = aws_iam_policy.denegar_modelo.arn }
      }
    }]
  })
}

resource "aws_budgets_budget_action" "corte" {
  for_each           = var.habilitar_corte_presupuesto ? var.clientes : {}
  budget_name        = aws_budgets_budget.cliente[each.key].name
  action_type        = "APPLY_IAM_POLICY"
  approval_model     = "AUTOMATIC"
  notification_type  = "ACTUAL"
  execution_role_arn = aws_iam_role.budgets_acciones[0].arn

  action_threshold {
    action_threshold_type  = "PERCENTAGE"
    action_threshold_value = 100
  }

  definition {
    iam_action_definition {
      policy_arn = aws_iam_policy.denegar_modelo.arn
      roles      = [aws_iam_role.trabajo[each.key].name]
    }
  }

  subscriber {
    address           = aws_sns_topic.alertas.arn
    subscription_type = "SNS"
  }
}
