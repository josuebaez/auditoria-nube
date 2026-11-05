"""El paquete de auditoría: manifiesto, referencias y PDF.

Estructura en S3 (la arma oficina/oficina.py subir):

    paquetes/<lote>/<version>/manifiesto.json
    paquetes/<lote>/<version>/referencias.tar.gz   ← árbol parcial de $FABRICA_DATA
    paquetes/<lote>/pdf/<sha256>.pdf               ← PDF por contenido

El trabajador reconstruye en disco temporal:

    <trabajo>/datos/      ← FABRICA_DATA (config, registry, meses/<periodo>/...)
    <trabajo>/entrega/    ← solo los PDF de esta tarea, con su ruta relativa
"""
from __future__ import annotations

import json
import shutil
import tarfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from .nube import Nube


class PaqueteRechazado(Exception):
    """Error permanente: no tiene caso reintentar la tarea."""


@dataclass
class Paquete:
    manifiesto: Dict[str, Any]
    raiz: Path
    datos: Path
    entrega: Path
    pdfs: Dict[str, Path]

    @property
    def periodo(self) -> str:
        return self.manifiesto.get("periodo") or "_actual"

    @property
    def lote(self) -> str:
        return self.manifiesto["lote"]

    @property
    def version(self) -> str:
        return self.manifiesto["version"]


def leer_manifiesto(nube: Nube, key: str) -> Dict[str, Any]:
    m = nube.leer_json(key)
    if m.get("cliente") != nube.cfg.cliente:
        raise PaqueteRechazado(f"el manifiesto es del cliente {m.get('cliente')!r}, no de {nube.cfg.cliente!r}")
    return m


def verificar_huella(manifiesto: Dict[str, Any], motor_dir: Path) -> None:
    propia = (motor_dir / ".huella").read_text().strip() if (motor_dir / ".huella").exists() else ""
    ajena = manifiesto.get("motor_huella", "")
    if not ajena:
        raise PaqueteRechazado("el manifiesto no trae motor_huella")
    if propia and propia != ajena:
        raise PaqueteRechazado(
            f"versión del Motor distinta: paquete {ajena} vs imagen {propia}. "
            f"Construir y publicar la imagen con el mismo Motor (worker/build_push.sh) "
            f"o subir el paquete con el Motor de la imagen.")


def _seguro(miembro: tarfile.TarInfo, destino: Path) -> bool:
    ruta = (destino / miembro.name).resolve()
    return str(ruta).startswith(str(destino.resolve())) and not miembro.issym() and not miembro.islnk()


def materializar(nube: Nube, manifiesto_key: str, archivos: List[str], dir_tarea: Path,
                 con_referencias: bool = True, con_motor: bool = False) -> Paquete:
    """`con_motor`: la tarea corre el Motor (capa 1), que debe ser la misma versión del paquete.
    La revisión con la skill no lo usa."""
    m = leer_manifiesto(nube, manifiesto_key)
    if con_motor:
        verificar_huella(m, nube.cfg.motor_dir)

    if dir_tarea.exists():
        shutil.rmtree(dir_tarea)
    datos = dir_tarea / "datos"
    entrega = dir_tarea / "entrega"
    datos.mkdir(parents=True)
    entrega.mkdir(parents=True)

    if con_referencias:
        tgz = nube.bajar(m["referencias"], dir_tarea / "referencias.tar.gz")
        with tarfile.open(tgz) as t:
            miembros = [x for x in t.getmembers() if _seguro(x, datos)]
            t.extractall(datos, members=miembros)  # noqa: S202 - filtrado arriba
        tgz.unlink()

    faltan = [a for a in archivos if a not in m["archivos"]]
    if faltan:
        raise PaqueteRechazado(f"{len(faltan)} archivo(s) no están en el manifiesto, p. ej. {faltan[0]!r}")

    pdfs: Dict[str, Path] = {}

    def _uno(nombre: str) -> None:
        destino = entrega / nombre
        nube.bajar(m["archivos"][nombre]["key"], destino)
        pdfs[nombre] = destino

    with ThreadPoolExecutor(max_workers=16) as ex:
        list(ex.map(_uno, archivos))

    return Paquete(manifiesto=m, raiz=dir_tarea, datos=datos, entrega=entrega, pdfs=pdfs)


def prefijo_resultados(m: Dict[str, Any]) -> str:
    return f"resultados/{m['lote']}/{m['version']}"


def prefijo_capa2(nube: Nube, m: Dict[str, Any], intento: Optional[str] = None) -> str:
    """Carpeta de resultados de la segunda revisión: una por intento (fecha y hora en que se
    encoló), para que repetirla no mezcle ni reenvíe lo del intento anterior, que se conserva.
    Sin intento, el vigente (capa2/vigente.json, lo escribe oficina.py encolar); sin ninguno,
    la carpeta plana de antes."""
    base = f"{prefijo_resultados(m)}/capa2"
    if intento is None:
        try:
            intento = nube.leer_json(f"{base}/vigente.json").get("intento")
        except Exception:  # noqa: BLE001
            intento = None
    return f"{base}/{intento}" if intento else base


def cargar_jsonl(p: Path) -> List[Dict[str, Any]]:
    if not p.exists():
        return []
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
