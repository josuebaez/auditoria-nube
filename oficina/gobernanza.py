"""Plan y universo del Motor armados con la Gobernanza del cliente.

Para PDF que ya llegan hechos (p. ej. por Drive): cada PDF se liga a su factura de la hoja
«RELACIÓN FACTURAS» por proveedor y folio; el código de 8 caracteres del nombre (inicio del UUID,
o md5 del UUID en lotes anteriores) se usa como comprobación. La auditoría contrasta cada PDF
contra el registro oficial de facturas, no contra los datos de quien lo generó.

Nombres que reconoce:
  …/<PROVEEDOR>/prov - ROL - FOLIO - xxxxxxxx.pdf           (el del Motor; puede ir en subcarpetas)
  …/<PROVEEDOR>/…/FAC-FOLIO_xxxxxxxx/ENTREGABLE.pdf         (una carpeta por factura)
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

HOJA = "RELACIÓN FACTURAS"

# Encabezados aceptados por campo (la Gobernanza ha cambiado de columnas entre periodos).
COLUMNAS = {
    "emisor": ("proveedor (emisor)", "empresa (emisor)", "proveedor", "emisor"),
    "tipo": ("tipo",),
    "serie": ("serie",),
    "folio": ("folio",),
    "uuid": ("uuid",),
    "fecha": ("fecha", "fecha timbrado"),
    "receptor": ("cliente final (receptor)", "cliente (receptor)", "receptor", "cliente final"),
    "receptor_rfc": ("rfc receptor", "rfc cliente final"),
    "concepto": ("concepto", "descripción", "descripcion"),
    "cantidad": ("cantidad",),
    "unidad": ("unidad",),
    "subtotal": ("subtotal",),
    "iva": ("iva", "iva trasladado", "iva (trasladado)"),
    "iva_retenido": ("iva retenido", "iva (retenido)"),
    "isr_retenido": ("isr retenido", "isr (retenido)"),
    "total": ("total",),
    "estatus": ("estatus sat", "estatus"),
}
OBLIGATORIAS = ("emisor", "tipo", "folio", "uuid")
RE_CARPETA_FACTURA = re.compile(r"^[A-Z]*-?(\d+)_([0-9a-f]{8})$", re.I)


class GobernanzaInvalida(Exception):
    pass


def _llave(texto: str) -> str:
    t = unicodedata.normalize("NFKD", str(texto)).encode("ascii", "ignore").decode().upper()
    return re.sub(r"[^A-Z0-9 ]", " ", t).split(",")[0].strip()


def _prov_coincide(carpeta: str, emisor: str) -> bool:
    a, b = " ".join(_llave(carpeta).split()), " ".join(_llave(emisor).split())
    return bool(a) and (b.startswith(a) or a.startswith(" ".join(b.split()[:2])))


def proveedor_id(emisor: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", _llave(emisor).lower()).strip("-")


# Palabras que no distinguen a un proveedor de otro al asociar un logo por el nombre del archivo.
_GENERICAS = {"LOGO", "LOGOS", "FACTURA", "S", "A", "DE", "C", "V", "Y", "SA", "CV", "RL", "R", "L", "SERVICIOS",
              "COMERCIALIZADORA", "CONSTRUCTORA", "ARRENDADORA", "CONSULTORES", "AGENTE", "MARKETING",
              "PUBLICIDAD", "GRUPO", "SEGUROS", "PNG", "JPG", "JPEG"}


def _distintivas(texto: str) -> set:
    return {w for w in _llave(re.sub(r"[_\-.]", " ", texto)).split() if w not in _GENERICAS and not w.isdigit()}


def emisor_de_logo(archivo: str, emisores: Iterable[str]) -> Optional[str]:
    """El emisor al que pertenece un logo por su nombre («8. LOGO SL STUDIO FACTURA.jpg» → SOLARIS
    STUDIO S.A. DE C.V.): el único que comparte una palabra distintiva. None si ninguno o varios."""
    p = _distintivas(Path(archivo).stem)
    cand = {e for e in emisores if p & _distintivas(e)}
    return cand.pop() if len(cand) == 1 else None


def _num(x):
    try:
        return f"{float(x):.2f}"
    except (TypeError, ValueError):
        return ""


def _folio(x) -> str:
    return str(x).strip().removesuffix(".0") if x is not None else ""


def _encabezado(fila) -> Dict[str, int]:
    nombres = [str(c or "").strip().lower() for c in fila]
    out = {}
    for campo, opciones in COLUMNAS.items():
        for op in opciones:
            i = next((i for i, n in enumerate(nombres) if n == op or (campo == "concepto" and n.startswith(op))), None)
            if i is not None:
                out[campo] = i
                break
    return out


def leer_gobernanza(ruta: Path) -> List[Dict[str, Any]]:
    from openpyxl import load_workbook
    wb = load_workbook(ruta, read_only=True, data_only=True)
    if HOJA not in wb.sheetnames:
        raise GobernanzaInvalida(f"{ruta.name}: no tiene la hoja «{HOJA}»")
    filas = list(wb[HOJA].iter_rows(values_only=True))
    col = next((c for c in (_encabezado(f) for f in filas[:10]) if all(k in c for k in OBLIGATORIAS)), None)
    if not col:
        raise GobernanzaInvalida(f"{ruta.name}: la hoja «{HOJA}» no tiene las columnas "
                                 f"{', '.join(OBLIGATORIAS)} (¿cambió el formato?)")

    def v(r, campo):
        i = col.get(campo)
        return r[i] if i is not None and i < len(r) else None

    out = []
    for r in filas:
        tipo = str(v(r, "tipo") or "").strip()
        # Los REP (complementos de pago) no se auditan, pero se leen: si traen entregable, es hallazgo
        # para retirarlo (catálogo, «Alcance»). Nómina y egresos no van.
        rep = tipo.lower().startswith("pago")
        if (tipo == "Ingreso" or rep) and v(r, "uuid") and len(str(v(r, "uuid"))) > 30:
            out.append({k: v(r, k) for k in COLUMNAS} | {"folio": _folio(v(r, "folio")),
                                                        "uuid": str(v(r, "uuid")).strip().upper(),
                                                        "fecha": str(v(r, "fecha") or "")[:10], "rep": rep})
    if not any(not f["rep"] for f in out):
        raise GobernanzaInvalida(f"{ruta.name}: la hoja «{HOJA}» no trae facturas de Ingreso con UUID")
    return out


def _rol(texto: str) -> str:
    t = re.sub(r"\s+", "", str(texto)).upper()
    m = re.match(r"COMPLEMENTO(\d+)$", t)
    return f"COMPLEMENTO{m.group(1)}" if m else t


def identificar(pdf: Path, raiz: Optional[Path] = None) -> Tuple[Optional[Dict[str, Any]], str]:
    """Rol, folio, código y posibles nombres de proveedor de un PDF, según su nombre o su carpeta."""
    carpetas = list(pdf.relative_to(raiz).parts[:-1]) if raiz else [pdf.parent.name]
    partes = pdf.stem.split(" - ")
    if len(partes) == 4:
        return {"rol": _rol(partes[1]), "folio": partes[2].strip(), "codigo": partes[3].strip().lower(),
                "proveedores": [partes[0]] + carpetas}, ""
    m = RE_CARPETA_FACTURA.match(pdf.parent.name)
    if m:
        return {"rol": _rol(pdf.stem), "folio": m.group(1), "codigo": m.group(2).lower(),
                "proveedores": carpetas[:-1]}, ""
    # «…/<PROVEEDOR>/296/296 RECIBO.pdf»: carpeta con el folio y el folio al inicio del nombre (sin código).
    folio = pdf.parent.name.strip()
    if folio.isdigit() and pdf.stem.startswith(folio + " "):
        return {"rol": _rol(pdf.stem[len(folio) + 1:]), "folio": folio, "codigo": "",
                "proveedores": carpetas[:-1]}, ""
    return None, ("el nombre no sigue «proveedor - ROL - folio - código.pdf» ni está en una carpeta "
                  "FAC-folio_código o <folio>/«folio ROL.pdf»")


def _codigo_ok(codigo: str, uuid: str) -> bool:
    u = uuid.lower()
    return codigo in {u[:8], hashlib.md5(u.encode()).hexdigest()[:8], hashlib.md5(u.upper().encode()).hexdigest()[:8]}


def ubicar(pdf: Path, facturas: List[Dict[str, Any]], raiz: Optional[Path] = None
           ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], str]:
    """(factura, identificación, motivo): la factura del PDF, o None y por qué no se encontró."""
    info, motivo = identificar(pdf, raiz)
    if not info:
        return None, None, motivo
    # La carpeta puede llevar el nombre del proveedor o el del cliente final (entregas organizadas por
    # cliente: «<CLIENTE>/<folio>/<folio> ROL.pdf»); el folio tiene que coincidir siempre.
    cand = [f for f in facturas if f["folio"] == info["folio"]
            and any(_prov_coincide(p, f["emisor"]) or (f.get("receptor") and _prov_coincide(p, str(f["receptor"])))
                    for p in info["proveedores"])]
    if len(cand) > 1:  # el código desempata (folios iguales de un mismo proveedor en series distintas)
        cand = [f for f in cand if _codigo_ok(info["codigo"], f["uuid"])] or cand
    if len(cand) > 1:  # un REP con el mismo folio que una factura: el documento es de la factura
        cand = [f for f in cand if not f.get("rep")] or cand
    if not cand:
        return None, info, f"no hay factura del folio {info['folio']} de ese proveedor en la Gobernanza"
    if len(cand) > 1:
        return None, info, f"el folio {info['folio']} aparece {len(cand)} veces en la Gobernanza"
    return cand[0], info, ""


def factura_de(pdf: Path, facturas: List[Dict[str, Any]], raiz: Optional[Path] = None):
    f, _, motivo = ubicar(pdf, facturas, raiz)
    return f, motivo


def nombre_canonico(f: Dict[str, Any], info: Dict[str, Any]) -> str:
    """«<PROVEEDOR>/proveedor - ROL - folio - código.pdf»: el Motor ubica los PDF por nombre, que
    debe ser único en todo el lote (en carpetas FAC-… todos se llaman ENTREGABLE.pdf)."""
    prov = " ".join(_llave(str(f["emisor"]).split(",")[0]).split())  # sin «S.A. de C.V.»
    codigo = info["codigo"] or f["uuid"].lower()[:8]  # sin código en el nombre: el inicio del UUID
    return f"{prov}/{prov.lower()} - {info['rol']} - {f['folio']} - {codigo}.pdf"


def _concepto(texto: str) -> Tuple[str, str, str]:
    """(cantidad, unidad, descripción) de «• 1 servicio — desc» o «9|servicio|desc|$precio»."""
    t = re.sub(r"^[•\s]*", "", str(texto or ""))
    if "|" in t:
        p = [x.strip() for x in t.split("|")]
        return (p[0] or "1"), (p[1] if len(p) > 1 else ""), (p[2] if len(p) > 2 else t)
    m = re.match(r"(\d+(?:\.\d+)?)\s+(\w+)\s+—\s+(.*)", t, re.S)
    return (m.group(1), m.group(2), m.group(3)) if m else ("1", "", t)


def armar_datos(pdfs: Iterable[Path], facturas: List[Dict[str, Any]], datos: Path, periodo: str,
                avisar=print) -> Tuple[int, int, List[str]]:
    """Escribe <datos>/meses/<periodo>/trabajo/{plan,universe}.jsonl para PDF con nombre del Motor
    («prov - ROL - folio - código»). Devuelve (documentos en el plan, facturas, PDF sin factura)."""
    plan, uni, sin = [], {}, []
    for p in sorted(pdfs):
        f, info, _motivo = ubicar(p, facturas)
        if not f or len(p.stem.split(" - ")) != 4:
            sin.append(p.name)
            continue
        rol, folio = info["rol"], f["folio"]
        oid = f["uuid"].lower()
        if not _codigo_ok(info["codigo"], f["uuid"]):
            avisar(f"  aviso: el código de «{p.name}» no corresponde al UUID de su factura")
        pid = proveedor_id(f["emisor"])
        plan.append({"operacion_id": oid, "artefacto_id": f"{oid}:{rol}",
                     "rol": "ENTREGABLE" if rol == "ENTREGABLE" else p.stem.split(" - ")[1],
                     "proveedor_id": pid, "proveedor": f["emisor"], "cliente": f["receptor"],
                     "nombre_archivo": p.stem, "nombre": p.stem, "factura": {"folio": folio, "uuid": f["uuid"]}})
        cantidad, unidad, desc = _concepto(f["concepto"])
        if f.get("cantidad") not in (None, ""):  # Gobernanza con Cantidad / Unidad / Descripción por separado
            cantidad, unidad = str(f["cantidad"]).removesuffix(".0"), str(f.get("unidad") or "")
        unidad = "" if unidad.lower() in ("servicio", "servicios", "actividad", "act", "e48") else unidad
        uni[oid] = {"operacion_id": oid, "folio": folio, "serie": f["serie"], "uuid": f["uuid"],
                    "concepto": desc, "partidas": [{"descripcion": desc, "cantidad": cantidad, "unidad": unidad}],
                    "subtotal": _num(f["subtotal"]), "iva": _num(f["iva"]), "total": _num(f["total"]),
                    "tasa_iva": "0.16", "fecha": f["fecha"],
                    "proveedor": f["emisor"], "emisor_nombre": f["emisor"], "proveedor_id": pid,
                    "cliente": f["receptor"], "receptor_nombre": f["receptor"], "cliente_rfc": f["receptor_rfc"],
                    "receptor_rfc": f["receptor_rfc"],
                    "iva_retenido": _num(f.get("iva_retenido")), "isr_retenido": _num(f.get("isr_retenido")),
                    "tipo_comprobante": "P" if f.get("rep") else "I",
                    "cancelado": str(f.get("estatus") or "").lower().startswith("cancel")}
    t = datos / "meses" / periodo / "trabajo"
    t.mkdir(parents=True, exist_ok=True)
    (datos / "config").mkdir(parents=True, exist_ok=True)
    (datos / "config" / "parametros.yaml").write_text("{}\n")
    (t / "plan.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in plan), encoding="utf-8")
    (t / "universe.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in uni.values()),
                                      encoding="utf-8")
    return len(plan), len(uni), sin
