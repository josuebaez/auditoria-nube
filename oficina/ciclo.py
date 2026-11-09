#!/usr/bin/env python3
"""Plan B sin Hermes: el ciclo completo de un lote con un solo comando.

    python ciclo.py --cliente empresa-a --lote S4 --pdfs D:/lotes/S4 --periodo 2026-09-empresa-a

  1. Sube la versión (v01, v02, …) y encola la capa 1.
  2. Espera a que termine, baja los hallazgos y, si hay, corre la reparación
     local del Motor (comando_reparar de oficina.yaml) y sube la versión
     siguiente solo con lo que cambió. Repite hasta --max-vueltas.
  3. Con la capa 1 limpia (o al llegar al tope), encola la capa 2; la
     consolidación se encadena sola. Espera el Excel oficial y lo baja.

Se puede programar con cron / Programador de tareas de Windows.
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

from comun import Oficina, consola_utf8, valor
import oficina as OF


def _ns(**k):
    base = {"json": True, "datos": None, "motor": None, "sin_assets": False, "motor_lote": None,
            "archivos": "auto", "grupo": None, "bloques": None, "con_modelo": False,
            "esperar": False, "minutos": 0, "fuente": None, "perfil": None}
    base.update(k)
    return argparse.Namespace(**base)


def _esperar_etapa(of: Oficina, cliente: str, lote: str, version: str, etapa: str, tope_min: int) -> None:
    t0 = time.time()
    while True:
        OF.cmd_resultados(of, _ns())  # baja lo que vaya llegando
        its = [i for i in of.etapas(cliente, f"{lote}#{version}#{etapa}")]
        if its:
            total, hechas = valor(its[0], "total", 0), valor(its[0], "hechas", 0)
            print(f"  {etapa}: {hechas}/{total}", flush=True)
            if total and hechas >= total:
                return
        if time.time() - t0 > tope_min * 60:
            sys.exit(f"Se agotó el tiempo esperando {etapa} de {lote}/{version}. Revisar monitor.py.")
        time.sleep(60)


def _esperar_consolidado(of: Oficina, cliente: str, lote: str, version: str, tope_min: int) -> dict:
    t0 = time.time()
    while time.time() - t0 < tope_min * 60:
        for r in OF.cmd_resultados(of, _ns()):
            if r.get("tipo") == "consolidar" and r.get("lote") == lote and r.get("version") == version:
                return r
            if r.get("estado") in ("rechazada", "pausada_por_gasto"):
                print(f"  aviso: {r.get('tipo')} {r.get('estado')}: {r.get('motivo')}")
        time.sleep(60)
    sys.exit("Se agotó el tiempo esperando la consolidación.")


def _hallazgos_capa1(of: Oficina, cliente: str, lote: str, version: str) -> list:
    carpeta = of.ruta("carpeta_resultados", "./resultados") / cliente / lote / version / "capa1"
    hs = []
    for p in carpeta.glob("*.jsonl"):
        hs += [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
    return [h for h in hs if int(h.get("punto", 0)) not in (25,)]


def main() -> None:
    consola_utf8()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cliente", required=True)
    ap.add_argument("--lote", required=True)
    ap.add_argument("--pdfs", required=True)
    ap.add_argument("--periodo", required=True)
    ap.add_argument("--version-inicial", default="v01")
    ap.add_argument("--version-previa", help="si ya hay una versión auditada de este lote")
    ap.add_argument("--max-vueltas", type=int, default=3)
    ap.add_argument("--sin-reparar", action="store_true")
    ap.add_argument("--tope-minutos", type=int, default=24 * 60)
    ap.add_argument("--perfil", help="perfil de auditoría (por omisión, perfil_por_omision de oficina.yaml)")
    ap.add_argument("--fuente", action="append", metavar="NOMBRE=RUTA", help="fuentes extra (gobernanza espejo)")
    a = ap.parse_args()

    of = Oficina()
    version, previa = a.version_inicial, a.version_previa
    for vuelta in range(1, a.max_vueltas + 1):
        print(f"\n== Vuelta {vuelta}: {a.lote}/{version} ==", flush=True)
        print(json.dumps(OF.cmd_subir(of, _ns(cliente=a.cliente, lote=a.lote, version=version, pdfs=a.pdfs,
                                              periodo=a.periodo, version_previa=previa, fuente=a.fuente)),
                         ensure_ascii=False))
        r = OF.cmd_encolar(of, _ns(cliente=a.cliente, lote=a.lote, version=version, capa="1", perfil=a.perfil))
        print(json.dumps(r, ensure_ascii=False))
        if r.get("encoladas"):
            _esperar_etapa(of, a.cliente, a.lote, version, "capa1", a.tope_minutos)
        hs = _hallazgos_capa1(of, a.cliente, a.lote, version)
        print(f"  capa 1: {len(hs)} hallazgos", flush=True)
        if not hs or a.sin_reparar or vuelta == a.max_vueltas:
            break
        plantilla = of.cfg.get("comando_reparar")
        if not plantilla:
            print("  (sin comando_reparar en oficina.yaml: no se repara)")
            break
        carpeta = of.ruta("carpeta_resultados", "./resultados") / a.cliente / a.lote / version / "capa1"
        for xlsx in sorted(carpeta.glob("*.xlsx")):
            cmd = plantilla.format(motor=of.ruta("motor_dir"), hallazgos=xlsx, lote=a.lote, version=version)
            print(f"  reparando: {cmd}", flush=True)
            env = dict(os.environ, FABRICA_DATA=str(of.ruta("fabrica_data")), FABRICA_MES=a.periodo)
            subprocess.run(shlex.split(cmd, posix=os.name != "nt"), cwd=str(of.ruta("motor_dir")), env=env, check=False)
        previa, version = version, f"v{int(version.lstrip('v')) + 1:02d}"

    print(f"\n== Capa 2 sobre {a.lote}/{version} ==", flush=True)
    print(json.dumps(OF.cmd_encolar(of, _ns(cliente=a.cliente, lote=a.lote, version=version, capa="2",
                                            archivos="todos", perfil=a.perfil)), ensure_ascii=False))
    r = _esperar_consolidado(of, a.cliente, a.lote, version, a.tope_minutos)
    print(json.dumps({"estado": r.get("estado"), "descargados": r.get("descargados"),
                      "resumen": r.get("metricas")}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
