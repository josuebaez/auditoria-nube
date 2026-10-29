#!/usr/bin/env python3
"""Respaldo diario de la PC de la oficina hacia la NAS.

    python respaldo.py                 hace el respaldo (lo programa el Programador de tareas o cron)
    python respaldo.py --probar        muestra qué respaldaría, sin escribir nada
    python respaldo.py --listar        lista los respaldos que hay en la NAS
    python respaldo.py --restaurar ARCHIVO.zip --en CARPETA
                                       extrae un respaldo en una carpeta NUEVA y verifica cada archivo
                                       (nunca encima de los datos en uso)

Qué respalda (configurable en oficina.yaml → respaldo):
  · el estado del Motor ($FABRICA_DATA): bases SQLite, configuración, registro,
    planes y universos, catálogos congelados — sin PDF, sin caché, sin credenciales;
  · la base del panel y su historial;
  · la configuración de la oficina (oficina.yaml, infra.json, bitácora de resultados).

Cómo lo hace:
  1. Las bases SQLite se copian con la API de respaldo de SQLite: la copia es
     consistente aunque el Motor o el panel estén escribiendo en ese momento.
  2. Cada base copiada pasa `PRAGMA integrity_check`.
  3. Todo se empaqueta en un .zip con un manifiesto (huella SHA-256 de cada archivo),
     primero con nombre temporal y al final se renombra: nunca queda un .zip a medias.
  4. Se verifica el .zip contra el manifiesto.
  5. Se aplica la rotación (por omisión: 7 diarios, 4 semanales, 12 mensuales).
  6. Si algo falla, termina con código 1 y manda un aviso (webhook, p. ej. el flujo de
     WhatsApp en n8n); la falla de respaldo es un aviso de urgencia ALTA.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fnmatch
import hashlib
import json
import os
import platform
import shutil
import sqlite3
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml

AQUI = Path(__file__).resolve().parent
PREFIJO = "respaldo_"
CABECERA_SQLITE = b"SQLite format 3\x00"

POR_OMISION: Dict[str, Any] = {
    "destino": "./respaldos",
    "conservar": {"diarios": 7, "semanales": 4, "mensuales": 12},
    "espacio_minimo_gb": 2,
    "aviso_webhook": "",
    "fuentes": [
        {
            "nombre": "motor",
            "ruta": "${fabrica_data}",
            "incluir": ["**/*.sqlite", "**/*.sqlite3", "**/*.db", "GRUPO.json", "config/**", "registry/**",
                        "diccionarios/**", "meses/*/trabajo/*.jsonl", "meses/*/trabajo/*.json",
                        "meses/*/trabajo/lotes/**", "meses/*/congelado/**", "meses/*/SELLO.json"],
            "excluir": ["credenciales/**", "cache/**", "**/salidas/**", "**/*.pdf", "**/__pycache__/**",
                        "**/*-wal", "**/*-shm", "**/.locks/**"],
        },
        {"nombre": "panel", "ruta": "${carpeta_panel}", "incluir": ["**/*"],
         "excluir": ["**/*-wal", "**/*-shm", "**/cache/**"]},
        {"nombre": "oficina", "ruta": str(AQUI),
         "incluir": ["oficina.yaml", "infra.json", "bitacora_resultados.jsonl"], "excluir": []},
    ],
}


# ----------------------------------------------------------------- utilidades
def leer_config(ruta: Optional[Path]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    ruta = Path(ruta or os.environ.get("AUDITORIA_CONFIG", AQUI / "oficina.yaml"))
    general = yaml.safe_load(ruta.read_text(encoding="utf-8")) if ruta.exists() else {}
    cfg = json.loads(json.dumps(POR_OMISION))
    cfg.update(general.get("respaldo") or {})
    return general, cfg


def expandir(texto: str, general: Dict[str, Any]) -> str:
    variables = {"fabrica_data": general.get("fabrica_data", ""),
                 "carpeta_panel": general.get("carpeta_panel", str(AQUI / "panel")),
                 "oficina": str(AQUI)}
    for k, v in variables.items():
        texto = texto.replace("${" + k + "}", str(v))
    return os.path.expandvars(os.path.expanduser(texto))


def coincide(rel: str, patrones: List[str]) -> bool:
    for p in patrones:
        if fnmatch.fnmatch(rel, p) or (p.startswith("**/") and fnmatch.fnmatch(rel, p[3:])):
            return True
    return False


def es_sqlite(p: Path) -> bool:
    try:
        with p.open("rb") as f:
            return f.read(16) == CABECERA_SQLITE
    except OSError:
        return False


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def avisar(cfg: Dict[str, Any], urgencia: str, texto: str) -> None:
    print(f"[{urgencia}] {texto}", file=sys.stderr)
    url = cfg.get("aviso_webhook")
    if not url:
        return
    cuerpo = json.dumps({"urgencia": urgencia, "origen": "respaldo", "mensaje": texto,
                         "hora": dt.datetime.now().isoformat(timespec="seconds")}).encode("utf-8")
    try:
        urllib.request.urlopen(urllib.request.Request(url, data=cuerpo, method="POST",
                                                      headers={"Content-Type": "application/json"}), timeout=15)
    except Exception as e:  # noqa: BLE001 - un aviso que no sale no debe ocultar la falla original
        print(f"no se pudo mandar el aviso: {e}", file=sys.stderr)


# ------------------------------------------------------------------ selección
def seleccionar(cfg: Dict[str, Any], general: Dict[str, Any]) -> List[Tuple[str, Path, str]]:
    """[(fuente, ruta absoluta, ruta relativa dentro del zip)]"""
    elegidos = []
    for fuente in cfg["fuentes"]:
        raiz = Path(expandir(fuente["ruta"], general))
        if not str(raiz) or not raiz.exists():
            print(f"aviso: la fuente «{fuente['nombre']}» no existe ({raiz}); se omite", file=sys.stderr)
            continue
        for p in sorted(raiz.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(raiz).as_posix()
            if coincide(rel, fuente.get("incluir", ["**/*"])) and not coincide(rel, fuente.get("excluir", [])):
                elegidos.append((fuente["nombre"], p, f"{fuente['nombre']}/{rel}"))
    return elegidos


# -------------------------------------------------------------------- respaldo
def copiar_sqlite(origen: Path, destino: Path) -> None:
    """Copia consistente con la API de respaldo de SQLite (sirve con WAL y en uso)."""
    destino.parent.mkdir(parents=True, exist_ok=True)
    fuente = sqlite3.connect(f"file:{origen}?mode=ro", uri=True, timeout=60)
    try:
        copia = sqlite3.connect(str(destino))
        try:
            fuente.backup(copia, pages=2048)
            copia.execute("PRAGMA journal_mode=DELETE")
            r = copia.execute("PRAGMA integrity_check").fetchone()[0]
            if r != "ok":
                raise RuntimeError(f"integrity_check de {origen.name}: {r}")
        finally:
            copia.close()
    finally:
        fuente.close()


def respaldar(cfg: Dict[str, Any], general: Dict[str, Any]) -> Path:
    destino = Path(expandir(cfg["destino"], general))
    destino.mkdir(parents=True, exist_ok=True)
    elegidos = seleccionar(cfg, general)
    if not elegidos:
        raise RuntimeError("no hay nada que respaldar: revisar las rutas de respaldo.fuentes")

    total = sum(p.stat().st_size for _, p, _ in elegidos)
    libre = shutil.disk_usage(destino).free
    if libre < max(2 * total, cfg.get("espacio_minimo_gb", 2) * 2**30):
        raise RuntimeError(f"espacio insuficiente en {destino}: libres {libre / 2**30:.1f} GB, "
                           f"se necesitan ~{max(2 * total, cfg['espacio_minimo_gb'] * 2**30) / 2**30:.1f} GB")

    sello = dt.datetime.now().strftime("%Y-%m-%d_%H%M")
    nombre = f"{PREFIJO}{sello}.zip"
    manifiesto: Dict[str, Any] = {"creado": dt.datetime.now().isoformat(timespec="seconds"),
                                  "equipo": platform.node(), "archivos": {}, "bases_sqlite": 0}
    with tempfile.TemporaryDirectory(prefix="respaldo_") as tmp:
        tmp = Path(tmp)
        for _, p, rel in elegidos:
            dst = tmp / rel
            if es_sqlite(p):
                copiar_sqlite(p, dst)
                manifiesto["bases_sqlite"] += 1
            else:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, dst)
            manifiesto["archivos"][rel] = {"sha256": sha256(dst), "bytes": dst.stat().st_size}
        (tmp / "MANIFIESTO.json").write_text(json.dumps(manifiesto, ensure_ascii=False, indent=1), encoding="utf-8")

        temporal = destino / (nombre + ".parcial")
        with zipfile.ZipFile(temporal, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as z:
            for p in sorted(tmp.rglob("*")):
                if p.is_file():
                    z.write(p, p.relative_to(tmp).as_posix())
    verificar(temporal)
    final = destino / nombre
    os.replace(temporal, final)
    (destino / f"{PREFIJO}{sello}.json").write_text(
        json.dumps({k: v for k, v in manifiesto.items() if k != "archivos"} |
                   {"archivos": len(manifiesto["archivos"]), "zip_bytes": final.stat().st_size},
                   ensure_ascii=False, indent=1), encoding="utf-8")
    return final


def verificar(zip_path: Path) -> Dict[str, Any]:
    with zipfile.ZipFile(zip_path) as z:
        malo = z.testzip()
        if malo:
            raise RuntimeError(f"{zip_path.name}: archivo dañado dentro del zip: {malo}")
        man = json.loads(z.read("MANIFIESTO.json"))
        nombres = set(z.namelist()) - {"MANIFIESTO.json"}
        faltan = set(man["archivos"]) - nombres
        if faltan:
            raise RuntimeError(f"{zip_path.name}: faltan {len(faltan)} archivos del manifiesto")
        for rel, info in man["archivos"].items():
            h = hashlib.sha256(z.read(rel)).hexdigest()
            if h != info["sha256"]:
                raise RuntimeError(f"{zip_path.name}: la huella de {rel} no coincide")
    return man


# ------------------------------------------------------------------- rotación
def respaldos(destino: Path) -> List[Tuple[dt.datetime, Path]]:
    out = []
    for p in destino.glob(f"{PREFIJO}*.zip"):
        try:
            out.append((dt.datetime.strptime(p.stem[len(PREFIJO):], "%Y-%m-%d_%H%M"), p))
        except ValueError:
            continue
    return sorted(out, reverse=True)


def rotar(cfg: Dict[str, Any], destino: Path) -> List[Path]:
    c = cfg["conservar"]
    lista = respaldos(destino)
    conservar = set()
    conservar |= {p for _, p in lista[: int(c.get("diarios", 7))]}
    vistos_sem, vistos_mes = [], []
    for fecha, p in lista:  # el más reciente de cada semana y de cada mes
        sem = fecha.isocalendar()[:2]
        if sem not in vistos_sem and len(vistos_sem) < int(c.get("semanales", 4)):
            vistos_sem.append(sem)
            conservar.add(p)
        mes = (fecha.year, fecha.month)
        if mes not in vistos_mes and len(vistos_mes) < int(c.get("mensuales", 12)):
            vistos_mes.append(mes)
            conservar.add(p)
    borrados = []
    for _, p in lista:
        if p not in conservar:
            p.unlink(missing_ok=True)
            p.with_suffix(".json").unlink(missing_ok=True)
            borrados.append(p)
    for p in destino.glob(f"{PREFIJO}*.zip.parcial"):  # restos de una corrida interrumpida
        p.unlink(missing_ok=True)
    return borrados


# ------------------------------------------------------------------ restaurar
def restaurar(zip_path: Path, en: Path) -> Dict[str, Any]:
    if en.exists() and any(en.iterdir()):
        raise SystemExit(f"{en} no está vacía. Restaurar siempre en una carpeta nueva y después mover a mano.")
    man = verificar(zip_path)
    en.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as z:
        z.extractall(en)
    return {"restaurado_en": str(en), "archivos": len(man["archivos"]), "creado": man["creado"],
            "nota": "Revisar el contenido y, con el Motor y el panel detenidos, copiar cada carpeta a su lugar."}


# ------------------------------------------------------------------------ main
def main() -> int:
    for flujo in (sys.stdout, sys.stderr):  # UTF-8 aunque Windows redirija la salida (ver comun.consola_utf8)
        if hasattr(flujo, "reconfigure"):
            flujo.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", help="ruta de oficina.yaml")
    ap.add_argument("--probar", action="store_true")
    ap.add_argument("--listar", action="store_true")
    ap.add_argument("--restaurar", metavar="ZIP")
    ap.add_argument("--en", metavar="CARPETA")
    a = ap.parse_args()
    general, cfg = leer_config(Path(a.config) if a.config else None)
    destino = Path(expandir(cfg["destino"], general))

    if a.listar:
        for fecha, p in respaldos(destino):
            print(f"{fecha:%Y-%m-%d %H:%M}  {p.stat().st_size / 2**20:8.1f} MB  {p.name}")
        return 0
    if a.restaurar:
        if not a.en:
            sys.exit("Falta --en CARPETA (una carpeta nueva y vacía).")
        print(json.dumps(restaurar(Path(a.restaurar), Path(a.en)), ensure_ascii=False, indent=1))
        return 0
    if a.probar:
        elegidos = seleccionar(cfg, general)
        por_fuente: Dict[str, List[int]] = {}
        for f, p, _ in elegidos:
            por_fuente.setdefault(f, [0, 0, 0])
            por_fuente[f][0] += 1
            por_fuente[f][1] += p.stat().st_size
            por_fuente[f][2] += 1 if es_sqlite(p) else 0
        for f, (n, b, s) in por_fuente.items():
            print(f"{f:<10} {n:>6} archivos  {b / 2**20:10.1f} MB  ({s} bases SQLite)")
        print(f"destino: {destino}")
        return 0

    try:
        final = respaldar(cfg, general)
        borrados = rotar(cfg, destino)
        print(f"ok: {final}  ({final.stat().st_size / 2**20:.1f} MB); rotación: {len(borrados)} borrados")
        return 0
    except Exception as e:  # noqa: BLE001
        avisar(cfg, "alta", f"El respaldo de la PC de la oficina falló: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
