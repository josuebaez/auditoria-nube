#!/usr/bin/env python3
"""Documentos que la IA no alcanzó a analizar: nunca aparecen como limpios y se
vuelven a mandar en la siguiente versión (solo esos, sin reintento automático).

    python -m pytest pruebas/prueba_pendientes.py -v

Usa la misma simulación de AWS que prueba_reintentos.py. No necesita el Motor.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import boto3
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "oficina"))

from prueba_reintentos import BUCKET, LOTE, MANIFIESTO, VER, _etapa, _preparar, nube  # noqa: E402,F401
from auditor import capa2  # noqa: E402
from auditor.consolidar import arrastrar  # noqa: E402

M = {"lote": LOTE, "version": VER}


# ------------------------------------------------------------ recoger
def _tarea_recoger(nube, job: str, ids: list, estado: str = "PartiallyCompleted") -> dict:
    key_ids = nube.escribir_json(f"{capa2._pref_bedrock(M, 'jobs')}/{job}/ids.json", ids)
    return {"tipo": "capa2_recoger", "task_id": f"recoger-{job}", "lote": LOTE, "version": VER,
            "manifiesto": MANIFIESTO, "job": job, "ids": key_ids, "lotes": True, "registrado": False,
            "estado_bedrock": estado, "salida": f"{capa2._pref_bedrock(M, 'salida')}/{job}/"}


def _salida(nube, job: str, ids: list) -> None:
    ok = {"content": [{"type": "text", "text": '{"hallazgos": []}'}], "usage": {"input_tokens": 10, "output_tokens": 5}}
    lineas = [json.dumps({"recordId": r, "modelOutput": ok}) for r in ids]
    nube.escribir_bytes(f"{capa2._pref_bedrock(M, 'salida')}/{job}/entrada.jsonl.out", "\n".join(lineas).encode())


def _errores(nube, job: str) -> list:
    return nube.leer_json(f"resultados/{LOTE}/{VER}/capa2/errores/{job}.json")


def test_documento_sin_respuesta_queda_como_no_analizado(nube, tmp_path):
    _preparar(nube, 3)                                    # r00000, r00001, r00002 → doc0, doc1, doc2
    nube.etapa_definir(LOTE, VER, "capa2_recoger", 1, {})
    _salida(nube, "job-a", ["r00000", "r00002"])          # Bedrock no devolvió nada para r00001
    capa2.recoger(nube, _tarea_recoger(nube, "job-a", ["r00000", "r00001", "r00002"]), tmp_path)
    assert [e["archivo"] for e in _errores(nube, "job-a")] == ["doc1.pdf"]


def test_trabajo_fallido_completo_no_detiene_el_lote(nube, tmp_path):
    _preparar(nube, 2)
    nube.etapa_definir(LOTE, VER, "capa2_recoger", 1, {"tipo": "consolidar", "task_id": "consolidar-x"})
    # Antes: sin archivos de salida la tarea se rechazaba y el Excel nunca se armaba.
    capa2.recoger(nube, _tarea_recoger(nube, "job-b", ["r00000", "r00001"], estado="Failed"), tmp_path)
    assert sorted(e["archivo"] for e in _errores(nube, "job-b")) == ["doc0.pdf", "doc1.pdf"]
    assert _etapa(nube)["hechas"]["N"] == "1"            # la etapa avanzó: consolidar se encoló


def test_trabajo_sin_lista_de_documentos_se_sigue_rechazando(nube, tmp_path):
    tarea = _tarea_recoger(nube, "job-c", [])
    tarea.pop("ids")                                      # trabajos creados antes de este cambio
    with pytest.raises(capa2.PaqueteRechazado):
        capa2.recoger(nube, tarea, tmp_path)


# ---------------------------------------------------------- arrastrar
def _m(cambiados):
    return {"version": "v02", "version_previa": "v01", "cambiados": cambiados,
            "archivos": {"a.pdf": {}, "b.pdf": {}, "c.pdf": {}, "d.pdf": {}}}


PREVIOS = [{"archivo": "b.pdf", "origen": "capa1", "punto": 5},
           {"archivo": "b.pdf", "origen": "capa2", "punto": 37},
           {"archivo": "c.pdf", "origen": "capa1", "punto": 7},
           {"archivo": "c.pdf", "origen": "capa2", "punto": 38}]


def test_pendiente_revisado_en_esta_version():
    # b.pdf no cambió pero estaba pendiente y ahora sí pasó por la IA (junto con a.pdf, que cambió).
    hs, errores = arrastrar(_m(["a.pdf"]), PREVIOS, ["b.pdf"], archivos_ia={"a.pdf", "b.pdf"})
    # Lo del Motor no se arrastra de aquí (lo resuelve capa1_vigente); de b.pdf lo de la IA ya es nuevo.
    assert {(h["archivo"], h["origen"]) for h in hs} == {("c.pdf", "capa2")}
    assert errores == []


def test_pendiente_no_revisado_sigue_pendiente():
    hs, errores = arrastrar(_m(["a.pdf"]), PREVIOS, ["b.pdf"], archivos_ia={"a.pdf"})
    assert [e["archivo"] for e in errores] == ["b.pdf"]  # nunca aparece como limpio
    assert errores[0]["arrastrado"] is True


def test_con_todos_no_duplica_hallazgos_de_la_ia():
    # Segunda revisión con --archivos todos: todo lo de la IA es nuevo, nada se arrastra.
    hs, _ = arrastrar(_m(["a.pdf"]), PREVIOS, [], archivos_ia={"a.pdf", "b.pdf", "c.pdf", "d.pdf"})
    assert hs == []


def test_pendiente_que_cambio_no_se_arrastra():
    _, errores = arrastrar(_m(["b.pdf"]), PREVIOS, ["b.pdf"], archivos_ia=set())
    assert errores == []                                  # cambió: se audita como cualquier cambiado


# -------------------------------------------------- encolar (oficina)
class _Oficina:
    def c(self, servicio):
        return boto3.client(servicio)


def test_encolar_suma_los_pendientes_de_la_version_previa(nube):
    import oficina as OF
    m = {"lote": LOTE, "version_previa": "v01", "archivos": {"a.pdf": {}, "b.pdf": {}, "c.pdf": {}}}
    assert OF._pendientes_ia(_Oficina(), BUCKET, m, ["a.pdf"]) == []           # v01 sin segunda revisión
    nube.escribir_json(f"resultados/{LOTE}/v01/consolidado/pendientes_ia.json", ["a.pdf", "b.pdf", "x.pdf"])
    # a.pdf ya va por haber cambiado; x.pdf ya no está en el lote.
    assert OF._pendientes_ia(_Oficina(), BUCKET, m, ["a.pdf"]) == ["b.pdf"]
    assert OF._pendientes_ia(_Oficina(), BUCKET, {**m, "version_previa": None}, []) == []


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
