"""Plan y universo del Motor armados con la Gobernanza del cliente.

Para PDF que ya llegan hechos (p. ej. por Drive): cada «PROV - ROL - FOLIO - xxxx.pdf» se liga a
su factura de la hoja «RELACIÓN FACTURAS» por proveedor (carpeta) y folio; «xxxx» (8 primeros
del md5 del UUID) se usa como comprobación. La auditoría contrasta cada PDF contra el registro
oficial de facturas, no contra los datos de quien lo generó.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from pathlib import Path
from typing import Any, Dict, Iterable, List, Tuple

HOJA = "RELACIÓN FACTURAS"


class GobernanzaInvalida(Exception):
    pass


def _llave(texto: str) -> str:
    t = unicodedata.normalize("NFKD", str(texto)).encode("ascii", "ignore").decode().upper()
    return re.sub(r"[^A-Z0-9 ]", " ", t).split(",")[0].strip()


def _prov_coincide(carpeta: str, emisor: str) -> bool:
    a, b = _llave(carpeta), _llave(emisor)
    return b.startswith(a) or a.startswith(" ".join(b.split()[:2]))


def _num(x):
    try:
        return f"{float(x):.2f}"
    except (TypeError, ValueError):
        return ""


def leer_gobernanza(ruta: Path) -> List[Dict[str, Any]]:
    from openpyxl import load_workbook
    wb = load_workbook(ruta, read_only=True, data_only=True)
    if HOJA not in wb.sheetnames:
        raise GobernanzaInvalida(f"{ruta.name}: no tiene la hoja «{HOJA}»")
    filas = []
    for r in wb[HOJA].iter_rows(min_row=2, values_only=True):
        if len(r) > 14 and r[7] and len(str(r[7])) > 30 and r[3] == "Ingreso":
            filas.append(dict(mes=r[1], emisor=r[2], serie=r[4], folio=str(r[5]).replace(".0", ""),
                              fecha=str(r[6])[:10], uuid=str(r[7]).upper(), receptor_rfc=r[8], receptor=r[9],
                              concepto=r[10], subtotal=r[12], iva=r[13],
                              total=r[14], estatus=r[16] if len(r) > 16 else ""))
    if not filas:
        raise GobernanzaInvalida(f"{ruta.name}: la hoja «{HOJA}» no trae facturas de Ingreso con UUID "
                                 "(¿cambió el formato?)")
    return filas


def factura_de(pdf: Path, facturas: List[Dict[str, Any]]) -> Tuple[Dict[str, Any] | None, str]:
    """(factura, motivo): la factura del PDF, o None y por qué no se encontró."""
    partes = pdf.stem.split(" - ")
    if len(partes) != 4:
        return None, "el nombre no sigue «proveedor - ROL - folio - código.pdf»"
    folio = partes[2]
    cand = [f for f in facturas if f["folio"] == folio and _prov_coincide(pdf.parent.name, f["emisor"])]
    if not cand:
        return None, f"no hay factura del folio {folio} de «{pdf.parent.name}» en la Gobernanza"
    if len(cand) > 1:
        return None, f"el folio {folio} de «{pdf.parent.name}» aparece {len(cand)} veces en la Gobernanza"
    return cand[0], ""


def armar_datos(pdfs: Iterable[Path], facturas: List[Dict[str, Any]], datos: Path, periodo: str,
                avisar=print) -> Tuple[int, int, List[str]]:
    """Escribe <datos>/meses/<periodo>/trabajo/{plan,universe}.jsonl. Devuelve (documentos en el
    plan, facturas en el universo, PDF sin factura)."""
    plan, uni, sin = [], {}, []
    for p in sorted(pdfs):
        f, _motivo = factura_de(p, facturas)
        if not f:
            sin.append(p.name)
            continue
        _, rol, folio, u8 = p.stem.split(" - ")
        oid = f["uuid"].lower()
        if u8 not in {hashlib.md5(x.encode()).hexdigest()[:8] for x in (oid, f["uuid"])}:
            avisar(f"  aviso: el sufijo de «{p.name}» no es el md5 del UUID de su factura")
        pid = re.sub(r"[^a-z0-9]+", "-", _llave(p.parent.name).lower()).strip("-")
        plan.append({"operacion_id": oid, "artefacto_id": f"{oid}:{rol}", "rol": rol.upper() if rol == "ENTREGABLE" else rol,
                     "proveedor_id": pid, "proveedor": f["emisor"], "cliente": f["receptor"],
                     "nombre_archivo": p.stem, "nombre": p.stem, "factura": {"folio": folio, "uuid": f["uuid"]}})
        desc = re.sub(r"^[•\s]*", "", str(f["concepto"] or ""))
        m = re.match(r"(\d+(?:\.\d+)?)\s+(\w+)\s+—\s+(.*)", desc, re.S)
        cantidad, unidad, desc = (m.group(1), m.group(2), m.group(3)) if m else ("1", "", desc)
        unidad = "" if unidad.lower() in ("servicio", "servicios", "actividad", "act", "e48") else unidad
        uni[oid] = {"operacion_id": oid, "folio": folio, "serie": f["serie"], "uuid": f["uuid"],
                    "concepto": desc, "partidas": [{"descripcion": desc, "cantidad": cantidad, "unidad": unidad}],
                    "subtotal": _num(f["subtotal"]), "iva": _num(f["iva"]), "total": _num(f["total"]),
                    "tasa_iva": "0.16", "tipo_comprobante": "I", "fecha": f["fecha"],
                    "proveedor": f["emisor"], "emisor_nombre": f["emisor"], "proveedor_id": pid,
                    "cliente": f["receptor"], "receptor_nombre": f["receptor"], "cliente_rfc": f["receptor_rfc"],
                    "receptor_rfc": f["receptor_rfc"], "cancelado": str(f["estatus"]).lower().startswith("cancel")}
    t = datos / "meses" / periodo / "trabajo"
    t.mkdir(parents=True, exist_ok=True)
    (datos / "config").mkdir(parents=True, exist_ok=True)
    (datos / "config" / "parametros.yaml").write_text("{}\n")
    (t / "plan.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in plan), encoding="utf-8")
    (t / "universe.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in uni.values()),
                                      encoding="utf-8")
    return len(plan), len(uni), sin
