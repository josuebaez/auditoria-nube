"""Configuración del trabajador y utilidades de AWS (S3, SQS, DynamoDB, métricas).

Toda la configuración llega por variables de entorno que pone la definición
de trabajo de AWS Batch (infra/computo.tf). Nada de credenciales: el
contenedor usa el rol de IAM del cliente.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import random
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

_RETRY = Config(retries={"max_attempts": 10, "mode": "adaptive"})


@dataclass
class Cfg:
    cliente: str
    cliente_nombre: str
    bucket: str
    cola_tareas: str
    cola_resultados: str
    tabla: str
    modelo_id: str
    bedrock_region: str
    bedrock_rol_arn: str
    bedrock_min: int
    bedrock_max: int
    precios: Dict[str, float]
    limite_mensual: float
    limite_diario: float
    ns_metricas: str
    visibilidad: int
    motor_dir: Path
    trabajo_dir: Path
    inactividad_s: int
    llamadas_minuto: int = 0
    extra: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def desde_entorno(cls) -> "Cfg":
        e = os.environ
        return cls(
            cliente=e["CLIENTE"],
            cliente_nombre=e.get("CLIENTE_NOMBRE", e["CLIENTE"]),
            bucket=e["BUCKET"],
            cola_tareas=e["COLA_TAREAS"],
            cola_resultados=e["COLA_RESULTADOS"],
            tabla=e["TABLA_CONTROL"],
            modelo_id=e.get("MODELO_ID", "anthropic.claude-sonnet-5-5"),
            bedrock_region=e.get("BEDROCK_REGION") or e.get("AWS_REGION", "us-east-1"),
            bedrock_rol_arn=e.get("BEDROCK_ROL_ARN", ""),
            bedrock_min=int(e.get("BEDROCK_MIN_REGISTROS", "100")),
            bedrock_max=int(e.get("BEDROCK_MAX_REGISTROS", "20000")),
            precios=json.loads(e.get("PRECIOS") or
                               '{"entrada":2,"salida":10,"cache_lectura":0.2,"descuento_lotes":0.5}'),
            limite_mensual=float(e.get("LIMITE_MENSUAL_USD", "0") or 0),
            limite_diario=float(e.get("LIMITE_DIARIO_USD", "0") or 0),
            ns_metricas=e.get("METRICAS_NS", "AuditoriaNube"),
            visibilidad=int(e.get("VISIBILIDAD_SEGUNDOS", "900")),
            motor_dir=Path(e.get("MOTOR_DIR", "/opt/motor")),
            trabajo_dir=Path(e.get("TRABAJO_DIR", "/tmp/auditoria")),
            inactividad_s=int(e.get("SALIR_TRAS_INACTIVIDAD_S", "90")),
            llamadas_minuto=int(e.get("MODELO_LLAMADAS_MINUTO", "0") or 0),
        )


class Nube:
    """Clientes de AWS y operaciones comunes."""

    def __init__(self, cfg: Cfg):
        self.cfg = cfg
        self.s3 = boto3.client("s3", config=_RETRY)
        self.sqs = boto3.client("sqs", config=_RETRY)
        self.ddb = boto3.client("dynamodb", config=_RETRY)
        self.cw = boto3.client("cloudwatch", config=_RETRY)
        self.bedrock = boto3.client("bedrock", region_name=cfg.bedrock_region, config=_RETRY)
        # Sin reintentos de boto3: cada intento cuenta contra la cuota de llamadas por minuto, que
        # se reparte con turno_modelo(); la saturación la reintenta capa2 cuando hay turno.
        self.bedrock_rt = boto3.client("bedrock-runtime", region_name=cfg.bedrock_region,
                                       config=Config(retries={"total_max_attempts": 1, "mode": "standard"},
                                                     read_timeout=600))

    # ------------------------------------------------------------------ S3
    def bajar(self, key: str, destino: Path) -> Path:
        destino.parent.mkdir(parents=True, exist_ok=True)
        self.s3.download_file(self.cfg.bucket, key, str(destino))
        return destino

    def subir(self, origen: Path, key: str, tipo: Optional[str] = None) -> str:
        extra = {"ContentType": tipo} if tipo else None
        self.s3.upload_file(str(origen), self.cfg.bucket, key, ExtraArgs=extra)
        return key

    def leer_json(self, key: str) -> Any:
        r = self.s3.get_object(Bucket=self.cfg.bucket, Key=key)
        return json.loads(r["Body"].read())

    def escribir_json(self, key: str, datos: Any) -> str:
        self.s3.put_object(Bucket=self.cfg.bucket, Key=key,
                           Body=json.dumps(datos, ensure_ascii=False, indent=1).encode("utf-8"),
                           ContentType="application/json")
        return key

    def escribir_bytes(self, key: str, datos: bytes, tipo: str = "application/octet-stream") -> str:
        self.s3.put_object(Bucket=self.cfg.bucket, Key=key, Body=datos, ContentType=tipo)
        return key

    def existe(self, key: str) -> bool:
        try:
            self.s3.head_object(Bucket=self.cfg.bucket, Key=key)
            return True
        except ClientError:
            return False

    def listar(self, prefijo: str) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        pag = self.s3.get_paginator("list_objects_v2")
        for p in pag.paginate(Bucket=self.cfg.bucket, Prefix=prefijo):
            out.extend(p.get("Contents", []))
        return out

    def copiar(self, origen: str, destino: str) -> None:
        self.s3.copy_object(Bucket=self.cfg.bucket, Key=destino,
                            CopySource={"Bucket": self.cfg.bucket, "Key": origen})

    # ------------------------------------------------------------------ SQS
    def recibir(self) -> Optional[Dict[str, Any]]:
        r = self.sqs.receive_message(
            QueueUrl=self.cfg.cola_tareas, MaxNumberOfMessages=1, WaitTimeSeconds=20,
            AttributeNames=["ApproximateReceiveCount"],
        )
        msgs = r.get("Messages", [])
        return msgs[0] if msgs else None

    def borrar(self, msg: Dict[str, Any]) -> None:
        self.sqs.delete_message(QueueUrl=self.cfg.cola_tareas, ReceiptHandle=msg["ReceiptHandle"])

    def encolar(self, tarea: Dict[str, Any]) -> None:
        self.sqs.send_message(QueueUrl=self.cfg.cola_tareas,
                              MessageBody=json.dumps(tarea, ensure_ascii=False))

    def publicar_resultado(self, resultado: Dict[str, Any]) -> None:
        self.sqs.send_message(QueueUrl=self.cfg.cola_resultados,
                              MessageBody=json.dumps(resultado, ensure_ascii=False, default=str))

    def latido(self, msg: Dict[str, Any]) -> "Latido":
        return Latido(self, msg)

    # ------------------------------------------------------------- DynamoDB
    def _k(self, pk: str, sk: str) -> Dict[str, Any]:
        return {"pk": {"S": f"{pk}#{self.cfg.cliente}"}, "sk": {"S": sk}}

    def tarea_estado(self, task_id: str) -> Optional[str]:
        r = self.ddb.get_item(TableName=self.cfg.tabla, Key=self._k("TAREA", task_id))
        return r.get("Item", {}).get("estado", {}).get("S")

    def tarea_marcar(self, task_id: str, estado: str, **extra: Any) -> None:
        expira = int(time.time()) + 90 * 86400
        valores = {":e": {"S": estado}, ":h": {"S": _ahora()}, ":x": {"N": str(expira)}}
        expr = "SET estado = :e, actualizado = :h, expira = :x"
        for i, (k, v) in enumerate(extra.items()):
            expr += f", {k} = :v{i}"
            valores[f":v{i}"] = {"S": json.dumps(v, ensure_ascii=False, default=str)
                                 if not isinstance(v, str) else v}
        self.ddb.update_item(TableName=self.cfg.tabla, Key=self._k("TAREA", task_id),
                             UpdateExpression=expr, ExpressionAttributeValues=valores)

    def turno_modelo(self, modelo: str = "", tope: Optional[int] = None) -> None:
        """Espera turno para una llamada a Claude. La cuota de llamadas por minuto es de toda la
        cuenta: un contador por minuto en la tabla de control, compartido por todas las máquinas y
        empresas. Sin cuota configurada (MODELO_LLAMADAS_MINUTO=0) no espera. Con `modelo`, el
        contador es el de ese modelo (cada modelo tiene su propia cuota en Bedrock)."""
        tope = self.cfg.llamadas_minuto if tope is None else tope
        while tope > 0:
            minuto = int(time.time() // 60)
            sk = f"{modelo}#{minuto}" if modelo else str(minuto)
            try:
                self.ddb.update_item(
                    TableName=self.cfg.tabla, Key={"pk": {"S": "CUPO#cuenta"}, "sk": {"S": sk}},
                    UpdateExpression="ADD n :uno SET expira = :x",
                    ConditionExpression="attribute_not_exists(n) OR n < :tope",
                    ExpressionAttributeValues={":uno": {"N": "1"}, ":tope": {"N": str(tope)},
                                               ":x": {"N": str(minuto * 60 + 3600)}})
                return
            except self.ddb.exceptions.ConditionalCheckFailedException:
                time.sleep(60 - time.time() % 60 + random.uniform(0.2, 3))  # al siguiente minuto

    def etapa_avanzar(self, lote: str, version: str, etapa: str, task_id: str) -> Dict[str, int]:
        """Cuenta una tarea terminada de la etapa y devuelve {total, hechas}. Cada task_id cuenta
        una sola vez: si la tarea se reintenta después de contar, no suma de nuevo (si sumara,
        la etapa siguiente arrancaría antes de que terminaran todas)."""
        key = self._k("ETAPA", f"{lote}#{version}#{etapa}")
        try:
            r = self.ddb.update_item(
                TableName=self.cfg.tabla, Key=key,
                UpdateExpression="ADD hechas :uno, hechas_ids :ids SET actualizado = :h",
                ConditionExpression="NOT contains(hechas_ids, :id)",
                ExpressionAttributeValues={":uno": {"N": "1"}, ":ids": {"SS": [task_id]},
                                           ":id": {"S": task_id}, ":h": {"S": _ahora()}},
                ReturnValues="ALL_NEW",
            )["Attributes"]
        except self.ddb.exceptions.ConditionalCheckFailedException:
            r = self.ddb.get_item(TableName=self.cfg.tabla, Key=key, ConsistentRead=True)["Item"]
        return {"total": int(r.get("total", {}).get("N", "0")), "hechas": int(r["hechas"]["N"])}

    def etapa_definir(self, lote: str, version: str, etapa: str, total: int, siguiente: Dict[str, Any],
                      corrida: Optional[str] = None) -> bool:
        """Define (o reinicia) una etapa. Con `corrida`, el reintento de la misma corrida no la
        reinicia: así no se pierde lo que ya contaron las tareas que terminaron. True si la escribió."""
        item = {
            **self._k("ETAPA", f"{lote}#{version}#{etapa}"),
            "total": {"N": str(total)}, "hechas": {"N": "0"},
            "siguiente": {"S": json.dumps(siguiente, ensure_ascii=False)},
            "creado": {"S": _ahora()},
            "expira": {"N": str(int(time.time()) + 90 * 86400)},
        }
        if corrida is None:
            self.ddb.put_item(TableName=self.cfg.tabla, Item=item)
            return True
        item["corrida"] = {"S": corrida}
        try:
            self.ddb.put_item(TableName=self.cfg.tabla, Item=item,
                              ConditionExpression="attribute_not_exists(pk) OR corrida <> :c",
                              ExpressionAttributeValues={":c": {"S": corrida}})
            return True
        except self.ddb.exceptions.ConditionalCheckFailedException:
            return False

    def etapa_siguiente(self, lote: str, version: str, etapa: str) -> Optional[Dict[str, Any]]:
        r = self.ddb.get_item(TableName=self.cfg.tabla, Key=self._k("ETAPA", f"{lote}#{version}#{etapa}"))
        s = r.get("Item", {}).get("siguiente", {}).get("S")
        return json.loads(s) if s else None

    def etapa_disparar_una_vez(self, lote: str, version: str, etapa: str) -> bool:
        """True solo para el primero que la marca como disparada."""
        try:
            self.ddb.update_item(
                TableName=self.cfg.tabla, Key=self._k("ETAPA", f"{lote}#{version}#{etapa}"),
                UpdateExpression="SET disparada = :t",
                ConditionExpression="attribute_not_exists(disparada)",
                ExpressionAttributeValues={":t": {"BOOL": True}},
            )
            return True
        except self.ddb.exceptions.ConditionalCheckFailedException:
            return False

    def gasto(self) -> Dict[str, float]:
        hoy = dt.datetime.now(dt.timezone.utc)
        out = {}
        for clave, sk in (("dia", f"DIA#{hoy:%Y-%m-%d}"), ("mes", f"MES#{hoy:%Y-%m}")):
            r = self.ddb.get_item(TableName=self.cfg.tabla, Key=self._k("COSTO", sk))
            out[clave] = float(r.get("Item", {}).get("usd", {}).get("N", "0"))
        return out

    def gasto_sumar(self, usd: float, tok_in: int, tok_out: int, tok_cache: int, pdfs: int, clave: str) -> bool:
        """Suma el gasto de un trabajo de Claude al día y al mes, una sola vez por `clave` (el
        nombre del trabajo): la marca y las dos sumas van en una transacción, así un reintento
        de capa2_recoger no lo cuenta doble ni dispara el corte antes de tiempo. True si sumó."""
        hoy = dt.datetime.now(dt.timezone.utc)
        ops: List[Dict[str, Any]] = [{"Put": {
            "TableName": self.cfg.tabla,
            "Item": {**self._k("GASTO", clave), "usd": {"N": f"{usd:.6f}"}, "registrado": {"S": _ahora()},
                     "expira": {"N": str(int(time.time()) + 120 * 86400)}},
            "ConditionExpression": "attribute_not_exists(pk)",
        }}]
        for sk, dias in ((f"DIA#{hoy:%Y-%m-%d}", 120), (f"MES#{hoy:%Y-%m}", 800)):
            ops.append({"Update": {
                "TableName": self.cfg.tabla, "Key": self._k("COSTO", sk),
                "UpdateExpression": "ADD usd :u, tokens_entrada :i, tokens_salida :o, tokens_cache :c, pdfs :p "
                                    "SET expira = :x",
                "ExpressionAttributeValues": {
                    ":u": {"N": f"{usd:.6f}"}, ":i": {"N": str(tok_in)}, ":o": {"N": str(tok_out)},
                    ":c": {"N": str(tok_cache)}, ":p": {"N": str(pdfs)},
                    ":x": {"N": str(int(time.time()) + dias * 86400)},
                },
            }})
        try:
            self.ddb.transact_write_items(TransactItems=ops)
            return True
        except self.ddb.exceptions.TransactionCanceledException as e:
            motivos = e.response.get("CancellationReasons") or [{}]
            if motivos[0].get("Code") == "ConditionalCheckFailed":
                return False  # ya se había sumado en un intento anterior
            raise

    def job_registrar(self, nombre: str, arn: str, tarea_recoger: Dict[str, Any], registros: int,
                      costo_estimado: float) -> None:
        self.ddb.put_item(TableName=self.cfg.tabla, Item={
            **self._k("JOB", nombre), "arn": {"S": arn}, "estado": {"S": "enviado"},
            "registros": {"N": str(registros)}, "costo_estimado": {"N": f"{costo_estimado:.4f}"},
            "tarea_recoger": {"S": json.dumps(tarea_recoger, ensure_ascii=False)},
            "creado": {"S": _ahora()}, "expira": {"N": str(int(time.time()) + 60 * 86400)},
        })

    def job_obtener(self, nombre: str) -> Optional[Dict[str, Any]]:
        r = self.ddb.get_item(TableName=self.cfg.tabla, Key=self._k("JOB", nombre))
        return r.get("Item")

    def job_marcar(self, nombre: str, estado: str) -> None:
        self.ddb.update_item(TableName=self.cfg.tabla, Key=self._k("JOB", nombre),
                             UpdateExpression="SET estado = :e, actualizado = :h",
                             ExpressionAttributeValues={":e": {"S": estado}, ":h": {"S": _ahora()}})

    # ------------------------------------------------------------ métricas
    def metricas(self, valores: Dict[str, float], unidad: Dict[str, str] | None = None) -> None:
        unidad = unidad or {}
        datos = [{"MetricName": k, "Value": float(v), "Unit": unidad.get(k, "None"),
                  "Dimensions": [{"Name": "Cliente", "Value": self.cfg.cliente}]}
                 for k, v in valores.items()]
        for i in range(0, len(datos), 20):
            try:
                self.cw.put_metric_data(Namespace=self.cfg.ns_metricas, MetricData=datos[i:i + 20])
            except Exception as e:  # noqa: BLE001 - las métricas nunca tumban una tarea
                print(f"aviso: no se pudieron publicar métricas: {e}")


class Latido:
    """Extiende la visibilidad del mensaje mientras la tarea trabaja."""

    def __init__(self, nube: Nube, msg: Dict[str, Any]):
        self.nube, self.msg = nube, msg
        self._alto = threading.Event()
        self._hilo = threading.Thread(target=self._correr, daemon=True)

    def __enter__(self) -> "Latido":
        self._hilo.start()
        return self

    def __exit__(self, *a: Any) -> None:
        self._alto.set()
        self._hilo.join(timeout=5)

    def _correr(self) -> None:
        intervalo = max(60, self.nube.cfg.visibilidad // 3)
        while not self._alto.wait(intervalo):
            try:
                self.nube.sqs.change_message_visibility(
                    QueueUrl=self.nube.cfg.cola_tareas, ReceiptHandle=self.msg["ReceiptHandle"],
                    VisibilityTimeout=self.nube.cfg.visibilidad)
            except Exception as e:  # noqa: BLE001
                print(f"aviso: latido falló: {e}")


def _ahora() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def trozos(seq: List[Any], n: int) -> Iterable[List[Any]]:
    for i in range(0, len(seq), n):
        yield seq[i:i + n]
