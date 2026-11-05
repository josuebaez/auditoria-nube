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
    """El texto en rojo (CellRichText) no pasa por el filtro de openpyxl: así falló agosto de EL&J."""
    from openpyxl import Workbook, load_workbook
    from openpyxl.cell.rich_text import CellRichText, TextBlock
    from openpyxl.cell.text import InlineFont
    from auditor import consolidar as C
    wb = Workbook()
    wb.active["A1"] = CellRichText("cita ", TextBlock(InlineFont(color="FFFF0000"), "en rojo"))
    C._limpiar_libro(wb)
    wb.save(tmp_path / "x.xlsx")
    assert "en rojo" in str(load_workbook(tmp_path / "x.xlsx", rich_text=True).active["A1"].value)
