"""Despachador: corre cada minuto (EventBridge).

1. Por cliente, compara las tareas en cola con los trabajadores activos de
   AWS Batch y lanza los que falten, hasta el tope del cliente.
2. Revisa los trabajos de lotes de Claude pendientes y, cuando terminan,
   encola la tarea "capa2_recoger".
3. Cortacircuito: si el cliente pasó su límite diario o mensual (gasto que
   registran los trabajadores en la tabla de control), no lanza trabajadores
   y avisa una vez por SNS.

Solo usa boto3 (incluido en el runtime de Lambda).
"""
import datetime as dt
import json
import math
import os
import uuid

import boto3

CLIENTES = json.loads(os.environ["CLIENTES"])
JOB_QUEUE = os.environ["JOB_QUEUE"]
TABLA = os.environ["TABLA_CONTROL"]
POR_TRABAJADOR = max(1, int(os.environ.get("MENSAJES_POR_TRABAJADOR", "2")))
SNS = os.environ.get("SNS_ALERTAS", "")
NS = os.environ.get("METRICAS_NS", "AuditoriaNube")
PROYECTO = os.environ.get("PROYECTO", "auditoria")

sqs = boto3.client("sqs")
batch = boto3.client("batch")
ddb = boto3.client("dynamodb")
sns = boto3.client("sns")
cw = boto3.client("cloudwatch")
bedrock = boto3.client("bedrock", region_name=os.environ.get("BEDROCK_REGION") or None)

ACTIVOS = {"SUBMITTED", "PENDING", "RUNNABLE", "STARTING", "RUNNING"}
TERMINALES_BEDROCK = {"Completed", "PartiallyCompleted", "Failed", "Stopped", "Expired"}


def _hoy():
    return dt.datetime.now(dt.timezone.utc)


def _gasto(cliente):
    """Gasto de modelo acumulado hoy y en el mes (USD), según los trabajadores."""
    ahora = _hoy()
    out = {}
    for clave, sk in (("dia", f"DIA#{ahora:%Y-%m-%d}"), ("mes", f"MES#{ahora:%Y-%m}")):
        r = ddb.get_item(TableName=TABLA, Key={"pk": {"S": f"COSTO#{cliente}"}, "sk": {"S": sk}})
        out[clave] = float(r.get("Item", {}).get("usd", {}).get("N", "0"))
    return out


def _corte(cliente, motivo):
    """Registra el corte y avisa una sola vez por día."""
    hoy = f"{_hoy():%Y-%m-%d}"
    try:
        ddb.put_item(
            TableName=TABLA,
            Item={"pk": {"S": f"CORTE#{cliente}"}, "sk": {"S": "ESTADO"},
                  "motivo": {"S": motivo}, "dia": {"S": hoy}, "activo": {"BOOL": True}},
            ConditionExpression="attribute_not_exists(pk) OR dia <> :d OR activo = :f",
            ExpressionAttributeValues={":d": {"S": hoy}, ":f": {"BOOL": False}},
        )
    except ddb.exceptions.ConditionalCheckFailedException:
        return  # ya avisado hoy
    if SNS:
        sns.publish(TopicArn=SNS, Subject=f"[{PROYECTO}] Corte de gasto: {cliente}"[:100],
                    Message=f"El cliente {cliente} alcanzó su límite: {motivo}. "
                            f"No se lanzan trabajadores nuevos. Las tareas siguen en cola.")


def _liberar_corte(cliente):
    try:
        ddb.update_item(
            TableName=TABLA, Key={"pk": {"S": f"CORTE#{cliente}"}, "sk": {"S": "ESTADO"}},
            UpdateExpression="SET activo = :f", ConditionExpression="activo = :t",
            ExpressionAttributeValues={":f": {"BOOL": False}, ":t": {"BOOL": True}},
        )
    except ddb.exceptions.ConditionalCheckFailedException:
        pass


def _trabajadores_activos(cliente):
    # Batch acepta un solo filtro y, con filtros, ignora jobStatus: se pide cada estado activo
    # (sin filtro) y el cliente se reconoce por el nombre.
    n = 0
    prefijo = f"aud-{cliente}-"
    for estado in ACTIVOS:
        token = None
        while True:
            kw = {"jobQueue": JOB_QUEUE, "jobStatus": estado}
            if token:
                kw["nextToken"] = token
            r = batch.list_jobs(**kw)
            n += sum(1 for j in r.get("jobSummaryList", []) if j.get("jobName", "").startswith(prefijo))
            token = r.get("nextToken")
            if not token:
                break
    return n


def _despachar(cliente, cfg):
    attrs = sqs.get_queue_attributes(
        QueueUrl=cfg["cola_tareas"],
        AttributeNames=["ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible"],
    )["Attributes"]
    visibles = int(attrs.get("ApproximateNumberOfMessages", 0))
    en_vuelo = int(attrs.get("ApproximateNumberOfMessagesNotVisible", 0))

    gasto = _gasto(cliente)
    if gasto["mes"] >= cfg["limite_mensual"]:
        _corte(cliente, f"gasto del mes USD {gasto['mes']:.2f} >= límite {cfg['limite_mensual']}")
        return {"visibles": visibles, "en_vuelo": en_vuelo, "lanzados": 0, "corte": True, **gasto}
    if gasto["dia"] >= cfg["limite_diario"]:
        _corte(cliente, f"gasto del día USD {gasto['dia']:.2f} >= límite {cfg['limite_diario']}")
        return {"visibles": visibles, "en_vuelo": en_vuelo, "lanzados": 0, "corte": True, **gasto}
    _liberar_corte(cliente)

    activos = _trabajadores_activos(cliente) if visibles else 0
    deseados = min(int(cfg["max_trabajadores"]), math.ceil(visibles / POR_TRABAJADOR))
    faltan = max(0, deseados - activos)
    for _ in range(faltan):
        batch.submit_job(
            jobName=f"aud-{cliente}-{_hoy():%m%d%H%M}-{uuid.uuid4().hex[:6]}",
            jobQueue=JOB_QUEUE,
            jobDefinition=cfg["job_definition"],
            tags={"Cliente": cliente, "Proyecto": PROYECTO},
            propagateTags=True,
        )
    return {"visibles": visibles, "en_vuelo": en_vuelo, "activos": activos, "lanzados": faltan,
            "corte": False, **gasto}


def _revisar_lotes_claude(cliente, cfg):
    """Trabajos de lotes de Bedrock registrados por los trabajadores."""
    r = ddb.query(
        TableName=TABLA, KeyConditionExpression="pk = :p",
        FilterExpression="estado = :e",
        ExpressionAttributeValues={":p": {"S": f"JOB#{cliente}"}, ":e": {"S": "enviado"}},
    )
    terminados = 0
    for it in r.get("Items", []):
        arn = it["arn"]["S"]
        try:
            st = bedrock.get_model_invocation_job(jobIdentifier=arn)["status"]
        except Exception as e:  # noqa: BLE001
            print(f"[{cliente}] no se pudo consultar {arn}: {e}")
            continue
        if st not in TERMINALES_BEDROCK:
            if it.get("ultimo_estado", {}).get("S") != st:
                ddb.update_item(TableName=TABLA, Key={"pk": it["pk"], "sk": it["sk"]},
                                UpdateExpression="SET ultimo_estado = :s",
                                ExpressionAttributeValues={":s": {"S": st}})
            continue
        # Marcar primero (condicional) para no encolar dos veces.
        try:
            ddb.update_item(
                TableName=TABLA, Key={"pk": it["pk"], "sk": it["sk"]},
                UpdateExpression="SET estado = :t, ultimo_estado = :s, terminado = :h",
                ConditionExpression="estado = :e",
                ExpressionAttributeValues={":t": {"S": "terminado"}, ":s": {"S": st},
                                           ":h": {"S": _hoy().isoformat()}, ":e": {"S": "enviado"}},
            )
        except ddb.exceptions.ConditionalCheckFailedException:
            continue
        tarea = json.loads(it["tarea_recoger"]["S"])
        tarea["estado_bedrock"] = st
        sqs.send_message(QueueUrl=cfg["cola_tareas"], MessageBody=json.dumps(tarea, ensure_ascii=False))
        terminados += 1
    return terminados


def handler(event, context):  # noqa: ARG001
    resumen = {}
    metricas = []
    for cliente, cfg in CLIENTES.items():
        try:
            terminados = _revisar_lotes_claude(cliente, cfg)
            info = _despachar(cliente, cfg)
            info["lotes_claude_terminados"] = terminados
            resumen[cliente] = info
            metricas += [
                {"MetricName": "TareasEnCola", "Dimensions": [{"Name": "Cliente", "Value": cliente}],
                 "Value": info["visibles"], "Unit": "Count"},
                {"MetricName": "TrabajadoresLanzados", "Dimensions": [{"Name": "Cliente", "Value": cliente}],
                 "Value": info["lanzados"], "Unit": "Count"},
            ]
        except Exception as e:  # noqa: BLE001
            print(f"[{cliente}] error: {e}")
            resumen[cliente] = {"error": str(e)}
    if metricas:
        for i in range(0, len(metricas), 20):
            cw.put_metric_data(Namespace=NS, MetricData=metricas[i:i + 20])
    print(json.dumps(resumen, ensure_ascii=False))
    if any("error" in v for v in resumen.values()):
        raise RuntimeError("Al menos un cliente falló; ver el registro.")
    return resumen
