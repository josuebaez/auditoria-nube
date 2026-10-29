data "aws_caller_identity" "actual" {}
data "aws_partition" "actual" {}

locals {
  p              = var.proyecto
  cuenta         = data.aws_caller_identity.actual.account_id
  bedrock_region = var.bedrock_region != "" ? var.bedrock_region : var.region
  imagen         = "${aws_ecr_repository.trabajador.repository_url}:${var.imagen_tag}"
  ns_metricas    = "AuditoriaNube"

  # El despachador recibe la configuración de todos los clientes.
  clientes_despachador = {
    for k, c in var.clientes : k => {
      cola_tareas      = aws_sqs_queue.tareas[k].url
      job_definition   = aws_batch_job_definition.trabajador[k].arn
      max_trabajadores = c.max_trabajadores
      limite_mensual   = c.limite_mensual_usd
      limite_diario    = c.limite_diario_usd
    }
  }
}
