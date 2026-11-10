#!/usr/bin/env python3
"""QA determinista de la skill (Bloques 1 y 2) que reemplaza al Motor.

    python -m pytest pruebas/prueba_forma.py -v
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "worker"))

from auditor import forma as FO  # noqa: E402
from auditor.extraccion import Documento, Pagina  # noqa: E402

UUID = "1a2b3c4d-1111-2222-3333-444455556666"
ENT = "PROV A/PROV A - ENTREGABLE - 101 - 1a2b3c4d.pdf"
FICHA = {"folio": "101", "uuid": UUID, "subtotal": "1000.00", "iva": "160.00", "total": "1160.00"}


def _doc(*textos: str, img: int = 0) -> Documento:
    return Documento("x.pdf", [Pagina(i, t, img, 0) for i, t in enumerate(textos, start=1)])


def _puntos(hs):
    return sorted(h["punto"] for h in hs)


def test_documento_correcto_no_da_hallazgos():
    doc = _doc(f"Reporte de servicio\nFolio fiscal: {UUID}\nPágina 1 de 2",
               "A continuación el desglose:\nSubtotal $1,000.00\nIVA 16% $160.00\nTotal $1,160.00\nPágina 2 de 2")
    assert FO.revisar(doc, ENT, FICHA) == []


def test_aritmetica_espejo_e_iva():
    doc = _doc("Cuadro financiero\nSubtotal\n$1,000.00\nIVA 16%\n$150.00\nTotal\n$1,160.00")
    hs = FO.revisar(doc, ENT, FICHA)
    assert 23 in _puntos(hs)                     # 1000 + 150 != 1160
    assert 21 in _puntos(hs)                     # IVA 150 vs 160 del espejo
    assert 24 in _puntos(hs)                     # 15 % contra 16 %
    assert all(h["origen"] == "forma" and h["archivo"] == ENT for h in hs)


def test_iva_cero_en_espejo():
    ficha = {**FICHA, "iva": "0", "total": "1000.00"}
    hs = FO.revisar(_doc("Subtotal $1,000.00\nIVA $160.00\nTotal $1,160.00"), ENT, ficha)
    assert 24 in _puntos(hs)


def test_sin_dato_de_iva_no_hay_punto_24():
    ficha = {"folio": "101", "uuid": UUID}
    hs = FO.revisar(_doc("Subtotal $1,000.00\nIVA $150.00\nTotal $1,150.00"), ENT, ficha)
    assert hs == []


def test_entregable_sin_cifras():
    assert _puntos(FO.revisar(_doc("Solo narrativa del servicio."), ENT, FICHA)) == [22]
    assert FO.revisar(_doc("Solo narrativa."), "PROV A/PROV A - COMPLEMENTO1 - 101.pdf", FICHA) == []


def test_forma():
    doc = _doc("Portada\nPágina 1 de 5", "", "Nombre del cliente GRUPO COMERCIAL DEL…\nPágina 3 de 5",
               "A continuación se presenta el cuadro financiero del servicio.\nPágina 4 de 5")
    p = _puntos(FO.revisar(doc, "c.pdf", {}))
    assert 1 in p and 4 in p and 5 in p and 2 in p


def test_indice_y_puntos_guia_no_son_texto_cortado():
    doc = _doc("Índice\nIntroducción...........3\nAlcance del servicio…", "Texto, etc...")
    assert 4 not in _puntos(FO.revisar(doc, "c.pdf", {}))


def test_uuid():
    otro = "9f9f9f9f-1111-2222-3333-444455556666"
    assert _puntos(FO.revisar(_doc(f"UUID: {otro}"), "c.pdf", FICHA)) == [9]
    assert _puntos(FO.revisar(_doc("Folio fiscal: 1a2b3c4d-1111-2222"), "c.pdf", FICHA)) == [15]


def test_otro_idioma():
    ingles = ("This report describes the work that was done for the client and the results of the "
              "service. The team has reviewed the documents and this is the summary of the findings "
              "that were found by the team with the support of the client for the project.")
    assert 10 in _puntos(FO.revisar(_doc(ingles), "c.pdf", {}))
    assert 10 not in _puntos(FO.revisar(_doc("El servicio se prestó con el equipo. " * 10), "c.pdf", {}))


def test_escaneado():
    assert _puntos(FO.revisar(_doc("", "", "", img=1), "c.pdf", {})) == [8]


def test_folio_sin_entregable():
    fichas = {"a/X - COMPLEMENTO1 - 7.pdf": {"folio": "7", "uuid": "u7"},
              "a/X - ENTREGABLE - 8.pdf": {"folio": "8", "uuid": "u8"},
              "a/X - COMPLEMENTO1 - 8.pdf": {"folio": "8", "uuid": "u8"}}
    hs = FO.folios_sin_entregable(fichas, fichas, {k: "X" for k in fichas})
    assert [(h["punto"], h["archivo"], h["origen"]) for h in hs] == [(14, "a/X - COMPLEMENTO1 - 7.pdf", "expediente")]


def test_excel_sin_caracteres_de_control(tmp_path):
    """El texto en rojo (CellRichText) no pasa por el filtro de openpyxl: así falló un lote de agosto."""
    from openpyxl import Workbook, load_workbook
    from openpyxl.cell.rich_text import CellRichText, TextBlock
    from openpyxl.cell.text import InlineFont
    from auditor import consolidar as C
    wb = Workbook()
    wb.active["A1"] = CellRichText("cita ", TextBlock(InlineFont(color="FFFF0000"), "en rojo"))
    C._limpiar_libro(wb)
    wb.save(tmp_path / "x.xlsx")
    assert "en rojo" in str(load_workbook(tmp_path / "x.xlsx", rich_text=True).active["A1"].value)


# ----------------------------------------------- cruces exactos de los Bloques 3 a 5
COMP = "PROV A/PROV A - COMPLEMENTO1 - 101 - 1a2b3c4d.pdf"  # sin el punto 22 del ENTREGABLE
FICHA2 = {**FICHA, "fecha": "2026-05-04", "proveedor": "GRUPO PROVEEDOR DEMO INTERNACIONAL, S.A. de C.V.",
          "rfc_emisor": "PDI010101AB1", "cliente_final": "CLIENTE ALFA", "rfc_receptor": "ALF161206DI7",
          "concepto": "Consultoría administrativa Mayo 2026"}


def test_fechas_imposibles_y_fuera_del_periodo():
    hs = FO.revisar(_doc("PERIODO AMPARADO\nel mes de mayo de 2028",
                         "Visita del lunes 26 de mayo de 2026 y del 31 de abril de 2026",
                         "Turnos de 30 horas diarias", "Vigencia del contrato hasta mayo de 2027"), COMP, FICHA2)
    defectos = sorted((h["punto"], h["defecto"]) for h in hs)
    assert (28, "fecha en un año posterior al CFDI") in defectos           # 2028
    assert (35, "día de la semana no corresponde a la fecha") in defectos  # el 26-may-2026 es martes (el 40 ya no se registra)
    assert (35, "fecha inexistente") in defectos                           # 31 de abril
    assert (35, "más de 24 horas al día") in defectos
    assert not any("2027" in h["cita"] for h in hs)                        # vigencia: fecha futura válida


def test_periodo_de_otro_anio():
    hs = FO.revisar(_doc("PERIODO\nmayo de 2025"), COMP, FICHA2)
    assert [h["punto"] for h in hs] == [28]
    enero = {**FICHA2, "fecha": "2026-01-10"}
    assert FO.revisar(_doc("Periodo: diciembre de 2025"), COMP, enero) == []  # factura de enero por diciembre


def test_tipo_de_sociedad():
    hs = FO.revisar(_doc("Prestado por GRUPO PROVEEDOR DEMO INTERNACIONAL, S. de R.L. de C.V."), COMP, FICHA2)
    assert [h["punto"] for h in hs] == [29]
    assert FO.revisar(_doc("GRUPO PROVEEDOR DEMO INTERNACIONAL, S.A. DE C.V."), COMP, FICHA2) == []


def test_otro_cliente_del_lote_y_rfc_con_error():
    otros = [{"cliente": "CLIENTE ALFA", "rfc": "ALF161206DI7"}, {"cliente": "COMERCIAL BETA", "rfc": "BET200101XY9"}]
    hs = FO.revisar(_doc("Servicio a CLIENTE ALFA", "Entregado a Comercial Beta"), COMP, FICHA2, {"otros": otros})
    assert [h["punto"] for h in hs] == [34]
    hs = FO.revisar(_doc("RFC BET200101XY9"), COMP, FICHA2, {"otros": otros})
    assert [h["punto"] for h in hs] == [34]
    hs = FO.revisar(_doc("RFC del cliente ALF161206D17"), COMP, FICHA2, {"otros": otros})  # I por 1
    assert [h["punto"] for h in hs] == [35]


def test_titulo_copiado_del_cfdi_solo_en_la_portada():
    ficha = {**FICHA2, "concepto": "SERVICIOS ADMINISTRATIVOS"}
    hs = FO.revisar(_doc("Registro administrativo de servicio —\nSERVICIOS ADMINISTRATIVOS"), COMP, ficha)
    assert [h["punto"] for h in hs] == [32]
    assert FO.revisar(_doc("Portada", "CONCEPTO\nSERVICIOS ADMINISTRATIVOS"), COMP, ficha) == []  # tabla: es lo correcto
    hs = FO.revisar(_doc("Consultoría administrativa Mayo 2026 80101500"), COMP, FICHA2)
    assert [h["punto"] for h in hs] == [32]                                                       # clave SAT


def test_etiquetas_sin_valor():
    vacia = _doc("C L I E N T E\nP E R I O D O\nF O L I O")
    assert [h["punto"] for h in FO.revisar(vacia, COMP, FICHA2)] == [41]
    en_columna = _doc("C L I E N T E\nP E R I O D O\nF O L I O\nCLIENTE ALFA\nMayo 2026\n101")
    assert FO.revisar(en_columna, COMP, FICHA2) == []


def test_concepto_real_y_confidencialidad_con_espejo():
    espejo = {"concepto_real": "Consultoría administrativa Mayo 2026",
              "concepto_espejo": "Acompañamiento estratégico en gestión", "tratamiento_marca": "Proyecto Aurora"}
    bien = _doc("Consultoría administrativa Mayo 2026", "Tabla: Consultoría administrativa Mayo 2026 · Proyecto Aurora")
    assert FO.revisar(bien, COMP, FICHA2, {"espejo": espejo}) == []
    mal = _doc("Acompañamiento estratégico en gestión", "Tabla: Consultoría administrativa Mayo 2026",
               "El Proyecto Aurora avanzó según lo previsto")
    hs = FO.revisar(mal, COMP, FICHA2, {"espejo": espejo})
    assert _puntos(hs) == [42, 44]
    assert FO.revisar(mal, COMP, FICHA2) == []  # sin espejo no se evalúan
