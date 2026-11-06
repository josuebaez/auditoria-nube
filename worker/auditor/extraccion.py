"""Extracción de texto por página, limpieza de boilerplate y render selectivo.

Reglas de eficiencia del catálogo:
  - El PDF entra al modelo como TEXTO, nunca como imagen completa.
  - Encabezados, pies y líneas repetidas se quitan antes de mandar.
  - Solo se renderizan las páginas con imagen o diagrama (puntos visuales),
    y en versiones nuevas solo las que no se revisaron antes (por digest).
"""
from __future__ import annotations

import collections
import hashlib
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

try:
    import pymupdf as fitz  # PyMuPDF >= 1.24
except ImportError:  # pragma: no cover
    import fitz

RE_ESPACIOS = re.compile(r"[ \t\u00a0]+")
RE_NUM_PAGINA = re.compile(r"^\s*(p[áa]g(ina)?\.?\s*)?\d+\s*(de|/)\s*\d+\s*$", re.I)

def normaliza(t: str) -> str:
    t = unicodedata.normalize("NFC", t or "")
    return RE_ESPACIOS.sub(" ", t).strip()


def clave_busqueda(t: str) -> str:
    """Forma tolerante para verificar citas: minúsculas, sin acentos, sin signos."""
    t = unicodedata.normalize("NFKD", (t or "").lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"[^a-z0-9ñ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


@dataclass
class Pagina:
    numero: int
    texto: str
    imagenes: int
    dibujos: int


@dataclass
class Documento:
    nombre: str
    paginas: List[Pagina]
    boilerplate: Set[str] = field(default_factory=set)

    def texto_limpio(self, max_chars: int) -> str:
        partes = []
        total = 0
        for p in self.paginas:
            lineas = [ln for ln in p.texto.splitlines()
                      if ln.strip() and ln.strip() not in self.boilerplate and not RE_NUM_PAGINA.match(ln)]
            bloque = f"=== Página {p.numero} ===\n" + "\n".join(lineas)
            if total + len(bloque) > max_chars:
                restante = max_chars - total
                if restante > 200:
                    partes.append(bloque[:restante] + "\n[... texto recortado por longitud ...]")
                break
            partes.append(bloque)
            total += len(bloque)
        return "\n\n".join(partes)

    def paginas_por_clave(self) -> Dict[int, str]:
        return {p.numero: clave_busqueda(p.texto) for p in self.paginas}

    def dict(self) -> Dict[str, Any]:
        return {"nombre": self.nombre,
                "paginas": [{"n": p.numero, "t": p.texto, "img": p.imagenes, "dib": p.dibujos}
                            for p in self.paginas]}

    @classmethod
    def desde_dict(cls, d: Dict[str, Any]) -> "Documento":
        return cls(d["nombre"], [Pagina(x["n"], x["t"], x.get("img", 0), x.get("dib", 0)) for x in d["paginas"]])


def extraer(ruta: Path, nombre: str) -> Documento:
    paginas: List[Pagina] = []
    with fitz.open(str(ruta)) as doc:
        for i, pg in enumerate(doc, start=1):
            texto = "\n".join(normaliza(x) for x in pg.get_text("text").splitlines())
            try:
                dibujos = len(pg.get_drawings())
            except Exception:  # noqa: BLE001
                dibujos = 0
            paginas.append(Pagina(i, texto, len(pg.get_images(full=True)), dibujos))
    d = Documento(nombre, paginas)
    d.boilerplate = _boilerplate(paginas)
    return d


def _boilerplate(paginas: List[Pagina]) -> Set[str]:
    """Líneas que se repiten en la mitad o más de las páginas (encabezados y pies)."""
    if len(paginas) < 3:
        return set()
    cuenta: collections.Counter = collections.Counter()
    for p in paginas:
        cuenta.update({ln.strip() for ln in p.texto.splitlines() if 3 <= len(ln.strip()) <= 160})
    umbral = max(2, len(paginas) // 2)
    return {ln for ln, n in cuenta.items() if n >= umbral}


def paginas_visuales(doc: Documento, min_dibujos: int) -> List[int]:
    return [p.numero for p in doc.paginas if p.imagenes > 0 or p.dibujos >= min_dibujos]


def render(ruta: Path, paginas: List[int], dpi: int, calidad: int) -> Dict[int, bytes]:
    out: Dict[int, bytes] = {}
    with fitz.open(str(ruta)) as doc:
        for n in paginas:
            pix = doc[n - 1].get_pixmap(dpi=dpi)
            out[n] = pix.tobytes("jpeg", jpg_quality=calidad)
    return out


def digest(datos: bytes) -> str:
    return hashlib.sha1(datos).hexdigest()[:20]


def aplicar_reglas(doc: Documento, reglas: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Reglas deterministas del perfil (regex = verdad): hallazgos ya demostrables."""
    out = []
    vistos = set()
    for r in reglas:
        for p in doc.paginas:
            for m in r["_re"].finditer(p.texto):
                cita = m.group(0)
                clave = (r["punto"], p.numero, cita.lower())
                if clave in vistos:
                    continue
                vistos.add(clave)
                pag = f"pág. {p.numero}"
                out.append({
                    "origen": "regla", "punto": int(r["punto"]), "pagina": p.numero,
                    "defecto": r.get("defecto", ""), "cita": cita,
                    "detectado": f"{r.get('defecto', 'Patrón del catálogo').capitalize()}: «{cita}».",
                    "contraste": r.get("contraste", "Texto del documento contra el catálogo."),
                    "porque": r.get("porque", ""),
                    "accion": r.get("accion", "").format(cita=cita, pagina=pag),
                })
    return out


def verificar_cita(cita: str, pagina: Any, por_pagina: Dict[int, str]) -> Optional[int]:
    """Devuelve la página donde está la cita (corrigiéndola si hace falta) o None."""
    clave = clave_busqueda(cita)
    if len(clave) < 8:
        return pagina if isinstance(pagina, int) else None
    fragmento = clave[:120]
    if isinstance(pagina, int) and fragmento in por_pagina.get(pagina, ""):
        return pagina
    for n, t in por_pagina.items():
        if fragmento in t:
            return n
    # Tolerancia: la extracción a veces parte líneas; probar con las primeras palabras. Las cifras
    # de la cita (años, montos, folios) tienen que estar en esa página: si no, la cita cambió el
    # dato (p. ej. «mayo de 2028» donde el documento dice «mayo de 2026»).
    palabras = fragmento.split()
    if len(palabras) >= 6:
        corto = " ".join(palabras[:6])
        cifras = set(re.findall(r"\d+", fragmento))
        for n, t in por_pagina.items():
            if corto in t and cifras <= set(re.findall(r"\d+", t)):
                return n
    return None


def shingles(texto: str, k: int = 7) -> Set[int]:
    palabras = clave_busqueda(texto).split()
    return {hash(" ".join(palabras[i:i + k])) for i in range(max(0, len(palabras) - k + 1))}


def jaccard(a: Set[int], b: Set[int]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)
