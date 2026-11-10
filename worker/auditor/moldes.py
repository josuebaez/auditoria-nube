"""Punto 46 — templetes y esqueletos únicos: el MOLDE del documento, 100 % por código (sin modelo).

Cada documento (ENTREGABLE y cada complemento) debe tener un molde propio. Se mide con tres huellas,
sin lo que sí puede repetirse (logo y membrete, encabezado y pie, firmas, encabezados del desglose):

  texto      tramos de 8 palabras del cuerpo, con los datos variables cambiados por un comodín (nombres,
             RFC, UUID, folios, fechas, montos, cantidades). Coincidencia = tramos compartidos ÷ tramos
             del documento más corto. Con menos de 100 palabras de cuerpo no se mide.
  esqueleto  secuencia de títulos (letra más grande que el cuerpo, o negrita corta). Coincidencia =
             parecido de las dos secuencias (difflib). Solo con 4 títulos o más.
  templete   cada página a 30 dpi en grises con los bloques de texto como rectángulos grises (queda el
             acomodo sin las palabras), en una rejilla de 16 × 22 con su tono (blanco, claro, medio,
             oscuro). Coincidencia = casillas con el mismo tono ÷ casillas no blancas en alguna de las
             dos, promediada en las páginas emparejadas (la portada siempre).

Se compara en tres niveles: mismo proveedor (1), entre proveedores (2, el más grave) y dentro del
folio (3). Dos documentos con 85 % o más en cualquiera de las tres forman par; los pares se unen en
grupos de clones (A≈B y B≈C → A-B-C).
"""
from __future__ import annotations

import collections
import difflib
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

try:
    import pymupdf as fitz
except ImportError:  # pragma: no cover
    import fitz

from .extraccion import clave_busqueda

COLUMNAS, FILAS = 16, 22
BAJOS = sum(1 << (2 * i) for i in range(COLUMNAS * FILAS))  # el bit bajo de cada casilla de 2 bits
MESES = r"enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|setiembre|octubre|noviembre|diciembre"
# Renglones que sí pueden repetirse: firmas y encabezados del desglose financiero.
PERMITIDOS = {"firma", "firmas", "cargo", "nombre", "fecha", "entrega", "recibe de conformidad", "recibe",
              "lugar de recepcion", "nombre y firma", "cantidad", "unidad", "precio unitario", "p u", "pu",
              "subtotal", "iva", "iva 16", "total", "importe", "descripcion", "concepto"}
MEDIDAS = {"texto": "texto", "esqueleto": "esqueleto", "templete": "templete"}
CAMBIO = {"templete": "la portada y el diseño de página", "esqueleto": "el orden de secciones y sus títulos",
          "texto": "los párrafos en los que solo cambian datos"}


@dataclass
class Huella:
    archivo: str
    proveedor: str
    folio: str
    paginas: int
    texto: Optional[frozenset] = None
    titulos: List[str] = field(default_factory=list)      # normalizados
    titulos_vistos: List[str] = field(default_factory=list)  # como están en el documento
    rejillas: List[int] = field(default_factory=list)


def _normal(t: str, variables: List[str]) -> str:
    t = f" {clave_busqueda(t)} "
    for v in variables:
        if v:
            t = t.replace(f" {v} ", " var ")
    t = re.sub(r"\b[0-9a-f]{8}( [0-9a-f]{4}){3} [0-9a-f]{12}\b", " uuid ", t)
    t = re.sub(r"\b[a-zñ]{3,4}\d{6}[a-z0-9]{3}\b", " rfc ", t)
    t = re.sub(rf"\b({MESES})\b", " mes ", t)
    t = re.sub(r"\d+", " n ", t)
    return " ".join(t.split())


def _rejilla(pg, banda: float) -> int:
    """Tono de cada casilla (2 bits) de la página sin palabras: los bloques de texto son grises."""
    pix = pg.get_pixmap(dpi=30, colorspace=fitz.csGRAY, alpha=False)
    w, h, st = pix.width, pix.height, pix.stride
    s = bytearray(pix.samples)
    z = 30 / 72
    for b in pg.get_text("blocks"):
        if b[6] == 0:
            x0, x1 = max(0, int(b[0] * z)), min(w, int(b[2] * z) + 1)
            if x1 > x0:
                gris = bytes([128]) * (x1 - x0)
                for y in range(max(0, int(b[1] * z)), min(h, int(b[3] * z) + 1)):
                    s[y * st + x0:y * st + x1] = gris
    out, i = 0, 0
    for f in range(FILAS):
        y0, y1 = f * h // FILAS, max(f * h // FILAS + 1, (f + 1) * h // FILAS)
        centro = (y0 + y1) / 2 / max(h, 1)
        for c in range(COLUMNAS):
            x0, x1 = c * w // COLUMNAS, max(c * w // COLUMNAS + 1, (c + 1) * w // COLUMNAS)
            tono = 0
            if banda <= centro <= 1 - banda:  # encabezado y pie (logo, membrete) no cuentan
                filas = [s[y * st + x0:y * st + min(x1, w):2] for y in range(y0, min(y1, h), 2)]
                n = sum(len(r) for r in filas)
                m = sum(sum(r) for r in filas) / max(n, 1)
                tono = 0 if m >= 230 else 1 if m >= 170 else 2 if m >= 90 else 3
            out |= tono << (2 * i)
            i += 1
    return out


def huella(doc, archivo: str, proveedor: str, folio: str, variables: List[str], cfg: Dict[str, Any]) -> Huella:
    banda = float(cfg.get("banda_encabezado_pie", 0.12))
    vars_n = sorted({clave_busqueda(v) for v in variables if v and len(clave_busqueda(v)) >= 4}, key=len, reverse=True)
    hu = Huella(archivo, proveedor, folio, len(doc))
    palabras: List[str] = []
    renglones: List[Tuple[float, bool, str]] = []  # (tamaño de letra, negrita, texto)
    for pg in doc:
        alto = pg.rect.height
        for b in pg.get_text("dict")["blocks"]:
            if b.get("type") != 0:
                continue
            for ln in b["lines"]:
                y0, y1 = ln["bbox"][1], ln["bbox"][3]
                if y1 < alto * banda or y0 > alto * (1 - banda):
                    continue
                texto = "".join(sp["text"] for sp in ln["spans"]).strip()
                if not texto or clave_busqueda(texto) in PERMITIDOS:
                    continue
                tam = max(sp["size"] for sp in ln["spans"])
                negrita = all(sp["flags"] & 16 for sp in ln["spans"] if sp["text"].strip())
                renglones.append((tam, negrita, texto))
                palabras += _normal(texto, vars_n).split()
    if len(palabras) >= int(cfg.get("min_palabras", 100)):
        n = 8
        hu.texto = frozenset(" ".join(palabras[i:i + n]) for i in range(len(palabras) - n + 1))
    pesos = collections.Counter()
    for tam, _, texto in renglones:
        pesos[round(tam, 1)] += len(texto)
    cuerpo = pesos.most_common(1)[0][0] if pesos else 10
    for tam, negrita, texto in renglones:
        nw = len(texto.split())
        if 1 <= nw <= 14 and (tam >= cuerpo * 1.15 or (negrita and nw <= 12 and not texto.endswith("."))):
            t = _normal(re.sub(r"^\s*\d+(\.\d+)*\.?\s*", "", texto), vars_n)
            if t and (not hu.titulos or hu.titulos[-1] != t):
                hu.titulos.append(t)
                hu.titulos_vistos.append(texto)
    for i, pg in enumerate(doc):
        if i >= int(cfg.get("max_paginas", 6)):
            break
        hu.rejillas.append(_rejilla(pg, banda))
    return hu


def _texto(a: Huella, b: Huella) -> Optional[float]:
    if not a.texto or not b.texto:
        return None
    return len(a.texto & b.texto) / min(len(a.texto), len(b.texto))


def _esqueleto(a: Huella, b: Huella, minimo: int) -> Optional[float]:
    if len(a.titulos) < minimo or len(b.titulos) < minimo:
        return None
    return difflib.SequenceMatcher(None, a.titulos, b.titulos, autojunk=False).ratio()


def _templete(a: Huella, b: Huella) -> Optional[float]:
    notas = []
    for x, y in zip(a.rejillas, b.rejillas):
        d = x ^ y
        distinto = (d | (d >> 1)) & BAJOS
        con_algo = (x | (x >> 1) | y | (y >> 1)) & BAJOS
        total = con_algo.bit_count()
        if total:
            notas.append((total - (con_algo & distinto).bit_count()) / total)
    return sum(notas) / len(notas) if notas else None


def _titulos_comunes(a: Huella, b: Huella) -> List[str]:
    sm = difflib.SequenceMatcher(None, a.titulos, b.titulos, autojunk=False)
    return [a.titulos_vistos[i] for m in sm.get_matching_blocks() for i in range(m.a, m.a + m.size)]


def comparar(huellas: List[Huella], cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Pares con alguna medida ≥ umbral: {a, b, nivel, texto, esqueleto, templete}."""
    umbral = float(cfg.get("umbral", 0.85))
    minimo = int(cfg.get("min_titulos", 4))
    grande = len(huellas) > int(cfg.get("max_documentos_todos_contra_todos", 1500))
    pares = []
    for i, a in enumerate(huellas):
        for b in huellas[i + 1:]:
            mismo_folio = a.folio and a.folio == b.folio and a.proveedor == b.proveedor
            nivel = 3 if mismo_folio else (1 if a.proveedor == b.proveedor else 2)
            # Lotes muy grandes: entre proveedores solo se comparan documentos del mismo número de páginas.
            if grande and nivel == 2 and a.paginas != b.paginas:
                continue
            m = {"texto": _texto(a, b), "esqueleto": _esqueleto(a, b, minimo), "templete": _templete(a, b)}
            if any(v is not None and v >= umbral for v in m.values()):
                pares.append({"a": a, "b": b, "nivel": nivel, **m})
    return pares


def grupos(pares: List[Dict[str, Any]]) -> List[List[str]]:
    padre: Dict[str, str] = {}

    def raiz(x: str) -> str:
        while padre.setdefault(x, x) != x:
            padre[x] = padre[padre[x]]
            x = padre[x]
        return x
    for p in pares:
        padre[raiz(p["a"].archivo)] = raiz(p["b"].archivo)
    juntos: Dict[str, List[str]] = collections.defaultdict(list)
    for x in list(padre):
        juntos[raiz(x)].append(x)
    return sorted((sorted(v) for v in juntos.values() if len(v) > 1), key=lambda g: (-len(g), g[0]))


def _medidas(p: Dict[str, Any], umbral: float) -> List[Tuple[str, float]]:
    return sorted(((k, p[k]) for k in ("esqueleto", "templete", "texto") if p[k] is not None and p[k] >= umbral),
                  key=lambda x: -x[1])


def hallazgos(huellas: List[Huella], cfg: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[List[Any]]]:
    """Hallazgos del pto 46 (uno por archivo de cada grupo) y las filas de PTO46_GRUPOS.csv."""
    umbral = float(cfg.get("umbral", 0.85))
    pares = comparar(huellas, cfg)
    por_archivo: Dict[str, List[Dict[str, Any]]] = collections.defaultdict(list)
    for p in pares:
        por_archivo[p["a"].archivo].append(p)
        por_archivo[p["b"].archivo].append(p)
    de = {h.archivo: h for h in huellas}
    out: List[Dict[str, Any]] = []
    csv_filas: List[List[Any]] = []
    for gid, miembros in enumerate(grupos(pares), start=1):
        proveedores = sorted({de[a].proveedor for a in miembros})
        for archivo in miembros:
            p = max(por_archivo[archivo], key=lambda x: max(v for _, v in _medidas(x, umbral)))
            otro = p["b"] if p["a"].archivo == archivo else p["a"]
            yo = de[archivo]
            ms = _medidas(p, umbral)
            texto_ms = " y ".join(f"{v:.0%} en {k}" for k, v in ms).replace("%", " %")
            comunes = _titulos_comunes(yo, otro) if p["esqueleto"] is not None else []
            secciones = (" Secciones iguales: " + ", ".join(f"«{t}»" for t in comunes[:6]) + ".") if comunes else ""
            nivel = {1: "mismo proveedor", 2: "entre proveedores", 3: "dentro del folio"}[p["nivel"]]
            out.append({
                "origen": "moldes", "punto": 46, "archivo": archivo, "pagina": "documento",
                "defecto": f"templete o esqueleto repetido · grupo {gid}", "cita": "",
                "detectado": f"Coincide {texto_ms} con «{otro.archivo}» (folio {otro.folio or '?'}, "
                             f"{otro.proveedor}).{secciones}",
                "contraste": f"Molde de «{otro.archivo}» ({nivel}); grupo {gid} de {len(miembros)} documentos.",
                "porque": "Cada documento debe tener un molde propio: el mismo templete o esqueleto con los datos "
                          "cambiados es indicio de que el documento se fabricó para justificar la factura (art. 69-B).",
                "accion": f"Rehacer el molde de «{archivo}»: cambiar {CAMBIO[ms[0][0]]}, que hoy coincide "
                          f"{ms[0][1]:.0%} con «{otro.archivo}», y desarrollar secciones propias de este folio "
                          f"(alcance, actividades y resultados reales). Conservar logo, datos del proveedor y "
                          f"desglose.".replace("%", " %"),
                "grupo46": gid, "grupo46_archivos": len(miembros), "grupo46_proveedores": proveedores,
                "nivel46": p["nivel"]})
    for p in pares:
        csv_filas.append([p["a"].archivo, p["a"].folio, p["a"].proveedor, p["b"].archivo, p["b"].folio,
                          p["b"].proveedor, {1: "mismo proveedor", 2: "entre proveedores", 3: "dentro del folio"}[p["nivel"]]]
                         + [f"{p[k]:.2f}" if p[k] is not None else "" for k in ("texto", "esqueleto", "templete")]
                         + [next((h["grupo46"] for h in out if h["archivo"] == p["a"].archivo), "")])
    return out, csv_filas
