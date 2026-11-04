"""Respuestas de la IA cortadas por el tope de tokens: se rescatan los hallazgos (ya pagados).

    python -m pytest pruebas/prueba_respuestas.py -v
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "worker"))

from auditor.capa2 import _json_de  # noqa: E402

HALLAZGOS = '"hallazgos": [{"punto": 32, "pagina": 1, "cita": "a"}, {"punto": 38, "pagina": 2, "cita": "b"}]'


def test_respuesta_completa():
    d = _json_de('```json\n{"criterio_materialidad": "SERVICIOS", ' + HALLAZGOS + ', "descartados": []}\n```')
    assert len(d["hallazgos"]) == 2 and "_cortada" not in d


def test_cortada_dentro_de_los_descartados_conserva_los_completos():
    t = ('```json\n{"criterio_materialidad": "SERVICIOS", ' + HALLAZGOS +
         ', "descartados": [{"punto": 25, "candidato": "x", "motivo": "y"}, {"punto": 26, "candidato": "inc')
    d = _json_de(t)
    assert len(d["hallazgos"]) == 2 and len(d["descartados"]) == 1 and d["_cortada"]


def test_cortada_al_empezar_los_descartados():
    d = _json_de('{"criterio_materialidad": "BIENES", ' + HALLAZGOS + ', "descartados": [{"pun')
    assert len(d["hallazgos"]) == 2 and d["_cortada"]


def test_cortada_dentro_de_los_hallazgos_sigue_siendo_error():
    try:
        _json_de('{"criterio_materialidad": "BIENES", "hallazgos": [{"punto": 32, "cita": "a')
    except ValueError:
        return
    raise AssertionError("debió fallar: no hay hallazgos completos que rescatar")
