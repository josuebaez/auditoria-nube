#!/usr/bin/env python3
"""Una llamada a Claude por folio: el ENTREGABLE y sus complementos van juntos, y cada hallazgo
se valida contra el archivo al que Claude lo atribuye.

    python -m pytest pruebas/prueba_folios.py -v

Usa la misma simulación de AWS que prueba_reintentos.py. No necesita el Motor.
"""
from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from prueba_reintentos import LOTE, MANIFIESTO, VER, nube  # noqa: E402,F401
from auditor import capa2  # noqa: E402

M = {"lote": LOTE, "version": VER}
ENT = "PROV A/PROV A - ENTREGABLE - 101 - abcd0001.pdf"
COM = "PROV A/PROV A - COMPLEMENTO1 - 101 - abcd0001.pdf"


class Perfil(dict):
    ref = "general@prueba"


def _parte(archivo: str, sha: str, folio: str = "101") -> dict:
    doc = {"archivo": archivo, "sha256": sha * 8, "proveedor": "PROV A", "folio": folio,
           "paginas_imagen": [], "con_fuentes": []}
    return {"doc": doc, "contenido": [{"type": "text", "text": f"ARCHIVO: {archivo}\n..."}], "tokens": 100}


# ------------------------------------------------------------ registros
def test_un_registro_por_folio_con_todos_sus_archivos():
    grupos = {"PROV A|101": [_parte(ENT, "a"), _parte(COM, "b")], "PROV A|102": [_parte("x.pdf", "c", "102")]}
    registros, mapa = capa2.registros_por_folio(grupos, "SISTEMA", Perfil(max_tokens_salida=4000))
    assert len(registros) == 2 and len(mapa) == 2
    r = json.loads(registros[0])
    textos = [b["text"] for b in r["modelInput"]["messages"][0]["content"]]
    assert textos[0].startswith("FOLIO 101: 2 archivos") and ENT in textos[0] and COM in textos[0]
    assert r["modelInput"]["max_tokens"] == 4000 + 2500           # más salida por el archivo extra
    assert [d["archivo"] for d in mapa[r["recordId"]]["documentos"]] == [ENT, COM]
    solo = json.loads(registros[1])                                 # un solo archivo: sin encabezado
    assert solo["recordId"] == ("c" * 8)[:24] and solo["modelInput"]["max_tokens"] == 4000
    assert not solo["modelInput"]["messages"][0]["content"][0]["text"].startswith("FOLIO")


def test_folio_grande_se_parte_y_la_salida_tiene_techo():
    partes = [_parte(f"d{i}.pdf", chr(97 + i)) for i in range(8)]
    registros, mapa = capa2.registros_por_folio({"P|1": partes}, "S", Perfil(
        max_tokens_salida=4000, max_archivos_por_llamada=6, max_tokens_salida_llamada=12000))
    assert [len(v["documentos"]) for v in mapa.values()] == [6, 2]
    assert [json.loads(x)["modelInput"]["max_tokens"] for x in registros] == [12000, 6500]


def test_doc_de_reconoce_el_archivo():
    docs = [{"archivo": ENT}, {"archivo": COM}]
    assert capa2._doc_de(COM, docs)["archivo"] == COM
    assert capa2._doc_de(Path(COM).name, docs)["archivo"] == COM            # sin carpeta
    assert capa2._doc_de(Path(COM).stem.upper(), docs)["archivo"] == COM    # sin .pdf, otra caja
    assert capa2._doc_de("otro.pdf", docs) is None and capa2._doc_de("", docs) is None
    assert capa2._doc_de(None, [{"archivo": ENT}])["archivo"] == ENT        # uno solo: es ese


# ------------------------------------------------------------- recoger
def _texto(nube, sha: str, archivo: str, texto: str) -> None:
    doc = {"nombre": archivo, "paginas": [{"n": 1, "t": texto, "img": 0, "dib": 0}]}
    nube.escribir_bytes(f"{capa2._pref_bedrock(M, 'textos')}/{sha}.json.gz", gzip.compress(json.dumps(doc).encode()))


def _hallazgo(archivo, cita: str) -> dict:
    return {"archivo": archivo, "punto": 37, "pagina": 1, "defecto": "genérico", "cita": cita,
            "detectado": "Texto genérico", "contraste": "Concepto del CFDI", "porque": "No es específico",
            "accion": "Agregar en la pág. 1 el detalle del servicio."}


def _recoger(nube, tmp_path, respuesta: dict) -> tuple:
    mapa = {"g1": {"documentos": [
        {"archivo": ENT, "sha256": "s-ent", "proveedor": "PROV A", "folio": "101", "paginas_imagen": [],
         "con_fuentes": []},
        {"archivo": COM, "sha256": "s-com", "proveedor": "PROV A", "folio": "101", "paginas_imagen": [],
         "con_fuentes": [], "copias": ["PROV B/copia.pdf"]}], "tokens_estimados": 10}}
    nube.escribir_json(f"{capa2._pref_bedrock(M, 'mapas')}/t1.json", mapa)
    _texto(nube, "s-ent", ENT, "El proveedor entrego el informe mensual de mantenimiento.")
    _texto(nube, "s-com", COM, "Se realizaron actividades diversas de apoyo.")
    salida = f"{capa2._pref_bedrock(M, 'salida')}/job-f/"
    out = {"content": [{"type": "text", "text": json.dumps(respuesta)}], "usage": {"input_tokens": 10, "output_tokens": 5}}
    nube.escribir_bytes(salida + "entrada.jsonl.out", json.dumps({"recordId": "g1", "modelOutput": out}).encode())
    key_ids = nube.escribir_json(f"{capa2._pref_bedrock(M, 'jobs')}/job-f/ids.json", ["g1"])
    nube.etapa_definir(LOTE, VER, "capa2_recoger", 1, {})
    capa2.recoger(nube, {"tipo": "capa2_recoger", "task_id": "recoger-job-f", "lote": LOTE, "version": VER,
                         "manifiesto": MANIFIESTO, "job": "job-f", "ids": key_ids, "lotes": True,
                         "registrado": False, "salida": salida}, tmp_path)
    pref = f"resultados/{LOTE}/{VER}/capa2"
    leer = lambda k: [json.loads(x) for x in nube.s3.get_object(Bucket=nube.cfg.bucket, Key=f"{pref}/{k}/job-f.jsonl")  # noqa: E731
                      ["Body"].read().decode().splitlines() if x]
    return leer("hallazgos"), leer("descartados"), nube.leer_json(f"{pref}/criterios/job-f.json")


def test_cada_hallazgo_va_a_su_archivo(nube, tmp_path):
    hs, ds, criterios = _recoger(nube, tmp_path, {"criterio_materialidad": "servicios", "hallazgos": [
        _hallazgo(Path(COM).name, "actividades diversas de apoyo"),     # del complemento (sin carpeta)
        _hallazgo(ENT, "actividades diversas de apoyo"),                # cita de OTRO archivo del folio
        _hallazgo("no-existe.pdf", "informe mensual")],                 # archivo que no es del folio
        "descartados": [{"archivo": ENT, "punto": 38, "candidato": "x", "motivo": "sí trae fechas"}]})
    # El hallazgo del complemento vale para él y para su copia exacta (otro folio).
    assert sorted(h["archivo"] for h in hs) == sorted([COM, "PROV B/copia.pdf"])
    assert next(h for h in hs if h["archivo"] == "PROV B/copia.pdf")["revision_compartida_con"] == COM
    motivos = {d["motivo"] for d in ds if d["archivo"] == ENT}
    assert "validación automática: la cita no aparece en el documento" in motivos
    assert any("no-existe.pdf" in m for m in motivos) and "sí trae fechas" in motivos
    assert criterios == {ENT: "SERVICIOS", COM: "SERVICIOS", "PROV B/copia.pdf": "SERVICIOS"}


def test_respuesta_fallida_marca_todos_los_archivos_del_folio(nube, tmp_path):
    _recoger(nube, tmp_path, {"hallazgos": []})  # deja el mapa y los textos
    salida = f"{capa2._pref_bedrock(M, 'salida')}/job-f/entrada.jsonl.out"
    nube.escribir_bytes(salida, json.dumps({"recordId": "g1", "error": {"errorMessage": "ThrottlingException"}}).encode())
    capa2.recoger(nube, {"tipo": "capa2_recoger", "task_id": "recoger-job-f2", "lote": LOTE, "version": VER,
                         "manifiesto": MANIFIESTO, "job": "job-f2", "lotes": False, "registrado": False,
                         "salida": f"{capa2._pref_bedrock(M, 'salida')}/job-f/"}, tmp_path)
    errores = nube.leer_json(f"resultados/{LOTE}/{VER}/capa2/errores/job-f2.json")
    assert sorted(e["archivo"] for e in errores) == sorted([ENT, COM, "PROV B/copia.pdf"])
