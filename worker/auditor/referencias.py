"""Plan y universo (espejo) del paquete: de cada PDF a su folio y su operación."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

CAMPOS = {
    "folio": ("folio",),
    "uuid": ("uuid", "folio_fiscal"),
    "fecha": ("fecha", "fecha_cfdi", "fecha_emision"),
    "proveedor": ("emisor_nombre", "emisor", "proveedor", "nombre_emisor", "razon_social_emisor"),
    "rfc_emisor": ("emisor_rfc", "rfc_emisor"),
    "cliente_final": ("receptor_nombre", "receptor", "cliente_final", "cliente", "nombre_receptor"),
    "rfc_receptor": ("receptor_rfc", "rfc_receptor"),
    "concepto": ("concepto", "descripcion"),
    "subtotal": ("subtotal", "importe"),
    "iva": ("iva", "iva_trasladado"),
    "total": ("total",),
    "metodo_pago": ("metodo_pago", "forma_pago", "tipo_pago"),
    "regimen": ("emisor_regimen", "regimen_fiscal", "regimen"),
    "moneda": ("moneda",),
    "iva_retenido": ("iva_retenido",),
    "isr_retenido": ("isr_retenido",),
    "tipo_comprobante": ("tipo_comprobante",),  # I = ingreso, P = pago (REP): este no se audita
    "cancelado": ("cancelado",),                # «sí» si la factura está cancelada ante el SAT
}


def campo(op: Dict[str, Any], nombre: str) -> str:
    for k in CAMPOS.get(nombre, (nombre,)):
        v = op.get(k)
        if isinstance(v, dict):
            v = v.get("nombre") or v.get("rfc")
        if isinstance(v, bool):
            v = "sí" if v else ""
        if v not in (None, ""):
            return str(v)
    return ""


def _sin_pdf(nombre: str) -> str:
    n = Path(str(nombre)).name
    return n[:-4] if n.lower().endswith(".pdf") else n


def _jsonl(p: Path) -> List[Dict[str, Any]]:
    if not p.exists():
        return []
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


class Referencias:
    def __init__(self, datos: Path, periodo: str):
        trabajo = datos / "meses" / periodo / "trabajo"
        self.plan = _jsonl(trabajo / "plan.jsonl")
        self.universo = _jsonl(trabajo / "universe.jsonl")
        self.ops = {o.get("operacion_id"): o for o in self.universo}
        self._por_nombre: Dict[str, Dict[str, Any]] = {}
        # El Motor guarda el nombre sin «.pdf» («prov - ROL - folio - uuid8»); se indexa sin extensión.
        for a in self.plan:
            for n in (a.get("nombre_archivo"), a.get("nombre")):
                if n:
                    self._por_nombre[_sin_pdf(n)] = a

    def artefacto(self, nombre_pdf: str) -> Optional[Dict[str, Any]]:
        return self._por_nombre.get(_sin_pdf(nombre_pdf))

    def operacion(self, nombre_pdf: str) -> Dict[str, Any]:
        a = self.artefacto(nombre_pdf) or {}
        return self.ops.get(a.get("operacion_id"), {})

    def ficha(self, nombre_pdf: str, proveedor_manifiesto: str = "") -> Dict[str, str]:
        """Datos del espejo que el modelo usa como contraste."""
        a = self.artefacto(nombre_pdf) or {}
        op = self.operacion(nombre_pdf)
        f = {k: campo(op, k) for k in CAMPOS}
        f["folio"] = f["folio"] or str(a.get("factura", {}).get("folio", "") if isinstance(a.get("factura"), dict) else "")
        f["proveedor"] = f["proveedor"] or proveedor_manifiesto
        f["rol"] = str(a.get("rol") or a.get("tipo") or "")
        f["proveedor_id"] = str(a.get("proveedor_id") or "")
        return f
