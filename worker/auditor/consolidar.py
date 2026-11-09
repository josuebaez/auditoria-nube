"""Consolidación: QA determinista de la skill + capa 2 → Excel oficial de auditoría.

El Motor (capa 1) ya no entra salvo que el perfil diga `usar_motor: true`: sus reglas son las
de fabricar los documentos, no las de la skill de auditoría, y daban falsos positivos.

Formato acordado (ajustes vigentes al 9-oct-2026):
  HALLAZGOS   una fila por archivo con hallazgo. A–D fijas (CLIENTE INICIAL,
              CLIENTE FINAL, FOLIO, NOMBRE DEL ARCHIVO) y, por grupo (VISUALES,
              CRUCE DE INFORMACIÓN, ARITMÉTICA, REDACCIÓN, OTROS), tres columnas:
              DETALLE | ACCIÓN CORRECTIVA | IMAGEN. Los masivos también van en
              la fila de su archivo, en rojo con [MASIVO], y la fila en azul claro.
  IMÁGENES    hallazgos del pto 20 (no aparecen en HALLAZGOS).
  MASIVOS     un renglón por (proveedor + punto + defecto) en 4 o más archivos.
  FOLIOS      todos los folios, criterio BIENES/SERVICIOS/MIXTO y conteo.
  CONTROL DE FALSOS POSITIVOS   descartes con su motivo y puntos limpios.
  COMPARATIVO desde la versión 2: CORREGIDO / PERSISTE / NUEVO / REUBICADO.

El libro no lleva fórmulas y no debe pasar por LibreOffice (borra el rojo).
"""
from __future__ import annotations

import collections
import csv
import datetime as dt
import gzip
import io
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    import pymupdf as fitz
except ImportError:  # pragma: no cover
    import fitz
from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont
from openpyxl.drawing.image import Image as XLImage
from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, OneCellAnchor
from openpyxl.drawing.xdr import XDRPositiveSize2D
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.utils.units import pixels_to_EMU

from . import extraccion as EX
from . import forma as FO
from . import fuentes as FU
from . import imagenes as IM
from .perfil import P
from .nube import Nube
from .paquete import cargar_jsonl, leer_manifiesto, materializar, prefijo_capa2, prefijo_resultados
from .referencias import Referencias

try:  # acciones y nombres del Motor para los hallazgos de la capa 1
    from fabrica.qa.auditoria.base import ACCION as ACCION_MOTOR, PUNTO_NOMBRE as NOMBRE_MOTOR
except Exception:  # noqa: BLE001
    ACCION_MOTOR, NOMBRE_MOTOR = {}, {}

MAX_IMAGENES = 600
RECUADRO = (220, 0, 0)  # rojo con que se señala la cita en la captura
AZUL = PatternFill("solid", fgColor="DDEBF7")
ENCABEZADO = PatternFill("solid", fgColor="1F3864")
ROJO = InlineFont(color="FFC00000", b=True)
NEGRO = InlineFont(color="FF000000")
DELGADO = Side(style="thin", color="BFBFBF")
BORDE = Border(left=DELGADO, right=DELGADO, top=DELGADO, bottom=DELGADO)
ANCHO_IMG_PX = 230
ALTO_MAX_FILA_PT = 409


# --------------------------------------------------------------- utilidades
def _clave_defecto(h: Dict[str, Any]) -> str:
    base = h.get("defecto") or h.get("regla") or P().puntos.get(h["punto"], {}).get("nombre", "")
    base = re.sub(r"[«»\"'“”]|\d+", " ", str(base).lower())
    return " ".join(EX.clave_busqueda(base).split()[:8])


def _pag(h: Dict[str, Any]) -> str:
    p = h.get("pagina")
    return "(documento)" if p in (None, "", "documento", "expediente") else f"(pág. {p})"


def _texto_detalle(h: Dict[str, Any]) -> str:
    nombre = P().puntos.get(h["punto"], {}).get("nombre", "")
    cita = str(h.get("cita") or "").strip()
    desc = str(h.get("detectado") or "").strip()
    if cita and cita not in desc:
        desc = f"{desc} «{cita[:200]}»"
    return f"[Pto. {h['punto']} · {nombre}] {_pag(h)} {desc}".strip()


def _normalizar_capa1(h: Dict[str, Any], nombres: Dict[str, str]) -> Optional[Dict[str, Any]]:
    punto_motor = int(h.get("punto", 0))
    if punto_motor in P().omitir_capa1:
        return None
    punto = P().equivalencias_motor.get(punto_motor, punto_motor)
    archivo = nombres.get(Path(str(h.get("archivo", ""))).name, h.get("archivo", ""))
    return {
        "origen": "capa1", "punto": punto, "punto_motor": punto_motor, "archivo": archivo,
        "pagina": h.get("pagina"), "defecto": h.get("regla") or NOMBRE_MOTOR.get(punto_motor, ""),
        "cita": (h.get("extra") or {}).get("cita", ""), "detectado": h.get("detectado", ""),
        "contraste": h.get("contraste", ""), "porque": h.get("porque", ""),
        "accion": ACCION_MOTOR.get(punto_motor, ""), "folio": h.get("folio", ""),
    }


def _limpiar_libro(wb) -> None:
    """Quita los caracteres de control que traen algunos PDF (y las citas tomadas de ellos):
    Excel no los admite y el libro no se podría guardar."""
    for ws in wb.worksheets:
        for fila in ws.iter_rows():
            for c in fila:
                v = c.value
                if isinstance(v, str) and ILLEGAL_CHARACTERS_RE.search(v):
                    c.value = ILLEGAL_CHARACTERS_RE.sub("", v)
                elif isinstance(v, CellRichText):
                    for b in v:
                        if isinstance(b, TextBlock) and ILLEGAL_CHARACTERS_RE.search(b.text):
                            b.text = ILLEGAL_CHARACTERS_RE.sub("", b.text)
                    if any(isinstance(b, str) and ILLEGAL_CHARACTERS_RE.search(b) for b in v):
                        c.value = CellRichText(*[ILLEGAL_CHARACTERS_RE.sub("", b) if isinstance(b, str) else b
                                                 for b in v])


def _dedupe(hs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Un mismo defecto en la misma página cuenta una vez, aunque lo detecten la regla,
    el Motor y el modelo con citas de distinto largo (una contiene a la otra)."""
    vistos: Dict[Tuple, List[str]] = collections.defaultdict(list)
    out = []
    for h in hs:
        k = (h["archivo"], h["punto"], str(h.get("pagina")))
        c = EX.clave_busqueda(str(h.get("cita") or h.get("detectado") or ""))[:120]
        if any(c == v or (c and v and (c in v or v in c)) for v in vistos[k]):
            continue
        vistos[k].append(c)
        out.append(h)
    return out


def _leer_prefijo(nube: Nube, prefijo: str, sufijo: str = ".jsonl") -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for o in nube.listar(prefijo):
        if o["Key"].endswith(sufijo):
            cuerpo = nube.s3.get_object(Bucket=nube.cfg.bucket, Key=o["Key"])["Body"].read().decode("utf-8")
            out += [json.loads(x) for x in cuerpo.splitlines() if x.strip()]
    return out


def _manifiesto_de(nube: Nube, lote: str, version: str) -> Optional[Dict[str, Any]]:
    """La copia en resultados/ dura lo que los resultados; la de paquetes/ se borra a los 14 días."""
    for key in (f"resultados/{lote}/{version}/manifiesto.json", f"paquetes/{lote}/{version}/manifiesto.json"):
        try:
            return nube.leer_json(key)
        except Exception:  # noqa: BLE001
            continue
    return None


def _cadena(nube: Nube, m: Dict[str, Any]):
    """Versiones del lote de la actual hacia atrás, con su manifiesto. Quien la recorre, después
    de cada versión, descarta los documentos que cambiaron en ella: lo anterior ya no les aplica."""
    version, man = m["version"], m
    while version and man:
        yield version, man
        if man.get("cambiados") is None:
            return  # sin versión previa con el mismo contenido
        version = man.get("version_previa")
        man = _manifiesto_de(nube, m["lote"], version) if version else None


def capa1_vigente(nube: Nube, m: Dict[str, Any], nombres: Dict[str, str]) -> List[Dict[str, Any]]:
    """Hallazgos crudos del Motor vigentes para cada documento de esta versión.

    El Motor solo revisa lo que cambió. Para lo demás se toma su resultado de la versión más
    reciente en que sí se revisó, siempre que el documento no haya cambiado desde entonces: así lo
    que no se corrigió se mantiene (PERSISTE) y lo corregido desaparece (CORREGIDO).
    """
    faltan = set(m["archivos"])
    crudos: List[Dict[str, Any]] = []
    for version, man in _cadena(nube, m):
        pref = f"resultados/{m['lote']}/{version}/capa1/"
        auditados: set = set()
        for o in nube.listar(f"{pref}archivos/"):
            auditados.update(nube.leer_json(o["Key"]))
        if not auditados and any(o["Key"].endswith(".jsonl") for o in nube.listar(pref)):
            # Resultados anteriores a este registro: el Motor revisó lo cambiado (o todo).
            auditados = set(man["cambiados"]) if man.get("cambiados") is not None else set(man["archivos"])
        tomar = faltan & auditados
        if tomar:
            crudos += [h for h in _leer_prefijo(nube, pref) if "punto" in h
                       and nombres.get(Path(str(h.get("archivo", ""))).name, h.get("archivo")) in tomar]
        faltan -= tomar | set(man.get("cambiados") or [])
        if not faltan:
            break
    return crudos


def _vigente(nube: Nube, m: Dict[str, Any], carpeta: str) -> Dict[str, Any]:
    """Lo que la segunda revisión guardó por documento en capa2/<carpeta>/: el de esta versión o,
    si el documento no cambió, el de la versión más reciente que lo tenga (en esta versión puede
    haberse preparado solo lo que cambió)."""
    faltan = set(m["archivos"])
    out: Dict[str, Any] = {}
    for version, man in _cadena(nube, m):
        c2 = prefijo_capa2(nube, {"lote": m["lote"], "version": version})
        for o in nube.listar(f"{c2}/{carpeta}/"):
            for a, datos in nube.leer_json(o["Key"]).items():
                if a in faltan:
                    out[a] = datos
        faltan -= set(out) | set(man.get("cambiados") or [])
        if not faltan:
            break
    return out


def imagenes_vigentes(nube: Nube, m: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
    """Inventario de imágenes de cada documento, para comparar contra todo el lote."""
    return _vigente(nube, m, "imagenes")


def logos_del_motor(hs: List[Dict[str, Any]], inv: Dict[str, List[Dict[str, Any]]]
                    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """El Motor (pto 20) marca como repetida toda imagen igual entre folios, incluido el logotipo
    de la portada y de encabezados y pies. Esas no cuentan: si en la página no quedó ninguna imagen
    en el inventario (que ya excluye portada, encabezado/pie y lo diminuto), el hallazgo se descarta."""
    quedan, fuera = [], []
    for h in hs:
        if (h.get("origen") == "capa1" and str(h.get("punto")) == "20" and h.get("archivo") in inv
                and "imagen idéntica" in str(h.get("detectado", ""))
                and not any(str(i["pagina"]) == str(h.get("pagina")) for i in inv[h["archivo"]])):
            fuera.append({"origen": "capa1", "archivo": h["archivo"], "punto": h["punto"],
                          "candidato": h["detectado"],
                          "motivo": "Logotipo de portada, encabezado o pie: se permite repetido."})
        else:
            quedan.append(h)
    return quedan, fuera


def bitacora_visualizaciones(m: Dict[str, Any], bit: Dict[str, Dict[str, Any]], pendientes: List[str],
                             tope: int) -> List[Dict[str, Any]]:
    """BITACORA_VISUALIZACIONES.json: una entrada por documento con las páginas con imagen o
    diagrama (las de revisión visual obligatoria) y si se revisaron como imagen (generada) o por qué no."""
    out = []
    for a in sorted(m["archivos"]):
        b, e = bit.get(a), {"archivo": a}
        if a in pendientes:
            e.update(generada=False, motivo="La IA no alcanzó a analizar el documento; se revisará en la siguiente versión.")
        elif b is None:
            e.update(generada=False, motivo="El documento no pasó por la segunda revisión.")
        elif b.get("ilegible"):
            e.update(generada=False, motivo="PDF ilegible (pto 16).")
        elif b.get("copia_de"):
            e.update(generada=True, motivo=f"Copia exacta de «{b['copia_de']}»: se usó su revisión.")
        else:
            paginas = []
            for p in b.get("visuales", []):
                if p in b.get("enviadas", []):
                    paginas.append({"pagina": p, "generada": True, "motivo": "Revisada como imagen."})
                elif p in b.get("ya_revisadas", []):
                    paginas.append({"pagina": p, "generada": True,
                                    "motivo": "Sin cambios: revisada como imagen en una versión anterior."})
                else:
                    paginas.append({"pagina": p, "generada": False,
                                    "motivo": f"No revisada: tope de {tope} páginas con imagen por documento."})
            e.update(generada=all(x["generada"] for x in paginas), paginas=paginas,
                     motivo="" if paginas else "Sin páginas con imagen o diagrama.")
        out.append(e)
    return out


# ---------------------------------------------------- QA determinista de la skill
def _documento(nube: Nube, m: Dict[str, Any], sha: str) -> Optional[EX.Documento]:
    """Texto que guardó la segunda revisión, de esta versión o de la previa."""
    for version in filter(None, (m["version"], m.get("version_previa"))):
        try:
            raw = nube.s3.get_object(Bucket=nube.cfg.bucket,
                                     Key=f"bedrock/textos/{m['lote']}/{version}/{sha}.json.gz")["Body"].read()
            return EX.Documento.desde_dict(json.loads(gzip.decompress(raw)))
        except Exception:  # noqa: BLE001
            continue
    return None


def forma_vigente(nube: Nube, m: Dict[str, Any], archivos_ia: set,
                  fichas: Dict[str, Dict[str, str]], fuentes: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """Revisión de la skill sin modelo: forma, aritmética y cruces exactos contra la Gobernanza,
    los demás clientes del lote y la Gobernanza espejo. Por documento solo lo que se revisó en esta
    versión (lo demás llega con arrastrar); el punto 14 (folio sin ENTREGABLE) siempre sobre todo el lote."""
    out: List[Dict[str, Any]] = []
    cache: Dict[str, Optional[EX.Documento]] = {}
    otros = [{"cliente": f.get("cliente_final", ""), "rfc": f.get("rfc_receptor", "")} for f in fichas.values()]
    espejo = next((f for f in (fuentes or {}).values() if f.hay_datos and f.nombre == "espejo_conceptos"), None)
    for a in sorted(archivos_ia & set(m["archivos"])):
        sha = m["archivos"][a]["sha256"]
        if sha not in cache:
            cache[sha] = _documento(nube, m, sha)
        if cache[sha] is not None:
            ficha = fichas.get(a, {})
            contexto = {"otros": otros,
                        "espejo": espejo.ficha(ficha.get("folio", ""), ficha.get("uuid", "")) if espejo else None}
            out += FO.revisar(cache[sha], a, ficha, contexto)
    out += FO.folios_sin_entregable(m["archivos"], fichas,
                                    {n: i.get("proveedor", "") for n, i in m["archivos"].items()})
    return out


# ------------------------------------------------------------------ punto 33
def _repetidos(nube: Nube, m: Dict[str, Any], archivos: Dict[str, Dict[str, Any]],
               folio_de: Dict[str, str]) -> List[Dict[str, Any]]:
    umbral = float(P().get("similitud_repetido", 0.9))
    textos: Dict[str, set] = {}
    for nombre, info in archivos.items():
        doc = _documento(nube, m, info["sha256"])
        if doc is not None:
            textos[nombre] = EX.shingles(" ".join(p.texto for p in doc.paginas))
    por_prov: Dict[str, List[str]] = collections.defaultdict(list)
    for n in textos:
        por_prov[archivos[n].get("proveedor", "")].append(n)
    out = []
    for prov, nombres in por_prov.items():
        nombres.sort()
        for i, a in enumerate(nombres):
            for b in nombres[i + 1:]:
                if folio_de.get(a) and folio_de.get(a) == folio_de.get(b):
                    continue
                sim = EX.jaccard(textos[a], textos[b])
                if sim >= umbral:
                    out.append({
                        "origen": "regla", "punto": 33, "archivo": b, "pagina": "documento",
                        "defecto": "informe repetido entre folios", "cita": "",
                        "detectado": f"El contenido coincide en {sim:.0%} con «{a}» (folio {folio_de.get(a, '?')}).",
                        "contraste": f"Texto completo de «{a}», del mismo proveedor.",
                        "porque": "El mismo informe reutilizado en otro folio no sustenta la operación propia.",
                        "accion": f"Reescribir el documento con los datos propios del folio {folio_de.get(b, '')}; "
                                  f"no reutilizar el texto de «{a}».",
                    })
    return out


# ------------------------------------------------------------------ imágenes
def _palabra(t: str) -> str:
    return re.sub(r"[^\w$.,/%-]", "", t.lower()).strip(".,")


def _renglon(pg, palabras: List[str]) -> List[Any]:
    """Cita armada con varias celdas de una tabla («3 CAJAS 40 30.00 $1,200.00»): en el PDF cada
    celda es un texto aparte. Se toma el renglón de la página que tiene casi todas sus palabras (todas
    si la cita es corta: «CONCEPTO FOLIO 120» no debe caer en el pie «Folio 120»)."""
    buscadas = [p for p in (_palabra(x) for x in palabras) if p]
    if len(buscadas) < 2:
        return []
    renglones: Dict[int, List[Any]] = collections.defaultdict(list)
    for w in pg.get_text("words"):
        renglones[round((w[1] + w[3]) / 2 / 3)].append(w)
    mejor, cuantas = None, 0
    for ws in renglones.values():
        quedan = list(buscadas)
        usadas = []
        for w in ws:
            p = _palabra(w[4])
            if p in quedan:
                quedan.remove(p)
                usadas.append(w)
        if len(usadas) > cuantas:
            mejor, cuantas = usadas, len(usadas)
    minimo = len(buscadas) if len(buscadas) <= 4 else 0.8 * len(buscadas)
    if not mejor or cuantas < minimo:
        return []
    caja = fitz.Rect(mejor[0][:4])
    for w in mejor[1:]:
        caja |= fitz.Rect(w[:4])
    return [caja]


def ubicar_cita(pg, cita: str) -> List[Any]:
    """Dónde está la cita en la página, un rectángulo por renglón ([] si no se encuentra): completa;
    si es un renglón de tabla, sus celdas; si no aparece seguida (la IA omitió o cambió alguna
    palabra), los tramos de seis palabras que sí están, solo mientras sigan uno tras otro: un tramo
    que aparece en otra zona de la página no es esta cita. Mejor sin recuadro que en otro lugar."""
    palabras = " ".join(str(cita or "").split()).split()
    if not palabras:
        return []
    hits = pg.search_for(" ".join(palabras))
    if hits:
        return hits
    hits = _renglon(pg, palabras)
    if hits:
        return hits
    seguidos: List[Any] = []
    for t in (" ".join(palabras[i:i + 6]) for i in range(0, len(palabras), 6)):
        candidatos = pg.search_for(t) if len(t) > 8 else []
        r = next((x for x in candidatos if not seguidos or -2 <= x.y0 - seguidos[-1].y0 <= 30), None)
        if r is not None:
            seguidos.append(r)
    return seguidos


def _recuadros(pix, rects: List[Any], zoom: float) -> None:
    """Dibuja el recuadro sobre la imagen ya generada (nunca sobre el PDF: la página sigue abierta para
    las demás capturas y el recuadro aparecería en ellas)."""
    for r in rects:
        x0, y0 = int(r.x0 * zoom) - 3, int(r.y0 * zoom) - 3
        x1, y1 = int(r.x1 * zoom) + 3, int(r.y1 * zoom) + 3
        for linea in (fitz.IRect(x0, y0, x1, y0 + 2), fitz.IRect(x0, y1 - 2, x1, y1),
                      fitz.IRect(x0, y0, x0 + 2, y1), fitz.IRect(x1 - 2, y0, x1, y1)):
            linea &= pix.irect
            if not linea.is_empty:
                pix.set_rect(linea, RECUADRO)


class Capturas:
    def __init__(self, nube: Nube, m: Dict[str, Any], dir_tmp: Path):
        self.nube, self.m, self.dir = nube, m, dir_tmp / "pdf"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.total = 0
        self._docs: Dict[str, Any] = {}

    def _doc(self, archivo: str):
        if archivo in self._docs:
            return self._docs[archivo]
        info = self.m["archivos"].get(archivo)
        doc = None
        if info:
            try:
                p = self.dir / f"{info['sha256']}.pdf"
                if not p.exists():  # copias exactas (mismo contenido) comparten el archivo
                    self.nube.bajar(info["key"], p)
                doc = fitz.open(str(p))
            except Exception:  # noqa: BLE001
                doc = None
        self._docs[archivo] = doc
        return doc

    def de(self, h: Dict[str, Any]) -> Optional[bytes]:
        if self.total >= MAX_IMAGENES or not isinstance(h.get("pagina"), int):
            return None
        doc = self._doc(h["archivo"])
        if doc is None or not (1 <= h["pagina"] <= len(doc)):
            return None
        pg = doc[h["pagina"] - 1]
        r = pg.rect
        clip = r
        hits: List[Any] = []
        cita = str(h.get("cita") or "").strip()
        if h.get("bbox"):  # imagen o firma ubicada: se recorta esa zona
            clip = (fitz.Rect(h["bbox"]) + (-12, -12, 12, 12)) & r
        elif cita:
            try:
                hits = ubicar_cita(pg, cita)
            except Exception:  # noqa: BLE001 - sin recuadro, la captura sale como antes
                hits = []
            if hits:
                y0 = max(r.y0, min(x.y0 for x in hits) - 40)
                y1 = min(r.y1, max(x.y1 for x in hits) + 40)
                clip = fitz.Rect(r.x0, y0, r.x1, y1)
        try:
            dpi = 90 if clip != r else 50
            pix = pg.get_pixmap(dpi=dpi, clip=clip)
            if hits:
                try:
                    _recuadros(pix, hits, dpi / 72)
                except Exception:  # noqa: BLE001
                    pix = pg.get_pixmap(dpi=dpi, clip=clip)
            self.total += 1
            return pix.tobytes("jpeg", jpg_quality=60)
        except Exception:  # noqa: BLE001
            return None

    def recorte(self, archivo: str, pagina: int, bbox: List[float]) -> Optional[bytes]:
        """Miniatura de una imagen o firma (Excel de revisión); no cuenta para el tope del Excel oficial."""
        doc = self._doc(archivo)
        if doc is None or not (1 <= pagina <= len(doc)):
            return None
        pg = doc[pagina - 1]
        try:
            return pg.get_pixmap(dpi=72, clip=(fitz.Rect(bbox) + (-6, -6, 6, 6)) & pg.rect).tobytes("jpeg", jpg_quality=60)
        except Exception:  # noqa: BLE001
            return None

    def cerrar(self) -> None:
        for d in self._docs.values():
            if d is not None:
                d.close()


def _anclar(ws, jpgs: List[bytes], fila: int, col: int) -> float:
    """Apila las imágenes dentro de la celda; devuelve el alto usado (pt)."""
    offset_px = 2
    for jpg in jpgs:
        img = XLImage(io.BytesIO(jpg))
        escala = ANCHO_IMG_PX / max(1, img.width)
        w, h = int(img.width * escala), int(img.height * escala)
        if (offset_px + h) * 0.75 > ALTO_MAX_FILA_PT:
            break
        img.width, img.height = w, h
        marca = AnchorMarker(col=col - 1, colOff=pixels_to_EMU(2), row=fila - 1, rowOff=pixels_to_EMU(offset_px))
        img.anchor = OneCellAnchor(_from=marca, ext=XDRPositiveSize2D(pixels_to_EMU(w), pixels_to_EMU(h)))
        ws.add_image(img)
        offset_px += h + 4
    return offset_px * 0.75


def _imagen(ws, fila: int, col: int, hs: List[Dict[str, Any]], cap: "Capturas") -> float:
    """Capturas ancladas (formato «insertar») o referencia para que el auditor pegue («referencia»)."""
    if P().formato("imagenes", "referencia") == "insertar":
        return _anclar(ws, [j for j in (cap.de(h) for h in hs) if j], fila, col)
    plantilla = P().formato("texto_referencia", "pegar captura · {pagina}")
    txt = "\n".join(f"{i}. " + plantilla.format(pagina=_pag(h).strip("()")) for i, h in enumerate(hs, 1))
    c = ws.cell(row=fila, column=col, value=txt)
    c.alignment = Alignment(wrap_text=True, vertical="top")
    c.font = Font(italic=True, color="808080")
    c.border = BORDE
    return 110.0  # alto para que quepa la captura que se pegará


# --------------------------------------------------------------- hojas Excel
def _encabezados(ws, cols: List[str], anchos: List[int]) -> None:
    ws.append(cols)
    for i, w in enumerate(anchos, start=1):
        c = ws.cell(row=1, column=i)
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = ENCABEZADO
        c.alignment = Alignment(wrap_text=True, vertical="center")
        c.border = BORDE
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.row_dimensions[1].height = 32


def _celda(ws, fila: int, col: int, valor: Any) -> None:
    c = ws.cell(row=fila, column=col, value=valor)
    c.alignment = Alignment(wrap_text=True, vertical="top")
    c.border = BORDE


def _hoja_hallazgos(wb, filas: Dict[str, List[Dict[str, Any]]], fichas: Dict[str, Dict[str, str]],
                    cap: Capturas) -> int:
    ws = wb.active
    ws.title = "HALLAZGOS"
    cols = ["CLIENTE INICIAL", "CLIENTE FINAL", "FOLIO", "NOMBRE DEL ARCHIVO"]
    anchos = [24, 24, 10, 42]
    for letra, grupo in P().grupos.items():
        cols += [f"DETALLE · {grupo}", f"ACCIÓN CORRECTIVA · {grupo}", f"IMAGEN · {grupo}"]
        anchos += [55, 50, 34]
    _encabezados(ws, cols, anchos)
    fila = 1
    for archivo in sorted(filas):
        en_fila = P().formato("masivos_en_fila", True)
        hs = [h for h in filas[archivo] if h["punto"] != 20 and (en_fila or not h.get("es_masivo"))]
        if not hs:
            continue
        fila += 1
        f = fichas.get(archivo, {})
        for i, v in enumerate([f.get("proveedor", ""), f.get("cliente_final", ""), f.get("folio", ""), archivo], 1):
            _celda(ws, fila, i, v)
        alto = 30.0
        hay_masivo = False
        for gi, letra in enumerate(P().grupos):
            del_grupo = [h for h in hs if P().columna(h["punto"]) == letra]
            normales = [h for h in del_grupo if not h.get("es_masivo")]
            masivos = [h for h in del_grupo if h.get("es_masivo")]
            if not del_grupo:
                continue
            col = 5 + gi * 3
            det, acc = CellRichText(), CellRichText()
            for n, h in enumerate(normales + masivos, start=1):
                sep = "\n" if n > 1 else ""
                if h.get("es_masivo"):
                    hay_masivo = True
                    det.append(TextBlock(ROJO, f"{sep}{n}. [MASIVO] {_texto_detalle(h)}"))
                    acc.append(TextBlock(ROJO, f"{sep}{n}. [MASIVO] {h.get('accion') or ''}"))
                else:
                    det.append(TextBlock(NEGRO, f"{sep}{n}. {_texto_detalle(h)}"))
                    acc.append(TextBlock(NEGRO, f"{sep}{n}. {h.get('accion') or ''}"))
            _celda(ws, fila, col, det)
            _celda(ws, fila, col + 1, acc)
            if P().formato("imagenes", "referencia") == "insertar":
                _celda(ws, fila, col + 2, None)
            alto = max(alto, _imagen(ws, fila, col + 2, normales + masivos, cap),
                       min(ALTO_MAX_FILA_PT, 15 * sum(str(x).count("\n") + 2 for x in (det,))))
        ws.row_dimensions[fila].height = min(ALTO_MAX_FILA_PT, alto)
        if hay_masivo:
            for c in range(1, len(cols) + 1):
                ws.cell(row=fila, column=c).fill = AZUL
    ws.freeze_panes = "E2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(cols))}{max(1, fila)}"
    return fila - 1


def _hoja_imagenes(wb, hs: List[Dict[str, Any]], fichas, cap: Capturas) -> int:
    ws = wb.create_sheet("IMÁGENES")
    _encabezados(ws, ["FOLIO", "NOMBRE DEL ARCHIVO", "PÁGINA", "HALLAZGO", "ACCIÓN CORRECTIVA", "IMAGEN"],
                 [10, 42, 8, 60, 55, 34])
    fila = 1
    for h in hs:
        fila += 1
        for i, v in enumerate([fichas.get(h["archivo"], {}).get("folio", ""), h["archivo"], h.get("pagina"),
                               _texto_detalle(h), h.get("accion", ""), None], 1):
            _celda(ws, fila, i, v)
        ws.row_dimensions[fila].height = min(ALTO_MAX_FILA_PT, max(60, _imagen(ws, fila, 6, [h], cap)))
    if fila == 1:
        ws.append(["Sin hallazgos de imágenes (pto 20)."])
    ws.freeze_panes = "A2"
    return fila - 1


def _hoja_masivos(wb, grupos: Dict[Tuple, List[Dict[str, Any]]], fichas, cap: Capturas) -> List[List[Any]]:
    ws = wb.create_sheet("MASIVOS")
    cols = ["PROVEEDOR", "PUNTO DEL CATÁLOGO", "HALLAZGO", "NÚMERO DE ARCHIVOS", "FOLIOS AFECTADOS",
            "ARCHIVOS AFECTADOS (con página)", "EJEMPLO (archivo y página)", "ACCIÓN CORRECTIVA",
            "IMAGEN (captura del ejemplo)"]
    _encabezados(ws, cols, [26, 22, 60, 12, 26, 70, 40, 50, 34])
    detalle: List[List[Any]] = []
    fila = 1
    for (prov, punto, _), hs in sorted(grupos.items(), key=lambda x: (x[0][0], x[0][1])):
        fila += 1
        ej = hs[0]
        archivos = sorted({h["archivo"] for h in hs})
        folios = sorted({fichas.get(a, {}).get("folio", "") for a in archivos} - {""})
        nombre = P().puntos.get(punto, {}).get("nombre", "")
        hallazgo = f"[Pto. {punto} · {nombre}] {ej.get('detectado', '')}" + (
            f" Ejemplo: «{str(ej.get('cita'))[:150]}»" if ej.get("cita") else "")
        afectados = "; ".join(f"{h['archivo']} {_pag(h)}" for h in hs)
        valores = [prov, f"{punto} · {nombre}", hallazgo, len(archivos), ", ".join(folios), afectados,
                   f"{ej['archivo']} {_pag(ej)}", ej.get("accion", ""), None]
        for i, v in enumerate(valores, 1):
            _celda(ws, fila, i, v)
        ws.row_dimensions[fila].height = min(ALTO_MAX_FILA_PT, max(60, _imagen(ws, fila, 9, [ej], cap)))
        detalle += [[prov, punto, nombre, h["archivo"], fichas.get(h["archivo"], {}).get("folio", ""),
                     h.get("pagina"), h.get("detectado", "")] for h in hs]
    if fila == 1:
        ws.append(["Sin hallazgos masivos."])
    ws.freeze_panes = "A2"
    return detalle


def _hoja_folios(wb, refs: Referencias, m: Dict[str, Any], conteo: Dict[str, int],
                 criterios: Dict[str, str], paginas: Dict[str, int], fuentes: Dict[str, Any]) -> int:
    ws = wb.create_sheet("FOLIOS")
    extra: List[Tuple[str, str, Any]] = []        # (título, campo, fuente)
    for f in fuentes.values():
        if f.hay_datos:
            extra += [(t, c, f) for t, c in (f.cfg.get("columnas_folios") or {}).items()]
    cols = ["FOLIO", "UUID", "FECHA CFDI", "PROVEEDOR (EMISOR)", "RFC EMISOR", "CLIENTE FINAL", "RFC RECEPTOR",
            "CONCEPTO FACTURADO"] + [t for t, _, _ in extra] + [
            "SUBTOTAL", "IVA", "TOTAL", "MÉTODO DE PAGO", "CRITERIO DE MATERIALIDAD",
            "ARCHIVO AUDITADO", "PÁGINAS", "HALLAZGOS"]
    _encabezados(ws, cols, [10, 38, 12, 30, 15, 30, 15, 45] + [30] * len(extra)
                 + [13, 12, 13, 12, 14, 60, 9, 11])
    amarillo = PatternFill("solid", fgColor="FFF2CC")
    por_folio: Dict[str, List[str]] = collections.defaultdict(list)
    for nombre, info in m["archivos"].items():
        f = refs.ficha(nombre, info.get("proveedor", ""))
        por_folio[f.get("folio") or f"(sin folio) {Path(nombre).name}"].append(nombre)
    fila = 1
    for folio in sorted(por_folio):
        archivos = sorted(por_folio[folio])
        f = refs.ficha(archivos[0], m["archivos"][archivos[0]].get("proveedor", ""))
        crit = collections.Counter(criterios[a] for a in archivos if a in criterios).most_common(1)
        resaltar = False
        valores_extra = []
        for _, campo, fuente in extra:
            ficha = fuente.ficha(f.get("folio", ""), f.get("uuid", "")) or {}
            valores_extra.append(ficha.get(campo, ""))
            est = str(ficha.get("estatus", "")).lower()
            resaltar |= any(x in est for x in (fuente.cfg.get("resaltar_estatus") or []))
        fila += 1
        valores = [folio, f["uuid"], f["fecha"], f["proveedor"], f["rfc_emisor"], f["cliente_final"],
                   f["rfc_receptor"], f["concepto"]] + valores_extra + [
                   f["subtotal"], f["iva"], f["total"], f["metodo_pago"],
                   crit[0][0] if crit else "", "\n".join(archivos),
                   sum(paginas.get(a, 0) for a in archivos) or "", sum(conteo.get(a, 0) for a in archivos)]
        for i, v in enumerate(valores, 1):
            _celda(ws, fila, i, v)
            if resaltar:
                ws.cell(row=fila, column=i).fill = amarillo
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(cols))}{max(1, fila)}"
    return fila - 1


def _modelos(nube: Nube) -> str:
    esc = P().get("escalamiento") or {}
    if not esc.get("activo"):
        return (P().get("modelo_unico") or {}).get("modelo") or nube.cfg.modelo_id
    return f"{esc['rapido']['modelo']} (todos) → {esc['profundo']['modelo']} (segunda opinión)"


def _hoja_info(wb, m: Dict[str, Any], nube: Nube, fuentes: Dict[str, Any], resumen: Dict[str, Any]) -> None:
    ws = wb.create_sheet("INFO")
    filas = [
        ("Catálogo (perfil)", P().ref), ("Descripción", P().get("descripcion", "")),
        ("Cliente", nube.cfg.cliente_nombre), ("Lote / versión", f"{m['lote']} / {m['version']}"),
        ("Versión previa", m.get("version_previa") or "—"),
        ("Intento de la segunda revisión", resumen.get("intento_capa2") or "—"), ("Motor (huella)", m.get("motor_huella", "")),
        ("Modelo", _modelos(nube)), ("Generado (UTC)", dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M")),
        ("Archivos / folios", f"{resumen['archivos']} / {resumen['folios']}"),
        ("Hallazgos / masivos", f"{resumen['hallazgos']} / {resumen['masivos']}"),
    ]
    for n, f in fuentes.items():
        filas.append((f"Fuente {n}", ", ".join(f.archivos) if f.hay_datos else "no se recibió (sus puntos no se evaluaron)"))
    for fila in filas:
        ws.append(list(fila))
    ws.column_dimensions["A"].width = 24
    ws.column_dimensions["B"].width = 90
    for c in ws["A"]:
        c.font = Font(bold=True)


# ------------------------------------------------------- Excel de revisión
EDITABLE = PatternFill("solid", fgColor="FFF2CC")
INSTRUCCIONES = [
    "EXCEL DE REVISIÓN · {lote} · {version}",
    "",
    "Este archivo es para la revisora. El Excel oficial de auditoría no se modifica.",
    "",
    "1. Hoja POR REVISAR: casos que el sistema no puede decidir solo (imágenes repetidas, firmas",
    "   repetidas o encimadas). Revisar las dos imágenes y elegir en DICTAMEN:",
    "     · Es error     → sigue como hallazgo en la siguiente versión.",
    "     · No es error  → no se vuelve a reportar mientras el documento no cambie.",
    "   También aparecen aquí los hallazgos de la revisora cuyo documento cambió: «Es error» si el",
    "   error sigue; «No es error» si ya se corrigió. Lo que se deje sin dictamen se vuelve a preguntar.",
    "   El comentario es opcional.",
    "",
    "2. Hoja NUEVOS: errores que el sistema no detectó. Una fila por error: elegir el archivo y el",
    "   punto del catálogo en las listas, y escribir la página, qué está mal y qué corregir.",
    "   El folio se llena solo.",
    "",
    "3. Guardar el archivo (con Excel) y avisar a quien opera el sistema para que lo suba.",
    "",
    "Solo se editan las celdas amarillas.",
]


def excel_revision(ruta: Path, m: Dict[str, Any], por_revisar: List[Dict[str, Any]],
                   fichas: Dict[str, Dict[str, str]], cap: Capturas) -> None:
    """Excel editable para la revisora: confirma los casos dudosos y agrega lo que no se detectó.
    `por_revisar`: {id, tipo, archivo, pagina, punto, detectado, [bbox], [coincide]}."""
    from openpyxl.worksheet.datavalidation import DataValidation
    wb = Workbook()
    ws = wb.active
    ws.title = "INSTRUCCIONES"
    for linea in INSTRUCCIONES:
        ws.append([linea.format(lote=m["lote"], version=m["version"])])
    ws["A1"].font = Font(bold=True, size=13)
    ws.column_dimensions["A"].width = 100

    archivos = sorted(m["archivos"])
    puntos = [f"{k} · {v.get('nombre', '')}" for k, v in sorted(P().puntos.items()) if not v.get("retirado")]

    # POR REVISAR
    ws = wb.create_sheet("POR REVISAR")
    _encabezados(ws, ["ID", "FOLIO", "ARCHIVO", "PÁGINA", "PUNTO", "QUÉ SE DETECTÓ", "IMAGEN", "COINCIDE CON",
                      "IMAGEN QUE COINCIDE", "DICTAMEN", "COMENTARIO"],
                 [13, 9, 40, 8, 22, 50, 34, 40, 34, 14, 30])
    dictamen = DataValidation(type="list", formula1='"Es error,No es error"', allow_blank=True)
    ws.add_data_validation(dictamen)
    fila = 1
    for c in por_revisar:
        fila += 1
        o = (c.get("coincide") or [None])[0]
        nombre_punto = P().puntos.get(int(c["punto"]), {}).get("nombre", "")
        valores = [c["id"], fichas.get(c["archivo"], {}).get("folio", ""), c["archivo"], c["pagina"],
                   f"{c['punto']} · {nombre_punto}", c["detectado"],
                   None, f"{o['archivo']} (pág. {o['pagina']})" if o else "", None, None, None]
        for col, v in enumerate(valores, 1):
            _celda(ws, fila, col, v)
        for col in (10, 11):
            ws.cell(row=fila, column=col).fill = EDITABLE
        dictamen.add(ws.cell(row=fila, column=10))
        alto = 0.0
        if c.get("bbox"):
            for col, (a, p, b) in ((7, (c["archivo"], c["pagina"], c["bbox"])),
                                   (9, (o["archivo"], o["pagina"], o["bbox"]) if o else (None, 0, None))):
                jpg = cap.recorte(a, p, b) if a else None
                if jpg:
                    alto = max(alto, _anclar(ws, [jpg], fila, col))
        ws.row_dimensions[fila].height = min(ALTO_MAX_FILA_PT, max(45, alto))
    if fila == 1:
        ws.append(["Sin casos por revisar en esta versión."])
    ws.freeze_panes = "B2"

    # NUEVOS
    ws = wb.create_sheet("NUEVOS")
    _encabezados(ws, ["ARCHIVO", "FOLIO", "PÁGINA", "PUNTO DEL CATÁLOGO", "QUÉ ESTÁ MAL", "ACCIÓN CORRECTIVA",
                      "COMENTARIO"], [45, 10, 9, 34, 50, 50, 30])
    lista_arch = DataValidation(type="list", formula1=f"=LISTAS!$A$1:$A${max(1, len(archivos))}", allow_blank=True)
    lista_pto = DataValidation(type="list", formula1=f"=LISTAS!$D$1:$D${max(1, len(puntos))}", allow_blank=True)
    ws.add_data_validation(lista_arch)
    ws.add_data_validation(lista_pto)
    for fila in range(2, 102):
        for col in range(1, 8):
            _celda(ws, fila, col, None)
            if col != 2:
                ws.cell(row=fila, column=col).fill = EDITABLE
        ws.cell(row=fila, column=2, value=f'=IFERROR(VLOOKUP(A{fila},LISTAS!$A:$B,2,FALSE),"")')
        lista_arch.add(ws.cell(row=fila, column=1))
        lista_pto.add(ws.cell(row=fila, column=4))
    ws.freeze_panes = "A2"

    # LISTAS (oculta): archivos con su folio y puntos del catálogo para las listas desplegables.
    li = wb.create_sheet("LISTAS")
    for i, a in enumerate(archivos, 1):
        li.cell(row=i, column=1, value=a)
        li.cell(row=i, column=2, value=fichas.get(a, {}).get("folio", ""))
    for i, p in enumerate(puntos, 1):
        li.cell(row=i, column=4, value=p)
    li.sheet_state = "hidden"
    _limpiar_libro(wb)
    wb.save(ruta)


def revisiones(nube: Nube, m: Dict[str, Any]) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    """Excel de revisión ya llenados (oficina.py revision) de esta versión y de las anteriores.
    Devuelve (dictámenes por id, hallazgos de la revisora por id); el más reciente manda."""
    revs = []
    version, man = m["version"], m
    while version and man:  # toda la cadena: una decisión vale mientras el documento no cambie
        try:
            revs.append(nube.leer_json(f"resultados/{m['lote']}/{version}/revision/revision.json"))
        except Exception:  # noqa: BLE001
            pass
        version = man.get("version_previa")
        man = _manifiesto_de(nube, m["lote"], version) if version else None
    dictamenes: Dict[str, Dict[str, Any]] = {}
    manuales: Dict[str, Dict[str, Any]] = {}
    for r in reversed(revs):  # de la más vieja a la más nueva
        for n in r.get("nuevos", []):
            manuales[n["id"]] = n
        for d in r.get("dictamenes", []):
            dictamenes[d["id"]] = d
    return dictamenes, manuales


def aplicar_revision(m: Dict[str, Any], hs: List[Dict[str, Any]], casos_img: List[Dict[str, Any]],
                     dictamenes: Dict[str, Dict[str, Any]], manuales: Dict[str, Dict[str, Any]]
                     ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Aplica lo que decidió la revisora. Devuelve (hallazgos, descartados, por_revisar).

    Cada decisión vale para el contenido exacto del documento (sha256): si el documento cambió,
    se vuelve a preguntar.
      · Casos de imágenes: «No es error» → se quita (queda en CONTROL DE FALSOS POSITIVOS);
        «Es error» → se queda y ya no se pregunta; sin dictamen → se pregunta.
      · Hallazgos de la revisora (NUEVOS): mientras el documento no cambie, van al Excel oficial.
        Si cambió, se pregunta si el error sigue (POR REVISAR); «No es error» lo cierra.
    """
    sha = {a: i.get("sha256") for a, i in m["archivos"].items()}
    descartados, por_revisar, quitar = [], [], set()
    casos = {c["id"]: c for c in casos_img}
    for h in hs:
        cid = h.get("id_revision")
        if not cid or cid not in casos:
            continue
        d = dictamenes.get(cid)
        vigente = d is not None and d.get("sha256") == sha.get(h["archivo"])
        if vigente and d["dictamen"] == "no_es_error":
            quitar.add(id(h))
            descartados.append({"origen": "revisora", "archivo": h["archivo"], "punto": h["punto"],
                                "candidato": h["detectado"],
                                "motivo": f"La revisora dictaminó que no es error ({d['version']})"
                                          + (f": {d['comentario']}" if d.get("comentario") else ".")})
        elif vigente:
            h["detectado"] += " (Confirmado por la revisora.)"
        else:
            c = casos[cid]
            por_revisar.append({"id": cid, "tipo": c["tipo"], "archivo": h["archivo"], "pagina": h["pagina"],
                                "punto": h["punto"], "detectado": h["detectado"], "bbox": c["bbox"],
                                "coincide": c["coincide"]})
    hs = [h for h in hs if id(h) not in quitar]

    for mid, n in sorted(manuales.items()):
        if n["archivo"] not in sha:
            continue  # ya no está en el lote
        d = dictamenes.get(mid)
        if d and d["dictamen"] == "no_es_error":
            continue  # la revisora lo dio por corregido o descartado
        confirmado = d["sha256"] if d and d["dictamen"] == "es_error" else n["sha256"]
        if confirmado == sha[n["archivo"]]:
            hs.append({"origen": "revisora", "punto": int(n["punto"]), "archivo": n["archivo"], "pagina": n["pagina"],
                       "defecto": n["detectado"][:80], "cita": "", "detectado": n["detectado"],
                       "contraste": "Revisión de la revisora", "porque": n.get("comentario") or "Detectado por la revisora.",
                       "accion": n["accion"], "id_revision": mid})
        else:
            por_revisar.append({"id": mid, "tipo": "revisora", "archivo": n["archivo"], "pagina": n["pagina"],
                                "punto": n["punto"],
                                "detectado": f"Hallazgo de la revisora ({n['version']}): {n['detectado']} "
                                             f"El documento cambió: ¿el error sigue?"})
    return hs, descartados, por_revisar


NO_ANALIZADO = "La IA no alcanzó a analizar este documento; se revisará en la siguiente versión."


def arrastrar(m: Dict[str, Any], previos: List[Dict[str, Any]], pendientes_prev: List[str],
              archivos_ia: set) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Qué se trae de la versión previa para los documentos que no cambiaron (lo del Motor no: eso
    lo resuelve capa1_vigente).

    - Si el documento no pasó por la segunda revisión en esta versión: sus hallazgos previos de la
      IA y de las reglas.
    - Si sí pasó (p. ej. porque la IA no lo alcanzó a analizar antes, o se encoló con «todos»): nada;
      lo de la IA y las reglas ya es nuevo.
    - Si estaba pendiente de la IA y tampoco se revisó ahora: sigue pendiente (nunca aparece limpio).
    """
    sin_cambio = set(m["archivos"]) - set(m.get("cambiados") or [])
    hs = [{**h, "arrastrado": True} for h in previos  # Motor e imágenes repetidas se recalculan aparte
          if h["archivo"] in sin_cambio and h["archivo"] not in archivos_ia
          and h.get("origen") not in ("capa1", "imagenes", "revisora", "expediente")]
    errores = [{"archivo": a, "error": f"pendiente desde la versión {m['version_previa']}", "arrastrado": True}
               for a in sorted(set(pendientes_prev) & sin_cambio - archivos_ia)]
    return hs, errores


def visuales_conservadas(previos: List[Dict[str, Any]], omitidas: List[Dict[str, Any]],
                         visuales: set) -> List[Dict[str, Any]]:
    """Una página con imagen que no cambió no se vuelve a mandar a la IA (no se paga dos veces);
    sus hallazgos visuales de la versión previa se conservan en la misma página. Si no, una imagen
    mal diseñada que no se corrigió desaparecería y el COMPARATIVO la daría por CORREGIDA."""
    visuales = visuales - {30, 41}  # visuales que también se citan con texto: esos se revisan con el texto
    por_pagina: Dict[Tuple, List[Dict[str, Any]]] = collections.defaultdict(list)
    for h in previos:
        if int(h["punto"]) in visuales and h.get("origen") not in ("imagenes", "revisora"):  # se recalculan
            por_pagina[(h["archivo"], h.get("pagina"))].append(h)
    out = []
    for o in omitidas:
        for h in por_pagina.get((o["de_archivo"], o["de_pagina"]), []):
            out.append({**h, "archivo": o["archivo"], "pagina": o["pagina"], "folio": "", "arrastrado": True})
    return out


def _hoja_control(wb, descartados, omitidos_c1: collections.Counter, errores, todos) -> None:
    ws = wb.create_sheet("CONTROL DE FALSOS POSITIVOS")
    _encabezados(ws, ["PUNTO", "ARCHIVO", "CANDIDATO DESCARTADO", "POR QUÉ SE DESCARTA (evidencia)"],
                 [10, 45, 70, 70])
    for p, n in sorted(omitidos_c1.items()):
        ws.append([p, "(todos)", f"{n} caso(s) del auditor del Motor",
                   "Ajuste 3-oct-2026: ortografía y gramática no se reportan."])
    for d in descartados:
        ws.append([d.get("punto"), d.get("archivo", ""), d.get("candidato", ""), d.get("motivo", "")])
    for e in errores:  # el detalle técnico queda en resultados/.../capa2/errores/
        nota = " (pendiente desde la versión anterior)" if e.get("arrastrado") else ""
        ws.append(["—", e.get("archivo", ""), "No analizado por la IA", NO_ANALIZADO + nota])
    con_hallazgo = {h["punto"] for h in todos}
    limpios = [str(p) for p in sorted(P().puntos) if p not in con_hallazgo]
    ws.append(["Limpios", "(todos)", ", ".join(limpios), "Puntos revisados sin hallazgos en esta versión."])
    for fila in ws.iter_rows(min_row=2):
        for c in fila:
            c.alignment = Alignment(wrap_text=True, vertical="top")
    ws.freeze_panes = "A2"


def _hoja_comparativo(wb, previos: List[Dict[str, Any]], actuales: List[Dict[str, Any]], fichas,
                      puntos_previos: set = frozenset()) -> Dict[str, int]:
    ws = wb.create_sheet("COMPARATIVO")
    def k_norm(h): return (h["archivo"], h["punto"])
    def k_mas(h): return (h.get("proveedor", ""), h["punto"], _clave_defecto(h))
    prev_n = collections.Counter(k_norm(h) for h in previos if not h.get("es_masivo"))
    act_n = collections.Counter(k_norm(h) for h in actuales if not h.get("es_masivo"))
    prev_m = {k_mas(h) for h in previos if h.get("es_masivo")}
    act_m = {k_mas(h) for h in actuales if h.get("es_masivo")}
    filas = []
    resumen = collections.Counter()
    reubicados = (prev_m ^ act_m)
    for k in sorted(set(prev_n) | set(act_n)):
        a, b = prev_n.get(k, 0), act_n.get(k, 0)
        archivo, punto = k
        prov = next((h.get("proveedor", "") for h in actuales + previos if h["archivo"] == archivo), "")
        reub = any(km[0] == prov and km[1] == punto for km in reubicados)
        estatus = "REUBICADO" if reub and (a == 0 or b == 0) else \
            ("PERSISTE" if a and b else ("CORREGIDO" if a else "NUEVO"))
        if estatus == "NUEVO" and puntos_previos and punto not in puntos_previos:
            estatus = "NUEVO (catálogo)"  # el punto no existía en el catálogo de la versión anterior
        resumen[estatus] += 1
        filas.append([fichas.get(archivo, {}).get("folio", ""), archivo,
                      f"{punto} · {P().puntos.get(punto, {}).get('nombre', '')}",
                      P().puntos.get(punto, {}).get("nombre", ""),
                      f"HALLAZGOS ({a})" if a else "—", f"HALLAZGOS ({b})" if b else "—", estatus])
    for km in sorted(prev_m | act_m):
        estatus = "PERSISTE" if km in prev_m and km in act_m else ("REUBICADO" if km in reubicados else "NUEVO")
        if km in prev_m and km not in act_m and not any(k[1] == km[1] for k in act_n):
            estatus = "CORREGIDO"
        resumen[estatus] += 1
        filas.append(["", f"(masivo) {km[0]}", f"{km[1]} · {P().puntos.get(km[1], {}).get('nombre', '')}", km[2],
                      "MASIVOS" if km in prev_m else "—", "MASIVOS" if km in act_m else "—", estatus])
    ws.append(["RESUMEN"] + [f"{k}: {resumen.get(k, 0)}" for k in ("CORREGIDO", "PERSISTE", "NUEVO", "NUEVO (catálogo)", "REUBICADO")])
    ws.append([])
    _start = ws.max_row + 1
    ws.append(["FOLIO", "ARCHIVO", "PUNTO DEL CATÁLOGO", "HALLAZGO", "VERSIÓN ANTERIOR", "VERSIÓN ACTUAL", "ESTATUS"])
    for c in ws[_start]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = ENCABEZADO
    for f in filas:
        ws.append(f)
    for i, w in enumerate([10, 50, 30, 40, 18, 18, 12], 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = ws.cell(row=_start + 1, column=1)
    return dict(resumen)


# ---------------------------------------------------------------- principal
def ejecutar(nube: Nube, tarea: Dict[str, Any], dir_tarea: Path) -> Dict[str, Any]:
    paq = materializar(nube, tarea["manifiesto"], [], dir_tarea)
    m = paq.manifiesto
    refs = Referencias(paq.datos, paq.periodo)
    fuentes = FU.cargar(P(), paq.datos)
    pref = prefijo_resultados(m)
    pref_c2 = prefijo_capa2(nube, m, tarea.get("intento"))  # intento vigente de la segunda revisión
    nombres = {Path(n).name: n for n in m["archivos"]}

    fichas = {n: refs.ficha(n, i.get("proveedor", "")) for n, i in m["archivos"].items()}

    # 1. Recolectar
    crudos_c1 = capa1_vigente(nube, m, nombres) if P().get("usar_motor", False) else []
    omitidos = collections.Counter(int(h["punto"]) for h in crudos_c1 if int(h.get("punto", 0)) in P().omitir_capa1)
    hs = [x for x in (_normalizar_capa1(h, nombres) for h in crudos_c1) if x]
    hs += _leer_prefijo(nube, f"{pref_c2}/hallazgos/")
    hs += [{**h, "archivo": nombres.get(Path(h["archivo"]).name, h["archivo"])}
           for h in _leer_prefijo(nube, f"{pref_c2}/reglas/")]
    descartados = _leer_prefijo(nube, f"{pref_c2}/descartados/")
    criterios: Dict[str, str] = {}
    errores: List[Dict[str, Any]] = []
    for o in nube.listar(f"{pref_c2}/criterios/"):
        criterios.update(nube.leer_json(o["Key"]))
    for o in nube.listar(f"{pref_c2}/errores/"):
        errores += nube.leer_json(o["Key"])
    archivos_ia: set = set()  # los que pasaron por la segunda revisión en esta versión
    for o in nube.listar(f"{pref_c2}/archivos/"):
        archivos_ia.update(nube.leer_json(o["Key"]))
    hs += forma_vigente(nube, m, archivos_ia, fichas, fuentes)

    # 2. Arrastrar de la versión previa lo que no se volvió a auditar
    previos: List[Dict[str, Any]] = []
    if m.get("version_previa"):
        pref_prev = f"resultados/{m['lote']}/{m['version_previa']}"
        try:
            cuerpo = nube.s3.get_object(Bucket=nube.cfg.bucket, Key=f"{pref_prev}/consolidado/hallazgos.jsonl")
            previos = [json.loads(x) for x in cuerpo["Body"].read().decode("utf-8").splitlines() if x.strip()]
        except Exception:  # noqa: BLE001
            previos = []
        try:
            puntos_previos = set(nube.leer_json(f"{pref_prev}/consolidado/resumen.json").get("perfil_puntos", []))
        except Exception:  # noqa: BLE001
            puntos_previos = set()
        try:
            pendientes_prev = nube.leer_json(f"{pref_prev}/consolidado/pendientes_ia.json")
        except Exception:  # noqa: BLE001
            pendientes_prev = []
        if m.get("cambiados") is not None:
            extra_hs, extra_err = arrastrar(m, previos, pendientes_prev, archivos_ia)
            hs += extra_hs
            errores += extra_err
            c2_prev = prefijo_capa2(nube, {"lote": m["lote"], "version": m["version_previa"]})
            for o in nube.listar(f"{c2_prev}/criterios/"):
                for a, c in nube.leer_json(o["Key"]).items():
                    criterios.setdefault(a, c)
        omitidas: List[Dict[str, Any]] = []
        for o in nube.listar(f"{pref_c2}/visuales_omitidas/"):
            omitidas += nube.leer_json(o["Key"])
        hs += visuales_conservadas(previos, omitidas, set(P().puntos_visuales))

    pendientes = sorted({e.get("archivo") for e in errores if e.get("archivo") in m["archivos"]})

    # Imágenes repetidas y firmas (código, sin modelo): contra todo el lote.
    cfg_img = IM.config(P())
    inv_img = imagenes_vigentes(nube, m) if cfg_img["activo"] else {}
    casos_img = IM.comparar(inv_img, cfg_img) if cfg_img["activo"] else []
    hs += [IM.a_hallazgo(c, cfg_img) for c in casos_img]
    hs, desc_logos = logos_del_motor(hs, inv_img)
    descartados += desc_logos
    # Lo que decidió la revisora (Excel de revisión ya subido, de esta versión o de las anteriores).
    dictamenes, manuales = revisiones(nube, m)
    hs, desc_revisora, por_revisar = aplicar_revision(m, hs, casos_img, dictamenes, manuales)
    descartados += desc_revisora

    # 3. Enriquecer, punto 33, deduplicar
    folio_de = {n: f.get("folio", "") for n, f in fichas.items()}
    hs += _repetidos(nube, m, m["archivos"], folio_de)
    for h in hs:
        h["punto"] = int(h["punto"])
        f = fichas.get(h["archivo"], {})
        h["proveedor"] = m["archivos"].get(h["archivo"], {}).get("proveedor") or f.get("proveedor", "")
        h["folio"] = h.get("folio") or f.get("folio", "")
    hs = [h for h in _dedupe(hs) if h["archivo"] in m["archivos"]]

    # 4. Masivos: proveedor + punto + defecto en >= umbral archivos
    grupos: Dict[Tuple, List[Dict[str, Any]]] = collections.defaultdict(list)
    for h in hs:
        if h["punto"] != 20:
            grupos[(h["proveedor"], h["punto"], _clave_defecto(h))].append(h)
    masivos = {k: v for k, v in grupos.items() if len({h["archivo"] for h in v}) >= int(P().get("umbral_masivo", 4))}
    for v in masivos.values():
        for h in v:
            h["es_masivo"] = True

    # 5. Excel
    paginas = {}
    for n, info in m["archivos"].items():
        if info.get("paginas"):
            paginas[n] = int(info["paginas"])
    por_archivo: Dict[str, List[Dict[str, Any]]] = collections.defaultdict(list)
    for h in hs:
        por_archivo[h["archivo"]].append(h)
    conteo = {a: len(v) for a, v in por_archivo.items()}

    cap = Capturas(nube, m, dir_tarea)
    wb = Workbook()
    filas = _hoja_hallazgos(wb, por_archivo, fichas, cap)
    n_img = _hoja_imagenes(wb, [h for h in hs if h["punto"] == 20], fichas, cap)
    detalle_masivos = _hoja_masivos(wb, masivos, fichas, cap)
    n_folios = _hoja_folios(wb, refs, m, conteo, criterios, paginas, fuentes)
    _hoja_control(wb, descartados, omitidos, errores, hs)
    ws_c = wb["CONTROL DE FALSOS POSITIVOS"]
    for n, f in fuentes.items():
        if not f.hay_datos:
            pts = ", ".join(str(x) for x in P().puntos_que_requieren(n))
            ws_c.append([pts, "(todos)", f"Puntos que requieren «{n}»", "No se recibió la fuente: no se evaluaron."])
    tope = int(P().get("render", {}).get("max_paginas_por_pdf", 3))
    bitacora = bitacora_visualizaciones(m, _vigente(nube, m, "bitacora"), pendientes, tope)
    sin_render = [(e["archivo"], p["pagina"]) for e in bitacora for p in e.get("paginas", []) if not p["generada"]]
    if sin_render:  # la revisión visual es obligatoria: si el tope dejó páginas fuera, se dice
        ws_c.append([", ".join(str(x) for x in P().puntos_visuales), f"({len({a for a, _ in sin_render})} archivos)",
                     f"{len(sin_render)} páginas con imagen o diagrama sin revisión visual",
                     f"Quedaron fuera por el tope de {tope} páginas con imagen por documento "
                     f"(render.max_paginas_por_pdf). Detalle en BITACORA_VISUALIZACIONES.json."])
    comparativo = _hoja_comparativo(wb, previos, hs, fichas, puntos_previos if m.get("version_previa") else set()) \
        if m.get("version_previa") else {}

    cliente = re.sub(r"[^A-Z0-9]+", "_", nube.cfg.cliente_nombre.upper()).strip("_")
    nombre_xlsx = f"AUDITORIA_{cliente}_{m['lote']}_{m['version'].upper()}.xlsx"
    salida = dir_tarea / nombre_xlsx
    nombre_rev = f"REVISION_{cliente}_{m['lote']}_{m['version'].upper()}.xlsx"
    excel_revision(dir_tarea / nombre_rev, m, por_revisar, fichas, cap)
    cap.cerrar()

    csv_io = io.StringIO()
    w = csv.writer(csv_io)
    w.writerow(["PROVEEDOR", "PUNTO", "NOMBRE", "ARCHIVO", "FOLIO", "PÁGINA", "DETALLE"])
    w.writerows(detalle_masivos)

    resumen = {
        "cliente": nube.cfg.cliente, "lote": m["lote"], "version": m["version"],
        "folios": n_folios, "archivos": len(m["archivos"]), "archivos_con_hallazgo": len(por_archivo),
        "hallazgos": len(hs), "filas_hallazgos": filas, "masivos": len(masivos), "imagenes": n_img,
        "descartados": len(descartados), "errores_modelo": len(errores), "pendientes_ia": len(pendientes),
        "omitidos_capa1": sum(omitidos.values()), "por_revisar": len(por_revisar),
        "paginas_sin_revision_visual": len(sin_render), "intento_capa2": pref_c2.rsplit("/capa2", 1)[1].strip("/") or None,
        "capturas": cap.total, "comparativo": comparativo,
        "por_punto": dict(collections.Counter(str(h["punto"]) for h in hs)),
        "perfil": P().ref, "perfil_puntos": sorted(P().puntos),
        "fuentes": {n: f.archivos for n, f in fuentes.items() if f.hay_datos},
    }
    _hoja_info(wb, m, nube, fuentes, resumen)
    _limpiar_libro(wb)
    wb.save(salida)
    claves = [
        nube.subir(salida, f"{pref}/consolidado/{nombre_xlsx}"),
        nube.subir(dir_tarea / nombre_rev, f"{pref}/consolidado/{nombre_rev}"),
        nube.escribir_json(f"{pref}/consolidado/BITACORA_VISUALIZACIONES.json", bitacora),
        # Lo que se le preguntó a la revisora: oficina.py revision valida contra esto.
        nube.escribir_json(f"{pref}/consolidado/por_revisar.json", por_revisar),
        nube.escribir_bytes(f"{pref}/consolidado/hallazgos.jsonl",
                            "".join(json.dumps(h, ensure_ascii=False) + "\n" for h in hs).encode("utf-8")),
        nube.escribir_bytes(f"{pref}/consolidado/MASIVOS_DETALLE.csv", csv_io.getvalue().encode("utf-8-sig"),
                            "text/csv"),
        nube.escribir_json(f"{pref}/consolidado/resumen.json", resumen),
        # La siguiente versión los vuelve a mandar a la IA aunque no cambien (oficina.py encolar).
        nube.escribir_json(f"{pref}/consolidado/pendientes_ia.json", pendientes),
    ]
    nube.metricas({"LotesConsolidados": 1, "HallazgosConsolidados": len(hs)})
    return {"salidas": claves, "metricas": resumen}
