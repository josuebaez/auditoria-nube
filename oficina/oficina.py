#!/usr/bin/env python3
"""Herramienta de la oficina (la usa Hermes o una persona).

    python oficina.py subir      --cliente empresa-a --lote S4 --version v01 --pdfs D:/lotes/S4 --periodo 2026-09-empresa-a
    python oficina.py encolar    --cliente empresa-a --lote S4 --version v01 --capa 1
    python oficina.py encolar    --cliente empresa-a --lote S4 --version v03 --capa 2
    python oficina.py resultados [--esperar] [--json]
    python oficina.py estado     --cliente empresa-a [--lote S4 --version v01]
    python oficina.py fallidas   --cliente empresa-a [--reintentar]
    python oficina.py reanudar   --cliente empresa-a --task-id <id>      (tareas pausadas por gasto)
    python oficina.py costos     [--cliente empresa-a] [--cost-explorer]
    python oficina.py corte      --cliente empresa-a --activar|--desactivar|--ver
    python oficina.py perfil     validar|publicar|listar|sincronizar [--archivo perfil.yaml] [--vigente]
    python oficina.py revision   --cliente empresa-a --lote S4 --version v02 --archivo REVISION_....xlsx [--reconsolidar]

Todas aceptan --json para que Hermes lea la salida.
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import hashlib
import io
import json
import sys
import tarfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional

from comun import Oficina, ahora, consola_utf8, consultar, imprimir_json, valor

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "worker"))
from auditor import perfil as PERFIL  # noqa: E402  (mismo código que usa el trabajador)
from auditor.huella import huella_motor  # noqa: E402  (la misma huella que calcula la imagen)

# Lo que viaja en referencias.tar.gz (rutas relativas a $FABRICA_DATA).
# credenciales/ y cache/ NUNCA salen de la oficina.
NUNCA = ("credenciales", "cache", ".locks", "sesiones", "_corpus", "salidas")


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _paginas(p: Path) -> Optional[int]:
    try:
        import pymupdf as fitz  # opcional en la oficina
        with fitz.open(str(p)) as d:
            return len(d)
    except Exception:  # noqa: BLE001
        return None


def _proveedor(rel: str) -> str:
    partes = rel.split("/")
    if len(partes) > 1:
        return partes[-2]
    return Path(rel).stem.split(" - ")[0].strip()


def _referencias(datos: Path, periodo: str, con_assets: bool, fuentes: Dict[str, List[Path]] | None = None) -> bytes:
    buf = io.BytesIO()
    incluir: List[Path] = []
    for rel in ("config/parametros.yaml", "GRUPO.json", "registry", "diccionarios",
                f"meses/{periodo}/trabajo/plan.jsonl", f"meses/{periodo}/trabajo/universe.jsonl",
                f"meses/{periodo}/congelado", f"meses/{periodo}/SELLO.json"):
        if (datos / rel).exists():
            incluir.append(datos / rel)
    trabajo = datos / "meses" / periodo / "trabajo"
    if trabajo.exists():  # vistas por lote del Motor (plan_<lote>.jsonl, universe_<lote>.jsonl, lotes/)
        incluir += [x for x in trabajo.glob("plan_*.jsonl")] + [x for x in trabajo.glob("universe_*.jsonl")]
        if (trabajo / "lotes").exists():
            incluir.append(trabajo / "lotes")
    if con_assets and (datos / "assets").exists():
        incluir += [d for d in (datos / "assets").glob("*/marca") if d.is_dir()]
    if not any(str(x).endswith("plan.jsonl") for x in incluir):
        sys.exit(f"No encontré {datos}/meses/{periodo}/trabajo/plan.jsonl: revisar --datos y --periodo")

    def filtro(ti: tarfile.TarInfo) -> Optional[tarfile.TarInfo]:
        if any(parte in NUNCA for parte in Path(ti.name).parts):
            return None
        return ti

    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for p in incluir:
            t.add(p, arcname=p.relative_to(datos).as_posix(), filter=filtro)
        for nombre, rutas in (fuentes or {}).items():   # fuentes extra del perfil (p. ej. gobernanza espejo)
            for r in rutas:
                t.add(r, arcname=f"fuentes/{nombre}/{r.name}")
    return buf.getvalue()


# ------------------------------------------------------------------- subir
def cmd_subir(of: Oficina, a: argparse.Namespace) -> Dict[str, Any]:
    cli = of.cliente(a.cliente)
    s3 = of.c("s3")
    bucket = cli["bucket"]
    pdfs_dir = Path(a.pdfs).expanduser().resolve()
    datos = Path(a.datos or of.ruta("fabrica_data")).expanduser().resolve()
    motor = Path(a.motor or of.ruta("motor_dir")).expanduser().resolve()
    huella = huella_motor(motor)

    archivos: Dict[str, Dict[str, Any]] = {}
    rutas = sorted(p for p in pdfs_dir.rglob("*") if p.suffix.lower() == ".pdf" and not p.name.startswith("._"))
    if not rutas:
        sys.exit(f"No hay PDF en {pdfs_dir}")
    print(f"Calculando huellas de {len(rutas)} PDF…", file=sys.stderr)

    def _info(p: Path):
        rel = p.relative_to(pdfs_dir).as_posix()
        sha = _sha256(p)
        return rel, {"sha256": sha, "bytes": p.stat().st_size, "key": f"paquetes/{a.lote}/pdf/{sha}.pdf",
                     "proveedor": _proveedor(rel), "paginas": _paginas(p)}

    with ThreadPoolExecutor(max_workers=8) as ex:
        for rel, info in ex.map(_info, rutas):
            archivos[rel] = info

    cambiados = None
    if a.version_previa:
        previo = json.loads(s3.get_object(Bucket=bucket, Key=f"paquetes/{a.lote}/{a.version_previa}/manifiesto.json")
                            ["Body"].read())
        cambiados = sorted(n for n, i in archivos.items()
                           if previo["archivos"].get(n, {}).get("sha256") != i["sha256"])

    existentes = set()
    pag = s3.get_paginator("list_objects_v2")
    for pg in pag.paginate(Bucket=bucket, Prefix=f"paquetes/{a.lote}/pdf/"):
        existentes |= {o["Key"] for o in pg.get("Contents", [])}
    por_subir = {i["key"]: pdfs_dir / n for n, i in archivos.items() if i["key"] not in existentes}
    t0 = time.time()
    total_bytes = sum(p.stat().st_size for p in por_subir.values())
    print(f"Subiendo {len(por_subir)} PDF nuevos ({total_bytes / 2**30:.2f} GB); "
          f"{len(archivos) - len(por_subir)} ya estaban.", file=sys.stderr)

    def _subir(kv):
        s3.upload_file(str(kv[1]), bucket, kv[0], ExtraArgs={"ContentType": "application/pdf"})

    with ThreadPoolExecutor(max_workers=int(of.cfg.get("hilos_subida", 8))) as ex:
        for i, _ in enumerate(ex.map(_subir, por_subir.items()), start=1):
            if i % 200 == 0:
                print(f"  {i}/{len(por_subir)}", file=sys.stderr)
    seg = max(0.1, time.time() - t0)

    fuentes: Dict[str, List[Path]] = collections.defaultdict(list)
    for f in a.fuente or []:
        nombre, _, ruta = f.partition("=")
        rutas = sorted(Path().glob(ruta)) if any(c in ruta for c in "*?") else [Path(ruta)]
        for r in rutas:
            if not r.exists():
                sys.exit(f"No existe la fuente {r}")
            fuentes[nombre].append(r.resolve())
    ref = _referencias(datos, a.periodo, not a.sin_assets, fuentes)
    pref = f"paquetes/{a.lote}/{a.version}"
    s3.put_object(Bucket=bucket, Key=f"{pref}/referencias.tar.gz", Body=ref, ContentType="application/gzip")
    manifiesto = {
        "esquema": 1, "cliente": a.cliente, "lote": a.lote, "version": a.version,
        "version_previa": a.version_previa, "periodo": a.periodo, "motor_lote": a.motor_lote,
        "motor_huella": huella, "creado": ahora(), "referencias": f"{pref}/referencias.tar.gz",
        "archivos": archivos, "cambiados": cambiados,
    }
    cuerpo = json.dumps(manifiesto, ensure_ascii=False).encode("utf-8")
    s3.put_object(Bucket=bucket, Key=f"{pref}/manifiesto.json", Body=cuerpo, ContentType="application/json")
    # Copia que dura lo que los resultados (paquetes/ se borra a los 14 días): con ella la consolidación
    # sigue la cadena de versiones para arrastrar lo que no se corrigió.
    s3.put_object(Bucket=bucket, Key=f"resultados/{a.lote}/{a.version}/manifiesto.json", Body=cuerpo,
                  ContentType="application/json")
    return {"manifiesto": f"{pref}/manifiesto.json", "archivos": len(archivos),
            "subidos": len(por_subir), "gb_subidos": round(total_bytes / 2**30, 3),
            "mbps": round(total_bytes * 8 / seg / 1e6, 1), "segundos": round(seg, 1),
            "cambiados": len(cambiados) if cambiados is not None else None, "motor_huella": huella,
            "fuentes": {k: [p.name for p in v] for k, v in fuentes.items()},
            "referencias_mb": round(len(ref) / 2**20, 2)}


# ----------------------------------------------------------------- encolar
def cmd_encolar(of: Oficina, a: argparse.Namespace) -> Dict[str, Any]:
    cli = of.cliente(a.cliente)
    key_m = f"paquetes/{a.lote}/{a.version}/manifiesto.json"
    m = json.loads(of.c("s3").get_object(Bucket=cli["bucket"], Key=key_m)["Body"].read())
    opciones = {k: v for k, v in (("bloques", a.bloques), ("con_modelo", a.con_modelo)) if v}
    # Prioridad: --perfil > perfil del cliente (terraform.tfvars) > perfil_por_omision > general
    perfil_ref = resolver_perfil(of, cli["bucket"],
                                 a.perfil or cli.get("perfil") or of.cfg.get("perfil_por_omision", "general"))

    intento = None
    if a.capa == "consolidar":
        tareas = [{"tipo": "consolidar", "task_id": f"consolidar-{a.lote}-{a.version}-{int(time.time())}-{uuid.uuid4().hex[:4]}",
                   "cliente": a.cliente, "lote": a.lote, "version": a.version, "manifiesto": key_m,
                   "opciones": opciones, "perfil": perfil_ref}]
    else:
        nombres = list(m["archivos"])
        pendientes: List[str] = []
        if a.archivos == "cambiados" or (a.archivos == "auto" and m.get("cambiados") is not None):
            nombres = list(m.get("cambiados") or [])
            if a.capa == "2":
                pendientes = _pendientes_ia(of, cli["bucket"], m, nombres)
                nombres += pendientes
        if not nombres:
            return {"encoladas": 0, "nota": "no hay archivos que auditar (ningún cambio respecto a la versión previa)"}
        if a.capa == "1":
            # El Motor cruza los documentos de un folio entre sí (falta el ENTREGABLE, montos entre
            # documentos…): si cambió uno, se revisa el folio completo. No cuesta: no usa IA.
            tocados = {_clave_folio(n) for n in nombres}
            nombres = [n for n in m["archivos"] if _clave_folio(n) in tocados]
        grupos = _agrupar(m, nombres, a.grupo or int(of.cfg.get("tam_grupo_capa1" if a.capa == "1"
                                                                  else "tam_grupo_capa2", 40)))
        tipo = "capa1" if a.capa == "1" else "capa2_preparar"
        sello = f"{int(time.time())}-{uuid.uuid4().hex[:4]}"  # único aunque se encole dos veces en el mismo segundo
        intento = _nuevo_intento(of, cli["bucket"], a.lote, a.version) if a.capa == "2" else None
        extra = {"intento": intento} if intento else {}
        tareas = [{"tipo": tipo, "task_id": f"{tipo}-{a.lote}-{a.version}-{sello}-{i:04d}", "cliente": a.cliente,
                   "lote": a.lote, "version": a.version, "manifiesto": key_m, "archivos": g, "opciones": opciones,
                   "perfil": perfil_ref, **extra}
                  for i, g in enumerate(grupos)]
        if a.capa == "2":
            enviar = {"tipo": "capa2_enviar", "task_id": f"enviar-{a.lote}-{a.version}-{sello}",
                      "cliente": a.cliente, "lote": a.lote, "version": a.version, "manifiesto": key_m,
                      "opciones": opciones, "perfil": perfil_ref, **extra}
            of.etapa_definir(a.cliente, a.lote, a.version, "capa2_preparar", len(tareas), enviar)
        else:
            of.etapa_definir(a.cliente, a.lote, a.version, "capa1", len(tareas))

    sqs = of.c("sqs")
    for i in range(0, len(tareas), 10):
        r = sqs.send_message_batch(QueueUrl=cli["cola_tareas"], Entries=[
            {"Id": str(j), "MessageBody": json.dumps(t, ensure_ascii=False)} for j, t in enumerate(tareas[i:i + 10])])
        if r.get("Failed"):
            sys.exit(f"SQS rechazó {len(r['Failed'])} mensajes: {r['Failed'][0]}")
    return {"encoladas": len(tareas), "capa": a.capa, "perfil": perfil_ref, "pdfs": sum(len(t.get("archivos", [])) for t in tareas),
            "pendientes_version_previa": len(pendientes) if a.capa == "2" else None, "intento": intento,
            "primera": tareas[0]["task_id"] if tareas else None}


def _clave_folio(nombre: str) -> str:
    """«prov - ROL - folio - uuid8.pdf» → «carpeta|folio|uuid8»: todos los documentos de un folio."""
    partes = Path(nombre).stem.split(" - ")
    if len(partes) < 4:
        return nombre
    return f"{Path(nombre).parent.as_posix()}|{partes[-2]}|{partes[-1]}"


def _agrupar(m: Dict[str, Any], nombres: List[str], tope: int) -> List[List[str]]:
    """Tareas por proveedor, de hasta `tope` documentos, sin partir un folio entre dos tareas."""
    por_prov: Dict[str, Dict[str, List[str]]] = collections.defaultdict(lambda: collections.defaultdict(list))
    for n in sorted(set(nombres)):
        por_prov[m["archivos"][n].get("proveedor", "")][_clave_folio(n)].append(n)
    grupos: List[List[str]] = []
    for folios in por_prov.values():
        actual: List[str] = []
        for docs in folios.values():
            if actual and len(actual) + len(docs) > tope:
                grupos.append(actual)
                actual = []
            actual += docs
        if actual:
            grupos.append(actual)
    return grupos


def _nuevo_intento(of: Oficina, bucket: str, lote: str, version: str) -> str:
    """Cada segunda revisión que se encola es un intento con su propia carpeta
    (resultados/<lote>/<versión>/capa2/<fecha_hora>/); los anteriores se conservan. Se marca
    como vigente: es el que cuenta para el Excel."""
    clave = f"resultados/{lote}/{version}/capa2/vigente.json"
    intento = dt.datetime.now().strftime("%Y-%m-%d_%H%M%S")
    previo = (_get_json(of, bucket, clave) or {}).get("intento", "")
    if previo.startswith(intento):  # dos en el mismo segundo
        intento += f"-{int(previo.rpartition('-')[2]) + 1 if previo != intento else 2}"
    _put_json(of, bucket, clave, {"intento": intento, "encolado": ahora(), "anterior": previo or None})
    return intento


def _pendientes_ia(of: Oficina, bucket: str, m: Dict[str, Any], ya: List[str]) -> List[str]:
    """Documentos que la IA no alcanzó a analizar en la versión previa y que siguen en esta: se
    vuelven a mandar aunque no hayan cambiado (si no, el Excel los daría por limpios)."""
    if not m.get("version_previa"):
        return []
    key = f"resultados/{m['lote']}/{m['version_previa']}/consolidado/pendientes_ia.json"
    try:
        previos = json.loads(of.c("s3").get_object(Bucket=bucket, Key=key)["Body"].read())
    except of.c("s3").exceptions.NoSuchKey:
        return []  # la versión previa no pasó por la segunda revisión, o no tuvo pendientes
    return sorted(set(previos) & set(m["archivos"]) - set(ya))


# -------------------------------------------------------------- resultados
def _bajar_prefijo(of: Oficina, bucket: str, claves: List[str], destino: Path) -> List[str]:
    destino.mkdir(parents=True, exist_ok=True)
    out = []
    for k in claves:
        if not isinstance(k, str) or not k.startswith("resultados/"):
            continue
        p = destino / Path(k).name
        try:
            of.c("s3").download_file(bucket, k, str(p))
        except PermissionError:
            # Excel abierto: Windows no deja reemplazarlo. El aviso vuelve a la cola y se reintenta.
            print(f"No pude guardar {p.name}: está abierto (¿en Excel?). Ciérralo; se vuelve a intentar.",
                  file=sys.stderr)
            raise
        out.append(str(p))
    return out


def cmd_resultados(of: Oficina, a: argparse.Namespace) -> List[Dict[str, Any]]:
    sqs = of.c("sqs")
    url = of.infra["cola_resultados"]
    nas = of.ruta("carpeta_resultados", "./resultados")
    bitacora = of.ruta("bitacora_resultados", "./bitacora_resultados.jsonl")
    vistos: List[Dict[str, Any]] = []
    vacios = 0
    while True:
        r = sqs.receive_message(QueueUrl=url, MaxNumberOfMessages=10, WaitTimeSeconds=10 if a.esperar else 2)
        msgs = r.get("Messages", [])
        if not msgs:
            vacios += 1
            if not a.esperar or (a.minutos and vacios * 10 >= a.minutos * 60):
                break
            continue
        vacios = 0
        for msg in msgs:
            res = json.loads(msg["Body"])
            cli = of.infra["clientes"].get(res.get("cliente"), {})
            destino = nas / str(res.get("cliente")) / str(res.get("lote")) / str(res.get("version"))
            if res.get("estado") == "ok" and res.get("tipo") in ("consolidar", "capa1") and cli:
                sub = destino if res["tipo"] == "consolidar" else destino / "capa1"
                res["descargados"] = _bajar_prefijo(of, cli["bucket"], res.get("salidas", []), sub)
            with bitacora.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"recibido": ahora(), **res}, ensure_ascii=False, default=str) + "\n")
            sqs.delete_message(QueueUrl=url, ReceiptHandle=msg["ReceiptHandle"])
            vistos.append(res)
            if not a.json:
                m = res.get("metricas", {})
                print(f"[{res.get('cliente')}] {res.get('tipo'):<15} {res.get('estado'):<18} "
                      f"{res.get('lote')}/{res.get('version')} {res.get('task_id')}  "
                      f"{res.get('motivo') or json.dumps(m, ensure_ascii=False)[:140]}")
    return vistos


# ------------------------------------------------------------------ estado
def cmd_estado(of: Oficina, a: argparse.Namespace) -> Dict[str, Any]:
    ddb = of.c("dynamodb")
    prefijo = f"{a.lote}#{a.version}#" if a.lote and a.version else (f"{a.lote}#" if a.lote else "")
    etapas = [{"etapa": valor(i, "sk"), "total": valor(i, "total", 0), "hechas": valor(i, "hechas", 0),
               "disparada": valor(i, "disparada", False), "actualizado": valor(i, "actualizado")}
              for i in of.etapas(a.cliente, prefijo)]
    jobs = [{"job": valor(i, "sk"), "estado": valor(i, "estado"), "bedrock": valor(i, "ultimo_estado"),
             "registros": valor(i, "registros", 0), "creado": valor(i, "creado")}
            for i in consultar(ddb, {"TableName": of.tabla, "KeyConditionExpression": "pk = :p",
                                     "ExpressionAttributeValues": {":p": {"S": f"JOB#{a.cliente}"}}})
            if valor(i, "estado") == "enviado" or (a.lote and a.lote in valor(i, "sk"))]
    problemas = [{"task_id": valor(i, "sk"), "estado": valor(i, "estado"), "motivo": valor(i, "motivo")}
                 for i in consultar(ddb, {
                     "TableName": of.tabla, "KeyConditionExpression": "pk = :p",
                     "FilterExpression": "estado IN (:a, :b, :c)",
                     "ExpressionAttributeValues": {":p": {"S": f"TAREA#{a.cliente}"}, ":a": {"S": "error"},
                                                   ":b": {"S": "rechazada"}, ":c": {"S": "pausada_por_gasto"}}})]
    return {"etapas": etapas, "lotes_claude": jobs, "tareas_con_problema": problemas,
            "gasto": of.gasto(a.cliente)}


# ---------------------------------------------------------------- fallidas
def cmd_fallidas(of: Oficina, a: argparse.Namespace) -> Dict[str, Any]:
    cli = of.cliente(a.cliente)
    sqs = of.c("sqs")
    attrs = sqs.get_queue_attributes(QueueUrl=cli["dlq_tareas"], AttributeNames=["ApproximateNumberOfMessages", "QueueArn"])
    n = int(attrs["Attributes"]["ApproximateNumberOfMessages"])
    muestra = []
    if n:
        r = sqs.receive_message(QueueUrl=cli["dlq_tareas"], MaxNumberOfMessages=10, VisibilityTimeout=0)
        muestra = [json.loads(x["Body"]) for x in r.get("Messages", [])]
    out = {"en_fallidas": n, "muestra": [{"task_id": t.get("task_id"), "tipo": t.get("tipo"),
                                          "lote": t.get("lote"), "version": t.get("version")} for t in muestra]}
    if a.reintentar and n:
        r = sqs.start_message_move_task(SourceArn=attrs["Attributes"]["QueueArn"])
        out["reintento"] = r.get("TaskHandle")
    return out


def cmd_reanudar(of: Oficina, a: argparse.Namespace) -> Dict[str, Any]:
    """Re-encola una tarea pausada por gasto (después de subir el límite o al día siguiente)."""
    it = of.c("dynamodb").get_item(TableName=of.tabla, Key={"pk": {"S": f"TAREA#{a.cliente}"},
                                                             "sk": {"S": a.task_id}}).get("Item")
    if not it:
        sys.exit("No existe esa tarea en la tabla de control.")
    bit = of.ruta("bitacora_resultados", "./bitacora_resultados.jsonl")
    tarea = None
    if bit.exists():
        for linea in bit.read_text(encoding="utf-8").splitlines():
            r = json.loads(linea)
            if r.get("task_id") == a.task_id and r.get("tarea"):
                tarea = r["tarea"]
    if not tarea:
        sys.exit("No encontré la tarea original en la bitácora de resultados (correr antes `resultados`).")
    of.c("dynamodb").update_item(TableName=of.tabla, Key={"pk": {"S": f"TAREA#{a.cliente}"}, "sk": {"S": a.task_id}},
                                 UpdateExpression="SET estado = :e", ExpressionAttributeValues={":e": {"S": "reanudada"}})
    of.c("sqs").send_message(QueueUrl=of.cliente(a.cliente)["cola_tareas"], MessageBody=json.dumps(tarea, ensure_ascii=False))
    return {"reencolada": a.task_id}


# ------------------------------------------------------------------ costos
def costo_explorer(of: Oficina) -> Dict[str, Any]:
    ce = of.c("ce", "us-east-1")
    hoy = dt.date.today()
    inicio = hoy.replace(day=1)
    fin = hoy + dt.timedelta(days=1)
    r = ce.get_cost_and_usage(TimePeriod={"Start": inicio.isoformat(), "End": fin.isoformat()},
                              Granularity="MONTHLY", Metrics=["UnblendedCost"],
                              GroupBy=[{"Type": "TAG", "Key": "Cliente"}])
    por_cliente = {}
    for g in r["ResultsByTime"][0]["Groups"]:
        clave = g["Keys"][0].split("$", 1)[-1] or "(sin etiqueta)"
        por_cliente[clave] = round(float(g["Metrics"]["UnblendedCost"]["Amount"]), 2)
    r2 = ce.get_cost_and_usage(TimePeriod={"Start": inicio.isoformat(), "End": fin.isoformat()},
                               Granularity="MONTHLY", Metrics=["UnblendedCost"],
                               GroupBy=[{"Type": "DIMENSION", "Key": "SERVICE"}])
    por_servicio = {g["Keys"][0]: round(float(g["Metrics"]["UnblendedCost"]["Amount"]), 2)
                    for g in r2["ResultsByTime"][0]["Groups"] if float(g["Metrics"]["UnblendedCost"]["Amount"]) >= 0.01}
    return {"desde": inicio.isoformat(), "por_cliente_etiqueta": por_cliente, "por_servicio": por_servicio,
            "nota": "Cost Explorer tiene ~24 h de retraso y cobra USD 0.01 por consulta."}


def cmd_costos(of: Oficina, a: argparse.Namespace) -> Dict[str, Any]:
    clientes = [a.cliente] if a.cliente else list(of.infra["clientes"])
    out = {"modelo_tiempo_real": {}}
    for c in clientes:
        g = of.gasto(c)
        lim = of.infra["clientes"][c]
        out["modelo_tiempo_real"][c] = {
            "hoy_usd": round(g["dia"]["usd"], 2), "limite_diario": lim["limite_diario_usd"],
            "mes_usd": round(g["mes"]["usd"], 2), "limite_mensual": lim["limite_mensual_usd"],
            "pdfs_mes": int(g["mes"]["pdfs"]),
            "usd_por_pdf": round(g["mes"]["usd"] / g["mes"]["pdfs"], 4) if g["mes"]["pdfs"] else None,
            "tokens_mes": {"entrada": int(g["mes"]["tokens_entrada"]), "salida": int(g["mes"]["tokens_salida"])},
        }
    if a.cost_explorer:
        out["facturado"] = costo_explorer(of)
    return out


# ---------------------------------------------------------------- revisión
DICTAMEN = {"es error": "es_error", "no es error": "no_es_error"}


def _texto(v: Any) -> str:
    return "" if v is None else str(v).strip()


def leer_revision(ruta: Path, m: Dict[str, Any], por_revisar: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Lee y valida el Excel de revisión llenado por la revisora. Cada decisión se guarda con la
    huella (sha256) del documento: vale mientras el documento no cambie."""
    from openpyxl import load_workbook
    wb = load_workbook(ruta, data_only=True)
    errores = [f"Falta la hoja {h}: ¿es un Excel de revisión?" for h in ("POR REVISAR", "NUEVOS") if h not in wb.sheetnames]
    if errores:
        return {"errores": errores}
    sha = {a: i["sha256"] for a, i in m["archivos"].items()}
    casos = {c["id"]: c for c in por_revisar}
    dictamenes, sin_dictamen = [], 0
    for n, fila in enumerate(wb["POR REVISAR"].iter_rows(min_row=2, values_only=True), 2):
        fila = list(fila) + [None] * 11
        cid = _texto(fila[0])
        if cid not in casos:
            if cid and not cid.startswith("Sin casos"):
                errores.append(f"POR REVISAR fila {n}: el ID «{cid}» no es de esta versión ({m['version']}).")
            continue
        texto = _texto(fila[9]).lower()
        if not texto:
            sin_dictamen += 1
            continue
        if texto not in DICTAMEN:
            errores.append(f"POR REVISAR fila {n}: el DICTAMEN «{fila[9]}» debe ser «Es error» o «No es error».")
            continue
        c = casos[cid]
        dictamenes.append({"id": cid, "tipo": c["tipo"], "archivo": c["archivo"], "sha256": sha.get(c["archivo"]),
                           "dictamen": DICTAMEN[texto], "comentario": _texto(fila[10]), "version": m["version"]})
    nuevos = []
    for n, fila in enumerate(wb["NUEVOS"].iter_rows(min_row=2, values_only=True), 2):
        fila = list(fila) + [None] * 7
        archivo, pagina, punto, detectado, accion, comentario = (_texto(fila[i]) for i in (0, 2, 3, 4, 5, 6))
        if not any((archivo, pagina, punto, detectado, accion, comentario)):
            continue
        faltan = [c for c, v in (("ARCHIVO", archivo), ("PUNTO DEL CATÁLOGO", punto), ("QUÉ ESTÁ MAL", detectado),
                                 ("ACCIÓN CORRECTIVA", accion)) if not v]
        if faltan:
            errores.append(f"NUEVOS fila {n}: falta {', '.join(faltan)}.")
            continue
        if archivo not in sha:
            errores.append(f"NUEVOS fila {n}: el archivo «{archivo}» no está en la versión {m['version']} del lote.")
            continue
        pto = punto.split("·")[0].strip()
        pag: Any = pagina.removesuffix(".0")
        if not pto.isdigit():
            errores.append(f"NUEVOS fila {n}: elegir el PUNTO DEL CATÁLOGO de la lista.")
            continue
        if pag.isdigit():
            pag = int(pag)
        elif pag.lower() in ("", "documento", "doc"):
            pag = "documento"
        else:
            errores.append(f"NUEVOS fila {n}: la PÁGINA «{pagina}» debe ser un número o «documento».")
            continue
        mid = "m-" + hashlib.sha1(f"{archivo}|{pag}|{pto}|{detectado}".encode()).hexdigest()[:10]
        nuevos.append({"id": mid, "archivo": archivo, "sha256": sha[archivo], "pagina": pag, "punto": int(pto),
                       "detectado": detectado, "accion": accion, "comentario": comentario, "version": m["version"]})
    return {"dictamenes": dictamenes, "nuevos": nuevos, "sin_dictamen": sin_dictamen, "errores": errores}


def cmd_revision(of: Oficina, a: argparse.Namespace) -> Dict[str, Any]:
    """Sube el Excel de revisión llenado. Se aplica al consolidar esa versión otra vez
    (--reconsolidar) y en todas las siguientes."""
    cli = of.cliente(a.cliente)
    bucket = cli["bucket"]
    pref = f"resultados/{a.lote}/{a.version}"
    m = _get_json(of, bucket, f"{pref}/manifiesto.json") or _get_json(of, bucket, f"paquetes/{a.lote}/{a.version}/manifiesto.json")
    if not m:
        sys.exit(f"No encontré el manifiesto de {a.lote}/{a.version}.")
    por_revisar = _get_json(of, bucket, f"{pref}/consolidado/por_revisar.json")
    if por_revisar is None:
        sys.exit(f"{a.lote}/{a.version} todavía no tiene Excel consolidado (no hay nada que revisar).")
    ruta = Path(a.archivo).expanduser().resolve()
    r = leer_revision(ruta, m, por_revisar)
    if r["errores"]:
        return {"subido": False, "errores": r["errores"],
                "nota": "No se subió nada. Corregir esas filas en el Excel y volver a subirlo."}
    _put_json(of, bucket, f"{pref}/revision/revision.json",
              {"version": a.version, "subido": ahora(), "archivo": ruta.name,
               "dictamenes": r["dictamenes"], "nuevos": r["nuevos"]})
    of.c("s3").upload_file(str(ruta), bucket, f"{pref}/revision/{ruta.name}")  # respaldo del Excel tal cual
    res = {"subido": True, "es_error": sum(d["dictamen"] == "es_error" for d in r["dictamenes"]),
           "no_es_error": sum(d["dictamen"] == "no_es_error" for d in r["dictamenes"]),
           "nuevos": len(r["nuevos"]), "sin_dictamen": r["sin_dictamen"],
           "nota": "Se aplica al consolidar: en la siguiente versión, o ya con --reconsolidar."}
    if a.reconsolidar:
        res["encolado"] = cmd_encolar(of, argparse.Namespace(
            cliente=a.cliente, lote=a.lote, version=a.version, capa="consolidar", archivos="auto", grupo=None,
            bloques=None, con_modelo=False, perfil=a.perfil))
    return res


# ------------------------------------------------------------------- corte
def cmd_corte(of: Oficina, a: argparse.Namespace) -> Dict[str, Any]:
    cli = of.cliente(a.cliente)
    iam = of.c("iam")
    pol = of.infra["politica_corte"]
    if a.activar:
        iam.attach_role_policy(RoleName=cli["rol_trabajo"], PolicyArn=pol)
    elif a.desactivar:
        try:
            iam.detach_role_policy(RoleName=cli["rol_trabajo"], PolicyArn=pol)
        except iam.exceptions.NoSuchEntityException:
            pass
    adj = [p["PolicyArn"] for p in iam.list_attached_role_policies(RoleName=cli["rol_trabajo"])["AttachedPolicies"]]
    it = of.c("dynamodb").get_item(TableName=of.tabla, Key={"pk": {"S": f"CORTE#{a.cliente}"},
                                                             "sk": {"S": "ESTADO"}}).get("Item", {})
    return {"corte_iam_activo": pol in adj, "corte_por_gasto": valor(it, "activo", False),
            "motivo": valor(it, "motivo")}


# ----------------------------------------------------------------- perfiles
CARPETA_PERFILES = PERFIL.CARPETA


def _leer_yaml(ruta: Path) -> Dict[str, Any]:
    import yaml
    return yaml.safe_load(ruta.read_text(encoding="utf-8"))


def _buscador(of: Oficina, bucket: Optional[str]):
    def buscar(ref: str) -> Optional[Dict[str, Any]]:
        pid, _, ver = ref.partition("@")
        if bucket and ver:
            try:
                return json.loads(of.c("s3").get_object(Bucket=bucket, Key=f"perfiles/{pid}/{ver}/perfil.json")["Body"].read())
            except Exception:  # noqa: BLE001
                pass
        return PERFIL._leer_local(ref)
    return buscar


def resolver_perfil(of: Oficina, bucket: str, nombre: str, salir: bool = True) -> str:
    """«general» → «general@<vigente en el bucket del cliente>». Fija la versión para todo el lote."""
    if "@" in nombre:
        return nombre
    v = _get_json(of, bucket, f"perfiles/{nombre}/vigente.json")
    if v:
        return f"{nombre}@{v['version']}"
    locales = [_leer_yaml(p) for p in CARPETA_PERFILES.rglob("*.yaml")]
    locales = [d for d in locales if d.get("id") == nombre]
    if not locales:
        if salir:
            sys.exit(f"No hay perfil «{nombre}» publicado para este cliente ni en la carpeta local. "
                     f"Publicarlo con: oficina.py perfil publicar --archivo … --vigente")
        return f"{nombre}@(no publicado)"
    return f"{nombre}@{max(str(d['version']) for d in locales)}"


def _evaluar(of: Oficina, datos: Dict[str, Any], bucket: Optional[str]) -> Dict[str, Any]:
    resuelto = PERFIL.resolver(datos, _buscador(of, bucket))
    p = PERFIL.Perfil(resuelto)
    sistema = p.sistema()
    tok = int(len(sistema) / 3.5)
    pr = of.infra.get("precios_modelo", {"entrada": 2, "descuento_lotes": 0.5})
    return {"perfil": p.ref, "problemas": p.problemas(), "puntos": len(p.puntos),
            "puntos_modelo": p.puntos_modelo, "reglas_activas": len(p.reglas),
            "fuentes": list((p.get("fuentes") or {}).keys()), "formato": p.get("formato"),
            "tokens_instrucciones": tok,
            "usd_instrucciones_por_1000_pdf_lotes": round(tok * 1000 * pr["entrada"] * pr.get("descuento_lotes", 0.5) / 1e6, 2)}


def _destinos(of: Oficina, datos: Dict[str, Any]) -> Dict[str, str]:
    """{cliente: bucket} donde debe vivir el perfil (solo_clientes acota; si no, todos)."""
    todos = {k: c["bucket"] for k, c in of.infra["clientes"].items()}
    solo = datos.get("solo_clientes")
    if not solo:
        return todos
    faltan = [c for c in solo if c not in todos]
    if faltan:
        sys.exit(f"solo_clientes menciona clientes que no existen: {', '.join(faltan)}")
    return {c: todos[c] for c in solo}


def _get_json(of: Oficina, bucket: str, key: str) -> Optional[Dict[str, Any]]:
    try:
        return json.loads(of.c("s3").get_object(Bucket=bucket, Key=key)["Body"].read())
    except Exception:  # noqa: BLE001
        return None


def _put_json(of: Oficina, bucket: str, key: str, datos: Dict[str, Any]) -> None:
    of.c("s3").put_object(Bucket=bucket, Key=key, ContentType="application/json",
                          Body=json.dumps(datos, ensure_ascii=False, sort_keys=True).encode("utf-8"))


def _publicados(of: Oficina, bucket: str) -> Dict[str, Dict[str, Any]]:
    """{«id@version»: contenido} publicados en un bucket, más «id@vigente» → puntero."""
    out: Dict[str, Dict[str, Any]] = {}
    for pg in of.c("s3").get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix="perfiles/"):
        for x in pg.get("Contents", []):
            partes = x["Key"].split("/")
            if len(partes) == 4 and partes[3] == "perfil.json":
                out[f"{partes[1]}@{partes[2]}"] = _get_json(of, bucket, x["Key"]) or {}
            elif len(partes) == 3 and partes[2] == "vigente.json":
                out[f"{partes[1]}@vigente"] = _get_json(of, bucket, x["Key"]) or {}
    return out


def _canon(d: Dict[str, Any]) -> str:
    # ida y vuelta por JSON: las llaves numéricas del YAML (1:) quedan como texto ("1"), igual que en S3
    return json.dumps(json.loads(json.dumps(d, ensure_ascii=False)), sort_keys=True, ensure_ascii=False)


def _mismo(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    return _canon(a) == _canon(b)


def cmd_perfil(of: Oficina, a: argparse.Namespace) -> Any:
    clientes = of.infra["clientes"]
    if a.accion == "listar":
        locales = sorted(f"{d['id']}@{d['version']}" for d in
                         (_leer_yaml(p) for p in CARPETA_PERFILES.rglob("*.yaml")))
        por_cliente = {}
        for k, c in clientes.items():
            pub = _publicados(of, c["bucket"])
            por_cliente[k] = {
                "perfil_por_omision": c.get("perfil", "general"),
                "usara": resolver_perfil(of, c["bucket"], c.get("perfil", "general"), salir=False),
                "publicados": sorted(r for r in pub if not r.endswith("@vigente")),
                "vigentes": {r.split("@")[0]: v.get("version") for r, v in pub.items() if r.endswith("@vigente")},
            }
        return {"locales": locales, "clientes": por_cliente}

    if a.accion == "sincronizar":
        return _sincronizar(of)

    if not a.archivo:
        sys.exit("Falta --archivo con el perfil .yaml")
    datos = _leer_yaml(Path(a.archivo))
    destinos = _destinos(of, datos)
    primero = next(iter(destinos.values()), None)
    # Fijar la versión del padre: «extiende: general» → «general@<vigente>».
    if datos.get("extiende") and "@" not in datos["extiende"] and primero:
        datos["extiende"] = resolver_perfil(of, primero, datos["extiende"])
    ev = _evaluar(of, datos, primero)
    ev["extiende"] = datos.get("extiende")
    ev["clientes"] = sorted(destinos)
    if a.accion == "validar":
        return ev
    if ev["problemas"]:
        sys.exit("No se publica: " + "; ".join(ev["problemas"]))

    pid, ver = datos["id"], str(datos["version"])
    key = f"perfiles/{pid}/{ver}/perfil.json"
    publicados, iguales = [], []
    for cli, b in destinos.items():   # cada rol de trabajador solo ve su propio bucket
        previo = _get_json(of, b, key)
        if previo is not None and not _mismo(previo, datos):
            if not a.forzar:
                sys.exit(f"{pid}@{ver} ya existe en {cli} con OTRO contenido. Las versiones no se "
                         f"sobrescriben: sube «version», o usa --forzar si aún no se usó en ningún lote.")
        if previo is not None and _mismo(previo, datos):
            iguales.append(cli)
        else:
            _put_json(of, b, key, datos)
            publicados.append(cli)
        if a.vigente:
            _put_json(of, b, f"perfiles/{pid}/vigente.json", {"version": ver, "desde": ahora()})
    ev.update({"publicado_en": publicados, "ya_estaba_en": iguales, "vigente": bool(a.vigente)})
    return ev


def _sincronizar(of: Oficina) -> Dict[str, Any]:
    """Copia a cada bucket las versiones publicadas que le falten (clientes nuevos) y el
    puntero de vigente más reciente. Nunca sobrescribe una versión existente."""
    clientes = of.infra["clientes"]
    por_bucket = {k: _publicados(of, c["bucket"]) for k, c in clientes.items()}
    versiones: Dict[str, Dict[str, Any]] = {}
    vigentes: Dict[str, Dict[str, Any]] = {}
    conflictos = []
    for cli, pubs in por_bucket.items():
        for ref, cont in pubs.items():
            if ref.endswith("@vigente"):
                pid = ref.split("@")[0]
                if pid not in vigentes or cont.get("desde", "") > vigentes[pid]["desde"]:
                    vigentes[pid] = {**cont, "desde": cont.get("desde", "")}
            elif ref in versiones and not _mismo(versiones[ref], cont):
                conflictos.append(f"{ref} distinto en {cli}")
            else:
                versiones.setdefault(ref, cont)
    copiados: Dict[str, List[str]] = collections.defaultdict(list)
    for ref, cont in versiones.items():
        pid, ver = ref.split("@", 1)
        for cli in _destinos(of, cont):
            if ref not in por_bucket[cli]:
                _put_json(of, clientes[cli]["bucket"], f"perfiles/{pid}/{ver}/perfil.json", cont)
                copiados[cli].append(ref)
    for pid, v in vigentes.items():
        ref = f"{pid}@{v.get('version')}"
        if ref not in versiones:
            continue
        for cli in _destinos(of, versiones[ref]):
            actual = por_bucket[cli].get(f"{pid}@vigente")
            if not actual or actual.get("desde", "") < v["desde"]:
                _put_json(of, clientes[cli]["bucket"], f"perfiles/{pid}/vigente.json",
                          {"version": v["version"], "desde": v["desde"]})
                copiados[cli].append(f"{pid}@vigente→{v['version']}")
    return {"copiados": dict(copiados), "conflictos": conflictos,
            "nota": "Sin cambios: todos los buckets ya estaban al día." if not copiados else ""}


# -------------------------------------------------------------------- main
def main() -> None:
    consola_utf8()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    base = argparse.ArgumentParser(add_help=False)
    base.add_argument("--json", action="store_true", help="salida en JSON (para Hermes)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    _add = sub.add_parser
    sub.add_parser = lambda *x, **k: _add(*x, parents=[base], **k)  # --json en todos

    s = sub.add_parser("subir", help="arma el paquete de auditoría y lo sube")
    s.add_argument("--cliente", required=True)
    s.add_argument("--lote", required=True)
    s.add_argument("--version", required=True, help="v01, v02, …")
    s.add_argument("--pdfs", required=True, help="carpeta con los PDF del lote (con subcarpetas por proveedor)")
    s.add_argument("--periodo", required=True, help="periodo del Motor (FABRICA_MES), p. ej. 2026-09-empresa-a")
    s.add_argument("--version-previa", dest="version_previa")
    s.add_argument("--motor-lote", dest="motor_lote", help="--lote del Motor si el plan tiene varios lotes")
    s.add_argument("--datos", help="$FABRICA_DATA (por omisión, fabrica_data de oficina.yaml)")
    s.add_argument("--motor", help="carpeta del Motor (por omisión, motor_dir de oficina.yaml)")
    s.add_argument("--sin-assets", dest="sin_assets", action="store_true", help="no incluir logos fuente")
    s.add_argument("--fuente", action="append", metavar="NOMBRE=RUTA",
                   help="fuente extra del perfil, p. ej. espejo_conceptos=D:/gob/CONCEPTOS_ESPEJO_*.xlsx (repetible)")

    s = sub.add_parser("encolar", help="publica las tareas de una capa")
    s.add_argument("--cliente", required=True)
    s.add_argument("--lote", required=True)
    s.add_argument("--version", required=True)
    s.add_argument("--capa", required=True, choices=["1", "2", "consolidar"])
    s.add_argument("--archivos", choices=["auto", "todos", "cambiados"], default="auto",
                   help="auto: solo los cambiados si hay versión previa")
    s.add_argument("--grupo", type=int, help="PDF por tarea")
    s.add_argument("--bloques", help="capa 1: bloques del Motor, p. ej. 1,2,3")
    s.add_argument("--con-modelo", dest="con_modelo", action="store_true", help="capa 1: punto 26 con el juez del Motor")
    s.add_argument("--perfil", help="perfil de auditoría: «general» (usa la versión vigente) o «general@2026-10-15»")

    s = sub.add_parser("perfil", help="validar, publicar y listar perfiles de auditoría (catálogos)")
    s.add_argument("accion", choices=["validar", "publicar", "listar", "sincronizar"])
    s.add_argument("--archivo", help="perfil .yaml (validar / publicar)")
    s.add_argument("--vigente", action="store_true", help="publicar: marcarlo como versión vigente")
    s.add_argument("--forzar", action="store_true", help="publicar: sobrescribir una versión ya publicada")

    s = sub.add_parser("revision", help="sube el Excel de revisión llenado por la revisora")
    s.add_argument("--cliente", required=True)
    s.add_argument("--lote", required=True)
    s.add_argument("--version", required=True, help="la versión del Excel de revisión (p. ej. v02)")
    s.add_argument("--archivo", required=True, help="REVISION_<cliente>_<lote>_<versión>.xlsx ya llenado")
    s.add_argument("--reconsolidar", action="store_true", help="volver a armar ya el Excel de esa versión")
    s.add_argument("--perfil", help="perfil para el reconsolidado (por omisión, el del cliente)")

    s = sub.add_parser("resultados", help="lee la cola de resultados y baja los archivos")
    s.add_argument("--esperar", action="store_true", help="seguir escuchando")
    s.add_argument("--minutos", type=int, default=0, help="con --esperar, terminar tras N minutos sin mensajes")

    s = sub.add_parser("estado")
    s.add_argument("--cliente", required=True)
    s.add_argument("--lote")
    s.add_argument("--version")

    s = sub.add_parser("fallidas")
    s.add_argument("--cliente", required=True)
    s.add_argument("--reintentar", action="store_true", help="devolver todas a la cola de tareas")

    s = sub.add_parser("reanudar")
    s.add_argument("--cliente", required=True)
    s.add_argument("--task-id", dest="task_id", required=True)

    s = sub.add_parser("costos")
    s.add_argument("--cliente")
    s.add_argument("--cost-explorer", dest="cost_explorer", action="store_true")

    s = sub.add_parser("corte")
    s.add_argument("--cliente", required=True)
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--activar", action="store_true")
    g.add_argument("--desactivar", action="store_true")
    g.add_argument("--ver", action="store_true")

    a = ap.parse_args()
    of = Oficina()
    fn = {"subir": cmd_subir, "encolar": cmd_encolar, "resultados": cmd_resultados, "estado": cmd_estado,
          "fallidas": cmd_fallidas, "reanudar": cmd_reanudar, "costos": cmd_costos, "corte": cmd_corte,
          "perfil": cmd_perfil, "revision": cmd_revision}[a.cmd]
    res = fn(of, a)
    if a.json or a.cmd != "resultados":
        imprimir_json(res)


if __name__ == "__main__":
    main()
