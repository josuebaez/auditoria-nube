"""QA determinista de la skill de auditoría: Bloque 1 (forma), Bloque 2 (aritmética y cruce
contra la Gobernanza) y los cruces exactos de los Bloques 3 a 5, sin modelo y sin el Motor.

La skill pide que lo determinista lo haga código y que el modelo no lo vuelva a revisar. Aquí
solo va lo que se puede demostrar con el texto extraído; ante la duda no hay hallazgo (regla de
oro). Lo que necesita la geometría del PDF (11, 12, 18) lo revisa geometria.py al preparar; las
imágenes repetidas (20) y el informe repetido (33) se comparan contra todo el lote en consolidar.

Cruces de contenido (contexto del lote y Gobernanza espejo): 28 y 40 (fechas imposibles o fuera
del periodo), 29 (régimen societario), 32 (título copiado del CFDI), 34 (datos de otro cliente),
35 (RFC con error), 41 (etiquetas sin valor), 42 y 44 (concepto real y confidencialidad, solo con
espejo). Lo que pide interpretación en esos puntos lo sigue viendo el modelo.

No se evalúan aquí: 6 y 7 (firmas: la revisora excluyó casi todos los casos) y 13 (formato
justificado: requiere la geometría de la página).
"""
from __future__ import annotations

import collections
import datetime as dt
import re
import unicodedata
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .extraccion import Documento, clave_busqueda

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

    # 24. IVA retenido (solo si la Gobernanza trae la columna)
    g_ret = _num(ficha.get("iva_retenido"))
    if g_ret is not None and (g_ret > TOLERANCIA or ret[0]):
        doc_ret = ret[0] or 0.0
        if abs(doc_ret - g_ret) > TOLERANCIA:
            pag_r = ret[1] or tot[1] or sub[1]
            out.append(_h(24, pag_r, "retención de IVA distinta a la Gobernanza", _f(doc_ret),
                          f"El documento {'retiene ' + _f(doc_ret) if doc_ret else 'no muestra retención de IVA'}.",
                          f"Gobernanza del folio {ficha.get('folio', '')}: IVA retenido {_f(g_ret)}.",
                          "La retención de IVA debe coincidir con la del CFDI.",
                          f"Ajustar la retención de IVA de la pág. {pag_r} a {_f(g_ret)} y el total neto."))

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


# ------------------------------------------------- Bloques 3 a 5: cruces exactos
MESES = {"enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7, "agosto": 8,
         "septiembre": 9, "setiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12}
DIAS = ["lunes", "martes", "miercoles", "jueves", "viernes", "sabado", "domingo"]  # date.weekday()
_M = "|".join(MESES)
RE_FECHA_LARGA = re.compile(rf"\b(?:(lunes|martes|mi[eé]rcoles|jueves|viernes|s[aá]bado|domingo),?\s+)?"
                            rf"(\d{{1,2}})\s+de\s+({_M})\s+(?:de|del)\s+(\d{{4}})\b", re.I)
RE_MES_ANIO = re.compile(rf"\b({_M})\s+(?:de\s+|del\s+)?(\d{{4}})\b", re.I)
RE_FECHA_NUM = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")
RE_FUTURO_VALIDO = re.compile(r"vigen|vence|vencimiento|hasta|pr[oó]xim|siguiente|garant|renovaci|caducidad|program",
                              re.I)
RE_PERIODO = re.compile(r"\bper[ií]odo\b", re.I)
RE_HORAS_DIA = re.compile(r"\b(\d{2,3})\s*horas\s*(?:diarias|al\s+d[ií]a|por\s+d[ií]a)", re.I)
RE_RFC = re.compile(r"\b([A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3})\b")
RE_SOCIEDAD = re.compile(r"\b(SAPI DE CV|SAB DE CV|SAS DE CV|S DE RL DE CV|S DE RL|SA DE CV|SAS|SC|AC|SA)\b")
ETIQUETAS = {"cliente", "periodo", "folio", "proveedor", "monto", "rfc", "uuid", "importe", "concepto",
             "rfc del cliente", "folio fiscal"}


def _fecha_cfdi(ficha: Dict[str, str]) -> Optional[dt.date]:
    try:
        return dt.date.fromisoformat(str(ficha.get("fecha") or "")[:10])
    except ValueError:
        return None


def _lineas(doc: Documento):
    for p in doc.paginas:
        lineas = [ln.strip() for ln in p.texto.splitlines() if ln.strip()]
        for i, ln in enumerate(lineas):
            yield p.numero, ln, (lineas[i - 1] if i else "")


def _fechas(doc: Documento, ficha: Dict[str, str]) -> List[Dict[str, Any]]:
    """28: fechas en un año posterior al CFDI o periodo de otro año; 35: fechas u horas imposibles
    (el 40, validación lógica, es de Producción: lo que se encuentra va al punto que corresponda)."""
    f = _fecha_cfdi(ficha)
    out, vistos = [], set()

    def agregar(clave, h):
        if clave not in vistos:
            vistos.add(clave)
            out.append(h)

    for pag, ln, previa in _lineas(doc):
        for m in RE_FECHA_LARGA.finditer(ln):
            dia_sem, d, mes, a = m.groups()
            try:
                fecha = dt.date(int(a), MESES[mes.lower()], int(d))
            except ValueError:
                if 1 <= int(d) <= 31:
                    agregar((35, m.group(0)), _h(35, pag, "fecha inexistente", m.group(0),
                                                 f"La fecha «{m.group(0)}» no existe en el calendario.",
                                                 "Calendario.", "Una fecha imposible le resta credibilidad a la operación.",
                                                 f"Corregir «{m.group(0)}» (pág. {pag}) por la fecha real."))
                continue
            if dia_sem and clave_busqueda(dia_sem) != DIAS[fecha.weekday()]:
                agregar((35, m.group(0)), _h(35, pag, "día de la semana no corresponde a la fecha", m.group(0),
                                             f"«{m.group(0)}»: esa fecha cae en {DIAS[fecha.weekday()]}.",
                                             "Calendario.", "La fecha y el día de la semana no coinciden.",
                                             f"Corregir el día o la fecha en «{m.group(0)}» (pág. {pag})."))
        if f is None:
            continue
        anios = [int(m.group(4)) for m in RE_FECHA_LARGA.finditer(ln)] + \
                [int(m.group(2)) for m in RE_MES_ANIO.finditer(ln)] + [int(m.group(3)) for m in RE_FECHA_NUM.finditer(ln)]
        for a in sorted({a for a in anios if 1990 <= a <= 2100}):
            if a > f.year and not RE_FUTURO_VALIDO.search(ln):
                agregar((28, a), _h(28, pag, "fecha en un año posterior al CFDI", ln,
                                    f"El documento menciona {a}; el CFDI es del {f:%d/%m/%Y}.",
                                    f"Fecha del CFDI en la Gobernanza: {f:%d/%m/%Y}.",
                                    "Una fecha posterior a la factura contradice la temporalidad de la operación.",
                                    f"Corregir el año {a} (pág. {pag}) a {f.year} o a la fecha real de la operación."))
            elif a < f.year and (RE_PERIODO.search(ln) or RE_PERIODO.search(previa)) \
                    and not (a == f.year - 1 and f.month <= 2):
                agregar((28, a), _h(28, pag, "periodo de un año distinto al del CFDI", ln,
                                    f"El periodo dice {a}; el CFDI es del {f:%d/%m/%Y}.",
                                    f"Fecha del CFDI en la Gobernanza: {f:%d/%m/%Y}.",
                                    "El periodo amparado no corresponde a la factura.",
                                    f"Corregir el periodo de la pág. {pag} al de la operación facturada."))
        m = RE_HORAS_DIA.search(ln)
        if m and int(m.group(1)) > 24:
            agregar((35, m.group(0)), _h(35, pag, "más de 24 horas al día", m.group(0),
                                         f"El documento dice «{m.group(0)}».", "Un día tiene 24 horas.",
                                         "Una cantidad imposible resta credibilidad.",
                                         f"Corregir «{m.group(0)}» (pág. {pag})."))
    return out


def _soc(t: str) -> str:
    """Texto para comparar razones sociales: mayúsculas, sin acentos ni puntos ni comas."""
    t = "".join(c for c in unicodedata.normalize("NFKD", t or "") if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", re.sub(r"[.,]", "", t.upper())).strip()


def _base_y_sociedad(nombre: str) -> Tuple[str, str]:
    n = _soc(nombre)
    m = None
    for m in RE_SOCIEDAD.finditer(n):
        pass
    if m is None or n[m.end():].strip():
        return n, ""
    return n[:m.start()].strip(), m.group(1)


def _regimen_societario(doc: Documento, ficha: Dict[str, str]) -> List[Dict[str, Any]]:
    """29: el documento escribe la razón social con otro tipo de sociedad que la Gobernanza."""
    out = []
    for quien in ("proveedor", "cliente_final"):
        base, esperado = _base_y_sociedad(ficha.get(quien, ""))
        if not esperado or len(base) < 4:
            continue
        patron = re.compile(re.escape(base) + r"\s+" + RE_SOCIEDAD.pattern)
        for pag, ln, _ in _lineas(doc):
            m = patron.search(_soc(ln))
            if m and m.group(1) != esperado:
                out.append(_h(29, pag, "tipo de sociedad distinto al del CFDI", ln,
                              f"El documento dice «{base} {m.group(1)}».",
                              f"Gobernanza: {ficha.get(quien)}.",
                              "El régimen societario debe coincidir con el del CFDI.",
                              f"Corregir «{m.group(1)}» por «{esperado}» en la pág. {pag}."))
                break
    return out


def _nombre_base(nombre: str) -> str:
    return clave_busqueda(_base_y_sociedad(nombre)[0])


def _otro_cliente(doc: Documento, ficha: Dict[str, str], otros: List[Dict[str, str]]) -> List[Dict[str, Any]]:
    """34: el documento trae el RFC o el nombre de otro cliente del lote."""
    propios_rfc = {ficha.get("rfc_receptor", "").upper(), ficha.get("rfc_emisor", "").upper()} - {""}
    propios = [x for x in (_nombre_base(ficha.get("cliente_final", "")), _nombre_base(ficha.get("proveedor", ""))) if x]
    out, vistos = [], set()
    for o in otros:
        rfc, nom = (o.get("rfc") or "").upper(), _nombre_base(o.get("cliente") or "")
        if (rfc and rfc in propios_rfc) or (nom and any(nom in p or p in nom for p in propios)):
            continue  # es el mismo cliente (o el proveedor) con otro folio
        for p in doc.paginas:
            cita = None
            if rfc and rfc in {m.group(1) for m in RE_RFC.finditer(p.texto.upper())}:
                cita = rfc
            elif len(nom) >= 8 and f" {nom} " in f" {clave_busqueda(p.texto)} ":
                cita = o.get("cliente")
            if cita and (rfc or nom) not in vistos:
                vistos.add(rfc or nom)
                out.append(_h(34, p.numero, "dato de otro cliente del lote", cita,
                              f"El documento menciona «{cita}», que es de otro folio del lote.",
                              f"Cliente de este folio en la Gobernanza: {ficha.get('cliente_final', '')}.",
                              "El soporte no debe nombrar a un cliente que pertenece a otro folio.",
                              f"Quitar «{cita}» de la pág. {p.numero} y poner los datos de "
                              f"{ficha.get('cliente_final', 'este cliente')}."))
                break
    return out


def _distancia(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _rfc_con_error(doc: Documento, ficha: Dict[str, str], otros_rfc: set) -> List[Dict[str, Any]]:
    """35: un RFC casi igual al del cliente o del proveedor (error de captura)."""
    propios = {ficha.get("rfc_receptor", "").upper(): "cliente", ficha.get("rfc_emisor", "").upper(): "proveedor"}
    propios.pop("", None)
    for p in doc.paginas:
        for m in RE_RFC.finditer(p.texto.upper()):
            r = m.group(1)
            if r in propios or r in otros_rfc:
                continue
            for bueno, quien in propios.items():
                if len(r) == len(bueno) and 1 <= _distancia(r, bueno) <= 2:
                    return [_h(35, p.numero, f"RFC del {quien} con error", r,
                               f"El documento escribe el RFC «{r}».", f"RFC del {quien} en la Gobernanza: {bueno}.",
                               "Un RFC mal escrito no identifica al contribuyente.",
                               f"Corregir «{r}» por «{bueno}» en la pág. {p.numero}.")]
    return []


def _es_titulo_mayusculas(t: str) -> bool:
    letras = [c for c in t if c.isalpha()]
    return len(letras) >= 15 and sum(c.isupper() for c in letras) / len(letras) > 0.85


def _titulo_cfdi(doc: Documento, ficha: Dict[str, str]) -> List[Dict[str, Any]]:
    """32: el título de la portada copia el concepto del CFDI en mayúsculas sostenidas o con su
    clave SAT. Solo la portada: en la tabla de identificación el concepto literal es lo correcto."""
    concepto = ficha.get("concepto", "")
    c = clave_busqueda(concepto)
    if len(c) < 12 or not doc.paginas:
        return []
    palabras = set(c.split())
    p = doc.paginas[0]
    lineas = [x.strip() for x in p.texto.splitlines() if x.strip()]
    for i, ln in enumerate(lineas):
        k = clave_busqueda(ln)
        if not k or len(ln) > 160 or (i and _etiqueta(lineas[i - 1]) == "concepto"):
            continue
        if _es_titulo_mayusculas(concepto) and _es_titulo_mayusculas(ln) and (k == c or (len(c) >= 25 and c in k)):
            return [_h(32, p.numero, "título copiado del CFDI en mayúsculas", ln,
                       "El título reproduce el concepto del CFDI tal cual, en mayúsculas sostenidas.",
                       f"Concepto del CFDI: «{concepto}».",
                       "El título debe describir el servicio real, no arrastrar el formato del CFDI.",
                       f"Redactar el título de la pág. {p.numero} en tipo oración, describiendo el servicio.")]
        clave_sat = re.search(r"(?<![\w-])\d{8}(?![\w-])", ln)  # no un trozo de UUID o de serie
        if clave_sat and len(palabras & set(k.split())) >= 3:
            return [_h(32, p.numero, "clave del CFDI en el título", ln,
                       f"El título trae la clave «{clave_sat.group(0)}» copiada del CFDI.",
                       f"Concepto del CFDI: «{concepto}».",
                       "El título no debe arrastrar claves ni códigos del CFDI.",
                       f"Quitar «{clave_sat.group(0)}» del título de la pág. {p.numero}.")]
    return []


def _etiqueta(ln: str) -> Optional[str]:
    s = ln.strip().rstrip(":").strip()
    if re.fullmatch(r"(?:\S ){2,}\S", s):  # «C L I E N T E»: letras espaciadas
        s = s.replace(" ", "")
    k = clave_busqueda(s)
    return k if k in ETIQUETAS else None


def _valores_esperados(etiqueta: str, ficha: Dict[str, str]) -> List[str]:
    """Cómo se vería en la página el dato de la Gobernanza que va con la etiqueta."""
    f = _fecha_cfdi(ficha)
    total = _num(ficha.get("total"))
    por_etiqueta = {
        "cliente": [_nombre_base(ficha.get("cliente_final", ""))],
        "proveedor": [_nombre_base(ficha.get("proveedor", ""))],
        "folio": [clave_busqueda(ficha.get("folio", ""))],
        "periodo": [m for m, n in MESES.items() if f and n == f.month],
        "rfc": [clave_busqueda(ficha.get("rfc_emisor", "")), clave_busqueda(ficha.get("rfc_receptor", ""))],
        "rfc del cliente": [clave_busqueda(ficha.get("rfc_receptor", ""))],
        "uuid": [clave_busqueda(ficha.get("uuid", ""))[:8]],
        "folio fiscal": [clave_busqueda(ficha.get("uuid", ""))[:8]],
        "monto": [clave_busqueda(f"{total:,.2f}")] if total else [],
        "importe": [clave_busqueda(f"{total:,.2f}")] if total else [],
        "concepto": _segmentos(ficha.get("concepto", ""))[:1],
    }
    return [v for v in por_etiqueta.get(etiqueta, []) if v]


def _etiquetas_vacias(doc: Documento, ficha: Dict[str, str]) -> List[Dict[str, Any]]:
    """41: dos o más etiquetas de datos sin su valor (molde sin llenar). Las portadas suelen poner
    las etiquetas en columna y los valores después: solo cuenta la etiqueta cuyo dato de la
    Gobernanza tampoco está en la página."""
    for p in doc.paginas:
        lineas = [ln for ln in p.texto.splitlines() if ln.strip()]
        texto = f" {clave_busqueda(p.texto)} "
        vacias = []
        for i, ln in enumerate(lineas):
            e = _etiqueta(ln)
            if not e or not (i + 1 == len(lineas) or _etiqueta(lineas[i + 1])):
                continue
            esperados = _valores_esperados(e, ficha)
            if esperados and not any(f" {v} " in texto or v in texto for v in esperados):
                vacias.append(ln.strip())
        if len(vacias) >= 2:
            cita = " / ".join(vacias[:4])
            return [_h(41, p.numero, "etiquetas sin valor", cita,
                       f"Las etiquetas «{cita}» no traen su dato.", "Texto del documento.",
                       "El molde quedó sin llenar: el documento no está personalizado.",
                       f"Llenar en la pág. {p.numero} los datos de {cita.lower()} del folio.")]
    return []


def _segmentos(concepto: str) -> List[str]:
    return [s for s in (clave_busqueda(x) for x in re.split(r"[;\n]", concepto or "")) if len(s) >= 8]


def _concepto_real(doc: Documento, ficha: Dict[str, str], espejo: Dict[str, str]) -> List[Dict[str, Any]]:
    """42 (solo con espejo): portada y tabla llevan el concepto real LITERAL, no el espejo."""
    real = espejo.get("concepto_real") or ficha.get("concepto", "")
    segs = _segmentos(real)
    if not segs:
        return []
    out = []
    portada = clave_busqueda(doc.paginas[0].texto) if doc.paginas else ""
    resto = clave_busqueda(" ".join(p.texto for p in doc.paginas[1:]))
    espejo_k = clave_busqueda(espejo.get("concepto_espejo", ""))
    for donde, texto, pag in (("portada", portada, 1), ("tabla", resto, "documento")):
        if all(s in texto for s in segs):
            continue
        con_espejo = len(espejo_k) >= 8 and espejo_k in texto
        out.append(_h(42, pag, f"{donde} sin el concepto real literal", espejo.get("concepto_espejo", "") if con_espejo else "",
                      f"La {donde} {'lleva el concepto espejo' if con_espejo else 'no trae el concepto real literal'}.",
                      f"Gobernanza: «{real}».",
                      "Portada y tabla deben llevar el concepto literal de la Gobernanza normal.",
                      f"Poner en la {donde} el concepto «{real}» tal cual."))
    return out


def _confidencialidad(doc: Documento, ficha: Dict[str, str], espejo: Dict[str, str]) -> List[Dict[str, Any]]:
    """44 (solo con espejo): los nombres de «tratamiento de marca/proyecto» no van en la narrativa."""
    marcas = [m.strip() for m in re.split(r"[;,/|\n]", espejo.get("tratamiento_marca", "")) if len(clave_busqueda(m)) >= 4]
    segs = _segmentos(espejo.get("concepto_real") or ficha.get("concepto", ""))
    out = []
    for marca in marcas:
        k = clave_busqueda(marca)
        for pag, ln, _ in _lineas(doc):
            kl = clave_busqueda(ln)
            if f" {k} " in f" {kl} " and not any(s in kl or kl in s for s in segs):  # en la cita de la tabla sí va
                out.append(_h(44, pag, "nombre confidencial en la narrativa", ln,
                              f"La narrativa menciona «{marca}».", "Gobernanza espejo: tratamiento de marca/proyecto.",
                              "Ese nombre solo puede aparecer en la cita literal de la tabla.",
                              f"Quitar «{marca}» de la pág. {pag} o sustituirlo por una referencia genérica."))
                break
    return out


# ------------------------------------------------- Pto 25: ortografía (tildes)
# Solo lo inequívoco: palabras que sin tilde no existen. Quedan fuera las que sin tilde son otra
# palabra válida, casi siempre un verbo (publico, numero, practica, calculo, limite, tramite, articulo,
# titulo, maquina, especifica, diagnostico, transito, periodo, mas, solo, este…): esas las juzgaría el
# contexto, y una falsa alarma cuesta más que una omisión.
TILDES = {w.replace("á", "a").replace("é", "e").replace("í", "i").replace("ó", "o").replace("ú", "u"): w
          for w in """técnico técnica técnicos técnicas análisis también después además través según así aquí allí
          área áreas código códigos método métodos metodología tecnología energía garantía garantías compañía
          compañías categoría categorías auditoría auditorías económico económica económicos económicas básico
          básica básicos básicas único única únicos únicas eléctrico eléctrica eléctricos eléctricas logística
          estratégico estratégica estratégicos estratégicas jurídico jurídica jurídicos jurídicas lógico lógica
          histórico histórica teléfono teléfonos crédito créditos régimen cálculos gráfico gráfica
          gráficos gráficas diagnósticos órgano órganos característica características
          específicos físico física físicos físicas químico química
          químicos químicas mecánico mecánica mecánicos mecánicas automático automática automáticos automáticas
          sistemático sistemática periódico periódica periódicos periódicas
          vehículo vehículos artículos capítulos títulos
          próximo próxima próximos próximas mínimo mínima máximo máxima óptimo óptima rápido rápida
          fácil difícil útil útiles móvil móviles días día""".split()}
RE_PALABRA = re.compile(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]{4,}")


def _mismo_caso(original: str, correcta: str) -> str:
    if original.isupper():
        return correcta.upper()
    if original[:1].isupper():
        return correcta[:1].upper() + correcta[1:]
    return correcta


def ortografia(doc: Documento, ficha: Dict[str, str]) -> List[Dict[str, Any]]:
    """Faltas de tilde, una por palabra y página. Las palabras que vienen literales del CFDI
    (concepto, proveedor, cliente) no cuentan: la portada y la tabla deben copiarlas tal cual (pto 42)."""
    literales = set(clave_busqueda(" ".join(str(ficha.get(k) or "") for k in
                                            ("concepto", "proveedor", "cliente_final"))).split())
    out, vistos = [], set()
    for p in doc.paginas:
        for m in RE_PALABRA.finditer(p.texto):
            w = m.group(0)
            low = w.lower()
            if any(c in low for c in "áéíóú") or clave_busqueda(low) in literales:
                continue
            if len(low) >= 6 and low.endswith(("cion", "sion")):
                correcta = low[:-2] + "ón"
            else:
                correcta = TILDES.get(low)
            if not correcta or (p.numero, low) in vistos:
                continue
            vistos.add((p.numero, low))
            correcta = _mismo_caso(w, correcta)
            out.append({**_h(25, p.numero, "falta de tilde", w, f"«{w}» va con tilde: «{correcta}».",
                             "Ortografía del español.", "Falta de ortografía (pto 25).",
                             f"({w}) por ({correcta})"),
                        "ortografia": True, "palabra": w, "correcta": correcta})
    return out


# ------------------------------------------------------------- entrada
def revisar(doc: Documento, nombre: str, ficha: Dict[str, str],
            contexto: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """`contexto`: {"otros": [{cliente, rfc}] de los demás folios del lote, "espejo": ficha de la
    Gobernanza espejo del folio o None}."""
    contexto = contexto or {}
    otros = contexto.get("otros") or []
    hs: List[Dict[str, Any]] = []
    for fn in (_hoja_en_blanco, _anunciado_no_presente, _texto_cortado, _numeracion, _anomalo,
               _otro_idioma, _uuid_incompleto):
        hs += fn(doc)
    hs += _etiquetas_vacias(doc, ficha)
    hs += _datos_cruzados(doc, ficha)
    hs += _financiero(doc, ficha, nombre)
    hs += _fechas(doc, ficha)
    hs += _regimen_societario(doc, ficha)
    hs += _titulo_cfdi(doc, ficha)
    hs += _otro_cliente(doc, ficha, otros)
    hs += _rfc_con_error(doc, ficha, {(o.get("rfc") or "").upper() for o in otros} - {""})
    if contexto.get("espejo"):
        hs += _concepto_real(doc, ficha, contexto["espejo"])
        hs += _confidencialidad(doc, ficha, contexto["espejo"])
    if contexto.get("ortografia"):
        hs += ortografia(doc, ficha)
    return [{**h, "archivo": nombre} for h in hs]


def folios_sin_entregable(archivos: Iterable[str], fichas: Dict[str, Dict[str, str]],
                          proveedor_de: Dict[str, str], tipo_documental=None) -> List[Dict[str, Any]]:
    """Punto 14, sobre todo el lote: un folio cuyo expediente no trae ENTREGABLE. `tipo_documental`:
    función (folio, uuid) → tipo de la Gobernanza espejo; el tipo «D» puede no traer entregable."""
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
            f = fichas.get(primero, {})
            if tipo_documental and str(tipo_documental(f.get("folio", ""), f.get("uuid", "")) or "").strip().upper() == "D":
                continue
            out.append({**_h(14, "expediente", "folio sin ENTREGABLE", "",
                             f"El folio {fichas[primero].get('folio') or llave} solo trae {len(docs)} complemento(s).",
                             "Expediente del folio.", "Sin ENTREGABLE el folio no tiene su soporte principal.",
                             "Agregar el ENTREGABLE del folio."),
                        "origen": "expediente", "archivo": primero})
    return out
