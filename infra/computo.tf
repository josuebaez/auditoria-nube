# --------------------------------------------------------------------------
# Roles de las máquinas (compartidos)
# --------------------------------------------------------------------------
data "aws_iam_policy_document" "confianza_ec2" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "instancia" {
  name               = "${local.p}-instancia"
  assume_role_policy = data.aws_iam_policy_document.confianza_ec2.json
}

resource "aws_iam_role_policy_attachment" "instancia_ecs" {
  role       = aws_iam_role.instancia.name
  policy_arn = "arn:${data.aws_partition.actual.partition}:iam::aws:policy/service-role/AmazonEC2ContainerServiceforEC2Role"
}

resource "aws_iam_instance_profile" "instancia" {
  name = "${local.p}-instancia"
  role = aws_iam_role.instancia.name
}

data "aws_iam_policy_document" "confianza_ecs_tareas" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "ejecucion" {
  name               = "${local.p}-ejecucion"
  assume_role_policy = data.aws_iam_policy_document.confianza_ecs_tareas.json
}

resource "aws_iam_role_policy_attachment" "ejecucion" {
  role       = aws_iam_role.ejecucion.name
  policy_arn = "arn:${data.aws_partition.actual.partition}:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

# --------------------------------------------------------------------------
# Plantilla de lanzamiento: disco cifrado de 60 GB, IMDSv2 obligatorio
# --------------------------------------------------------------------------
resource "aws_launch_template" "trabajador" {
  name = "${local.p}-trabajador"

  block_device_mappings {
    device_name = "/dev/xvda"
    ebs {
      volume_size           = 60
      volume_type           = "gp3"
      encrypted             = true
      delete_on_termination = true
    }
  }

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 2
  }

  # Cuando AWS va a reclamar una máquina Spot (aviso de ~2 min), ECS detiene el contenedor con
  # SIGTERM y el trabajador devuelve su tarea a la cola en ese momento (auditor/main.py), en vez
  # de que la tarea espere a que venza su visibilidad. AWS Batch exige el formato MIME multipart.
  user_data = base64encode(<<-EOT
    MIME-Version: 1.0
    Content-Type: multipart/mixed; boundary="==LIMITE=="

    --==LIMITE==
    Content-Type: text/x-shellscript; charset="us-ascii"

    #!/bin/bash
    echo ECS_ENABLE_SPOT_INSTANCE_DRAINING=true >> /etc/ecs/ecs.config

    --==LIMITE==--
  EOT
  )

  tag_specifications {
    resource_type = "instance"
    tags = {
      Name     = "${local.p}-trabajador"
      Proyecto = var.proyecto
    }
  }
}

# --------------------------------------------------------------------------
# Entornos de cómputo: Spot primero, bajo demanda como respaldo
# --------------------------------------------------------------------------
resource "aws_batch_compute_environment" "spot" {
  compute_environment_name_prefix = "${local.p}-spot-"
  type                            = "MANAGED"
  state                           = "ENABLED" # sin Spot no se apaga (Batch no deja crearlo apagado): queda fuera de la cola

  compute_resources {
    type                = "SPOT"
    allocation_strategy = "SPOT_PRICE_CAPACITY_OPTIMIZED"
    min_vcpus           = 0
    max_vcpus           = var.max_vcpus_spot
    instance_type       = var.tipos_instancia
    instance_role       = aws_iam_instance_profile.instancia.arn
    subnets             = aws_subnet.publica[*].id
    security_group_ids  = [aws_security_group.trabajadores.id]
    launch_template {
      launch_template_id = aws_launch_template.trabajador.id
      version            = aws_launch_template.trabajador.latest_version
    }
    # Amazon Linux 2023 optimizado para ECS (el AL2 por omisión está por quedar sin soporte).
    ec2_configuration {
      image_type = "ECS_AL2023"
    }
    tags = {
      Name       = "${local.p}-trabajador-spot"
      Proyecto   = var.proyecto
      TipoCompra = "spot"
    }
  }

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_batch_compute_environment" "bajo_demanda" {
  compute_environment_name_prefix = "${local.p}-demanda-"
  type                            = "MANAGED"
  state                           = "ENABLED"

  compute_resources {
    type                = "EC2"
    allocation_strategy = "BEST_FIT_PROGRESSIVE"
    min_vcpus           = 0
    max_vcpus           = var.max_vcpus_bajo_demanda
    instance_type       = var.tipos_instancia
    instance_role       = aws_iam_instance_profile.instancia.arn
    subnets             = aws_subnet.publica[*].id
    security_group_ids  = [aws_security_group.trabajadores.id]
    launch_template {
      launch_template_id = aws_launch_template.trabajador.id
      version            = aws_launch_template.trabajador.latest_version
    }
    # Amazon Linux 2023 optimizado para ECS (el AL2 por omisión está por quedar sin soporte).
    ec2_configuration {
      image_type = "ECS_AL2023"
    }
    tags = {
      Name       = "${local.p}-trabajador-demanda"
      Proyecto   = var.proyecto
      TipoCompra = "bajo-demanda"
    }
  }

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_batch_job_queue" "principal" {
  name     = "${local.p}-cola-trabajos"
  state    = "ENABLED"
  priority = 1

  dynamic "compute_environment_order" {
    for_each = var.usar_spot ? [aws_batch_compute_environment.spot.arn] : []
    content {
      order               = 1
      compute_environment = compute_environment_order.value
    }
  }
  compute_environment_order {
    order               = 2
    compute_environment = aws_batch_compute_environment.bajo_demanda.arn
  }
}

# --------------------------------------------------------------------------
# Rol del trabajador, uno por cliente: solo ve su bucket, su cola y su parte
# de la tabla de control.
# --------------------------------------------------------------------------
resource "aws_iam_role" "trabajo" {
  for_each           = var.clientes
  name               = "${local.p}-${each.key}-trabajo"
  assume_role_policy = data.aws_iam_policy_document.confianza_ecs_tareas.json
  tags               = { Cliente = each.key }
}

data "aws_iam_policy_document" "trabajo" {
  for_each = var.clientes

  statement {
    sid       = "BucketDelCliente"
    actions   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:GetObjectTagging", "s3:PutObjectTagging"]
    resources = ["${aws_s3_bucket.cliente[each.key].arn}/*"]
  }
  statement {
    sid       = "ListarBucketDelCliente"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.cliente[each.key].arn]
  }
  statement {
    sid = "ColaDelCliente"
    actions = [
      "sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:ChangeMessageVisibility",
      "sqs:GetQueueAttributes", "sqs:SendMessage",
    ]
    resources = [aws_sqs_queue.tareas[each.key].arn]
  }
  statement {
    sid       = "PublicarResultados"
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.resultados.arn]
  }
  statement {
    sid = "TablaDeControlSoloSuParte"
    actions = [
      "dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem",
      "dynamodb:Query", "dynamodb:DeleteItem",
    ]
    resources = [aws_dynamodb_table.control.arn]
    condition {
      test     = "ForAllValues:StringLike"
      variable = "dynamodb:LeadingKeys"
      values   = ["*#${each.key}"]
    }
  }
  statement {
    sid       = "CupoDelModeloCompartido" # contador por minuto de las llamadas a Claude de toda la cuenta
    actions   = ["dynamodb:UpdateItem"]
    resources = [aws_dynamodb_table.control.arn]
    condition {
      test     = "ForAllValues:StringEquals"
      variable = "dynamodb:LeadingKeys"
      values   = ["CUPO#cuenta"]
    }
  }
  statement {
    sid       = "Metricas"
    actions   = ["cloudwatch:PutMetricData"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "cloudwatch:namespace"
      values   = [local.ns_metricas]
    }
  }
  statement {
    sid = "ClaudeBajoDemanda"
    actions = [
      "bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream",
    ]
    resources = [
      "arn:${data.aws_partition.actual.partition}:bedrock:*::foundation-model/*",
      "arn:${data.aws_partition.actual.partition}:bedrock:*:${local.cuenta}:inference-profile/*",
    ]
  }
  statement {
    sid = "ClaudePorLotes"
    actions = [
      "bedrock:CreateModelInvocationJob", "bedrock:GetModelInvocationJob",
      "bedrock:ListModelInvocationJobs", "bedrock:StopModelInvocationJob",
      "bedrock:TagResource",
    ]
    resources = ["*"]
  }
  statement {
    sid       = "PasarRolDeLotes"
    actions   = ["iam:PassRole"]
    resources = [aws_iam_role.bedrock_lotes[each.key].arn]
    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["bedrock.amazonaws.com"]
    }
  }
}

resource "aws_iam_role_policy" "trabajo" {
  for_each = var.clientes
  name     = "permisos-trabajo"
  role     = aws_iam_role.trabajo[each.key].id
  policy   = data.aws_iam_policy_document.trabajo[each.key].json
}

# --------------------------------------------------------------------------
# Definición de trabajo por cliente (misma imagen, distinto rol y entorno)
# --------------------------------------------------------------------------
resource "aws_batch_job_definition" "trabajador" {
  for_each              = var.clientes
  name                  = "${local.p}-${each.key}"
  type                  = "container"
  platform_capabilities = ["EC2"]
  propagate_tags        = true
  tags                  = { Cliente = each.key }

  retry_strategy {
    attempts = 3
    evaluate_on_exit {
      on_status_reason = "Host EC2*"
      action           = "RETRY"
    }
    evaluate_on_exit {
      on_reason = "*"
      action    = "EXIT"
    }
  }

  timeout {
    attempt_duration_seconds = 4 * 3600
  }

  container_properties = jsonencode({
    image            = local.imagen
    jobRoleArn       = aws_iam_role.trabajo[each.key].arn
    executionRoleArn = aws_iam_role.ejecucion.arn
    resourceRequirements = [
      { type = "VCPU", value = tostring(var.vcpus_por_trabajo) },
      { type = "MEMORY", value = tostring(var.memoria_mib_por_trabajo) },
    ]
    readonlyRootFilesystem = false
    environment = [
      { name = "CLIENTE", value = each.key },
      { name = "CLIENTE_NOMBRE", value = each.value.nombre },
      { name = "BUCKET", value = aws_s3_bucket.cliente[each.key].bucket },
      { name = "COLA_TAREAS", value = aws_sqs_queue.tareas[each.key].url },
      { name = "COLA_RESULTADOS", value = aws_sqs_queue.resultados.url },
      { name = "TABLA_CONTROL", value = aws_dynamodb_table.control.name },
      { name = "MODELO_ID", value = var.modelo_id },
      { name = "BEDROCK_REGION", value = local.bedrock_region },
      { name = "BEDROCK_ROL_ARN", value = aws_iam_role.bedrock_lotes[each.key].arn },
      { name = "BEDROCK_MIN_REGISTROS", value = tostring(var.bedrock_min_registros) },
      { name = "MODELO_LLAMADAS_MINUTO", value = tostring(var.modelo_llamadas_por_minuto) },
      { name = "BEDROCK_MAX_REGISTROS", value = tostring(var.bedrock_max_registros) },
      { name = "PRECIOS", value = jsonencode(var.precios_modelo) },
      { name = "LIMITE_MENSUAL_USD", value = tostring(each.value.limite_mensual_usd) },
      { name = "LIMITE_DIARIO_USD", value = tostring(each.value.limite_diario_usd) },
      { name = "METRICAS_NS", value = local.ns_metricas },
      { name = "VISIBILIDAD_SEGUNDOS", value = tostring(var.visibilidad_segundos) },
    ]
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        "awslogs-group"         = aws_cloudwatch_log_group.trabajadores.name
        "awslogs-region"        = var.region
        "awslogs-stream-prefix" = each.key
      }
    }
  })
}
