output "ecr_repositorio" {
  description = "Destino de worker/build_push.sh"
  value       = aws_ecr_repository.trabajador.repository_url
}

output "usuario_oficina" {
  value = aws_iam_user.oficina.name
}

# Toda la configuración que necesitan oficina.py y monitor.py.
# Guardarla con:  terraform output -json config_oficina > ../oficina/infra.json
output "config_oficina" {
  value = {
    proyecto           = local.p
    region             = var.region
    bedrock_region     = local.bedrock_region
    modelo_id          = var.modelo_id
    precios_modelo     = var.precios_modelo
    tabla_control      = aws_dynamodb_table.control.name
    cola_resultados    = aws_sqs_queue.resultados.url
    dlq_resultados     = aws_sqs_queue.resultados_dlq.url
    job_queue          = aws_batch_job_queue.principal.name
    entornos_computo   = [aws_batch_compute_environment.spot.compute_environment_name, aws_batch_compute_environment.bajo_demanda.compute_environment_name]
    grupo_logs         = aws_cloudwatch_log_group.trabajadores.name
    metricas_ns        = local.ns_metricas
    politica_corte     = aws_iam_policy.denegar_modelo.arn
    presupuesto_cuenta = aws_budgets_budget.cuenta.name
    clientes = {
      for k, c in var.clientes : k => {
        nombre             = c.nombre
        bucket             = aws_s3_bucket.cliente[k].bucket
        cola_tareas        = aws_sqs_queue.tareas[k].url
        dlq_tareas         = aws_sqs_queue.tareas_dlq[k].url
        job_definition     = aws_batch_job_definition.trabajador[k].name
        rol_trabajo        = aws_iam_role.trabajo[k].name
        presupuesto        = aws_budgets_budget.cliente[k].name
        limite_mensual_usd = c.limite_mensual_usd
        limite_diario_usd  = c.limite_diario_usd
        max_trabajadores   = c.max_trabajadores
        perfil             = c.perfil
      }
    }
  }
}
