# --------------------------------------------------------------------------
# Identidad de la PC de la oficina (Hermes, oficina.py y monitor.py)
#
# Se crea el usuario y su política; la llave de acceso NO se crea aquí (no
# debe quedar en el estado de Terraform). Crearla con:
#   aws iam create-access-key --user-name <proyecto>-oficina
# y guardarla con `aws configure --profile auditoria` en la PC.
# Alternativa recomendada si la organización usa IAM Identity Center:
# asignar esta misma política a un conjunto de permisos.
# --------------------------------------------------------------------------
resource "aws_iam_user" "oficina" {
  name = "${local.p}-oficina"
}

data "aws_iam_policy_document" "oficina" {
  statement {
    sid       = "Buckets"
    actions   = ["s3:GetObject", "s3:PutObject", "s3:ListBucket", "s3:GetBucketLocation"]
    resources = flatten([for b in aws_s3_bucket.cliente : [b.arn, "${b.arn}/*"]])
  }
  statement {
    sid     = "PublicarTareas"
    actions = ["sqs:SendMessage", "sqs:GetQueueAttributes", "sqs:GetQueueUrl"]
    resources = concat(
      [for q in aws_sqs_queue.tareas : q.arn],
      [for q in aws_sqs_queue.tareas_dlq : q.arn],
      [aws_sqs_queue.resultados.arn, aws_sqs_queue.resultados_dlq.arn],
    )
  }
  statement {
    sid       = "LeerResultados"
    actions   = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:ChangeMessageVisibility"]
    resources = [aws_sqs_queue.resultados.arn]
  }
  statement {
    sid     = "RevisarYReintentarFallidas"
    actions = ["sqs:ReceiveMessage", "sqs:ChangeMessageVisibility", "sqs:StartMessageMoveTask", "sqs:ListMessageMoveTasks", "sqs:DeleteMessage"]
    resources = concat(
      [for q in aws_sqs_queue.tareas_dlq : q.arn],
      [aws_sqs_queue.resultados_dlq.arn],
    )
  }
  statement {
    sid       = "TablaDeControl"
    actions   = ["dynamodb:Query", "dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem"]
    resources = [aws_dynamodb_table.control.arn]
  }
  statement {
    sid = "VerMaquinas"
    actions = [
      "batch:DescribeComputeEnvironments", "batch:DescribeJobQueues", "batch:DescribeJobs",
      "batch:ListJobs", "batch:DescribeJobDefinitions", "batch:TerminateJob",
      "ecs:ListContainerInstances", "ecs:DescribeContainerInstances", "ecs:ListTasks", "ecs:DescribeTasks",
      "ec2:DescribeInstances", "ec2:DescribeSpotPriceHistory",
    ]
    resources = ["*"]
  }
  statement {
    sid = "MetricasYRegistros"
    actions = [
      "cloudwatch:GetMetricData", "cloudwatch:GetMetricStatistics", "cloudwatch:DescribeAlarms",
      "cloudwatch:ListMetrics", "logs:FilterLogEvents", "logs:GetLogEvents", "logs:DescribeLogStreams",
    ]
    resources = ["*"]
  }
  statement {
    sid       = "Costos"
    actions   = ["ce:GetCostAndUsage", "budgets:ViewBudget", "budgets:DescribeBudgetActionsForBudget"]
    resources = ["*"]
  }
  statement {
    sid       = "LotesDeClaude"
    actions   = ["bedrock:ListModelInvocationJobs", "bedrock:GetModelInvocationJob", "bedrock:StopModelInvocationJob"]
    resources = ["*"]
  }
  statement {
    sid       = "CorteManual"
    actions   = ["iam:AttachRolePolicy", "iam:DetachRolePolicy"]
    resources = [for r in aws_iam_role.trabajo : r.arn]
    condition {
      test     = "ArnEquals"
      variable = "iam:PolicyARN"
      values   = [aws_iam_policy.denegar_modelo.arn]
    }
  }
  statement {
    sid       = "VerCorte"
    actions   = ["iam:ListAttachedRolePolicies"]
    resources = [for r in aws_iam_role.trabajo : r.arn]
  }
}

resource "aws_iam_policy" "oficina" {
  name   = "${local.p}-oficina"
  policy = data.aws_iam_policy_document.oficina.json
}

resource "aws_iam_user_policy_attachment" "oficina" {
  user       = aws_iam_user.oficina.name
  policy_arn = aws_iam_policy.oficina.arn
}
