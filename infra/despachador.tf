# El despachador corre cada minuto:
#   1. Mira cuántas tareas hay en la cola de cada cliente y lanza trabajadores
#      de AWS Batch hasta el tope del cliente (crecen en el pico, bajan a cero).
#   2. Revisa los trabajos de lotes de Claude pendientes; cuando terminan,
#      encola la tarea "capa2_recoger".
#   3. Respeta el cortacircuito: si el cliente pasó su límite diario o mensual,
#      no lanza trabajadores nuevos y avisa una vez por SNS.

data "archive_file" "despachador" {
  type        = "zip"
  source_file = "${path.module}/lambda/despachador.py"
  output_path = "${path.module}/.build/despachador.zip"
}

data "aws_iam_policy_document" "confianza_lambda" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "despachador" {
  name               = "${local.p}-despachador"
  assume_role_policy = data.aws_iam_policy_document.confianza_lambda.json
}

resource "aws_iam_role_policy_attachment" "despachador_logs" {
  role       = aws_iam_role.despachador.name
  policy_arn = "arn:${data.aws_partition.actual.partition}:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

data "aws_iam_policy_document" "despachador" {
  statement {
    actions   = ["sqs:GetQueueAttributes", "sqs:SendMessage"]
    resources = [for q in aws_sqs_queue.tareas : q.arn]
  }
  statement {
    actions   = ["batch:SubmitJob", "batch:ListJobs", "batch:TagResource"]
    resources = ["*"]
  }
  statement {
    actions   = ["dynamodb:Query", "dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem"]
    resources = [aws_dynamodb_table.control.arn]
  }
  statement {
    actions   = ["bedrock:GetModelInvocationJob"]
    resources = ["*"]
  }
  statement {
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.alertas.arn]
  }
  statement {
    actions   = ["cloudwatch:PutMetricData"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "cloudwatch:namespace"
      values   = [local.ns_metricas]
    }
  }
}

resource "aws_iam_role_policy" "despachador" {
  name   = "permisos-despachador"
  role   = aws_iam_role.despachador.id
  policy = data.aws_iam_policy_document.despachador.json
}

resource "aws_cloudwatch_log_group" "despachador" {
  name              = "/aws/lambda/${local.p}-despachador"
  retention_in_days = 30
}

resource "aws_lambda_function" "despachador" {
  function_name    = "${local.p}-despachador"
  role             = aws_iam_role.despachador.arn
  runtime          = "python3.12"
  handler          = "despachador.handler"
  filename         = data.archive_file.despachador.output_path
  source_code_hash = data.archive_file.despachador.output_base64sha256
  timeout          = 55
  memory_size      = 256
  # Corre cada minuto con tope de 55 s, así que dos ejecuciones no se enciman.
  # (No se reserva concurrencia: en cuentas nuevas con límite 10 fallaría.)

  environment {
    variables = {
      CLIENTES                = jsonencode(local.clientes_despachador)
      JOB_QUEUE               = aws_batch_job_queue.principal.arn
      TABLA_CONTROL           = aws_dynamodb_table.control.name
      MENSAJES_POR_TRABAJADOR = tostring(var.mensajes_por_trabajador)
      SNS_ALERTAS             = aws_sns_topic.alertas.arn
      BEDROCK_REGION          = local.bedrock_region
      METRICAS_NS             = local.ns_metricas
      PROYECTO                = local.p
    }
  }

  depends_on = [aws_cloudwatch_log_group.despachador]
}

# Sin reintentos automáticos de la invocación: el despachador ya corre cada minuto, y un reintento
# se encimaría con la ejecución siguiente (doble revisión de la cola).
resource "aws_lambda_function_event_invoke_config" "despachador" {
  function_name                = aws_lambda_function.despachador.function_name
  maximum_retry_attempts       = 0
  maximum_event_age_in_seconds = 60
}

resource "aws_cloudwatch_event_rule" "cada_minuto" {
  name                = "${local.p}-despachador"
  schedule_expression = "rate(1 minute)"
}

resource "aws_cloudwatch_event_target" "despachador" {
  rule = aws_cloudwatch_event_rule.cada_minuto.name
  arn  = aws_lambda_function.despachador.arn
}

resource "aws_lambda_permission" "eventbridge" {
  statement_id  = "PermitirEventBridge"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.despachador.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.cada_minuto.arn
}
