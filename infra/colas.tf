# --------------------------------------------------------------------------
# Colas por cliente: tareas + cola de fallidos (DLQ)
# Las tareas solo llevan referencias al paquete en S3 (ficha de reclamo).
# --------------------------------------------------------------------------
resource "aws_sqs_queue" "tareas_dlq" {
  for_each                  = var.clientes
  name                      = "${local.p}-${each.key}-tareas-dlq"
  message_retention_seconds = 1209600 # 14 días
  sqs_managed_sse_enabled   = true
  tags                      = { Cliente = each.key }
}

resource "aws_sqs_queue" "tareas" {
  for_each                   = var.clientes
  name                       = "${local.p}-${each.key}-tareas"
  visibility_timeout_seconds = var.visibilidad_segundos
  message_retention_seconds  = 345600 # 4 días
  receive_wait_time_seconds  = 20
  sqs_managed_sse_enabled    = true
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.tareas_dlq[each.key].arn
    maxReceiveCount     = var.max_intentos
  })
  tags = { Cliente = each.key }
}

resource "aws_sqs_queue_redrive_allow_policy" "tareas_dlq" {
  for_each  = var.clientes
  queue_url = aws_sqs_queue.tareas_dlq[each.key].id
  redrive_allow_policy = jsonencode({
    redrivePermission = "byQueue"
    sourceQueueArns   = [aws_sqs_queue.tareas[each.key].arn]
  })
}

# --------------------------------------------------------------------------
# Cola de resultados (una para todos; cada mensaje dice de qué cliente es)
# La consume la oficina (Hermes o oficina/oficina.py resultados).
# --------------------------------------------------------------------------
resource "aws_sqs_queue" "resultados_dlq" {
  name                      = "${local.p}-resultados-dlq"
  message_retention_seconds = 1209600
  sqs_managed_sse_enabled   = true
}

resource "aws_sqs_queue" "resultados" {
  name                       = "${local.p}-resultados"
  visibility_timeout_seconds = 300
  message_retention_seconds  = 1209600
  receive_wait_time_seconds  = 20
  sqs_managed_sse_enabled    = true
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.resultados_dlq.arn
    maxReceiveCount     = 10
  })
}

# --------------------------------------------------------------------------
# Tabla de control (DynamoDB, pago por uso)
#
#   pk = TAREA#<cliente>   sk = <task_id>                 idempotencia de tareas
#   pk = ETAPA#<cliente>   sk = <lote>#<version>#<etapa>   avance (total / hechas)
#   pk = COSTO#<cliente>   sk = MES#aaaa-mm | DIA#aaaa-mm-dd  gasto acumulado
#   pk = JOB#<cliente>     sk = <nombre del trabajo Bedrock> lotes de Claude
#   pk = CORTE#<cliente>   sk = ESTADO                      cortacircuito activo
# --------------------------------------------------------------------------
resource "aws_dynamodb_table" "control" {
  name         = "${local.p}-control"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"
  range_key    = "sk"

  attribute {
    name = "pk"
    type = "S"
  }
  attribute {
    name = "sk"
    type = "S"
  }

  ttl {
    attribute_name = "expira"
    enabled        = true
  }

  point_in_time_recovery {
    enabled = true
  }

  server_side_encryption {
    enabled = true
  }
}

resource "aws_cloudwatch_log_group" "trabajadores" {
  name              = "/aws/batch/${local.p}"
  retention_in_days = 30
}
