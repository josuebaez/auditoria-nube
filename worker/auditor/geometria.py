"""Revisión de la página con sus coordenadas (sin modelo): lo que se mide en el PDF.

  11  texto fuera de la hoja o pegado al borde (cortado);
  12  imagen que se sale de la hoja;
  17  textos encimados en la portada (27 en las demás páginas);
  18  logo de la portada distinto al logo de referencia del proveedor.

Las figuras decorativas que llegan al borde a propósito (portadas a sangre) no cuentan, ni las
imágenes de fondo. Ante la duda no hay hallazgo: lo estético lo sigue viendo el modelo.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from . import imagenes as IM

try:
    import pymupdf as fitz  # PyMuPDF >= 1.24
except ImportError:  # pragma: no cover
    import fitz

BORDE = 3.0          # pt: un texto a menos de esto del borde quedó cortado
FUERA = 2.0          # pt: tolerancia de una imagen que rebasa la hoja
ENCIMADO = 0.5       # fracción del renglón más chico que tapa el otro
UMBRAL_LOGO = 10     # bits de diferencia de la huella para considerar «el mismo logo»
EXT_LOGO = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".pdf", ".svg")


def _h(punto: int, pagina: Any, defecto: str, cita: str, detectado: str, contraste: str, porque: str,
       accion: str) -> Dict[str, Any]:
    return {"origen": "geometria", "punto": punto, "pagina": pagina, "defecto": defecto, "cita": cita[:200],
            "detectado": detectado, "contraste": contraste, "porque": porque, "accion": accion}


def _renglones(pg) -> List[tuple]:
    out = []
    for b in pg.get_text("dict")["blocks"]:
        if b.get("type") != 0:
            continue
        for ln in b["lines"]:
            texto = "".join(s["text"] for s in ln["spans"]).strip()
            if len(texto) >= 3 and tuple(round(x, 2) for x in ln["dir"]) == (1.0, 0.0):  # solo texto horizontal
                out.append((fitz.Rect(ln["bbox"]), texto))
    return out


def _texto_fuera(n: int, pg, renglones) -> List[Dict[str, Any]]:
    r = pg.rect
    for caja, texto in renglones:
        if caja.x1 > r.x1 - BORDE or caja.x0 < r.x0 + BORDE or caja.y1 > r.y1 - BORDE or caja.y0 < r.y0 + BORDE:
            return [_h(11, n, "texto fuera de la hoja", texto,
                       f"El texto «{texto[:80]}» rebasa o toca el borde de la página.",
                       "Medidas de la página del PDF.", "El texto que se sale de la hoja queda cortado al imprimir.",
                       f"Ajustar los márgenes de la pág. {n} para que «{texto[:60]}» quede completo dentro de la hoja.")]
    return []


def _imagen_fuera(n: int, pg) -> List[Dict[str, Any]]:
    r = pg.rect
    for info in pg.get_image_info():
        c = fitz.Rect(info["bbox"])
        if c.is_empty or c.get_area() >= 0.5 * r.get_area():
            continue  # fondo de página
        if (c.x0 <= r.x0 + FUERA and c.x1 >= r.x1 - FUERA) or (c.y0 <= r.y0 + FUERA and c.y1 >= r.y1 - FUERA):
            continue  # franja decorativa de lado a lado
        if c.x1 > r.x1 + FUERA or c.x0 < r.x0 - FUERA or c.y1 > r.y1 + FUERA or c.y0 < r.y0 - FUERA:
            return [_h(12, n, "imagen fuera de la hoja", "",
                       f"Una imagen de la pág. {n} se sale de la hoja ({c.width:.0f}×{c.height:.0f} pt).",
                       "Medidas de la página del PDF.", "La imagen queda cortada.",
                       f"Reducir o mover la imagen de la pág. {n} para que quede completa dentro de la hoja.")]
    return []


def _encimados(n: int, renglones) -> List[Dict[str, Any]]:
    for i, (a, ta) in enumerate(renglones):
        for b, tb in renglones[i + 1:]:
            comun = a & b
            menor = min(a.get_area(), b.get_area())
            if ta != tb and not comun.is_empty and menor > 0 and comun.get_area() / menor >= ENCIMADO:
                punto = 17 if n == 1 else 27
                return [_h(punto, n, "textos encimados", f"{ta[:90]} / {tb[:90]}",
                           f"«{ta[:60]}» y «{tb[:60]}» se dibujan uno encima del otro.",
                           "Posición de los textos en la página.", "El texto encimado no se puede leer.",
                           f"Separar los textos encimados de la pág. {n}.")]
    return []


def huellas_logo(carpeta: Optional[Path]) -> List[int]:
    """Huellas de los logos de referencia de un proveedor (assets/<proveedor_id>/marca)."""
    out: List[int] = []
    if not carpeta or not carpeta.is_dir():
        return out
    for f in sorted(carpeta.rglob("*")):
        if f.suffix.lower() not in EXT_LOGO:
            continue
        try:
            with fitz.open(str(f)) as d:
                pg = d[0]
                h = IM._dhash(pg, pg.rect)
            if h is not None:
                out.append(h)
        except Exception:  # noqa: BLE001 - un archivo que no es imagen no detiene la revisión
            continue
    return out


def _logo(pg, referencias: List[int]) -> List[Dict[str, Any]]:
    """El logo de la portada (imagen en la franja superior) contra los logos del proveedor. Sin
    imagen arriba no se concluye nada: el logo puede venir dibujado y eso lo ve el modelo."""
    r = pg.rect
    candidatos = []
    for info in pg.get_image_info():
        c = fitz.Rect(info["bbox"]) & r
        if c.is_empty or min(c.width, c.height) < 20 or c.get_area() > 0.25 * r.get_area():
            continue
        h = IM._dhash(pg, c)
        if h is None:
            continue
        if any(IM._distancia(h, ref) <= UMBRAL_LOGO for ref in referencias):
            return []  # el logo del proveedor sí está en la portada
        if c.y1 <= r.y0 + 0.25 * r.height:
            candidatos.append(c)
    if not candidatos:
        return []
    return [_h(18, 1, "logo distinto al del proveedor", "",
               "El logo de la portada no coincide con ninguno de los logos de referencia del proveedor.",
               "Logos fuente del proveedor entregados con el lote.",
               "El logo debe ser el de la empresa que emite el documento.",
               "Sustituir el logo de la portada por el logo vigente del proveedor.")]


def revisar(ruta: Path, nombre: str, logos: Optional[List[int]] = None) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    with fitz.open(str(ruta)) as doc:
        for n, pg in enumerate(doc, start=1):
            renglones = _renglones(pg)
            out += _texto_fuera(n, pg, renglones)
            out += _imagen_fuera(n, pg)
            out += _encimados(n, renglones)
            if n == 1 and logos:
                out += _logo(pg, logos)
    return [{**h, "archivo": nombre} for h in out]
