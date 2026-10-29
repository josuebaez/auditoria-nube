# Avisos en cada plan (no detienen el despliegue).
check "imagen_publicada" {
  assert {
    condition     = var.imagen_tag != "sin-imagen"
    error_message = "Aún no hay imagen del trabajador: correr worker/build_push.sh <Motor> y después terraform apply. Sin imagen, las máquinas no pueden arrancar."
  }
}

check "bedrock_misma_region" {
  assert {
    condition     = local.bedrock_region == var.region
    error_message = "bedrock_region (${local.bedrock_region}) es distinta de region (${var.region}). Los trabajos por lotes de Bedrock leen y escriben en el bucket del cliente, que debe estar en la misma región que el trabajo: confirmarlo antes de usar regiones distintas."
  }
}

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
