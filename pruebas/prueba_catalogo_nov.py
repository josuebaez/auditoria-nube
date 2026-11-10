#!/usr/bin/env python3
"""Catálogo de Auditoría General del 9-nov-2026: lo que se agregó (pto 46, ortografía, gramática
corta, alcance REP/canceladas, retención de IVA, tipo «D», filtros y hojas del Excel).

    python -m pytest pruebas/prueba_catalogo_nov.py -v
"""
from __future__ import annotations

import sys
from pathlib import Path

import pymupdf as fitz
from openpyxl import Workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "worker"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "oficina"))

from auditor import capa2 as C2  # noqa: E402
from auditor import consolidar as CO  # noqa: E402
from auditor import forma as FO  # noqa: E402
from auditor import moldes as MO  # noqa: E402
from auditor import perfil as PF  # noqa: E402
from auditor.extraccion import Documento, Pagina  # noqa: E402
import gobernanza as GOB  # noqa: E402
import pytest  # noqa: E402

UUID = "1a2b3c4d-1111-2222-3333-444455556666"
ENT = "PROV A/PROV A - ENTREGABLE - 101 - 1a2b3c4d.pdf"


@pytest.fixture(autouse=True)
def _perfil_del_9_nov():
    """Este archivo prueba el perfil general@2026-11-10; las demás pruebas usan el suyo."""
    antes = PF._ACTIVO
    PF.activar(PF.cargar("general@2026-11-10"))
    yield
    PF._ACTIVO = antes


def _doc(*textos: str) -> Documento:
    return Documento("x.pdf", [Pagina(i, t, 0, 0) for i, t in enumerate(textos, start=1)])


# ---------------------------------------------------------------- pto 25: ortografía
def test_ortografia_solo_lo_inequivoco():
    doc = _doc("La operacion se concluyó. El TECNICO revisó el analisis.\nEl publico asistió; se limite el gasto.",
               "SERVICIOS DE ADMINISTRACION")
    hs = FO.ortografia(doc, {"concepto": "SERVICIOS DE ADMINISTRACION"})
    assert {(h["palabra"], h["correcta"]) for h in hs} == {
        ("operacion", "operación"), ("TECNICO", "TÉCNICO"), ("analisis", "análisis")}
    assert all(h["pagina"] == 1 and h["accion"].startswith("(") for h in hs)  # el concepto literal no cuenta


# ---------------------------------------------------------------- pto 46: moldes
def _pdf(ruta: Path, titulos, cuerpo: str, color=(0.1, 0.3, 0.7)) -> Path:
    d = fitz.open()
    for n in range(2):
        pg = d.new_page(width=612, height=792)
        pg.draw_rect(fitz.Rect(0, 150, 612, 260), color=color, fill=color)
        y = 300
        for t in titulos:
            pg.insert_text((72, y), t, fontsize=16)
            pg.insert_textbox(fitz.Rect(72, y + 8, 540, y + 90), cuerpo, fontsize=10)
            y += 110
    d.save(str(ruta))
    return ruta


def _huella(ruta: Path, prov: str, folio: str):
    with fitz.open(ruta) as d:
        return MO.huella(d, ruta.name, prov, folio, [], {})


def test_pto46_mismo_molde_con_datos_cambiados(tmp_path):
    titulos = ["Antecedentes", "Alcance del servicio", "Metodología aplicada", "Resultados obtenidos"]
    texto = ("Durante el periodo se atendieron {n} solicitudes del cliente con personal asignado y se "
             "documentaron las actividades realizadas en cada visita al sitio de operación. ") * 3
    a = _huella(_pdf(tmp_path / "a.pdf", titulos, texto.format(n=12)), "prov-a", "1")
    b = _huella(_pdf(tmp_path / "b.pdf", titulos, texto.format(n=47)), "prov-b", "2")
    otro = _huella(_pdf(tmp_path / "c.pdf", ["Resumen", "Hallazgos", "Plan de trabajo", "Cierre", "Anexos"],
                        "Texto distinto sobre otra cosa por completo. " * 20, color=(0.9, 0.9, 0.2)), "prov-a", "3")
    hs, filas = MO.hallazgos([a, b, otro], {"umbral": 0.85})
    assert {h["archivo"] for h in hs} == {"a.pdf", "b.pdf"}
    assert all(h["punto"] == 46 and h["nivel46"] == 2 for h in hs)  # entre proveedores: el caso más grave
    assert "Secciones iguales" in hs[0]["detectado"] and "%" in hs[0]["detectado"]
    assert len(filas) == 1 and filas[0][6] == "entre proveedores"


# ---------------------------------------------------------------- validación de la capa 2
def test_gramatica_en_formato_corto_va_a_su_columna():
    h = {"archivo": ENT, "punto": 25, "pagina": 1, "tipo": "gramatica", "cita": "los servicio prestado",
         "correccion": "los servicios prestados"}
    ok, _ = C2.validar(h, _doc("Se entregaron los servicio prestado en tiempo."), [])
    assert ok and h["detectado"] and h["accion"].startswith("Cambiar")
    assert CO._columna({**h, "punto": 25}) == "I"
    assert CO._columna({"punto": 25, "tipo": "redaccion"}) == "J"


def test_firmas_en_blanco_y_dato_presente_no_son_hallazgo():
    firma = {"archivo": ENT, "punto": 36, "pagina": 1, "defecto": "Bloque de conformidad sin datos",
             "cita": "LUGAR DE RECEPCIÓN", "detectado": "x", "contraste": "x", "porque": "x"}
    ok, motivo = C2.validar(firma, _doc("ENTREGA\nCARGO\nLUGAR DE RECEPCIÓN"), [])
    assert not ok and "firmas" in motivo
    monto = {"archivo": ENT, "punto": 36, "pagina": 1, "defecto": "Campo MONTO sin valor en la tabla",
             "cita": "MONTO", "detectado": "x", "contraste": "x", "porque": "x"}
    ok, motivo = C2.validar(monto, _doc("FOLIO\n101\nMONTO\n$1,160.00"), [])
    assert not ok and "sí tiene su dato" in motivo
    vacio = dict(monto)
    assert C2.validar(vacio, _doc("FOLIO\n101\nMONTO\nCONCEPTO\nServicio"), [])[0]  # de veras vacío: se queda


# ---------------------------------------------------------------- alcance, IVA retenido, tipo D
def test_rep_y_canceladas_fuera_de_alcance(tmp_path):
    from openpyxl import Workbook as WB
    wb = WB()
    ws = wb.active
    ws.title = GOB.HOJA
    ws.append(["Proveedor (Emisor)", "Tipo", "Folio", "UUID", "Cliente final (Receptor)", "Concepto",
               "Subtotal", "IVA", "IVA Retenido", "Total", "Estatus SAT"])
    ws.append(["PROV A", "Ingreso", "101", UUID.upper(), "CLIENTE", "Servicio", 1000, 160, 106.67, 1053.33, "Vigente"])
    ws.append(["PROV A", "Pago (REP)", "101", UUID.upper().replace("1A2B", "9F9F"), "CLIENTE", "Pago", 0, 0, 0, 0, "Vigente"])
    ws.append(["PROV A", "Nómina", "500", UUID.upper().replace("1A2B", "8E8E"), "X", "N", 0, 0, 0, 0, "Vigente"])
    wb.save(tmp_path / "g.xlsx")
    fact = GOB.leer_gobernanza(tmp_path / "g.xlsx")
    assert [f["rep"] for f in fact] == [False, True]                  # Nómina no entra
    assert fact[0]["iva_retenido"] == 106.67
    pdf = tmp_path / "PROV A" / "prov a - ENTREGABLE - 101 - 1a2b3c4d.pdf"
    pdf.parent.mkdir()
    pdf.write_bytes(b"%PDF")
    f, _, _ = GOB.ubicar(pdf, fact, tmp_path)
    assert f is not None and not f["rep"]                             # mismo folio: gana la factura
    assert C2.fuera_de_alcance({"tipo_comprobante": "P"}) and C2.fuera_de_alcance({"cancelado": "sí"})
    assert not C2.fuera_de_alcance({"tipo_comprobante": "I", "cancelado": ""})


def test_retencion_de_iva_contra_la_gobernanza():
    ficha = {"folio": "101", "uuid": UUID, "subtotal": "1000.00", "iva": "160.00", "total": "1053.33",
             "iva_retenido": "106.67"}
    bien = _doc("Subtotal $1,000.00\nIVA 16% $160.00\nIVA retenido $106.67\nTotal $1,053.33")
    assert not [h for h in FO.revisar(bien, ENT, ficha) if h["punto"] == 24]
    sin = _doc("Subtotal $1,000.00\nIVA 16% $160.00\nTotal $1,053.33")
    assert any(h["defecto"].startswith("retención de IVA") for h in FO.revisar(sin, ENT, ficha))


def test_folio_tipo_d_sin_entregable_no_es_hallazgo():
    archivos = ["P/p - COMPLEMENTO1 - 7 - aaaaaaaa.pdf"]
    fichas = {archivos[0]: {"folio": "7", "uuid": "U7"}}
    prov = {archivos[0]: "P"}
    assert FO.folios_sin_entregable(archivos, fichas, prov)                       # sin espejo: hallazgo 14
    assert FO.folios_sin_entregable(archivos, fichas, prov, lambda f, u: "D") == []


# ---------------------------------------------------------------- Excel
def test_excel_resumen_ortografia_y_columnas_sin_hallazgos(tmp_path):
    wb = Workbook()
    hs = [{"archivo": ENT, "punto": 26, "pagina": 2, "defecto": "concepto distinto", "detectado": "x",
           "accion": "y", "proveedor": "PROV A", "folio": "101"},
          {"archivo": ENT, "punto": 25, "tipo": "gramatica", "pagina": 1, "defecto": "error gramatical",
           "detectado": "x", "accion": "y", "proveedor": "PROV A", "folio": "101"}]
    filas, quitados = CO._hoja_hallazgos(wb, {ENT: hs}, {ENT: {"folio": "101"}}, None)
    encabezados = [c.value for c in wb["HALLAZGOS"][1]]
    assert filas == 1 and "DETALLE · GRAMÁTICA" in encabezados and "DETALLE · OTROS" in encabezados
    assert "DETALLE · VISUALES" not in encabezados and set(quitados) == {"VISUALES", "CRUCE DE INFORMACIÓN",
                                                                        "ARITMÉTICA", "REDACCIÓN"}
    orto = FO.ortografia(_doc("La operacion"), {})
    CO._hoja_ortografia(wb, [{**h, "archivo": ENT} for h in orto], {ENT: {"folio": "101"}})
    assert list(wb["ORTOGRAFÍA"].iter_rows(min_row=2, values_only=True))[0][3:] == ("operacion", "(operacion) por (operación)")
    datos = {"lote": "L", "version": "v01", "folios": 3, "folios_con_hallazgo": 1, "archivos": 5,
             "archivos_con_hallazgo": 1, "masivos": 0, "ortografia": 1, "pendientes_ia": 0, "columnas_quitadas": quitados}
    CO._hoja_resumen(wb, datos, hs, {})
    assert wb.sheetnames[0] == "RESUMEN"
    valores = [r for r in wb["RESUMEN"].iter_rows(values_only=True)]
    assert ("Folios limpios", 2) in [r[:2] for r in valores]


def test_entrega_organizada_por_cliente_final(tmp_path):
    """«<CLIENTE>/<folio>/<folio> ROL.pdf»: la carpeta del cliente final también liga el folio."""
    wb = Workbook()
    ws = wb.active
    ws.title = GOB.HOJA
    ws.append(["Proveedor (Emisor)", "Tipo", "Folio", "UUID", "Cliente final", "Concepto", "Subtotal", "IVA", "Total"])
    ws.append(["PROV A S.A. DE C.V.", "Ingreso", "1463", UUID.upper(), "HOTEL ALFA", "Servicio", 100, 16, 116])
    ws.append(["PROV B S.A. DE C.V.", "Ingreso", "1463", UUID.upper().replace("1A2B", "7C7C"), "OTRO CLIENTE", "S", 1, 0, 1])
    wb.save(tmp_path / "g.xlsx")
    fact = GOB.leer_gobernanza(tmp_path / "g.xlsx")
    assert fact[0]["receptor"] == "HOTEL ALFA"                      # columna «Cliente final»
    pdf = tmp_path / "ENTREGA" / "HOTEL ALFA" / "1463" / "1463 ENTREGABLE.pdf"
    pdf.parent.mkdir(parents=True)
    pdf.write_bytes(b"%PDF")
    f, _, _ = GOB.ubicar(pdf, fact, tmp_path)
    assert f is not None and f["emisor"].startswith("PROV A")      # el folio 1463 del cliente correcto
    otro = tmp_path / "ENTREGA" / "CLIENTE Z" / "1463" / "1463 ENTREGABLE.pdf"
    otro.parent.mkdir(parents=True)
    otro.write_bytes(b"%PDF")
    assert GOB.ubicar(otro, fact, tmp_path)[0] is None              # ni proveedor ni cliente: no se liga
