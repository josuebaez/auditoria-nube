"""Vigía de Drive: qué documentos manda a auditar y cuáles retiene (sin AWS).

    python -m pytest pruebas/prueba_vigia.py -v
"""
import hashlib
import os
import sys
import time
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "oficina"))

import vigia  # noqa: E402

CFG = {"estabilidad_minutos": 10, "espera_folio_horas": 24, "min_pdfs": 100, "max_espera_horas": 12}
UUID = "11111111-2222-3333-4444-555555555555"
U8 = hashlib.md5(UUID.lower().encode()).hexdigest()[:8]
FACTURAS = [{"folio": "10", "emisor": "PROVEEDOR UNO SA DE CV", "uuid": UUID.upper()},
            {"folio": "11", "emisor": "PROVEEDOR UNO SA DE CV", "uuid": UUID.upper()}]


def _pdf(periodo: Path, nombre: str, horas: float) -> Path:
    p = periodo / "PROVEEDOR UNO" / nombre
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"%PDF-1.4 " + nombre.encode())
    t = time.time() - horas * 3600
    os.utime(p, (t, t))
    return p


def _rels(periodo, xs):
    return sorted(p.relative_to(periodo).as_posix() if isinstance(p, Path) else p[0] for p in xs)


def test_folio_completo_estable_y_con_factura_se_manda(tmp_path):
    per = tmp_path / "AGOSTO"
    _pdf(per, f"proveedor uno - ENTREGABLE - 10 - {U8}.pdf", 2)
    _pdf(per, f"proveedor uno - Complemento1 - 10 - {U8}.pdf", 2)
    sel = vigia.seleccionar(per, FACTURAS, {}, CFG, time.time())
    assert len(sel["listos"]) == 2 and not sel["esperando"] and not sel["sin_factura"]


def test_retiene_lo_que_se_esta_sincronizando_y_folios_sin_entregable(tmp_path):
    per = tmp_path / "AGOSTO"
    _pdf(per, f"proveedor uno - ENTREGABLE - 10 - {U8}.pdf", 0)          # recién copiado
    _pdf(per, f"proveedor uno - Complemento1 - 11 - {U8}.pdf", 2)        # folio 11 sin ENTREGABLE
    sel = vigia.seleccionar(per, FACTURAS, {}, CFG, time.time())
    assert not sel["listos"]
    motivos = {r: m for r, m in sel["esperando"]}
    assert "sincroniz" in motivos[f"PROVEEDOR UNO/proveedor uno - ENTREGABLE - 10 - {U8}.pdf"]
    assert "ENTREGABLE" in motivos[f"PROVEEDOR UNO/proveedor uno - Complemento1 - 11 - {U8}.pdf"]


def test_folio_sin_entregable_se_manda_al_vencer_la_espera(tmp_path):
    per = tmp_path / "AGOSTO"
    p = _pdf(per, f"proveedor uno - Complemento1 - 11 - {U8}.pdf", 2)
    vistos = {}
    vigia.seleccionar(per, FACTURAS, vistos, CFG, time.time())
    vistos[p.relative_to(per).as_posix()]["desde"] -= 25 * 3600   # lo vio hace 25 h
    sel = vigia.seleccionar(per, FACTURAS, vistos, CFG, time.time())
    assert _rels(per, sel["listos"]) == [f"PROVEEDOR UNO/proveedor uno - Complemento1 - 11 - {U8}.pdf"]


def test_sin_factura_no_se_manda(tmp_path):
    per = tmp_path / "AGOSTO"
    _pdf(per, "proveedor uno - ENTREGABLE - 999 - deadbeef.pdf", 2)
    _pdf(per, "nombre libre.pdf", 2)
    sel = vigia.seleccionar(per, FACTURAS, {}, CFG, time.time())
    assert not sel["listos"] and len(sel["sin_factura"]) == 2


def test_nombre_de_lote():
    assert vigia.nombre_lote("Septiembre Q1") == "SEPTIEMBRE_Q1"
    assert vigia.nombre_lote("AGOSTO") == "AGOSTO"
    assert vigia.nombre_lote("1A QUINCENA SEPTIEMBRE 2026") == "1Q_SEP_2026"
    assert vigia.nombre_lote("2nda quincena de septiembre 2026") == "2Q_SEP_2026"


def test_carpeta_por_factura_se_audita_con_nombre_unico(tmp_path):
    """…/PROVEEDOR/CLIENTE/FAC-10_<uuid8>/ENTREGABLE.pdf: todos se llaman igual; el Motor los
    ubica por nombre, así que se copian como «prov - ROL - folio - código.pdf»."""
    per = tmp_path / "1A QUINCENA"
    u8 = UUID.lower()[:8]
    for rol in ("ENTREGABLE", "COMPLEMENTO 1"):
        p = per / "PROVEEDOR UNO" / "CLIENTE X" / f"FAC-10_{u8}" / f"{rol}.pdf"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"%PDF " + rol.encode())
        os.utime(p, (time.time() - 7200,) * 2)
    sel = vigia.seleccionar(per, FACTURAS, {}, CFG, time.time())
    assert sorted(sel["destino"].values()) == [f"PROVEEDOR UNO SA DE CV/proveedor uno sa de cv - COMPLEMENTO1 - 10 - {u8}.pdf",
                                               f"PROVEEDOR UNO SA DE CV/proveedor uno sa de cv - ENTREGABLE - 10 - {u8}.pdf"]


def test_carpeta_folio_sin_codigo(tmp_path):
    """…/PROVEEDOR/10/«10 RECIBO.pdf» (sin código): se liga por proveedor y folio; el código es el UUID."""
    per = tmp_path / "03 MARZO 2026"
    for rol in ("ENTREGABLE", "RECIBO"):
        p = per / "PROVEEDOR UNO" / "10" / f"10 {rol}.pdf"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"%PDF " + rol.encode())
        os.utime(p, (time.time() - 7200,) * 2)
    sel = vigia.seleccionar(per, FACTURAS, {}, CFG, time.time())
    u8 = UUID.lower()[:8]
    assert sorted(sel["destino"].values()) == [f"PROVEEDOR UNO SA DE CV/proveedor uno sa de cv - ENTREGABLE - 10 - {u8}.pdf",
                                               f"PROVEEDOR UNO SA DE CV/proveedor uno sa de cv - RECIBO - 10 - {u8}.pdf"]
    assert vigia.nombre_lote(per.name) == "MAR_2026" and vigia.nombre_lote("2026-06 JUNIO") == "JUN_2026"
