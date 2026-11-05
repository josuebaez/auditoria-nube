"""Capa 1: el auditor determinista del Motor (`cli.py auditar`), sin modelo.

Corre sobre los PDF de la tarea con el plan, el universo y el registro del
paquete. Sube AUDITORIA_LOCAL.jsonl y el Excel del Motor, que la oficina usa
para `cli.py reparar --hallazgos`.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict

from .nube import Nube
from .paquete import PaqueteRechazado, cargar_jsonl, materializar, prefijo_resultados

EXITO = {0, 1}  # 1 = el Motor encontró hallazgos bloqueantes: es un resultado válido


def ejecutar(nube: Nube, tarea: Dict[str, Any], dir_tarea: Path) -> Dict[str, Any]:
    t0 = time.time()
    paq = materializar(nube, tarea["manifiesto"], tarea["archivos"], dir_tarea, con_motor=True)
    salida = dir_tarea / "salida_capa1"
    opciones = tarea.get("opciones", {})

    cmd = [sys.executable, str(nube.cfg.motor_dir / "cli.py"), "auditar",
           "--entrega", str(paq.entrega), "--salida", str(salida),
           "--workers", str(max(1, os.cpu_count() or 1)),
           "--titulo", f"{nube.cfg.cliente_nombre} · {paq.lote} · {paq.version} · {tarea['task_id']}"]
    if opciones.get("bloques"):
        cmd += ["--bloques", str(opciones["bloques"])]
    if paq.manifiesto.get("motor_lote"):
        cmd += ["--lote", paq.manifiesto["motor_lote"]]
    if opciones.get("con_modelo"):
        cmd += ["--con-modelo"]

    entorno = dict(os.environ, FABRICA_DATA=str(paq.datos), FABRICA_MES=paq.periodo,
                   PYTHONPATH=str(nube.cfg.motor_dir / "src"), PYTHONIOENCODING="utf-8")
    proc = subprocess.run(cmd, cwd=str(nube.cfg.motor_dir), env=entorno, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=3 * 3600)
    registro = (proc.stdout or "")[-20000:] + "\n--- stderr ---\n" + (proc.stderr or "")[-20000:]
    pref = prefijo_resultados(paq.manifiesto)
    nube.escribir_bytes(f"{pref}/capa1/registros/{tarea['task_id']}.log", registro.encode("utf-8"),
                        "text/plain; charset=utf-8")

    jsonl = salida / "AUDITORIA_LOCAL.jsonl"
    if proc.returncode == 2:
        raise PaqueteRechazado("el Motor no encontró plan.jsonl/universe.jsonl o la entrega; "
                               "revisar el registro de la tarea en S3")
    if proc.returncode not in EXITO or not jsonl.exists():
        raise RuntimeError(f"auditar terminó con código {proc.returncode}; ver {pref}/capa1/registros/")

    hallazgos = cargar_jsonl(jsonl)
    salidas = [nube.subir(jsonl, f"{pref}/capa1/{tarea['task_id']}.jsonl", "application/x-ndjson")]
    xlsx = salida / "AUDITORIA_LOCAL.xlsx"
    if xlsx.exists():
        salidas.append(nube.subir(xlsx, f"{pref}/capa1/{tarea['task_id']}.xlsx"))

    # Qué documentos revisó el Motor en esta versión: consolidar toma de aquí (o de versiones
    # anteriores, si el documento no cambió) los hallazgos de la capa 1 de cada documento.
    nube.escribir_json(f"{pref}/capa1/archivos/{tarea['task_id']}.json", sorted(paq.pdfs))
    nube.etapa_avanzar(paq.lote, paq.version, "capa1", tarea["task_id"])  # avance para el monitor
    segundos = round(time.time() - t0, 1)
    nube.metricas({"PDFsCapa1": len(paq.pdfs), "HallazgosCapa1": len(hallazgos),
                   "SegundosCapa1": segundos}, {"SegundosCapa1": "Seconds", "PDFsCapa1": "Count"})
    return {
        "salidas": salidas,
        "metricas": {"pdfs": len(paq.pdfs), "hallazgos": len(hallazgos), "segundos": segundos,
                     "codigo_motor": proc.returncode,
                     "archivos_con_hallazgos": len({h.get("archivo") for h in hallazgos})},
    }
