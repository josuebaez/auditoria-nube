#!/usr/bin/env python3
"""Monitor de la auditoría en la nube, para la PC de la oficina.

    python monitor.py                 tablero que se actualiza cada 30 s (Ctrl+C para salir)
    python monitor.py --una-vez       imprime una vez y termina
    python monitor.py --json          datos en JSON (para Hermes o para guardar)
    python monitor.py --demo          tablero con datos de ejemplo, sin tocar AWS
    python monitor.py --cost-explorer agrega lo facturado del mes (USD 0.01 por consulta; se guarda 6 h)

Qué muestra:
  · Clientes: tareas en cola, en proceso y fallidas; trabajadores; gasto de
    Claude hoy y en el mes contra sus límites; USD por PDF; cortes activos.
  · Máquinas: cada instancia encendida (tipo, Spot o bajo demanda, zona,
    tiempo encendida, trabajos, CPU, USD/hora y USD acumulado estimado).
  · Lotes en curso: avance de cada etapa (capa 1, capa 2, consolidación).
  · Lotes de Claude en Bedrock: estado de cada trabajo por lotes.
  · Vigía de Drive: qué encontró en cada periodo (listos, en espera, sin factura),
    en qué etapa va cada lote y lo último que hizo; si no corre hace más de una hora, avisa.
  · Alertas: alarmas activas, tareas fallidas, trabajos que fallaron en 24 h.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import random
import time
from pathlib import Path
from typing import Any, Dict, List

from rich import box
from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.progress_bar import ProgressBar
from rich.table import Table
from rich.text import Text

from comun import consola_utf8

AHORA = lambda: dt.datetime.now(dt.timezone.utc)  # noqa: E731

# USD por hora bajo demanda (us-east-1, Linux). Verificar y ajustar en oficina.yaml → precios_instancia.
PRECIOS_INSTANCIA = {"c6i.xlarge": 0.170, "c6a.xlarge": 0.153, "c5.xlarge": 0.170,
                     "m6i.xlarge": 0.192, "m6a.xlarge": 0.173, "c6i.2xlarge": 0.340, "m6i.2xlarge": 0.384}
ACTIVOS = ("SUBMITTED", "PENDING", "RUNNABLE", "STARTING", "RUNNING")
CACHE = Path(__file__).resolve().parent / ".cache_monitor.json"


# ====================================================================== datos
class Recolector:
    def __init__(self, of, con_ce: bool):
        self.of = of
        self.con_ce = con_ce
        self.precios = {**PRECIOS_INSTANCIA, **(of.cfg.get("precios_instancia") or {})}
        self._spot: Dict[str, Any] = {}
        self._spot_t = 0.0

    def todo(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {"hora": AHORA().isoformat(timespec="seconds"), "errores": []}
        for nombre, fn in (("clientes", self.clientes), ("maquinas", self.maquinas), ("lotes", self.lotes),
                           ("bedrock", self.bedrock), ("alarmas", self.alarmas), ("fallos", self.fallos_batch),
                           ("vigia", self.vigia)):
            try:
                d[nombre] = fn()
            except Exception as e:  # noqa: BLE001 - el tablero nunca se cae por un panel
                d[nombre] = []
                d["errores"].append(f"{nombre}: {e}")
        if self.con_ce:
            try:
                d["facturado"] = self.facturado()
            except Exception as e:  # noqa: BLE001
                d["errores"].append(f"cost explorer: {e}")
        return d

    # ------------------------------------------------------------- clientes
    def _trabajos(self) -> Dict[str, Dict[str, int]]:
        batch = self.of.c("batch")
        out: Dict[str, Dict[str, int]] = {}
        for st in ACTIVOS:
            tok = None
            while True:
                kw = {"jobQueue": self.of.infra["job_queue"], "jobStatus": st}
                if tok:
                    kw["nextToken"] = tok
                r = batch.list_jobs(**kw)
                for j in r.get("jobSummaryList", []):
                    cli = j["jobName"].split("-")[1] if j["jobName"].startswith("aud-") else "?"
                    out.setdefault(cli, {}).setdefault(st, 0)
                    out[cli][st] += 1
                tok = r.get("nextToken")
                if not tok:
                    break
        return out

    def clientes(self) -> List[Dict[str, Any]]:
        sqs = self.of.c("sqs")
        trabajos = self._trabajos()
        filas = []
        for clave, c in self.of.infra["clientes"].items():
            a = sqs.get_queue_attributes(QueueUrl=c["cola_tareas"], AttributeNames=[
                "ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible"])["Attributes"]
            dlq = sqs.get_queue_attributes(QueueUrl=c["dlq_tareas"],
                                           AttributeNames=["ApproximateNumberOfMessages"])["Attributes"]
            g = self.of.gasto(clave)
            corte = self.of.c("dynamodb").get_item(TableName=self.of.tabla, Key={
                "pk": {"S": f"CORTE#{clave}"}, "sk": {"S": "ESTADO"}}).get("Item", {})
            t = trabajos.get(clave, {})
            filas.append({
                "cliente": clave, "nombre": c["nombre"],
                "en_cola": int(a["ApproximateNumberOfMessages"]),
                "en_proceso": int(a["ApproximateNumberOfMessagesNotVisible"]),
                "fallidas": int(dlq["ApproximateNumberOfMessages"]),
                "trabajadores_corriendo": t.get("RUNNING", 0),
                "trabajadores_esperando": sum(t.get(s, 0) for s in ACTIVOS if s != "RUNNING"),
                "hoy_usd": g["dia"]["usd"], "limite_diario": c["limite_diario_usd"],
                "mes_usd": g["mes"]["usd"], "limite_mensual": c["limite_mensual_usd"],
                "pdfs_mes": int(g["mes"]["pdfs"]),
                "usd_por_pdf": g["mes"]["usd"] / g["mes"]["pdfs"] if g["mes"]["pdfs"] else None,
                "corte": bool(corte.get("activo", {}).get("BOOL")),
                "motivo_corte": corte.get("motivo", {}).get("S", ""),
            })
        return filas

    # -------------------------------------------------------------- máquinas
    def _precio_spot(self, tipo: str, zona: str) -> float | None:
        if time.time() - self._spot_t > 1800:
            self._spot, self._spot_t = {}, time.time()
        k = f"{tipo}@{zona}"
        if k not in self._spot:
            r = self.of.c("ec2").describe_spot_price_history(
                InstanceTypes=[tipo], AvailabilityZone=zona, ProductDescriptions=["Linux/UNIX"],
                StartTime=AHORA(), MaxResults=1)
            h = r.get("SpotPriceHistory", [])
            self._spot[k] = float(h[0]["SpotPrice"]) if h else None
        return self._spot[k]

    def maquinas(self) -> List[Dict[str, Any]]:
        batch, ecs, ec2 = self.of.c("batch"), self.of.c("ecs"), self.of.c("ec2")
        ces = batch.describe_compute_environments(
            computeEnvironments=self.of.infra["entornos_computo"])["computeEnvironments"]
        instancias: Dict[str, Dict[str, Any]] = {}
        for ce in ces:
            cluster = ce.get("ecsClusterArn")
            if not cluster:
                continue
            arns = ecs.list_container_instances(cluster=cluster).get("containerInstanceArns", [])
            for i in range(0, len(arns), 100):
                for ci in ecs.describe_container_instances(cluster=cluster, containerInstances=arns[i:i + 100]
                                                           ).get("containerInstances", []):
                    instancias[ci["ec2InstanceId"]] = {"trabajos": ci.get("runningTasksCount", 0),
                                                       "entorno": ce["computeEnvironmentName"]}
        if not instancias:
            return []
        filas = []
        r = ec2.describe_instances(InstanceIds=list(instancias))
        for res in r.get("Reservations", []):
            for ins in res["Instances"]:
                iid = ins["InstanceId"]
                tipo, zona = ins["InstanceType"], ins["Placement"]["AvailabilityZone"]
                spot = ins.get("InstanceLifecycle") == "spot"
                horas = (AHORA() - ins["LaunchTime"]).total_seconds() / 3600
                precio = (self._precio_spot(tipo, zona) if spot else None) or self.precios.get(tipo)
                filas.append({"id": iid, "tipo": tipo, "spot": spot, "zona": zona,
                              "estado": ins["State"]["Name"], "horas": horas,
                              "trabajos": instancias[iid]["trabajos"], "usd_hora": precio,
                              "usd_acumulado": precio * horas if precio else None, "cpu": None})
        if filas:
            cw = self.of.c("cloudwatch")
            q = [{"Id": f"c{i}", "MetricStat": {"Metric": {"Namespace": "AWS/EC2", "MetricName": "CPUUtilization",
                  "Dimensions": [{"Name": "InstanceId", "Value": f["id"]}]}, "Period": 300, "Stat": "Average"}}
                 for i, f in enumerate(filas)]
            for i in range(0, len(q), 400):
                r = cw.get_metric_data(MetricDataQueries=q[i:i + 400], StartTime=AHORA() - dt.timedelta(minutes=15),
                                       EndTime=AHORA())
                for m in r["MetricDataResults"]:
                    if m["Values"]:
                        filas[int(m["Id"][1:])]["cpu"] = m["Values"][0]
        return sorted(filas, key=lambda f: -f["horas"])

    # ---------------------------------------------------------------- lotes
    def lotes(self) -> List[Dict[str, Any]]:
        from comun import valor
        corte = (AHORA() - dt.timedelta(days=3)).isoformat()
        filas = []
        for clave in self.of.infra["clientes"]:
            for it in self.of.etapas(clave):
                act = valor(it, "actualizado") or valor(it, "creado")
                if act and act < corte:
                    continue
                lote, version, etapa = (valor(it, "sk").split("#") + ["", "", ""])[:3]
                filas.append({"cliente": clave, "lote": lote, "version": version, "etapa": etapa,
                              "total": valor(it, "total", 0), "hechas": valor(it, "hechas", 0),
                              "actualizado": act})
        return sorted(filas, key=lambda f: (f["cliente"], f["lote"], f["version"], f["etapa"]))

    def bedrock(self) -> List[Dict[str, Any]]:
        from comun import consultar, valor
        filas = []
        for clave in self.of.infra["clientes"]:
            for it in consultar(self.of.c("dynamodb"), {
                    "TableName": self.of.tabla, "KeyConditionExpression": "pk = :p",
                    "ExpressionAttributeValues": {":p": {"S": f"JOB#{clave}"}}}):
                if valor(it, "estado") == "recogido" and valor(it, "creado", "") < (AHORA() - dt.timedelta(days=2)).isoformat():
                    continue
                filas.append({"cliente": clave, "trabajo": valor(it, "sk"), "estado": valor(it, "estado"),
                              "bedrock": valor(it, "ultimo_estado") or "Submitted",
                              "registros": valor(it, "registros", 0), "creado": valor(it, "creado"),
                              "costo_estimado": valor(it, "costo_estimado", 0)})
        return filas

    # ------------------------------------------------------------- alertas
    def alarmas(self) -> List[Dict[str, Any]]:
        r = self.of.c("cloudwatch").describe_alarms(AlarmNamePrefix=self.of.infra["proyecto"], StateValue="ALARM")
        return [{"nombre": a["AlarmName"], "descripcion": a.get("AlarmDescription", ""),
                 "desde": a["StateUpdatedTimestamp"].isoformat(timespec="minutes")}
                for a in r.get("MetricAlarms", [])]

    def fallos_batch(self) -> List[Dict[str, Any]]:
        batch = self.of.c("batch")
        r = batch.list_jobs(jobQueue=self.of.infra["job_queue"], jobStatus="FAILED")
        desde = (AHORA() - dt.timedelta(hours=24)).timestamp() * 1000
        return [{"trabajo": j["jobName"], "motivo": j.get("statusReason", ""),
                 "cuando": dt.datetime.fromtimestamp(j.get("stoppedAt", j["createdAt"]) / 1000, dt.timezone.utc)
                 .isoformat(timespec="minutes")}
                for j in r.get("jobSummaryList", []) if j.get("createdAt", 0) >= desde][:10]

    def vigia(self) -> Dict[str, Any]:
        """Estado local del vigía de Drive (vigia_estado.json y la hora de su última pasada)."""
        ruta = self.of.ruta("vigia_estado", str(Path(__file__).resolve().parent / "vigia_estado.json"))
        if not (self.of.cfg.get("vigia") and ruta.exists()):
            return {}
        estado = json.loads(ruta.read_text(encoding="utf-8"))
        bitacora = ruta.with_name("vigia.log")
        ultima = dt.datetime.fromtimestamp(bitacora.stat().st_mtime).astimezone() if bitacora.exists() else None
        lotes = []
        for cliente, ls in estado.items():
            if cliente.startswith("_"):  # p. ej. _sin_alta
                continue
            for lote, st in ls.items():
                if st.get("archivado"):  # ya entregado; el vigía lo sigue llevando pero no ocupa tarjeta
                    continue
                c = st.get("conteo") or {}
                lotes.append({"cliente": cliente, "lote": lote, "version": st.get("version") or "—",
                              "fase": st.get("fase") or "—", "listos": c.get("listos"), "nuevos": c.get("nuevos"),
                              "esperando": c.get("esperando"), "sin_factura": c.get("sin_factura"),
                              "ultima": (st.get("ultima") or {}).get("msg", ""),
                              "hora": (st.get("ultima") or {}).get("hora", "")})
        return {"ultima_pasada": ultima.isoformat(timespec="seconds") if ultima else None,
                "raiz": str(self.of.cfg["vigia"].get("raiz", "")), "lotes": lotes,
                "sin_alta": sorted(estado.get("_sin_alta", {})),
                "provisionales": [{"carpeta": n, "alta": r.get("alta"), "lotes": r.get("lotes", [])}
                                  for n, r in sorted(estado.get("_provisionales", {}).items())
                                  if r.get("alta") in ("pendiente", "no")]}

    def facturado(self) -> Dict[str, Any]:
        if CACHE.exists():
            c = json.loads(CACHE.read_text())
            if time.time() - c.get("t", 0) < 6 * 3600:
                return c["datos"]
        from oficina import costo_explorer
        datos = costo_explorer(self.of)
        CACHE.write_text(json.dumps({"t": time.time(), "datos": datos}))
        return datos


# ======================================================================= demo
def demo() -> Dict[str, Any]:
    r = random.Random(int(time.time() // 30))
    clientes = []
    for clave, nombre, lim_d, lim_m in (("empresa-a", "EMPRESA A", 600, 6000), ("empresa-b", "EMPRESA B", 200, 2000)):
        hoy = r.uniform(0.1, 0.9) * lim_d
        clientes.append({"cliente": clave, "nombre": nombre, "en_cola": r.randint(0, 900),
                         "en_proceso": r.randint(0, 24), "fallidas": r.choice([0, 0, 0, 2]),
                         "trabajadores_corriendo": r.randint(0, 12), "trabajadores_esperando": r.randint(0, 3),
                         "hoy_usd": hoy, "limite_diario": lim_d, "mes_usd": hoy * r.uniform(5, 9),
                         "limite_mensual": lim_m, "pdfs_mes": int(hoy * 90),
                         "usd_por_pdf": r.uniform(0.006, 0.012), "corte": False, "motivo_corte": ""})
    maquinas = [{"id": f"i-0{r.randint(10**15, 10**16 - 1):x}"[:19], "tipo": r.choice(list(PRECIOS_INSTANCIA)[:5]),
                 "spot": i < 9, "zona": r.choice(["us-east-1a", "us-east-1b"]), "estado": "running",
                 "horas": r.uniform(0.1, 6), "trabajos": r.randint(1, 2), "cpu": r.uniform(35, 98),
                 "usd_hora": 0.06 if i < 9 else 0.17, "usd_acumulado": None} for i in range(11)]
    for m in maquinas:
        m["usd_acumulado"] = m["usd_hora"] * m["horas"]
    lotes = [{"cliente": "empresa-a", "lote": "S4", "version": "v03", "etapa": e, "total": t, "hechas": h,
              "actualizado": AHORA().isoformat(timespec="seconds")}
             for e, t, h in (("capa1", 120, 120), ("capa2_preparar", 120, r.randint(40, 120)),
                             ("capa2_recoger", 3, r.randint(0, 3)))]
    bedrock = [{"cliente": "empresa-a", "trabajo": f"aud-empresa-a-S4-v03-00{i}-41233", "estado": "enviado",
                "bedrock": r.choice(["InProgress", "Scheduled", "Completed"]), "registros": 16000,
                "creado": AHORA().isoformat(timespec="minutes"), "costo_estimado": 140.5} for i in range(3)]
    alarmas = [] if r.random() < 0.6 else [{"nombre": "auditoria-empresa-b-tareas-fallidas",
                                            "descripcion": "Hay tareas de EMPRESA B en la cola de fallidos",
                                            "desde": AHORA().isoformat(timespec="minutes")}]
    return {"hora": AHORA().isoformat(timespec="seconds"), "clientes": clientes, "maquinas": maquinas,
            "lotes": lotes, "bedrock": bedrock, "alarmas": alarmas, "fallos": [], "errores": [], "demo": True}


# ===================================================================== vista
def _usd(x: Any, d: int = 2) -> str:
    return "—" if x is None else f"{x:,.{d}f}"


def _barra(valor: float, total: float, ancho: int = 14) -> Group:
    pct = 0 if not total else min(1.0, valor / total)
    color = "green" if pct < 0.7 else ("yellow" if pct < 0.9 else "red")
    return Group(ProgressBar(total=1, completed=pct, width=ancho, complete_style=color, finished_style=color))


def vista(d: Dict[str, Any], intervalo: int) -> Group:
    hora = dt.datetime.fromisoformat(d["hora"]).astimezone().strftime("%d-%b %H:%M:%S")
    titulo = Text(f" Auditoría en la nube · {hora}" + ("  [DEMO]" if d.get("demo") else "")
                  + f" · se actualiza cada {intervalo} s · Ctrl+C para salir", style="bold white on blue")

    t = Table(box=box.SIMPLE_HEAVY, expand=True, title="Clientes", title_style="bold")
    for c, j in (("Cliente", "left"), ("En cola", "right"), ("En proceso", "right"), ("Fallidas", "right"),
                 ("Trabajadores", "right"), ("Claude hoy (USD)", "right"), ("", "left"),
                 ("Claude mes (USD)", "right"), ("", "left"), ("USD/PDF", "right"), ("Corte", "center")):
        t.add_column(c, justify=j)
    for c in d.get("clientes", []):
        t.add_row(f"[bold]{c['cliente']}[/] {c['nombre'][:22]}", f"{c['en_cola']:,}", str(c["en_proceso"]),
                  f"[red bold]{c['fallidas']}[/]" if c["fallidas"] else "0",
                  f"{c['trabajadores_corriendo']}" + (f" (+{c['trabajadores_esperando']})" if c["trabajadores_esperando"] else ""),
                  f"{_usd(c['hoy_usd'])} / {c['limite_diario']:,.0f}", _barra(c["hoy_usd"], c["limite_diario"]),
                  f"{_usd(c['mes_usd'])} / {c['limite_mensual']:,.0f}", _barra(c["mes_usd"], c["limite_mensual"]),
                  _usd(c["usd_por_pdf"], 4), "[red bold]SÍ[/]" if c["corte"] else "no")

    m = Table(box=box.SIMPLE, expand=True, title="Máquinas encendidas", title_style="bold")
    for c, j in (("Instancia", "left"), ("Tipo", "left"), ("Compra", "left"), ("Zona", "left"),
                 ("Encendida", "right"), ("Trabajos", "right"), ("CPU %", "right"), ("USD/h", "right"),
                 ("USD acumulado", "right")):
        m.add_column(c, justify=j)
    total_h = total_acum = 0.0
    for x in d.get("maquinas", []):
        total_h += x["usd_hora"] or 0
        total_acum += x["usd_acumulado"] or 0
        cpu = "—" if x["cpu"] is None else f"{x['cpu']:.0f}"
        m.add_row(x["id"], x["tipo"], "Spot" if x["spot"] else "[yellow]bajo demanda[/]", x["zona"],
                  f"{int(x['horas'])} h {int(x['horas'] % 1 * 60):02d} min", str(x["trabajos"]), cpu,
                  _usd(x["usd_hora"], 3), _usd(x["usd_acumulado"]))
    if not d.get("maquinas"):
        m.add_row("[dim]sin máquinas encendidas (todo en cero)[/]", *[""] * 8)
    else:
        m.add_row("[bold]Total[/]", f"{len(d['maquinas'])} máquinas", "", "", "", "", "", f"[bold]{total_h:.3f}[/]",
                  f"[bold]{total_acum:.2f}[/]")

    lo = Table(box=box.SIMPLE, expand=True, title="Lotes en curso", title_style="bold")
    for c in ("Cliente", "Lote", "Versión", "Etapa", "Avance", "", "Actualizado"):
        lo.add_column(c)
    for x in d.get("lotes", []):
        lo.add_row(x["cliente"], x["lote"], x["version"], x["etapa"], f"{x['hechas']}/{x['total']}",
                   _barra(x["hechas"], x["total"] or 1, 20), (x.get("actualizado") or "")[5:16].replace("T", " "))

    be = Table(box=box.SIMPLE, expand=True, title="Claude por lotes (Bedrock)", title_style="bold")
    for c in ("Cliente", "Trabajo", "Estado", "Registros", "Costo est. USD", "Enviado"):
        be.add_column(c)
    for x in d.get("bedrock", []):
        color = {"Completed": "green", "Failed": "red", "PartiallyCompleted": "yellow"}.get(x["bedrock"], "cyan")
        be.add_row(x["cliente"], x["trabajo"], f"[{color}]{x['bedrock']}[/] ({x['estado']})", f"{x['registros']:,}",
                   _usd(x.get("costo_estimado")), (x.get("creado") or "")[5:16].replace("T", " "))

    vg = None
    v = d.get("vigia") or {}
    if v:
        ult = dt.datetime.fromisoformat(v["ultima_pasada"]) if v.get("ultima_pasada") else None
        hace = (AHORA() - ult).total_seconds() / 60 if ult else None
        estado_v = ("[red]sin pasadas registradas[/]" if hace is None else
                    f"[{'green' if hace < 60 else 'red'}]última pasada hace {hace:.0f} min[/]")
        vg = Table(box=box.SIMPLE, expand=True, title=f"Vigía de Drive · {v['raiz']} · {estado_v}", title_style="bold")
        for c, j in (("Cliente", "left"), ("Lote", "left"), ("Versión", "left"), ("Etapa", "left"),
                     ("Listos", "right"), ("Nuevos", "right"), ("En espera", "right"), ("Sin factura", "right"),
                     ("Lo último", "left"), ("Hora", "left")):
            vg.add_column(c, justify=j)
        fases = {"capa1": "[cyan]1ª revisión[/]", "capa2": "[cyan]IA / Excel[/]", "listo": "[green]Excel listo[/]"}
        for x in v.get("lotes", []):
            sf = x["sin_factura"]
            vg.add_row(x["cliente"], x["lote"], x["version"], fases.get(x["fase"], x["fase"]),
                       str(x["listos"] if x["listos"] is not None else "—"),
                       f"[yellow]{x['nuevos']}[/]" if x["nuevos"] else "0", str(x["esperando"] or 0),
                       f"[red]{sf}[/]" if sf else "0",
                       ("[red]" if "ERROR" in x["ultima"] else "") + x["ultima"][:70] + ("[/]" if "ERROR" in x["ultima"] else ""),
                       x["hora"][5:16].replace("T", " "))
        if not v.get("lotes"):
            vg.add_row("[dim]aún no hay periodos en la carpeta de Drive[/]", *[""] * 9)

    avisos: List[str] = [f"[red]● {a['nombre']}[/]: {a['descripcion']} (desde {a['desde'][11:16]} UTC)"
                         for a in d.get("alarmas", [])]
    avisos += [f"[red]● {c['cliente']}: {c['fallidas']} tarea(s) en fallidas[/] → oficina.py fallidas --cliente {c['cliente']}"
               for c in d.get("clientes", []) if c["fallidas"]]
    avisos += [f"[red]● Corte de gasto {c['cliente']}[/]: {c['motivo_corte']}" for c in d.get("clientes", []) if c["corte"]]
    avisos += [f"[yellow]● Trabajo fallido {f['trabajo']}[/]: {f['motivo'][:90]} ({f['cuando'][11:16]})"
               for f in d.get("fallos", [])]
    avisos += [f"[red]● Vigía {x['cliente']}/{x['lote']}[/]: {x['ultima'][:110]}"
               for x in v.get("lotes", []) if "ERROR" in x["ultima"]]
    avisos += [f"[yellow]● Vigía {x['cliente']}/{x['lote']}[/]: {x['sin_factura']} PDF sin factura en la Gobernanza "
               f"(ver VIGIA_PENDIENTES.txt)" for x in v.get("lotes", []) if x["sin_factura"]]
    avisos += [f"[yellow]● Carpeta «{n}» en Drive sin dar de alta[/]: sus documentos no se auditan"
               for n in v.get("sin_alta", [])]
    avisos += [f"[yellow]● {p['carpeta']}: se audita como provisional[/], pendiente de alta oficial "
               f"(acceso directo «Dar de alta empresas» o py alta.py --pendientes)" for p in v.get("provisionales", [])]
    avisos += [f"[dim]· no se pudo leer {e}[/]" for e in d.get("errores", [])]
    al = Panel("\n".join(avisos) or "[green]Sin alertas[/]", title="Alertas", border_style="red" if avisos else "green")

    partes = [titulo, t, m, lo, be] + ([vg] if vg is not None else []) + [al]
    if d.get("facturado"):
        f = d["facturado"]
        txt = " · ".join(f"{k}: USD {v:,.2f}" for k, v in sorted(f["por_servicio"].items(), key=lambda x: -x[1])[:6])
        partes.append(Panel(f"Desde {f['desde']}: {txt}\n[dim]{f['nota']}[/]", title="Facturado en el mes (Cost Explorer)"))
    return Group(*partes)


def main() -> None:
    consola_utf8()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--intervalo", type=int, default=30)
    ap.add_argument("--una-vez", dest="una_vez", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--cost-explorer", dest="ce", action="store_true")
    a = ap.parse_args()

    if a.demo:
        obtener = demo
    else:
        from comun import Oficina
        rec = Recolector(Oficina(), a.ce)
        obtener = rec.todo

    if a.json:
        print(json.dumps(obtener(), ensure_ascii=False, indent=1, default=str))
        return
    consola = Console()
    if a.una_vez:
        consola.print(vista(obtener(), a.intervalo))
        return
    with Live(vista(obtener(), a.intervalo), console=consola, screen=False, refresh_per_second=1) as live:
        try:
            while True:
                time.sleep(a.intervalo)
                live.update(vista(obtener(), a.intervalo))
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
