"""Revisión de la página con sus coordenadas (sin modelo): lo que se mide en el PDF.

  11  texto fuera de la hoja o pegado al borde (cortado);
  12  imagen que se sale de la hoja;
  17  textos encimados en la portada (27 en las demás páginas);
  18  logo de la portada que es el de OTRO proveedor del cliente (contra los logos fuente).

Las figuras decorativas que llegan al borde a propósito (portadas a sangre) no cuentan, ni las
imágenes de fondo. Ante la duda no hay hallazgo: lo estético lo sigue viendo el modelo.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    import pymupdf as fitz  # PyMuPDF >= 1.24
except ImportError:  # pragma: no cover
    import fitz

BORDE = 3.0          # pt: un texto a menos de esto del borde quedó cortado
FUERA = 2.0          # pt: tolerancia de una imagen que rebasa la hoja
ENCIMADO = 0.5       # fracción del renglón más chico que tapa el otro
REJILLA = 12         # casillas por lado de la huella de forma del logo
UMBRAL_LOGO = 0.10   # diferencia de forma para considerar «el mismo logo»
MARGEN_LOGO = 0.05   # cuánto más cerca del logo ajeno que del propio para marcarlo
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


def _silueta(pix) -> Optional[Tuple[float, ...]]:
    """Huella de la FORMA del logo, no de sus colores: el Motor lo pone a veces en blanco sobre el
    fondo de la portada, o recortado sin el margen del archivo fuente. La figura sale de la
    transparencia si la hay; si no, de lo que se distingue del color de las esquinas (el fondo). Se
    recorta a la figura y se mide qué tanto de cada casilla de una cuadrícula de REJILLA×REJILLA
    ocupa (más estable que los bits de _dhash con trazos delgados)."""
    if pix.colorspace and pix.colorspace.n not in (1, 3):
        pix = fitz.Pixmap(fitz.csRGB, pix)
    while max(pix.width, pix.height) > 256:
        pix.shrink(1)
    w, h, n, s = pix.width, pix.height, pix.n, pix.samples
    color = n - (1 if pix.alpha else 0)
    alfa = list(s[n - 1::n]) if pix.alpha else None
    if alfa and min(alfa) < 128 <= max(alfa):
        figura = [a >= 128 for a in alfa]
    else:
        gris = [sum(s[i:i + color]) // color for i in range(0, w * h * n, n)]
        esquinas = sorted(gris[i] for i in (0, w - 1, (h - 1) * w, h * w - 1))
        fondo = (esquinas[1] + esquinas[2]) / 2
        figura = [abs(g - fondo) > 40 for g in gris]
    xs = [i % w for i, f in enumerate(figura) if f]
    ys = [i // w for i, f in enumerate(figura) if f]
    if len(xs) < 20:
        return None
    x0, x1, y0, y1 = min(xs), max(xs) + 1, min(ys), max(ys) + 1
    if x1 - x0 < REJILLA or y1 - y0 < REJILLA:
        return None
    out = []
    for r in range(REJILLA):
        a, b = y0 + r * (y1 - y0) // REJILLA, y0 + (r + 1) * (y1 - y0) // REJILLA
        for c in range(REJILLA):
            i, j = x0 + c * (x1 - x0) // REJILLA, x0 + (c + 1) * (x1 - x0) // REJILLA
            celdas = [figura[y * w + x] for y in range(a, b) for x in range(i, j)]
            out.append(sum(celdas) / len(celdas))
    return tuple(out)


def _diferencia(a: Tuple[float, ...], b: Tuple[float, ...]) -> float:
    """0 = misma forma; 1 = opuestas. Promedio de lo que difiere el relleno de cada casilla."""
    return sum(abs(x - y) for x, y in zip(a, b)) / len(a)


def marcas(assets: Optional[Path]) -> Dict[str, List[Tuple[float, ...]]]:
    """Huellas de los logos fuente de cada proveedor (assets/<proveedor_id>/marca/*); los logos del
    cliente que no se asociaron a un proveedor de la Gobernanza vienen en assets/_otros/marca."""
    if not assets or not assets.is_dir():
        return {}
    out = {}
    for d in sorted(assets.glob("*/marca")):
        hs = [h for f in sorted(d.rglob("*")) if f.suffix.lower() in EXT_LOGO for h in [_huella_archivo(f)] if h is not None]
        if hs:
            out[d.parent.name] = hs
    return out


def _huella_archivo(f: Path) -> Optional[Tuple[float, ...]]:
    try:
        if f.suffix.lower() in (".pdf", ".svg"):
            with fitz.open(str(f)) as d:
                return _silueta(d[0].get_pixmap(alpha=True))
        return _silueta(fitz.Pixmap(str(f)))
    except Exception:  # noqa: BLE001 - un archivo que no es imagen no detiene la revisión
        return None


def _imagen(doc, xref: int):
    """La imagen tal como está guardada en el PDF, con su transparencia (SMask) si la tiene."""
    pix = fitz.Pixmap(doc, xref)
    mascara = doc.xref_get_key(xref, "SMask")
    if mascara[0] == "xref" and not pix.alpha:
        try:
            m = fitz.Pixmap(doc, int(mascara[1].split()[0]))
            if (m.width, m.height) == (pix.width, pix.height):
                if pix.colorspace and pix.colorspace.n not in (1, 3):
                    pix = fitz.Pixmap(fitz.csRGB, pix)
                pix = fitz.Pixmap(pix, m)
        except Exception:  # noqa: BLE001 - sin máscara se usa el fondo de las esquinas
            pass
    return pix


def _logo(pg, proveedor: str, marcas: Dict[str, List[Tuple[float, ...]]]) -> List[Dict[str, Any]]:
    """¿El logo de la portada es el de OTRO proveedor del cliente? El Motor suele poner variantes
    redibujadas del logo (en blanco, recortado, con otras proporciones) que ninguna medida de forma
    confirma como «el mismo», así que solo se marca cuando una imagen de la portada se parece mucho a
    un logo ajeno y claramente más que a los del proveedor. Lo demás (sin logo, logo dudoso) lo ve
    el modelo."""
    propios = marcas.get(proveedor, [])
    ajenos = {k: v for k, v in marcas.items() if k != proveedor}
    if not propios or not ajenos:
        return []
    r = pg.rect
    vistos, sospechoso = set(), ""
    for info in pg.get_image_info(xrefs=True):
        c = fitz.Rect(info["bbox"]) & r
        x = info.get("xref") or 0
        if c.is_empty or min(c.width, c.height) < 20 or c.get_area() > 0.25 * r.get_area() or not x or x in vistos:
            continue
        vistos.add(x)
        try:
            h = _silueta(_imagen(pg.parent, x))
        except Exception:  # noqa: BLE001
            h = None
        if h is None:
            continue
        dp = min(_diferencia(h, ref) for ref in propios)
        if dp <= UMBRAL_LOGO:
            return []  # el logo del proveedor sí está en la portada
        quien, da = min(((k, min(_diferencia(h, ref) for ref in v)) for k, v in ajenos.items()), key=lambda x: x[1])
        if da <= UMBRAL_LOGO and da + MARGEN_LOGO <= dp:
            sospechoso = sospechoso or quien
    if not sospechoso:
        return []
    otro = "un logo del cliente sin proveedor asociado" if sospechoso == "_otros" else f"el logo de «{sospechoso}»"
    return [_h(18, 1, "logo de otro proveedor", "",
               f"El logo de la portada coincide con {otro}, no con el del proveedor que emite.",
               "Logos fuente del cliente entregados con el lote.",
               "El logo debe ser el de la empresa que emite el documento.",
               "Sustituir el logo de la portada por el logo vigente del proveedor.")]


def revisar(ruta: Path, nombre: str, marcas: Optional[Dict[str, List[Tuple[float, ...]]]] = None,
            proveedor: str = "") -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    with fitz.open(str(ruta)) as doc:
        for n, pg in enumerate(doc, start=1):
            renglones = _renglones(pg)
            out += _texto_fuera(n, pg, renglones)
            out += _imagen_fuera(n, pg)
            out += _encimados(n, renglones)
            if n == 1 and marcas:
                out += _logo(pg, proveedor, marcas)
    return [{**h, "archivo": nombre} for h in out]
