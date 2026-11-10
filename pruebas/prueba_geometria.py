#!/usr/bin/env python3
"""Revisión con las coordenadas de la página (puntos 11, 12, 17, 18 y 27), con PDF de prueba.

    python -m pytest pruebas/prueba_geometria.py -v
"""
from __future__ import annotations

import sys
from pathlib import Path

import pymupdf as fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "worker"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "oficina"))

from auditor import extraccion as EX  # noqa: E402
from auditor import geometria as GEO  # noqa: E402
import gobernanza as GOB  # noqa: E402


def _png(ruta: Path, franjas: str) -> Path:
    """Logo de prueba: franjas «v» (verticales) o «h» (horizontales) en blanco y negro."""
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 90, 60), False)
    pix.set_rect(pix.irect, (255, 255, 255))
    for i in range(0, 90 if franjas == "v" else 60, 20):
        pix.set_rect(fitz.IRect(i, 0, i + 10, 60) if franjas == "v" else fitz.IRect(0, i, 90, i + 10), (0, 0, 0))
    pix.save(str(ruta))
    return ruta


def _pdf(ruta: Path, textos=(), imagen=None) -> Path:
    d = fitz.open()
    pg = d.new_page(width=612, height=792)
    for (x, y), t in textos:
        pg.insert_text((x, y), t, fontsize=11)
    if imagen:
        pg.insert_image(fitz.Rect(*imagen[1]), filename=str(imagen[0]))
    d.save(str(ruta))
    return ruta


def _puntos(hs):
    return sorted(h["punto"] for h in hs)


def test_pagina_correcta(tmp_path):
    assert GEO.revisar(_pdf(tmp_path / "a.pdf", [((72, 100), "Reporte de servicio")]), "a.pdf") == []


def test_texto_fuera_y_encimado(tmp_path):
    pdf = _pdf(tmp_path / "a.pdf", [((560, 100), "Texto que se sale de la hoja por la derecha"),
                                    ((72, 300), "Primer renglón"), ((74, 301), "Segundo renglón")])
    assert _puntos(GEO.revisar(pdf, "a.pdf")) == [11, 17]


def test_imagen_fuera_de_la_hoja(tmp_path):
    img = _png(tmp_path / "i.png", "v")
    assert _puntos(GEO.revisar(_pdf(tmp_path / "a.pdf", imagen=(img, (560, 300, 660, 380))), "a.pdf")) == [12]


def _marcas(tmp_path):
    for pid, franjas in (("prov", "v"), ("otro-prov", "h")):
        (tmp_path / "assets" / pid / "marca").mkdir(parents=True)
        _png(tmp_path / "assets" / pid / "marca" / "logo.png", franjas)
    return GEO.marcas(tmp_path / "assets")


def test_logo_propio_con_sus_colores(tmp_path):
    marcas = _marcas(tmp_path)
    assert set(marcas) == {"prov", "otro-prov"}
    propio = _pdf(tmp_path / "a.pdf", imagen=(tmp_path / "assets/prov/marca/logo.png", (40, 30, 160, 110)))
    assert GEO.revisar(propio, "a.pdf", marcas, "prov") == []


def _azul(ruta: Path, blanco: bool = False) -> Path:
    """Logo de franjas azules con margen blanco; `blanco`: la misma forma en blanco sobre transparente."""
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 100, 60), blanco)
    pix.set_rect(pix.irect, (255, 255, 255, 0) if blanco else (255, 255, 255))
    for i in range(10, 90, 20):
        pix.set_rect(fitz.IRect(i, 8, i + 10, 52), (255, 255, 255, 255) if blanco else (30, 80, 200))
    pix.save(str(ruta))
    return ruta


def test_logo_propio_en_otro_color_es_hallazgo(tmp_path):
    """Catálogo 9-nov (decisión del 10-nov): el logo debe respetar sus colores."""
    d = tmp_path / "assets" / "prov" / "marca"
    d.mkdir(parents=True)
    _azul(d / "logo.png")
    marcas = GEO.marcas(tmp_path / "assets")
    igual = _pdf(tmp_path / "a.pdf", imagen=(d / "logo.png", (40, 30, 160, 110)))
    assert GEO.revisar(igual, "a.pdf", marcas, "prov") == []
    blanco = _pdf(tmp_path / "b.pdf", imagen=(_azul(tmp_path / "w.png", blanco=True), (40, 30, 160, 110)))
    hs = GEO.revisar(blanco, "b.pdf", marcas, "prov")
    assert _puntos(hs) == [18] and hs[0]["defecto"] == "logo en otro color"
    assert GEO.miniatura(tmp_path / "assets", "prov").startswith(b"\x89PNG")
    assert GEO.miniatura(tmp_path / "assets", "sin-logo") is None


def test_logo_de_otro_proveedor(tmp_path):
    marcas = _marcas(tmp_path)
    ajeno = _pdf(tmp_path / "a.pdf", imagen=(tmp_path / "assets/otro-prov/marca/logo.png", (40, 30, 160, 110)))
    hs = GEO.revisar(ajeno, "a.pdf", marcas, "prov")
    assert _puntos(hs) == [18] and "otro-prov" in hs[0]["detectado"]
    # Una imagen que no se parece a ningún logo (variante dudosa, foto): no se concluye nada.
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 90, 60), False)
    pix.set_rect(pix.irect, (255, 255, 255))
    for i in range(0, 90, 30):
        for j in range(0, 60, 30):
            pix.set_rect(fitz.IRect(i, j, i + 15, j + 15), (0, 0, 0))
    pix.save(str(tmp_path / "foto.png"))
    otra = _pdf(tmp_path / "b.pdf", imagen=(tmp_path / "foto.png", (40, 30, 160, 110)))
    assert GEO.revisar(otra, "b.pdf", marcas, "prov") == []


def test_logo_se_asocia_al_proveedor_por_el_nombre():
    emisores = ["SOLARIS STUDIO S.A. DE C.V.", "MARKETING NORTEÑA S.A. DE C.V.", "ACME AGENTE DE SEGUROS"]
    assert GOB.emisor_de_logo("8. LOGO SL STUDIO FACTURA.jpg", emisores) == "SOLARIS STUDIO S.A. DE C.V."
    assert GOB.emisor_de_logo("13. LOGO_MARKETING NORTEÑA.jpg", emisores) == "MARKETING NORTEÑA S.A. DE C.V."
    assert GOB.emisor_de_logo("LOGO ACME AGENTE.png", emisores) == "ACME AGENTE DE SEGUROS"
    assert GOB.emisor_de_logo("4. LOGO ZETA.jpg", emisores) is None


def test_cita_con_cifra_cambiada_no_se_acepta():
    paginas = {2: EX.clave_busqueda("PERIODO AMPARADO el mes de mayo de 2026 y otros datos del servicio prestado")}
    assert EX.verificar_cita("PERIODO AMPARADO: el mes de mayo de 2026", 2, paginas) == 2
    assert EX.verificar_cita("PERIODO AMPARADO: el mes de mayo de 2028", 2, paginas) is None
