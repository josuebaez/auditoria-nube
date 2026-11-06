#!/usr/bin/env python3
"""Vigía de Drive: audita solo los PDF que se van subiendo a una carpeta sincronizada.

    python vigia.py              # una pasada (programarla cada 30 min en el Programador de tareas)
    python vigia.py --simular    # dice qué haría, sin subir ni encolar nada (no cuesta)

Estructura que espera dentro de `vigia.raiz` (Google Drive para escritorio):

    <raiz>/<carpeta del cliente>/GOBERNANZA_*.xlsx           (o dentro de cada periodo)
    <raiz>/<carpeta del cliente>/<PERIODO>/<PROVEEDOR>/*.pdf  (PERIODO: AGOSTO, SEPTIEMBRE_Q1…)
    <raiz>/<carpeta del cliente>/_LOGOS/*.png|jpg            (logos fuente; el nombre dice de quién es)

Cada periodo es un lote; cada vez que hay documentos nuevos o cambiados sube la versión siguiente
(v01, v02…), corre la primera revisión (Motor) y después la segunda (IA) y el Excel. Solo se
audita lo que cambió (lo demás se arrastra de la versión previa).

Antes de mandar un documento comprueba que:
- ya no esté cambiando (Drive puede ir a medio sincronizar): `estabilidad_minutos`;
- su folio tenga ENTREGABLE (si no, espera hasta `espera_folio_horas` y lo manda igual: el Motor
  lo marcará como folio sin ENTREGABLE);
- tenga factura en la Gobernanza. Los que no la tienen no se mandan y quedan en
  <carpeta_resultados>/<cliente>/<lote>/VIGIA_PENDIENTES.txt.

Para gastar poco, junta documentos: lanza una versión cuando hay `min_pdfs` nuevos (con 100 o más
la IA cobra la mitad) o cuando el más antiguo lleva `max_espera_horas` esperando.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional

from comun import Oficina, consola_utf8, valor
import gobernanza as GOB
import oficina as OF

AQUI = Path(__file__).resolve().parent
# motor: correr también el Motor (capa 1). Por defecto no: se audita solo con la skill.
DEFECTOS = {"estabilidad_minutos": 10, "espera_folio_horas": 24, "min_pdfs": 100, "max_espera_horas": 12,
            "motor": False}


def _ns(**k):
    base = {"json": True, "datos": None, "motor": None, "sin_assets": False, "motor_lote": None,
            "archivos": "auto", "grupo": None, "bloques": None, "con_modelo": False,
            "esperar": False, "minutos": 0, "fuente": None, "perfil": None}
    base.update(k)
    return argparse.Namespace(**base)


def nombre_lote(carpeta: str) -> str:
    """«1A QUINCENA SEPTIEMBRE 2026» → «1Q_SEP_2026»; cualquier otro nombre, en mayúsculas y sin espacios."""
    t = unicodedata.normalize("NFKD", carpeta).encode("ascii", "ignore").decode().upper()
    m = re.search(r"\b([12])\s*(?:A|ERA|RA|DA|NDA|O)?\.?\s+QUINCENA\s+(?:DE\s+)?([A-Z]{3})[A-Z]*\s+(\d{4})", t)
    if m:
        return f"{m.group(1)}Q_{m.group(2)}_{m.group(3)}"
    # «03 MARZO 2026» o «2026-06 JUNIO» → «MAR_2026» / «JUN_2026»
    mes = re.search(r"\b(ENERO|FEBRERO|MARZO|ABRIL|MAYO|JUNIO|JULIO|AGOSTO|SEPTIEMBRE|SETIEMBRE|OCTUBRE|"
                    r"NOVIEMBRE|DICIEMBRE)\b", t)
    anio = re.search(r"\b(20\d\d)\b", t)
    if mes and anio:
        return f"{mes.group(1)[:3]}_{anio.group(1)}"
    return re.sub(r"[^A-Z0-9]+", "_", t).strip("_")


def _ahora() -> float:
    return time.time()


def _gobernanza(carpeta_cliente: Path, carpeta_periodo: Path) -> Optional[Path]:
    """La del periodo si hay; si no, la más reciente del cliente."""
    for d in (carpeta_periodo, carpeta_cliente):
        xs = sorted((p for p in d.glob("*.xlsx") if p.name.upper().startswith("GOBERNANZA")
                     and not p.name.startswith("~$")), key=lambda p: p.stat().st_mtime)
        if xs:
            return xs[-1]
    return None


def seleccionar(periodo: Path, facturas: List[Dict[str, Any]], vistos: Dict[str, Dict[str, Any]],
                cfg: Dict[str, Any], ahora: float) -> Dict[str, Any]:
    """Qué PDF del periodo están listos para auditarse. `vistos` (rel → {mtime, desde}) se actualiza:
    `desde` es cuándo el vigía vio por primera vez esa versión del archivo."""
    listos, esperando, sin_factura = [], [], []
    por_factura: Dict[str, List[Path]] = {}
    destino: Dict[Path, str] = {}  # PDF → nombre con el que se audita
    actuales = set()
    for p in sorted(periodo.rglob("*.pdf")):
        rel = p.relative_to(periodo).as_posix()
        if p.name.startswith(("~", ".")) or p.parent == periodo or any(c.startswith(("_", ".")) for c in rel.split("/")[:-1]):
            continue
        actuales.add(rel)
        mt = p.stat().st_mtime
        v = vistos.get(rel)
        if not v or v.get("mtime") != mt:
            vistos[rel] = v = {"mtime": mt, "desde": ahora}
        if ahora - mt < cfg["estabilidad_minutos"] * 60:
            esperando.append((rel, "se está sincronizando o cambió hace poco"))
            continue
        f, info, motivo = GOB.ubicar(p, facturas, periodo)
        if not f:
            sin_factura.append((rel, motivo))
            continue
        nombre = GOB.nombre_canonico(f, info)
        if nombre in destino.values():
            otro = next(q for q, n in destino.items() if n == nombre).relative_to(periodo).as_posix()
            sin_factura.append((rel, f"es el mismo documento ({info['rol']}, folio {f['folio']}) que {otro}"))
            continue
        destino[p] = nombre
        por_factura.setdefault(f["uuid"], []).append(p)
    for rel in set(vistos) - actuales:
        del vistos[rel]
    for docs in por_factura.values():
        con_entregable = any(" - ENTREGABLE - " in destino[d] for d in docs)
        viejo = min(vistos[d.relative_to(periodo).as_posix()]["desde"] for d in docs)
        if con_entregable or ahora - viejo >= cfg["espera_folio_horas"] * 3600:
            listos += docs
        else:
            esperando += [(d.relative_to(periodo).as_posix(), "su folio aún no tiene ENTREGABLE") for d in docs]
    return {"listos": sorted(listos), "esperando": esperando, "sin_factura": sin_factura,
            "destino": {p: destino[p] for p in listos}}


def _copiar(sel: Dict[str, Any], destino: Path) -> None:
    """Copia de trabajo con solo lo que se va a auditar, con el nombre del Motor
    («PROVEEDOR/prov - ROL - folio - código.pdf»). La carpeta de Drive no se toca."""
    shutil.rmtree(destino, ignore_errors=True)
    for p, nombre in sel["destino"].items():
        d = destino / nombre
        d.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, d)


def _logos(carpeta_cliente: Path, facturas: List[Dict[str, Any]], assets: Path) -> Dict[str, int]:
    """Copia los logos fuente de <carpeta del cliente>/_LOGOS a assets/<proveedor_id>/marca, según
    el nombre del archivo; los que no se asocian a un proveedor de la Gobernanza van a assets/_otros
    (sirven para reconocer el logo de otra empresa en una portada, pto 18)."""
    shutil.rmtree(assets, ignore_errors=True)
    origen = carpeta_cliente / "_LOGOS"
    if not origen.is_dir():
        return {}
    emisores = {f["emisor"] for f in facturas}
    cuenta: Dict[str, int] = {}
    for p in sorted(origen.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".pdf", ".svg"):
            continue
        e = GOB.emisor_de_logo(p.name, emisores)
        pid = GOB.proveedor_id(e) if e else "_otros"
        d = assets / pid / "marca"
        d.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, d / p.name)
        cuenta[pid] = cuenta.get(pid, 0) + 1
    return cuenta


def _consolidado_listo(of: Oficina, bucket: str, lote: str, version: str) -> bool:
    r = of.c("s3").list_objects_v2(Bucket=bucket, Prefix=f"resultados/{lote}/{version}/consolidado/pendientes_ia.json")
    return r.get("KeyCount", 0) > 0


def _etapa_hecha(of: Oficina, cliente: str, lote: str, version: str, etapa: str) -> bool:
    its = of.etapas(cliente, f"{lote}#{version}#{etapa}")
    return bool(its) and valor(its[0], "total", 0) > 0 and valor(its[0], "hechas", 0) >= valor(its[0], "total", 0)


# Aviso de Windows (esquina inferior derecha), sin instalar nada: la API de notificaciones de
# Windows desde PowerShell. Los textos van por variables de entorno para no escaparlos.
_TOAST = r"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
$x = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$t = $x.GetElementsByTagName('text')
$t.Item(0).AppendChild($x.CreateTextNode($env:VIGIA_TITULO)) > $null
$t.Item(1).AppendChild($x.CreateTextNode($env:VIGIA_TEXTO)) > $null
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($x))
"""


def avisar(titulo: str, texto: str) -> None:
    if os.name != "nt":
        return
    try:
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _TOAST], timeout=20,
                       env={**os.environ, "VIGIA_TITULO": titulo, "VIGIA_TEXTO": texto},
                       capture_output=True, check=False)
    except Exception:  # noqa: BLE001  un aviso que no sale no detiene la auditoría
        pass


def abrir_alta() -> bool:
    """Abre en una ventana nueva el alta de empresas (alta.py --pendientes), si no hay ya una abierta.
    El vigía no la espera: sigue con lo demás aunque nadie conteste."""
    if os.name != "nt":
        return False
    candado = AQUI / "alta.lock"
    if candado.exists() and time.time() - candado.stat().st_mtime < 12 * 3600:
        return False
    lanzador = shutil.which("py") or str(Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/Python/Launcher/py.exe")
    try:
        subprocess.Popen([lanzador, str(AQUI / "alta.py"), "--pendientes"], cwd=str(AQUI),
                         creationflags=subprocess.CREATE_NEW_CONSOLE)
        return True
    except Exception:  # noqa: BLE001  queda el acceso directo «Dar de alta empresas»
        return False


def _a_drive(of: Oficina, cliente: str, carpeta_cliente: Path, lote: str, version: str) -> Path:
    """Copia los Excel del lote a <carpeta del cliente>/_RESULTADOS/<lote>/<VERSION>/ en Drive (el equipo
    los ve sin entrar a esta PC), junto con la lista de pendientes del vigía."""
    destino = carpeta_cliente / "_RESULTADOS" / lote / version.upper()
    destino.mkdir(parents=True, exist_ok=True)
    bucket, s3 = of.cliente(cliente)["bucket"], of.c("s3")
    r = s3.list_objects_v2(Bucket=bucket, Prefix=f"resultados/{lote}/{version}/consolidado/")
    for o in r.get("Contents", []):
        if o["Key"].endswith(".xlsx"):
            s3.download_file(bucket, o["Key"], str(destino / Path(o["Key"]).name))
    pend = of.ruta("carpeta_resultados", "./resultados") / cliente / lote / "VIGIA_PENDIENTES.txt"
    if pend.exists():
        shutil.copy2(pend, destino / pend.name)
    return destino


def _informe(of: Oficina, cliente: str, lote: str, sel: Dict[str, Any]) -> None:
    d = of.ruta("carpeta_resultados", "./resultados") / cliente / lote
    d.mkdir(parents=True, exist_ok=True)
    lineas = [f"Vigía · {dt.datetime.now():%Y-%m-%d %H:%M}", ""]
    for titulo, xs in (("SIN FACTURA EN LA GOBERNANZA (no se auditan)", sel["sin_factura"]),
                       ("EN ESPERA", sel["esperando"])):
        lineas += [f"{titulo}: {len(xs)}"] + [f"  {r}  —  {m}" for r, m in xs] + [""]
    (d / "VIGIA_PENDIENTES.txt").write_text("\n".join(lineas), encoding="utf-8")


def atender_lote(of: Oficina, cliente: str, carpeta_cliente: Path, periodo: Path, st: Dict[str, Any],
                 cfg: Dict[str, Any], simular: bool, log, perfil: Optional[str] = None, lote: str = "") -> None:
    """Avanza un lote un paso. `perfil`: catálogo del cliente en el vigía (p. ej. general-con-capturas).
    `lote`: nombre del lote si no es el del periodo (las empresas provisionales le anteponen la suya)."""
    lote = lote or nombre_lote(periodo.name)
    cli = of.cliente(cliente)
    version = st.get("version")
    log_general = log

    def log(msg: str) -> None:  # además de la bitácora, lo último queda en el estado (lo muestra monitor.py)
        st["ultima"] = {"msg": msg, "hora": dt.datetime.now().isoformat(timespec="seconds")}
        log_general(msg)

    # 1) Una versión en curso: avanzarla (no se abre otra hasta que tenga su Excel).
    if st.get("fase") == "capa1":
        if st.get("tareas_capa1") and not _etapa_hecha(of, cliente, lote, version, "capa1"):
            log(f"{lote}/{version}: primera revisión en curso")
            return
        if simular:
            log(f"{lote}/{version}: encolaría la segunda revisión (IA)")
            return
        r = OF.cmd_encolar(of, _ns(cliente=cliente, lote=lote, version=version, capa="2", perfil=perfil))
        if not r.get("encoladas"):  # nada que mandar a la IA: el Excel sale directo de consolidar
            OF.cmd_encolar(of, _ns(cliente=cliente, lote=lote, version=version, capa="consolidar", perfil=perfil))
        log(f"{lote}/{version}: primera revisión lista → segunda revisión encolada ({r.get('pdfs', 0)} PDF)")
        st["fase"] = "capa2"
        return
    if st.get("fase") == "capa2":
        if not _consolidado_listo(of, cli["bucket"], lote, version):
            log(f"{lote}/{version}: segunda revisión / Excel en curso")
            return
        st["fase"] = "listo"
        donde = ""
        if not simular:
            try:
                donde = f" → {_a_drive(of, cliente, carpeta_cliente, lote, version)}"
            except Exception as e:  # noqa: BLE001  el Excel sigue en la carpeta de resultados de la PC
                donde = f" (no se pudo copiar a Drive: {e})"
            avisar(f"Auditoría lista: {lote} {version.upper()}", f"{carpeta_cliente.name}. Excel en Drive: {carpeta_cliente.name}/_RESULTADOS/{lote}")
        log(f"{lote}/{version}: Excel listo{donde}")

    # 2) Sin versión en curso: ¿hay algo nuevo que valga la pena mandar?
    gob = _gobernanza(carpeta_cliente, periodo)
    if not gob:
        log(f"{lote}: falta la Gobernanza (GOBERNANZA_*.xlsx en {carpeta_cliente.name} o en {periodo.name})")
        return
    try:
        facturas = GOB.leer_gobernanza(gob)
    except GOB.GobernanzaInvalida as e:
        log(f"{lote}: {e}")
        return
    ahora = _ahora()
    sel = seleccionar(periodo, facturas, st.setdefault("vistos", {}), cfg, ahora)
    _informe(of, cliente, lote, sel)
    subidos = st.get("subidos", {})
    nuevos = [p for p in sel["listos"]
              if subidos.get(p.relative_to(periodo).as_posix()) != st["vistos"][p.relative_to(periodo).as_posix()]["mtime"]]
    st["conteo"] = {"listos": len(sel["listos"]), "nuevos": len(nuevos), "esperando": len(sel["esperando"]),
                    "sin_factura": len(sel["sin_factura"]), "periodo": periodo.name}
    if not nuevos:
        log(f"{lote}: sin cambios ({len(sel['listos'])} listos, {len(sel['esperando'])} en espera, "
            f"{len(sel['sin_factura'])} sin factura)")
        return
    espera_h = (ahora - min(st["vistos"][p.relative_to(periodo).as_posix()]["desde"] for p in nuevos)) / 3600
    if len(nuevos) < cfg["min_pdfs"] and espera_h < cfg["max_espera_horas"]:
        log(f"{lote}: {len(nuevos)} PDF nuevos; se juntan hasta {cfg['min_pdfs']} o "
            f"{cfg['max_espera_horas']} h (llevan {espera_h:.1f} h)")
        return

    siguiente = f"v{int((version or 'v00').lstrip('v')) + 1:02d}"
    log(f"{lote}/{siguiente}: {len(nuevos)} PDF nuevos o cambiados de {len(sel['listos'])} listos "
        f"(Gobernanza: {gob.name})")
    if simular:
        return
    trabajo = of.ruta("vigia_trabajo", str(AQUI / "vigia_trabajo")) / cliente / lote
    _copiar(sel, trabajo / "pdfs")
    n_plan, _, sin = GOB.armar_datos((trabajo / "pdfs").rglob("*.pdf"), facturas, trabajo / "datos", lote, log)
    if sin:  # no debería pasar: seleccionar() ya los dejó fuera
        log(f"{lote}: {len(sin)} PDF sin factura al armar el plan: {sin[:3]}")
    logos = _logos(carpeta_cliente, facturas, trabajo / "datos" / "assets")
    if logos:
        sin_logo = sorted({GOB.proveedor_id(f["emisor"]) for f in facturas} - set(logos))
        log(f"{lote}: logos de {len([k for k in logos if k != '_otros'])} proveedores"
            + (f"; sin logo: {', '.join(sin_logo)}" if sin_logo else ""))
    r = OF.cmd_subir(of, _ns(cliente=cliente, lote=lote, version=siguiente, pdfs=str(trabajo / "pdfs"),
                             periodo=lote, datos=str(trabajo / "datos"), version_previa=version))
    log(f"{lote}/{siguiente}: subidos {r['subidos']} PDF ({r['archivos']} en la versión, {n_plan} en el plan)")
    subidos = {p.relative_to(periodo).as_posix(): st["vistos"][p.relative_to(periodo).as_posix()]["mtime"]
               for p in sel["listos"]}
    avisar(f"Auditando {lote} {siguiente.upper()}", f"{carpeta_cliente.name}: {len(nuevos)} PDF nuevos o cambiados")
    if cfg.get("motor"):
        r = OF.cmd_encolar(of, _ns(cliente=cliente, lote=lote, version=siguiente, capa="1", perfil=perfil))
        log(f"{lote}/{siguiente}: primera revisión (Motor) encolada ({r.get('pdfs', 0)} PDF)")
        # Sin tareas (p. ej. se volvió a guardar un PDF sin cambiar su contenido): pasa directo a la IA.
        st.update(version=siguiente, fase="capa1", tareas_capa1=r.get("encoladas", 0), subidos=subidos)
        return
    # Solo la skill: QA determinista y Claude, sin el Motor.
    r = OF.cmd_encolar(of, _ns(cliente=cliente, lote=lote, version=siguiente, capa="2", perfil=perfil))
    if not r.get("encoladas"):  # nada que mandar a la IA: el Excel sale directo de consolidar
        OF.cmd_encolar(of, _ns(cliente=cliente, lote=lote, version=siguiente, capa="consolidar", perfil=perfil))
    log(f"{lote}/{siguiente}: revisión con la skill encolada ({r.get('pdfs', 0)} PDF)")
    st.update(version=siguiente, fase="capa2", subidos=subidos)


def main() -> None:
    consola_utf8()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--simular", action="store_true", help="solo decir qué haría; no sube ni encola")
    a = ap.parse_args()

    of = Oficina()
    vcfg = of.cfg.get("vigia") or sys.exit("Falta la sección «vigia» en oficina.yaml")
    cfg = {**DEFECTOS, **{k: vcfg[k] for k in DEFECTOS if k in vcfg}}
    raiz = Path(os.path.expandvars(str(vcfg["raiz"])))
    if not raiz.is_dir():
        sys.exit(f"No encuentro la carpeta de Drive {raiz} (¿está abierto Google Drive para escritorio?)")

    ruta_estado = of.ruta("vigia_estado", str(AQUI / "vigia_estado.json"))
    candado = ruta_estado.with_suffix(".lock")
    if candado.exists() and time.time() - candado.stat().st_mtime < 3 * 3600:
        print("Otra pasada del vigía sigue corriendo; se omite esta.")
        return
    candado.write_text(str(os.getpid()))
    bitacora = ruta_estado.with_name("vigia.log")

    def log(msg: str) -> None:
        linea = f"{dt.datetime.now():%Y-%m-%d %H:%M} {'[simulación] ' if a.simular else ''}{msg}"
        print(linea, flush=True)
        if not a.simular:
            with bitacora.open("a", encoding="utf-8") as f:
                f.write(linea + "\n")

    try:
        estado = json.loads(ruta_estado.read_text(encoding="utf-8")) if ruta_estado.exists() else {}
        if not a.simular:
            try:
                OF.cmd_resultados(of, _ns())  # baja los Excel y resultados que hayan llegado
            except PermissionError as e:  # un Excel abierto no debe detener la auditoría de lo demás
                log(f"no se pudo bajar un resultado (¿Excel abierto?): {e.filename or e}; se reintenta en la siguiente pasada")
        clientes = vcfg.get("clientes") or {}
        por_carpeta = {c["carpeta"]: (k, c) for k, c in clientes.items()}
        # Empresa provisional: audita las carpetas de empresas que aún no están dadas de alta.
        prov = vcfg.get("provisional") or {}
        prov_cli = prov.get("cliente") if prov.get("cliente") in of.infra["clientes"] else None
        registro = estado.setdefault("_provisionales", {})  # carpeta → {desde, lotes, alta, preguntado}
        hoy = dt.datetime.now().isoformat(timespec="seconds")

        # Primero las empresas dadas de alta (en el orden de oficina.yaml), después las nuevas.
        # Las carpetas que empiezan con «_» o «.» no son empresas ni periodos (p. ej. _RESULTADOS).
        visibles = {d.name for d in raiz.iterdir() if d.is_dir() and not d.name.startswith(("_", "."))}
        orden = [c["carpeta"] for c in clientes.values()] + sorted(visibles - set(por_carpeta))
        sin_alta = []
        for nombre in orden:
            carpeta = raiz / nombre
            if not carpeta.is_dir():
                log(f"{por_carpeta[nombre][0]}: no existe {carpeta}")
                continue
            reg = registro.get(nombre)
            if nombre not in por_carpeta:
                if not prov_cli:
                    sin_alta.append(nombre)
                    continue
                if reg is None:  # empresa nueva: se audita ya como provisional y se pide su alta
                    reg = registro[nombre] = {"desde": hoy, "lotes": [], "alta": "pendiente", "preguntado": False}
                    log(f"empresa nueva «{nombre}»: se audita como provisional ({prov_cli}); pendiente de alta oficial")
                    if not a.simular:
                        avisar(f"Empresa nueva: {nombre}", "Se audita como provisional. Se abrirá la ventana para darla de alta.")
            prefijo = re.sub(r"[^A-Z0-9]+", "_", unicodedata.normalize("NFKD", nombre).encode("ascii", "ignore")
                             .decode().upper()).strip("_") + "_"
            for periodo in sorted(d for d in carpeta.iterdir() if d.is_dir() and not d.name.startswith(("_", "."))):
                lote_prov = prefijo + nombre_lote(periodo.name)
                # Un periodo que empezó como provisional se queda ahí aunque la empresa ya tenga alta:
                # su historial de versiones vive en ese espacio (cambiarlo obligaría a pagar todo de nuevo).
                if nombre in por_carpeta and not (reg and lote_prov in reg["lotes"]):
                    cliente, c = por_carpeta[nombre]
                    lote, perfil = nombre_lote(periodo.name), c.get("perfil")
                elif prov_cli:
                    cliente, lote, perfil = prov_cli, lote_prov, prov.get("perfil")
                    if lote not in reg["lotes"]:
                        reg["lotes"].append(lote)
                else:
                    continue
                st = estado.setdefault(cliente, {}).setdefault(lote, {})
                try:
                    atender_lote(of, cliente, carpeta, periodo, st, cfg, a.simular, log, perfil, lote)
                except Exception as e:  # noqa: BLE001  un lote con problema no detiene a los demás
                    log(f"{cliente}/{periodo.name}: ERROR {type(e).__name__}: {e}")
                    st["ultima"] = {"msg": f"ERROR {type(e).__name__}: {e}", "hora": dt.datetime.now().isoformat(timespec="seconds")}
                    if not a.simular:
                        avisar(f"Vigía: error en {periodo.name}", f"{type(e).__name__}: {str(e)[:120]}")
                if not a.simular:  # después de cada lote: si algo falla luego, no se repite lo ya hecho
                    ruta_estado.write_text(json.dumps(estado, ensure_ascii=False, indent=1), encoding="utf-8")

        # Sin empresa provisional configurada, las carpetas nuevas no se auditan: solo se avisa una vez.
        previas = estado.get("_sin_alta", {})
        estado["_sin_alta"] = {n: previas.get(n, hoy) for n in sin_alta}
        for n in sin_alta:
            if n not in previas:
                log(f"carpeta «{n}» sin dar de alta: no se audita hasta agregar la empresa (terraform.tfvars y oficina.yaml)")
                if not a.simular:
                    avisar(f"Empresa sin dar de alta: {n}", "Sus documentos no se auditarán hasta darla de alta.")
        # Ventana para dar de alta a las empresas nuevas (una sola vez por empresa).
        nuevas = [n for n, r in registro.items() if r.get("alta") == "pendiente" and not r.get("preguntado")]
        if nuevas and not a.simular and abrir_alta():
            for n in nuevas:
                registro[n]["preguntado"] = True
        if not a.simular:
            ruta_estado.write_text(json.dumps(estado, ensure_ascii=False, indent=1), encoding="utf-8")
    finally:
        candado.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
