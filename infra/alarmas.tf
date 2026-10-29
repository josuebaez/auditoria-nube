# Alarmas que mandan correo (vía SNS) y que el monitor de la oficina muestra.

resource "aws_cloudwatch_metric_alarm" "dlq_tareas" {
  for_each            = var.clientes
  alarm_name          = "${local.p}-${each.key}-tareas-fallidas"
  alarm_description   = "Hay tareas de ${each.value.nombre} en la cola de fallidos: revisar con oficina.py fallidas"
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateNumberOfMessagesVisible"
  dimensions          = { QueueName = aws_sqs_queue.tareas_dlq[each.key].name }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alertas.arn]
}

resource "aws_cloudwatch_metric_alarm" "tarea_atorada" {
  for_each            = var.clientes
  alarm_name          = "${local.p}-${each.key}-tarea-atorada"
  alarm_description   = "La tarea más antigua de ${each.value.nombre} lleva más de 2 horas en cola"
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateAgeOfOldestMessage"
  dimensions          = { QueueName = aws_sqs_queue.tareas[each.key].name }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 2
  threshold           = 7200
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alertas.arn]
}

resource "aws_cloudwatch_metric_alarm" "gasto_diario" {
  for_each            = var.clientes
  alarm_name          = "${local.p}-${each.key}-gasto-diario"
  alarm_description   = "Gasto de Claude de ${each.value.nombre} por encima de USD ${each.value.limite_diario_usd} en 24 h"
  namespace           = local.ns_metricas
  metric_name         = "CostoModeloUSD"
  dimensions          = { Cliente = each.key }
  statistic           = "Sum"
  period              = 86400
  evaluation_periods  = 1
  threshold           = each.value.limite_diario_usd
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alertas.arn]
}

resource "aws_cloudwatch_metric_alarm" "dlq_resultados" {
  alarm_name          = "${local.p}-resultados-fallidos"
  alarm_description   = "Hay resultados que la oficina no pudo procesar"
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateNumberOfMessagesVisible"
  dimensions          = { QueueName = aws_sqs_queue.resultados_dlq.name }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alertas.arn]
}

resource "aws_cloudwatch_metric_alarm" "despachador_errores" {
  alarm_name          = "${local.p}-despachador-errores"
  alarm_description   = "El despachador falló 3 veces seguidas: no se están lanzando trabajadores"
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = aws_lambda_function.despachador.function_name }
  statistic           = "Sum"
  period              = 60
  evaluation_periods  = 3
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alertas.arn]
}

resource "aws_cloudwatch_metric_alarm" "resultados_sin_leer" {
  alarm_name          = "${local.p}-resultados-sin-leer"
  alarm_description   = "Hay resultados esperando más de 1 hora: ¿está encendida la PC de la oficina / Hermes?"
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateAgeOfOldestMessage"
  dimensions          = { QueueName = aws_sqs_queue.resultados.name }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 2
  threshold           = 3600
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alertas.arn]
}
