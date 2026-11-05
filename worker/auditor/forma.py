"""QA determinista de la skill de auditoría: Bloque 1 (forma) y Bloque 2 (aritmética y cruce
contra la Gobernanza), sin modelo y sin el Motor.

La skill pide que lo determinista lo haga código y que el modelo no lo vuelva a revisar. Aquí
solo va lo que se puede demostrar con el texto extraído; ante la duda no hay hallazgo (regla de
oro). Los puntos visuales (11, 12, 17-20, 27) los revisa Claude con el render; las imágenes
repetidas (20) y el informe repetido (33) se comparan contra todo el lote en consolidar.

No se evalúan aquí: 6 y 7 (firmas: la revisora excluyó casi todos los casos) y 13 (formato
justificado: requiere la geometría de la página).
"""
from __future__ import annotations

import collections
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .extraccion import Documento

TOLERANCIA = 1.00  # pesos: diferencias de redondeo no son hallazgo

RE_MONTO = re.compile(r"\$?\s?(\d{1,3}(?:,\d{3})+|\d+)\.(\d{2})(?!\d)")
RE_PAGINACION = re.compile(r"^\s*(?:p[áa]g(?:ina)?\.?\s*)?(\d{1,3})\s*(?:de|/)\s*(\d{1,3})\s*$", re.I)
RE_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
RE_UUID_ETIQUETA = re.compile(r"(?:uuid|folio\s+fiscal)\s*[:#]?\s*([0-9a-f][0-9a-f\- ]{9,44}[0-9a-f])", re.I)
RE_CORTADO = re.compile(r"[A-Za-zÁÉÍÓÚÑáéíóúñ]{2,}\s?(?:…|\.\.\.)\s*$")
RE_ANUNCIO = re.compile(
    r"\b(?:a\s+continuaci[oó]n|en\s+(?:la|el)\s+siguiente)\b[^.\n]{0,60}?\b(desglose|tabla|cuadro)\b"
    r"(?P<resto>[^.\n]{0,60})", re.I)
RE_FINANCIERO = re.compile(r"financier|econ[oó]mic|importe|costo|monto|precio|cotizaci", re.I)
RE_INDICE = re.compile(r"^\s*(?:[íi]ndice|contenido|tabla de contenido)\s*$", re.I | re.M)

INGLES = {"the", "and", "of", "to", "with", "for", "is", "are", "this", "that", "which", "be", "was",
          "were", "will", "has", "have", "from", "by", "on", "it", "as", "an", "our", "their"}
ESPANOL = {"el", "la", "de", "que", "y", "en", "los", "las", "para", "con", "del", "se", "por", "una",
           "un", "su", "al", "es", "lo", "como", "más", "este", "esta"}


def _h(punto: int, pagina: Any, defecto: str, cita: str, detectado: str, contraste: str, porque: str,
       accion: str) -> Dict[str, Any]:
    return {"origen": "forma", "punto": punto, "pagina": pagina, "defecto": defecto, "cita": cita[:200],
            "detectado": detectado, "contraste": contraste, "porque": porque, "accion": accion}


def _monto(texto: str) -> Optional[float]:
    m = RE_MONTO.search(texto)
    return float(m.group(1).replace(",", "") + "." + m.group(2)) if m else None


def _num(v: Any) -> Optional[float]:
    try:
        return float(str(v).replace("$", "").replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def _f(x: float) -> str:
    return f"${x:,.2f}"


def es_entregable(nombre: str, ficha: Optional[Dict[str, str]] = None) -> bool:
    return "ENTREGABLE" in Path(nombre).name.upper() or "ENTREGABLE" in str((ficha or {}).get("rol", "")).upper()


# ------------------------------------------------------------- Bloque 1
def _hoja_en_blanco(doc: Documento) -> List[Dict[str, Any]]:
    out = []
    for p in doc.paginas[1:-1]:  # interiores: la portada y la última (firmas) no cuentan
        if len(p.texto.strip()) < 15 and p.imagenes == 0 and p.dibujos < 5:
            out.append(_h(1, p.numero, "hoja en blanco", "", f"La página {p.numero} no tiene contenido.",
                          "Páginas del propio documento.", "Una hoja interior vacía resta seriedad al soporte.",
                          f"Eliminar la página {p.numero} o completar su contenido."))
    return out


def _anunciado_no_presente(doc: Documento) -> List[Dict[str, Any]]:
    out = []
    for i, p in enumerate(doc.paginas):
        for m in RE_ANUNCIO.finditer(p.texto):
            despues = p.texto[m.end():] + "\n" + (doc.paginas[i + 1].texto if i + 1 < len(doc.paginas) else "")
            despues = "\n".join(ln for ln in despues.splitlines() if not RE_PAGINACION.match(ln))
            if re.search(r"\d", despues):  # hay cifras después: la tabla o el desglose sí está
                continue
            financiero = bool(RE_FINANCIERO.search(m.group(0)))
            punto = 2 if financiero else 3
            que = "tabla financiera" if financiero else m.group(1).lower()
            out.append(_h(punto, p.numero, f"{que} anunciada y no presente", m.group(0).strip(),
                          f"Anuncia {que} y no aparece en la página ni en la siguiente.",
                          "El propio documento.", "Anuncia un contenido que no entrega.",
                          f"Agregar {que} en la pág. {p.numero} o quitar el anuncio."))
    return out


def _texto_cortado(doc: Documento) -> List[Dict[str, Any]]:
    out = []
    for p in doc.paginas:
        if RE_INDICE.search(p.texto):
            continue
        for ln in p.texto.splitlines():
            s = ln.strip()
            if len(s) <= 140 and RE_CORTADO.search(s) and "...." not in s and not re.search(r"\betc\.{0,3}$", s, re.I):
                out.append(_h(4, p.numero, "texto cortado", s, f"Texto truncado con puntos suspensivos: «{s}».",
                              "El propio documento.", "Un nombre o concepto truncado no identifica la operación.",
                              f"Escribir completo «{s}» (pág. {p.numero})."))
                break  # uno por página basta
    return out


def _numeracion(doc: Documento) -> List[Dict[str, Any]]:
    marcas: List[Tuple[int, int, int]] = []
    for p in doc.paginas:
        for ln in p.texto.splitlines():
            m = RE_PAGINACION.match(ln)
            if m:
                marcas.append((p.numero, int(m.group(1)), int(m.group(2))))
                break
    if len(marcas) < 2:
        return []
    total = len(doc.paginas)
    for pag, n, de in marcas:
        if de != total:
            return [_h(5, pag, "denominador de páginas incorrecto", f"{n} de {de}",
                       f"La numeración dice «{n} de {de}» y el documento tiene {total} páginas.",
                       "Número real de páginas del PDF.", "La numeración no corresponde al documento.",
                       f"Corregir la numeración a «N de {total}».")]
    desfase = marcas[0][1] - marcas[0][0]
    for pag, n, _ in marcas[1:]:
        if n - pag != desfase:
            return [_h(5, pag, "salto en la numeración de páginas", str(n),
                       f"La página {pag} trae el número {n}: hay un salto o hueco en la numeración.",
                       "Secuencia de páginas del PDF.", "Falta o sobra una página en la numeración.",
                       "Revisar la numeración de todo el documento.")]
    return []


def _anomalo(doc: Documento) -> List[Dict[str, Any]]:
    ps = doc.paginas
    sin_texto = [p for p in ps if len(p.texto.strip()) < 30 and p.imagenes > 0]
    if len(ps) >= 3 and len(sin_texto) >= 0.8 * len(ps):
        return [_h(8, "documento", "documento escaneado o como imagen", "",
                   f"{len(sin_texto)} de {len(ps)} páginas son imagen sin texto.",
                   "Texto extraíble del PDF.", "Un documento largo como imagen no se puede verificar ni buscar.",
                   "Generar el PDF con texto (no escaneado).")]
    return []


def _datos_cruzados(doc: Documento, ficha: Dict[str, str]) -> List[Dict[str, Any]]:
    uuid = (ficha.get("uuid") or "").lower()
    if not RE_UUID.fullmatch(uuid):
        return []
    for p in doc.paginas[:2]:  # portada
        for m in RE_UUID.finditer(p.texto):
            if m.group(0).lower() != uuid:
                return [_h(9, p.numero, "UUID de la portada distinto al del folio", m.group(0),
                           f"La portada trae el UUID {m.group(0)}.", f"UUID del folio en la Gobernanza: {uuid}.",
                           "Los datos de la portada no corresponden al expediente.",
                           f"Corregir el UUID de la pág. {p.numero} a {uuid}.")]
    return []


def _otro_idioma(doc: Documento) -> List[Dict[str, Any]]:
    for p in doc.paginas:
        lineas = [ln for ln in p.texto.splitlines() if ln.strip()]
        for i in range(0, len(lineas), 4):
            bloque = " ".join(lineas[i:i + 6])
            palabras = re.findall(r"[a-záéíóúñ]+", bloque.lower())
            if len(bloque) < 200:
                continue
            en = sum(w in INGLES for w in palabras)
            es = sum(w in ESPANOL for w in palabras)
            if en >= 12 and en > 2 * es:
                return [_h(10, p.numero, "párrafo en otro idioma", bloque[:150],
                           "Párrafo de cuerpo en inglés.", "Idioma del resto del documento.",
                           "El soporte debe estar en español.", f"Traducir el párrafo de la pág. {p.numero}.")]
    return []


def _uuid_incompleto(doc: Documento) -> List[Dict[str, Any]]:
    for p in doc.paginas:
        for m in RE_UUID_ETIQUETA.finditer(p.texto):
            valor = m.group(1).strip()
            if "-" in valor and not RE_UUID.search(valor):
                return [_h(15, p.numero, "UUID incompleto", valor,
                           f"El Folio Fiscal «{valor}» no cumple el formato 8-4-4-4-12.",
                           "Formato estándar del UUID del CFDI.", "Un UUID incompleto no identifica el CFDI.",
                           f"Escribir el UUID completo en la pág. {p.numero}.")]
    return []


# ------------------------------------------------------------- Bloque 2
def cifras(doc: Documento) -> Dict[str, Tuple[float, int]]:
    """Subtotal, IVA, retención y total impresos: el último de cada uno (el cuadro de cierre)."""
    out: Dict[str, Tuple[float, int]] = {}
    for p in doc.paginas:
        lineas = [ln.strip() for ln in p.texto.splitlines()]
        for i, ln in enumerate(lineas):
            low = ln.lower()
            if re.match(r"sub\s*-?\s*total\b", low):
                clave = "subtotal"
            elif re.match(r"(i\.?\s*v\.?\s*a\.?|iva)\b.*\bret", low) or re.match(r"ret(enci[oó]n|\.)", low):
                clave = "retencion"
            elif re.match(r"(i\.?\s*v\.?\s*a\.?|iva)\b", low):
                clave = "iva"
            elif re.match(r"(importe\s+)?total\b(?!\s+de\s)", low):
                clave = "total"
            else:
                continue
            for j, cand in enumerate([ln] + lineas[i + 1:i + 3]):  # la cifra va en la línea o justo debajo
                if j and re.match(r"[A-Za-zÁÉÍÓÚÑáéíóúñ]", cand):
                    break  # otra etiqueta: esta no trae cifra
                v = _monto(re.sub(r"\d{1,2}(\.\d+)?\s?%", "", cand))
                if v is not None:
                    out[clave] = (v, p.numero)
                    break
    return out


def _financiero(doc: Documento, ficha: Dict[str, str], nombre: str) -> List[Dict[str, Any]]:
    c = cifras(doc)
    out: List[Dict[str, Any]] = []
    if not c:
        if es_entregable(nombre, ficha) and not RE_MONTO.search("\n".join(p.texto for p in doc.paginas)):
            out.append(_h(22, "documento", "sin cantidad ni desglose", "",
                          "El ENTREGABLE no trae cantidades ni desglose financiero, solo narrativa.",
                          "Catálogo, punto 22.", "Sin cifras no se puede relacionar el documento con el CFDI.",
                          "Agregar el cuadro con cantidad, precio, subtotal, IVA y total."))
        return out

    sub, iva, ret, tot = (c.get(k, (None, None)) for k in ("subtotal", "iva", "retencion", "total"))
    # 23. Aritmética interna
    if sub[0] is not None and tot[0] is not None:
        esperado = sub[0] + (iva[0] or 0) - (ret[0] or 0)
        if abs(esperado - tot[0]) > TOLERANCIA:
            out.append(_h(23, tot[1], "total no cuadra", _f(tot[0]),
                          f"Subtotal {_f(sub[0])} + IVA {_f(iva[0] or 0)}"
                          f"{f' − retención {_f(ret[0])}' if ret[0] else ''} = {_f(esperado)}, "
                          f"y el documento dice total {_f(tot[0])}.",
                          "Cifras del propio documento.", "Las operaciones del cuadro no cuadran.",
                          f"Corregir el total o el desglose de la pág. {tot[1]}."))

    # 21. Contra el espejo (Gobernanza)
    gob = {k: _num(ficha.get(k)) for k in ("subtotal", "iva", "total")}
    for clave, (v, pag) in (("subtotal", sub), ("iva", iva), ("total", tot)):
        g = gob[clave]
        if v is not None and g is not None and abs(v - g) > TOLERANCIA:
            out.append(_h(21, pag, f"{clave} distinto al espejo", _f(v),
                          f"El documento dice {clave} {_f(v)}.",
                          f"Gobernanza del folio {ficha.get('folio', '')}: {clave} {_f(g)}.",
                          "El desglose debe coincidir con el espejo de facturación.",
                          f"Corregir el {clave} de la pág. {pag} a {_f(g)}."))

    # 24. Tratamiento de IVA (solo si el espejo trae el dato)
    g_sub, g_iva = gob["subtotal"], gob["iva"]
    if g_iva is not None and sub[0]:
        doc_iva = iva[0] or 0.0
        if (g_iva == 0) != (doc_iva == 0) or (
                g_sub and g_iva and abs(doc_iva / sub[0] - g_iva / g_sub) > 0.006):
            tasa_g = f"{g_iva / g_sub:.0%}" if g_sub else _f(g_iva)
            tasa_d = f"{doc_iva / sub[0]:.0%}"
            out.append(_h(24, iva[1] or sub[1], "tratamiento de IVA distinto a la Gobernanza", _f(doc_iva),
                          f"El documento aplica IVA {tasa_d} ({_f(doc_iva)}).",
                          f"Gobernanza del folio {ficha.get('folio', '')}: IVA {tasa_g} ({_f(g_iva)}).",
                          "El tipo de IVA debe coincidir con el del CFDI.",
                          f"Ajustar el IVA de la pág. {iva[1] or sub[1]} al tratamiento de la Gobernanza."))
    return out


# ------------------------------------------------------------- entrada
def revisar(doc: Documento, nombre: str, ficha: Dict[str, str]) -> List[Dict[str, Any]]:
    hs: List[Dict[str, Any]] = []
    for fn in (_hoja_en_blanco, _anunciado_no_presente, _texto_cortado, _numeracion, _anomalo,
               _otro_idioma, _uuid_incompleto):
        hs += fn(doc)
    hs += _datos_cruzados(doc, ficha)
    hs += _financiero(doc, ficha, nombre)
    return [{**h, "archivo": nombre} for h in hs]


def folios_sin_entregable(archivos: Iterable[str], fichas: Dict[str, Dict[str, str]],
                          proveedor_de: Dict[str, str]) -> List[Dict[str, Any]]:
    """Punto 14, sobre todo el lote: un folio cuyo expediente no trae ENTREGABLE."""
    folios: Dict[Tuple[str, str], List[str]] = collections.defaultdict(list)
    for a in archivos:
        f = fichas.get(a, {})
        llave = f.get("uuid") or f.get("folio")
        if llave:
            folios[(proveedor_de.get(a, ""), llave)].append(a)
    out = []
    for (_, llave), docs in sorted(folios.items()):
        if not any(es_entregable(a, fichas.get(a)) for a in docs):
            primero = sorted(docs)[0]
            out.append({**_h(14, "expediente", "folio sin ENTREGABLE", "",
                             f"El folio {fichas[primero].get('folio') or llave} solo trae {len(docs)} complemento(s).",
                             "Expediente del folio.", "Sin ENTREGABLE el folio no tiene su soporte principal.",
                             "Agregar el ENTREGABLE del folio."),
                        "origen": "expediente", "archivo": primero})
    return out
