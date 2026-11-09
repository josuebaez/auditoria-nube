#!/usr/bin/env python3
"""Capturas del Excel con el recuadro rojo sobre la cita del hallazgo, con PDF de prueba.

    python -m pytest pruebas/prueba_capturas.py -v
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pymupdf as fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "worker"))

from auditor import consolidar as CO  # noqa: E402

PARRAFO = ("La entrega efectuada a favor del cliente comprende diversos materiales de oficina, papelería y "
           "consumibles de impresión necesarios para la operación de sus áreas administrativas durante el periodo.")


def _pdf(ruta: Path) -> Path:
    d = fitz.open()
    pg = d.new_page(width=612, height=792)
    pg.insert_text((72, 100), "Soporte documental de 10 partidas", fontsize=11)
    pg.insert_textbox(fitz.Rect(72, 200, 400, 300), PARRAFO, fontsize=11)
    for x, celda in ((72, "3"), (110, "CAJAS"), (170, "DE"), (200, "ARCHIVO"), (330, "40"), (400, "$1,200.00")):
        pg.insert_text((x, 500), celda, fontsize=11)  # renglón de tabla: cada celda es un texto aparte
    pg.insert_text((72, 770), "Folio 120 · UUID ABCD1234", fontsize=8)  # pie de página
    d.save(str(ruta))
    return ruta


class _Nube:
    def __init__(self, origen: Path):
        self.origen = origen

    def bajar(self, _key, destino):
        shutil.copy(self.origen, destino)


def _capturas(tmp_path):
    pdf = _pdf(tmp_path / "a.pdf")
    m = {"archivos": {"a.pdf": {"sha256": "abc", "key": "k"}}}
    return CO.Capturas(_Nube(pdf), m, tmp_path)


def _rojos(jpg: bytes) -> int:
    pix = fitz.Pixmap(jpg)
    return sum(1 for y in range(0, pix.height, 2) for x in range(0, pix.width, 2)
               if (lambda p: p[0] > 170 and p[1] < 90 and p[2] < 90)(pix.pixel(x, y)))


def _h(cita, pagina=1):
    return {"archivo": "a.pdf", "pagina": pagina, "cita": cita}


def test_ubica_cita_de_un_renglon_de_varios_y_de_tabla(tmp_path):
    pg = fitz.open(_pdf(tmp_path / "a.pdf"))[0]
    assert len(CO.ubicar_cita(pg, "Soporte documental de 10 partidas")) == 1
    varios = CO.ubicar_cita(pg, "materiales de oficina, papelería y consumibles de impresión necesarios para la operación")
    assert len(varios) >= 2  # un recuadro por renglón
    caja = None
    for r in CO.ubicar_cita(pg, "3 CAJAS DE ARCHIVO 40 $1,200.00"):
        caja = r if caja is None else caja | r
    assert caja.x0 < 80 and caja.x1 > 440 and 485 < caja.y1 < 510  # todo el renglón de la tabla
    # Celdas citadas en otro orden que en la página: no aparece seguida; se toma el renglón.
    tabla = CO.ubicar_cita(pg, "ARCHIVO 3 CAJAS $1,200.00 40")
    assert len(tabla) == 1 and tabla[0].x0 < 80 and tabla[0].x1 > 440 and 485 < tabla[0].y1 < 510
    assert CO.ubicar_cita(pg, "frase que no está en la página") == []
    assert CO.ubicar_cita(pg, "") == []


def test_mejor_sin_recuadro_que_en_otro_lugar(tmp_path):
    pg = fitz.open(_pdf(tmp_path / "a.pdf"))[0]
    # Cita corta de una tabla que no está: coincide a medias con el pie «Folio 120», no se marca.
    assert CO.ubicar_cita(pg, "CONCEPTO FOLIO 120") == []
    # La IA cambió una palabra: se marcan los tramos que sí están seguidos en el párrafo y no el
    # «10 partidas» del título, que está en otra zona.
    hits = CO.ubicar_cita(pg, "materiales de oficina, papelería y consumibles de impresión necesarios ALTERADO 10 partidas")
    assert hits and all(190 < r.y0 < 310 for r in hits)


def test_captura_con_recuadro_en_su_lugar(tmp_path):
    cap = _capturas(tmp_path)
    jpg = cap.de(_h("Soporte documental de 10 partidas"))
    assert jpg and _rojos(jpg) > 20
    pix = fitz.Pixmap(jpg)
    # La franja va de la cita −40 pt a +40 pt: el recuadro queda en la parte media, no en los bordes.
    filas = [y for y in range(pix.height) if any(pix.pixel(x, y)[0] > 170 and pix.pixel(x, y)[1] < 90
                                                 for x in range(0, pix.width, 3))]
    assert filas and 0.2 * pix.height < min(filas) and max(filas) < 0.8 * pix.height


def test_sin_cita_ubicable_no_hay_recuadro_ni_error(tmp_path):
    cap = _capturas(tmp_path)
    jpg = cap.de(_h("frase que no está en la página"))
    assert jpg and _rojos(jpg) == 0


def test_el_recuadro_no_pasa_a_la_siguiente_captura_de_la_pagina(tmp_path):
    cap = _capturas(tmp_path)
    assert _rojos(cap.de(_h("Soporte documental de 10 partidas"))) > 20
    # Misma página, captura completa (cita no ubicable): no debe traer el recuadro de la anterior.
    assert _rojos(cap.de(_h("frase que no está en la página"))) == 0


def test_si_falla_el_dibujo_la_captura_sale_sin_recuadro(tmp_path, monkeypatch):
    def falla(*_a, **_k):
        raise RuntimeError("falla al dibujar")
    monkeypatch.setattr(CO, "_recuadros", falla)
    cap = _capturas(tmp_path)
    jpg = cap.de(_h("Soporte documental de 10 partidas"))
    assert jpg and _rojos(jpg) == 0 and cap.total == 1
