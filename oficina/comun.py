"""Configuración compartida de las herramientas de la oficina.

Lee dos archivos junto a este script:
  infra.json      salida de Terraform:  terraform output -json config_oficina > infra.json
  oficina.yaml    rutas locales y preferencias (copiar de oficina.example.yaml)
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

import boto3
import yaml
from botocore.config import Config

AQUI = Path(__file__).resolve().parent


class Oficina:
    def __init__(self, infra: Optional[Path] = None, config: Optional[Path] = None):
        infra = Path(infra or os.environ.get("AUDITORIA_INFRA", AQUI / "infra.json"))
        config = Path(config or os.environ.get("AUDITORIA_CONFIG", AQUI / "oficina.yaml"))
        if not infra.exists():
            sys.exit(f"Falta {infra}. Generarlo con:\n  cd infra && terraform output -json config_oficina > "
                     f"{infra}")
        self.infra: Dict[str, Any] = json.loads(infra.read_text(encoding="utf-8-sig"))  # «Out-File -Encoding utf8» de PowerShell 5 agrega BOM
        self.cfg: Dict[str, Any] = yaml.safe_load(config.read_text(encoding="utf-8-sig")) if config.exists() else {}
        perfil = self.cfg.get("perfil_aws") or os.environ.get("AWS_PROFILE")
        self.sesion = boto3.Session(profile_name=perfil, region_name=self.infra["region"])
        self._clientes: Dict[str, Any] = {}

    def c(self, servicio: str, region: Optional[str] = None):
        clave = f"{servicio}@{region or ''}"
        if clave not in self._clientes:
            self._clientes[clave] = self.sesion.client(
                servicio, region_name=region or self.infra["region"],
                config=Config(retries={"max_attempts": 8, "mode": "adaptive"}))
        return self._clientes[clave]

    def cliente(self, clave: str) -> Dict[str, Any]:
        try:
            return self.infra["clientes"][clave]
        except KeyError:
            sys.exit(f"Cliente desconocido {clave!r}. Disponibles: {', '.join(self.infra['clientes'])}")

    @property
    def tabla(self) -> str:
        return self.infra["tabla_control"]

    def ruta(self, clave: str, defecto: str = "") -> Path:
        return Path(os.path.expandvars(os.path.expanduser(str(self.cfg.get(clave, defecto)))))

    # ------------------------------------------------------- tabla de control
    def etapa_definir(self, cliente: str, lote: str, version: str, etapa: str, total: int,
                      siguiente: Optional[Dict[str, Any]] = None) -> None:
        self.c("dynamodb").put_item(TableName=self.tabla, Item={
            "pk": {"S": f"ETAPA#{cliente}"}, "sk": {"S": f"{lote}#{version}#{etapa}"},
            "total": {"N": str(total)}, "hechas": {"N": "0"},
            "siguiente": {"S": json.dumps(siguiente or {}, ensure_ascii=False)} if siguiente else {"S": ""},
            "creado": {"S": ahora()}, "expira": {"N": str(int(time.time()) + 90 * 86400)},
        })

    def etapas(self, cliente: str, prefijo: str = "") -> list:
        kw = {"TableName": self.tabla, "KeyConditionExpression": "pk = :p",
              "ExpressionAttributeValues": {":p": {"S": f"ETAPA#{cliente}"}}}
        if prefijo:
            kw["KeyConditionExpression"] += " AND begins_with(sk, :s)"
            kw["ExpressionAttributeValues"][":s"] = {"S": prefijo}
        return consultar(self.c("dynamodb"), kw)

    def gasto(self, cliente: str) -> Dict[str, Dict[str, float]]:
        hoy = dt.datetime.now(dt.timezone.utc)
        out = {}
        for clave, sk in (("dia", f"DIA#{hoy:%Y-%m-%d}"), ("mes", f"MES#{hoy:%Y-%m}")):
            it = self.c("dynamodb").get_item(TableName=self.tabla, Key={
                "pk": {"S": f"COSTO#{cliente}"}, "sk": {"S": sk}}).get("Item", {})
            out[clave] = {k: float(it.get(k, {}).get("N", "0"))
                          for k in ("usd", "tokens_entrada", "tokens_salida", "tokens_cache", "pdfs")}
        return out


def consultar(ddb, kw: Dict[str, Any]) -> list:
    items = []
    while True:
        r = ddb.query(**kw)
        items += r.get("Items", [])
        if "LastEvaluatedKey" not in r:
            return items
        kw["ExclusiveStartKey"] = r["LastEvaluatedKey"]


def valor(item: Dict[str, Any], k: str, defecto: Any = "") -> Any:
    v = item.get(k)
    if not v:
        return defecto
    if "N" in v:
        n = float(v["N"])
        return int(n) if n.is_integer() else n
    if "S" in v:
        return v["S"]
    if "BOOL" in v:
        return v["BOOL"]
    return defecto


def ahora() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def consola_utf8() -> None:
    """En Windows, con la salida redirigida (Hermes, el Programador de tareas), Python escribe en
    cp1252 y se detiene con error ante «→», «…» o algunos acentos. Se fuerza UTF-8."""
    import sys
    for flujo in (sys.stdout, sys.stderr):
        if hasattr(flujo, "reconfigure"):
            flujo.reconfigure(encoding="utf-8", errors="replace")


def imprimir_json(datos: Any) -> None:
    print(json.dumps(datos, ensure_ascii=False, indent=1, default=str))
