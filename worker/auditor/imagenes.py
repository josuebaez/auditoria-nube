"""Imágenes repetidas y firmas, con código (sin modelo: costo cero).

El catálogo pide imágenes «no repetidas indebidamente» (pto 20 a), pero Claude ve un
documento a la vez y no puede saber si una foto ya salió en otro. Aquí se saca una huella
de cada imagen de cada PDF y se compara contra todo el lote:

  · imagen repetida: la misma foto en dos lugares (otro documento, otro folio o el mismo
    documento). Se reconoce aunque cambie de tamaño o de compresión (huella por parecido).
  · firma repetida: la misma firma dos veces en un mismo documento. Entre documentos es
    normal (la misma persona firma todos) y no se marca.
  · firmas encimadas: dos firmas que se enciman en la página.

No cuentan la portada ni las franjas de encabezado y pie (logos), ni imágenes diminutas.
Todo se ajusta en el perfil (`imagenes_repetidas`). Los casos van al Excel oficial y al
Excel de revisión, donde la revisora confirma si es error o no.
"""
from __future__ import annotations

import collections
import hashlib
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    import pymupdf as fitz
except ImportError:  # pragma: no cover
    import fitz

PALABRAS_FIRMA = ("firma", "responsable", "elaboro", "autorizo", "reviso", "aprobo", "recibio",
                  "vo. bo", "vo.bo", "visto bueno", "atentamente")

POR_OMISION = {"activo": True, "punto": 20, "punto_firma_repetida": 6, "punto_firmas_encimadas": 27,
               "ignorar_portada": True, "banda_encabezado_pie": 0.12, "min_lado_pt": 30,
               "umbral_parecido": 5, "margen_firma_pt": 40, "palabras_firma": list(PALABRAS_FIRMA)}


def config(perfil) -> Dict[str, Any]:
    return {**POR_OMISION, **(perfil.get("imagenes_repetidas") or {})}


def _n(t: str) -> str:
    t = unicodedata.normalize("NFKD", t.lower())
    return "".join(c for c in t if not unicodedata.combining(c))


def _dhash(pg, rect) -> Optional[int]:
    """Huella por parecido (64 bits): compara el brillo de zonas vecinas, así que sobrevive a
    cambios de tamaño y de compresión. None si la imagen es lisa (no sirve para comparar)."""
    try:
        pix = pg.get_pixmap(matrix=fitz.Matrix(36 / rect.width, 32 / rect.height), clip=rect,
                            colorspace=fitz.csGRAY, alpha=False)
    except Exception:  # noqa: BLE001
        return None
    w, h, s = pix.width, pix.height, pix.samples
    if w < 9 or h < 8:
        return None
    medias = []
    for r in range(8):
        fila = []
        for c in range(9):
            ys, ye = r * h // 8, max(r * h // 8 + 1, (r + 1) * h // 8)
            xs, xe = c * w // 9, max(c * w // 9 + 1, (c + 1) * w // 9)
            vals = [s[y * pix.stride + x] for y in range(ys, ye) for x in range(xs, xe)]
            fila.append(sum(vals) / len(vals))
        medias.append(fila)
    planas = [v for f in medias for v in f]
    if max(planas) - min(planas) < 3:
        return None
    bits = 0
    for f in medias:
        for c in range(8):
            bits = (bits << 1) | (f[c] > f[c + 1])
    return bits


def inventario(ruta: Path, cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Las imágenes que cuentan de un PDF, con su huella y si son firma."""
    out: List[Dict[str, Any]] = []
    palabras = [_n(p) for p in cfg["palabras_firma"]]
    with fitz.open(str(ruta)) as doc:
        for i, pg in enumerate(doc, 1):
            if i == 1 and cfg["ignorar_portada"]:
                continue
            alto = pg.rect.height
            banda = alto * float(cfg["banda_encabezado_pie"])
            palabras_pag = None
            for info in pg.get_image_info(hashes=True, xrefs=True):
                r = fitz.Rect(info["bbox"]) & pg.rect
                if r.is_empty or min(r.width, r.height) < float(cfg["min_lado_pt"]):
                    continue
                centro = (r.y0 + r.y1) / 2
                if centro < pg.rect.y0 + banda or centro > pg.rect.y1 - banda:
                    continue  # encabezado o pie: logos
                if palabras_pag is None:
                    palabras_pag = pg.get_text("words")
                mg = float(cfg["margen_firma_pt"])
                zona = r + (-mg, -mg, mg, mg)
                cerca = _n(" ".join(w[4] for w in palabras_pag if fitz.Rect(w[:4]).intersects(zona)))
                digest = info.get("digest")
                out.append({"pagina": i, "bbox": [round(x, 1) for x in r],
                            "md5": digest.hex() if isinstance(digest, (bytes, bytearray)) else None,
                            "dhash": _dhash(pg, r), "plana": _plana(pg, r),
                            "firma": any(p in cerca for p in palabras)})
    return out


def _plana(pg, rect) -> bool:
    """Diagrama, esquema o captura: pocos colores lisos. Con 64×64 muestras y 8 niveles por canal,
    los diagramas del lote de oct-2026 dan 10-17 colores y 95 % en los 6 principales; una fotografía,
    más de 100 colores y cerca de la mitad."""
    try:
        pix = pg.get_pixmap(matrix=fitz.Matrix(64 / rect.width, 64 / rect.height), clip=rect,
                            colorspace=fitz.csRGB, alpha=False)
    except Exception:  # noqa: BLE001
        return False
    s, cuenta = pix.samples, collections.Counter()
    for y in range(pix.height):
        for x in range(pix.width):
            i = y * pix.stride + x * 3
            cuenta[(s[i] // 32, s[i + 1] // 32, s[i + 2] // 32)] += 1
    total = sum(cuenta.values()) or 1
    return len(cuenta) <= 40 and sum(n for _, n in cuenta.most_common(6)) / total >= 0.9


# ------------------------------------------------------------------ comparar
def _distancia(a: Optional[int], b: Optional[int]) -> int:
    return 64 if a is None or b is None else bin(a ^ b).count("1")


def _iguales(x: Dict[str, Any], y: Dict[str, Any], umbral: int, planas_solo_identicas: bool = False) -> bool:
    if x["md5"] and x["md5"] == y["md5"]:
        return True
    # Dos diagramas de la misma plantilla (mismas cajas, otro texto) tienen huellas casi iguales; un
    # diagrama no es fotografía (pto 20), así que entre imágenes planas solo cuenta la copia exacta.
    if planas_solo_identicas and x.get("plana") and y.get("plana"):
        return False
    return _distancia(x["dhash"], y["dhash"]) <= umbral


def _grupos(items: List[Tuple[str, Dict[str, Any]]], umbral: int,
            planas_solo_identicas: bool = False) -> List[List[int]]:
    """Agrupa las imágenes iguales o parecidas. Para no comparar todas contra todas (50,000 PDF),
    la huella se parte en 4 trozos de 16 bits y solo se comparan las que comparten alguno: dos
    huellas a distancia <= 3 (la misma foto reescalada o recomprimida) siempre comparten uno."""
    padre = list(range(len(items)))

    def raiz(i):
        while padre[i] != i:
            padre[i] = padre[padre[i]]
            i = padre[i]
        return i

    cubetas: Dict[Any, List[int]] = collections.defaultdict(list)
    for i, (_, it) in enumerate(items):
        if it["md5"]:
            cubetas[("md5", it["md5"])].append(i)
        if it["dhash"] is not None:
            for b in range(4):
                cubetas[("dh", b, (it["dhash"] >> (16 * b)) & 0xFFFF)].append(i)
    for idx in cubetas.values():
        if len(idx) < 2:
            continue
        for a_pos, a in enumerate(idx):
            for b in idx[a_pos + 1:]:
                if raiz(a) != raiz(b) and _iguales(items[a][1], items[b][1], umbral, planas_solo_identicas):
                    padre[raiz(a)] = raiz(b)
    por_raiz: Dict[int, List[int]] = collections.defaultdict(list)
    for i in range(len(items)):
        por_raiz[raiz(i)].append(i)
    return [g for g in por_raiz.values() if len(g) > 1]


def _id(tipo: str, archivo: str, it: Dict[str, Any]) -> str:
    return hashlib.sha1(f"{tipo}|{archivo}|{it['pagina']}|{it['bbox']}".encode()).hexdigest()[:12]


def comparar(inv: Dict[str, List[Dict[str, Any]]], cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Casos para revisar: imágenes repetidas (todo el lote), firmas repetidas (mismo
    documento) y firmas encimadas."""
    umbral = int(cfg["umbral_parecido"])
    casos: List[Dict[str, Any]] = []
    fotos = [(a, it) for a in sorted(inv) for it in inv[a] if not it["firma"]]
    firmas_por_doc: Dict[str, List[Tuple[str, Dict[str, Any]]]] = collections.defaultdict(list)
    for a in sorted(inv):
        firmas_por_doc[a] += [(a, it) for it in inv[a] if it["firma"]]

    def _agregar(tipo, items, grupo):
        for i in grupo:
            archivo, it = items[i]
            otros = [{"archivo": items[j][0], "pagina": items[j][1]["pagina"], "bbox": items[j][1]["bbox"]}
                     for j in grupo if j != i]
            casos.append({"tipo": tipo, "id": _id(tipo, archivo, it), "archivo": archivo,
                          "pagina": it["pagina"], "bbox": it["bbox"], "coincide": otros[:3]})

    for g in _grupos(fotos, umbral, planas_solo_identicas=True):
        _agregar("imagen_repetida", fotos, sorted(g))
    for firmas in firmas_por_doc.values():
        for g in _grupos(firmas, umbral):
            _agregar("firma_repetida", firmas, sorted(g))
        for i, (a, x) in enumerate(firmas):
            for _, y in firmas[i + 1:]:
                if x["pagina"] != y["pagina"]:
                    continue
                rx, ry = fitz.Rect(x["bbox"]), fitz.Rect(y["bbox"])
                inter = rx & ry
                if not inter.is_empty and inter.get_area() > 0.15 * min(rx.get_area(), ry.get_area()):
                    casos.append({"tipo": "firmas_encimadas", "id": _id("firmas_encimadas", a, x), "archivo": a,
                                  "pagina": x["pagina"], "bbox": list(rx | ry),
                                  "coincide": [{"archivo": a, "pagina": y["pagina"], "bbox": y["bbox"]}]})
    return casos


def _donde(c: Dict[str, Any], o: Dict[str, Any]) -> str:
    if o["archivo"] == c["archivo"]:
        return f"en la página {o['pagina']} de este mismo documento"
    return f"en «{Path(o['archivo']).name}» (pág. {o['pagina']})"


def a_hallazgo(c: Dict[str, Any], cfg: Dict[str, Any]) -> Dict[str, Any]:
    o = c["coincide"][0]
    pag = c["pagina"]
    if c["tipo"] == "imagen_repetida":
        punto, defecto = cfg["punto"], "imagen repetida"
        detectado = f"La imagen de la página {pag} también aparece {_donde(c, o)}."
        porque = "Pto 20 (a): una imagen repetida no demuestra el servicio propio de este documento."
        # Hoja IMÁGENES: se describe qué debe mostrar la imagen correcta, sin el término literal del CFDI.
        accion = (f"Colocar en la pág. {pag} una imagen propia que muestre el bien o servicio realmente "
                  f"prestado en este folio. No reutilizar la imagen que también aparece {_donde(c, o)}.")
    elif c["tipo"] == "firma_repetida":
        punto, defecto = cfg["punto_firma_repetida"], "firma repetida en el documento"
        detectado = f"La firma de la página {pag} se repite {_donde(c, o)}."
        porque = "La misma firma dos veces en un documento indica un área de firmas duplicada."
        accion = f"Dejar una sola vez la firma (pág. {pag} y pág. {o['pagina']})."
    else:
        punto, defecto = cfg["punto_firmas_encimadas"], "firmas encimadas"
        detectado = f"Dos firmas se enciman en la página {pag}."
        porque = "Firmas encimadas no se leen y se ven mal armadas."
        accion = f"Separar las firmas de la pág. {pag} para que cada una quede en su espacio."
    # Control de falsos positivos: qué (detectado), archivo, página, contra qué dato (la otra imagen) y por qué.
    contraste = f"Imagen {_donde(c, o)}, comparada por huella (exacta o por parecido)."
    return {"origen": "imagenes", "punto": int(punto), "archivo": c["archivo"], "pagina": pag, "bbox": c["bbox"],
            "defecto": defecto, "cita": "", "detectado": detectado, "contraste": contraste, "porque": porque,
            "accion": accion, "id_revision": c["id"]}
