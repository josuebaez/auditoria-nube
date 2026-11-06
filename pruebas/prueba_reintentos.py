#!/usr/bin/env python3
"""Reintentos: Claude nunca se manda ni se cobra dos veces, y el avance no se cuenta doble.

    pip install pytest "moto[s3,dynamodb]" -r worker/requirements.txt
    python -m pytest pruebas/prueba_reintentos.py -v

S3 y DynamoDB simulados con moto; Bedrock con un doble que cuenta cuántos
trabajos se crean y cuántas llamadas directas se hacen. No necesita el Motor.
"""
from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "worker"))
os.environ.update(AWS_DEFAULT_REGION="us-east-1", AWS_ACCESS_KEY_ID="x", AWS_SECRET_ACCESS_KEY="x")

from auditor import capa2  # noqa: E402
from auditor.nube import Cfg, Nube  # noqa: E402

CLIENTE, BUCKET, TABLA, LOTE, VER = "demo", "auditoria-demo", "control", "L1", "v01"
MANIFIESTO = f"paquetes/{LOTE}/{VER}/manifiesto.json"


class Falla(Exception):
    """Simula que la máquina muere o AWS falla a media tarea."""


class BedrockSimulado:
    def __init__(self):
        self.trabajos = {}          # nombre → arn (lo que existe en Bedrock)
        self.creaciones = []        # cada llamada que habría generado un cobro
        self.fallar_en = None       # número de creación (1, 2, …) que falla ANTES de crear

    def list_model_invocation_jobs(self, nameContains=""):
        return {"invocationJobSummaries": [{"jobName": n, "jobArn": a, "status": "InProgress"}
                                           for n, a in self.trabajos.items() if nameContains in n]}

    def create_model_invocation_job(self, jobName, clientRequestToken, **_):
        if self.fallar_en == len(self.creaciones) + 1:
            self.fallar_en = None
            raise Falla("Bedrock no respondió")
        assert clientRequestToken == jobName
        if jobName not in self.trabajos:  # mismo token = Bedrock ignora la petición repetida
            self.creaciones.append(jobName)
            self.trabajos[jobName] = f"arn:aws:bedrock:us-east-1:1:model-invocation-job/{jobName}"
        return {"jobArn": self.trabajos[jobName]}


class RuntimeSimulado:
    def __init__(self):
        self.llamadas = 0

    def invoke_model(self, **_):
        self.llamadas += 1
        cuerpo = {"content": [{"type": "text", "text": '{"hallazgos": [], "criterio_materialidad": "servicios"}'}],
                  "usage": {"input_tokens": 1000, "output_tokens": 100}}
        return {"body": io.BytesIO(json.dumps(cuerpo).encode())}


@pytest.fixture
def nube(tmp_path):
    with mock_aws():
        boto3.client("s3").create_bucket(Bucket=BUCKET)
        boto3.client("dynamodb").create_table(
            TableName=TABLA, BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"},
                                  {"AttributeName": "sk", "AttributeType": "S"}])
        cola = boto3.client("sqs").create_queue(QueueName="tareas")["QueueUrl"]
        os.environ.update(CLIENTE=CLIENTE, BUCKET=BUCKET, COLA_TAREAS=cola, COLA_RESULTADOS=cola,
                          TABLA_CONTROL=TABLA, BEDROCK_MIN_REGISTROS="100", BEDROCK_MAX_REGISTROS="100",
                          LIMITE_MENSUAL_USD="1000", LIMITE_DIARIO_USD="1000", TRABAJO_DIR=str(tmp_path))
        n = Nube(Cfg.desde_entorno())
        n.bedrock, n.bedrock_rt = BedrockSimulado(), RuntimeSimulado()
        n.escribir_json(MANIFIESTO, {"cliente": CLIENTE, "lote": LOTE, "version": VER, "archivos": {}})
        yield n


def _preparar(nube: Nube, registros: int) -> None:
    """Lo que dejan las tareas capa2_preparar: entradas JSONL y mapas."""
    m = {"lote": LOTE, "version": VER}
    lineas, mapa = [], {}
    for i in range(registros):
        rid = f"r{i:05d}"
        lineas.append(json.dumps({"recordId": rid, "modelInput": {"messages": []}}))
        mapa[rid] = {"archivo": f"doc{i}.pdf", "sha256": rid, "tokens_estimados": 1000}
    nube.escribir_bytes(f"{capa2._pref_bedrock(m, 'entrada')}/t1.jsonl", ("\n".join(lineas) + "\n").encode())
    nube.escribir_json(f"{capa2._pref_bedrock(m, 'mapas')}/t1.json", mapa)


def _tarea(task_id: str = "enviar-L1-v01-111") -> dict:
    return {"tipo": "capa2_enviar", "task_id": task_id, "lote": LOTE, "version": VER, "manifiesto": MANIFIESTO}


def _enviar(nube: Nube, tarea: dict, tmp_path: Path) -> dict:
    return capa2.enviar(nube, tarea, tmp_path / "t")


def _jobs_en_tabla(nube: Nube) -> list:
    r = nube.ddb.query(TableName=TABLA, KeyConditionExpression="pk = :p",
                       ExpressionAttributeValues={":p": {"S": f"JOB#{CLIENTE}"}})
    return [it["sk"]["S"] for it in r["Items"]]


def _etapa(nube: Nube) -> dict:
    return nube.ddb.get_item(TableName=TABLA, Key=nube._k("ETAPA", f"{LOTE}#{VER}#capa2_recoger"))["Item"]


def test_falla_a_media_corrida_no_duplica(nube, tmp_path):
    _preparar(nube, 250)                      # 3 trabajos parejos: 84 + 83 + 83
    nube.bedrock.fallar_en = 2
    with pytest.raises(Falla):
        _enviar(nube, _tarea(), tmp_path)
    assert len(nube.bedrock.creaciones) == 1  # el primero sí se creó

    r = _enviar(nube, _tarea(), tmp_path)     # SQS reintenta la misma tarea
    assert len(nube.bedrock.creaciones) == 3, nube.bedrock.creaciones
    assert len(set(nube.bedrock.creaciones)) == 3
    assert r["metricas"]["trabajos_ya_enviados"] == 1
    assert sorted(_jobs_en_tabla(nube)) == sorted(nube.bedrock.creaciones)

    _enviar(nube, _tarea(), tmp_path)         # un tercer intento tampoco crea nada
    assert len(nube.bedrock.creaciones) == 3


def test_muere_entre_crear_y_anotar(nube, tmp_path, monkeypatch):
    _preparar(nube, 150)
    original = nube.job_registrar
    llamadas = {"n": 0}

    def registrar_y_morir(*a, **k):
        llamadas["n"] += 1
        if llamadas["n"] == 1:
            raise Falla("la máquina Spot se apagó")
        return original(*a, **k)

    monkeypatch.setattr(nube, "job_registrar", registrar_y_morir)
    with pytest.raises(Falla):
        _enviar(nube, _tarea(), tmp_path)
    assert len(nube.bedrock.creaciones) == 1 and not _jobs_en_tabla(nube)  # creado pero sin anotar

    _enviar(nube, _tarea(), tmp_path)
    assert len(nube.bedrock.creaciones) == 2  # el primero se encontró por nombre, no se creó otro
    assert len(_jobs_en_tabla(nube)) == 2


def test_reintento_no_reinicia_la_etapa(nube, tmp_path):
    _preparar(nube, 250)
    nube.bedrock.fallar_en = 3
    with pytest.raises(Falla):
        _enviar(nube, _tarea(), tmp_path)
    m = {"lote": LOTE, "version": VER}
    nube.etapa_avanzar(m["lote"], m["version"], "capa2_recoger", "recoger-1")  # un trabajo ya se recogió
    _enviar(nube, _tarea(), tmp_path)
    assert _etapa(nube)["hechas"]["N"] == "1"  # el conteo no se perdió


def test_reintento_ya_autorizado_no_lo_frena_el_gasto(nube, tmp_path):
    _preparar(nube, 250)
    nube.bedrock.fallar_en = 2
    with pytest.raises(Falla):
        _enviar(nube, _tarea(), tmp_path)
    nube.gasto_sumar(5000, 0, 0, 0, 0, clave="otro-trabajo")  # mientras tanto, el gasto pasó el límite
    _enviar(nube, _tarea(), tmp_path)         # la corrida ya autorizada se completa
    assert len(nube.bedrock.creaciones) == 3
    with pytest.raises(capa2.CorteGasto):     # una corrida nueva sí se frena
        _enviar(nube, _tarea("enviar-L1-v01-222"), tmp_path)


def test_corrida_nueva_si_envia(nube, tmp_path):
    _preparar(nube, 150)
    _enviar(nube, _tarea("enviar-L1-v01-111"), tmp_path)
    _enviar(nube, _tarea("enviar-L1-v01-222"), tmp_path)  # re-encolar a propósito
    assert len(nube.bedrock.creaciones) == 4


def test_bajo_demanda_no_vuelve_a_llamar(nube, tmp_path):
    _preparar(nube, 5)                        # menos del mínimo: llamada directa
    _enviar(nube, _tarea(), tmp_path)
    assert nube.bedrock_rt.llamadas == 5
    _enviar(nube, _tarea(), tmp_path)         # reintento: las respuestas ya están guardadas
    assert nube.bedrock_rt.llamadas == 5


def _mensajes_en_cola(nube: Nube) -> int:
    attrs = nube.sqs.get_queue_attributes(QueueUrl=nube.cfg.cola_tareas, AttributeNames=["ApproximateNumberOfMessages"])
    return int(attrs["Attributes"]["ApproximateNumberOfMessages"])


def test_contador_no_suma_dos_veces_la_misma_tarea(nube):
    m = {"lote": LOTE, "version": VER}
    nube.etapa_definir(LOTE, VER, "capa2_preparar", 3, {"tipo": "capa2_enviar", "task_id": "enviar-1"})
    assert capa2._avanzar_etapa(nube, m, "capa2_preparar", "prep-1") is None
    assert capa2._avanzar_etapa(nube, m, "capa2_preparar", "prep-1") is None  # reintento de la misma tarea
    assert capa2._avanzar_etapa(nube, m, "capa2_preparar", "prep-2") is None  # antes: aquí ya iba en 3 de 3
    assert _mensajes_en_cola(nube) == 0, "enviar arrancó antes de que terminara prep-3"
    assert capa2._avanzar_etapa(nube, m, "capa2_preparar", "prep-3")["tipo"] == "capa2_enviar"
    assert capa2._avanzar_etapa(nube, m, "capa2_preparar", "prep-3") is None  # reintento de la última
    assert _mensajes_en_cola(nube) == 1
    etapa = nube.ddb.get_item(TableName=TABLA, Key=nube._k("ETAPA", f"{LOTE}#{VER}#capa2_preparar"))["Item"]
    assert etapa["hechas"]["N"] == "3"


def test_gasto_se_suma_una_vez_por_trabajo(nube):
    assert nube.gasto_sumar(10.0, 1000, 100, 0, 5, clave="trabajo-A") is True
    assert nube.gasto_sumar(10.0, 1000, 100, 0, 5, clave="trabajo-A") is False  # reintento de recoger
    assert nube.gasto()["mes"] == pytest.approx(10.0)
    assert nube.gasto_sumar(4.0, 1000, 100, 0, 5, clave="trabajo-B") is True
    assert nube.gasto() == pytest.approx({"dia": 14.0, "mes": 14.0})


def test_recoger_reintentado_no_duplica_gasto_ni_avance(nube, tmp_path):
    _preparar(nube, 5)
    _enviar(nube, _tarea(), tmp_path)         # bajo demanda: envía, recoge y avanza
    gasto = nube.gasto()["mes"]
    assert gasto > 0
    nombre = capa2._nombre_job(CLIENTE, LOTE, VER, _tarea()["task_id"], 999)
    recoger = {"tipo": "capa2_recoger", "task_id": f"recoger-{nombre}", "lote": LOTE, "version": VER,
               "manifiesto": MANIFIESTO, "job": nombre, "lotes": False, "registrado": False,
               "salida": f"{capa2._pref_bedrock({'lote': LOTE, 'version': VER}, 'salida')}/{nombre}/"}
    capa2.recoger(nube, recoger, tmp_path / "r")  # SQS entrega la misma tarea otra vez
    assert nube.gasto()["mes"] == pytest.approx(gasto)
    assert _etapa(nube)["hechas"]["N"] == "1"
    assert _mensajes_en_cola(nube) == 1       # consolidar se encoló una sola vez


def test_reparto_parejo_por_registros():
    # Antes: 20,050 registros → 20,000 + 50 (Bedrock rechaza el de 50). Ahora: 10,025 + 10,025.
    cortes = capa2.repartir([1000] * 20050, max_reg=20000, min_reg=100, max_bytes=capa2.TOPE_BYTES_TROZO)
    assert [b - a for a, b in cortes] == [10025, 10025]


def test_reparto_parejo_por_tamano():
    # Registros con imágenes (~120 KB): el tope que manda es el de tamaño, no el de registros.
    tamanos = [120_000] * 15_100
    cortes = capa2.repartir(tamanos, max_reg=20000, min_reg=100, max_bytes=capa2.TOPE_BYTES_TROZO)
    piezas = [b - a for a, b in cortes]
    assert max(piezas) - min(piezas) <= 1 and min(piezas) >= 100
    assert all(sum(tamanos[a:b]) <= capa2.TOPE_BYTES_TROZO for a, b in cortes)
    assert cortes[0][0] == 0 and cortes[-1][1] == len(tamanos)


def test_reparto_con_registros_desiguales_agrega_un_trozo():
    tamanos = [10] * 300 + [300] * 300           # los pesados quedan juntos al final
    cortes = capa2.repartir(tamanos, max_reg=1000, min_reg=100, max_bytes=60_000)
    # Por tamaño total bastarían 2 trozos, pero el segundo se pasaría (90,000): se usan 3 de 200.
    assert [b - a for a, b in cortes] == [200, 200, 200]
    assert all(sum(tamanos[a:b]) <= 60_000 for a, b in cortes)


def test_aviso_de_apagado_devuelve_la_tarea_a_la_cola(nube, monkeypatch):
    """Spot: al SIGTERM la tarea vuelve a la cola de inmediato (no espera a que venza su visibilidad)."""
    from auditor import main as W
    nube.sqs.send_message(QueueUrl=nube.cfg.cola_tareas,
                          MessageBody=json.dumps({"tipo": "capa1", "task_id": "capa1-x", "lote": LOTE}))
    msg = nube.recibir()
    assert nube.recibir() is None                      # mientras se procesa, nadie más la ve

    def tarea_larga(*_):
        W._al_terminar(15, None)                       # llega el aviso a media tarea
        raise AssertionError("no debió seguir")

    monkeypatch.setitem(W.MANEJADORES, "capa1", tarea_larga)
    monkeypatch.setattr(W.perfil, "cargar", lambda *a, **k: None)
    monkeypatch.setattr(W.perfil, "activar", lambda *a, **k: None)
    monkeypatch.setattr(W, "_DETENER", False)
    with pytest.raises(W.Detenido):
        W.procesar(nube, msg)
    otra = nube.recibir()                              # otra máquina la toma ya
    assert otra is not None and json.loads(otra["Body"])["task_id"] == "capa1-x"
    assert nube.tarea_estado("capa1-x") == "en_proceso"  # no se marcó como error ni como terminada
    assert not W._EN_CURSO


def test_nombre_de_trabajo():
    n = capa2._nombre_job("cliente-largo", "LOTE_CON ESPACIOS Y MUCHO TEXTO" * 3, "v01", "enviar-x", 7)
    assert len(n) <= 63 and n.endswith("-007") and "--" not in n
    assert n == capa2._nombre_job("cliente-largo", "LOTE_CON ESPACIOS Y MUCHO TEXTO" * 3, "v01", "enviar-x", 7)
    assert n != capa2._nombre_job("cliente-largo", "LOTE_CON ESPACIOS Y MUCHO TEXTO" * 3, "v01", "enviar-y", 7)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))


# ------------------------------------------------- cuota de llamadas por minuto
def test_turno_reparte_la_cuota_por_minuto(nube, monkeypatch):
    """La cuota es de la cuenta: el contador del minuto lo comparten todas las máquinas."""
    import auditor.nube as NB
    reloj = {"t": 6000.0}
    esperas = []
    monkeypatch.setattr(NB.time, "time", lambda: reloj["t"])
    monkeypatch.setattr(NB.time, "sleep", lambda s: (esperas.append(s), reloj.update(t=reloj["t"] + s)))
    nube.cfg.llamadas_minuto = 2
    for _ in range(3):
        nube.turno_modelo()
    assert len(esperas) == 1 and int(reloj["t"] // 60) == 101   # la tercera pasó al minuto siguiente


def test_saturada_se_repite_sin_cobrar_y_otro_error_no(nube, tmp_path, monkeypatch):
    monkeypatch.setattr(capa2.time, "sleep", lambda s: None)
    rechazos = {"n": 2}
    normal = nube.bedrock_rt.invoke_model

    def saturada(**k):
        if rechazos["n"]:
            rechazos["n"] -= 1
            raise Exception("An error occurred (ThrottlingException) when calling the InvokeModel operation")
        return normal(**k)

    nube.bedrock_rt.invoke_model = saturada
    _preparar(nube, 1)
    _enviar(nube, _tarea(), tmp_path)
    assert nube.bedrock_rt.llamadas == 1 and rechazos["n"] == 0  # dos rechazos y luego la respuesta

    def falla(**_):
        nube.bedrock_rt.llamadas += 1
        raise Exception("ValidationException: el mensaje es inválido")

    nube.bedrock_rt.invoke_model = falla
    _enviar(nube, _tarea("enviar-L1-v01-222"), tmp_path)
    assert nube.bedrock_rt.llamadas == 2                          # un solo intento: pudo cobrarse


def _salida(nube: Nube, tarea: dict) -> list:
    key = capa2._salida_bajo_demanda(nube, {"lote": LOTE, "version": VER}, tarea["task_id"])
    return [json.loads(x) for x in nube.s3.get_object(Bucket=BUCKET, Key=key)["Body"].read().decode().splitlines() if x]


def test_tarea_que_muere_no_pierde_lo_pagado(nube, tmp_path):
    """El trabajo muere antes de juntar las respuestas: el reintento no vuelve a pagar las ya recibidas."""
    _preparar(nube, 5)
    normal, vivas = nube.bedrock_rt.invoke_model, {"n": 3}

    def muere(**k):
        if not vivas["n"]:
            raise SystemExit("Batch mató la tarea por tiempo")
        vivas["n"] -= 1
        return normal(**k)

    nube.bedrock_rt.invoke_model = muere
    with pytest.raises(SystemExit):
        _enviar(nube, _tarea(), tmp_path)
    assert nube.bedrock_rt.llamadas == 3
    nube.bedrock_rt.invoke_model = normal
    _enviar(nube, _tarea(), tmp_path)
    assert nube.bedrock_rt.llamadas == 5                          # solo las 2 que faltaban
    assert all("modelOutput" in r for r in _salida(nube, _tarea()))


def test_tope_diario_deja_pendientes_sin_insistir(nube, tmp_path, monkeypatch):
    monkeypatch.setattr(capa2.time, "sleep", lambda s: None)
    _preparar(nube, 30)

    def agotada(**_):
        nube.bedrock_rt.llamadas += 1
        raise Exception("An error occurred (ThrottlingException) when calling the InvokeModel operation "
                        "(reached max retries: 0): Too many tokens per day, please wait before trying again.")

    nube.bedrock_rt.invoke_model = agotada
    _enviar(nube, _tarea(), tmp_path)
    assert nube.bedrock_rt.llamadas <= 8                          # a lo más las que ya iban en curso
    salida = _salida(nube, _tarea())
    assert len(salida) == 30 and all("error" in r for r in salida)
    assert not nube.listar(capa2._salida_bajo_demanda(nube, {"lote": LOTE, "version": VER}, "enviar-L1-v01-111")
                           + ".partes/")                         # rechazadas: nada que conservar


def test_sin_tiempo_cierra_con_pendientes(nube, tmp_path, monkeypatch):
    monkeypatch.setattr(capa2, "ENVIO_MAX_MINUTOS", -1)
    _preparar(nube, 4)
    _enviar(nube, _tarea(), tmp_path)
    assert nube.bedrock_rt.llamadas == 0
    assert all("se acabó el tiempo" in r["error"]["errorMessage"] for r in _salida(nube, _tarea()))


# ------------------------------------------------------ escalamiento de modelos
class RuntimePorModelo(RuntimeSimulado):
    def __init__(self):
        super().__init__()
        self.modelos = []

    def invoke_model(self, modelId, **k):
        self.modelos.append(modelId)
        return super().invoke_model(**k)


def _perfil_escalamiento(monkeypatch, muestra: float):
    from auditor import perfil as PF
    datos = json.loads(json.dumps(PF.cargar("general-escalamiento@2026-11-06").datos))
    datos["escalamiento"]["muestra_control"] = muestra
    monkeypatch.setattr(PF, "_ACTIVO", PF.Perfil(datos))
    return datos["escalamiento"]


def _preparar_con_mensaje(nube: Nube, registros: int) -> None:
    m = {"lote": LOTE, "version": VER}
    lineas, mapa = [], {}
    for i in range(registros):
        rid = f"r{i:05d}"
        lineas.append(json.dumps({"recordId": rid, "modelInput": {
            "messages": [{"role": "user", "content": [{"type": "text", "text": f"ARCHIVO: doc{i}.pdf"}]}]}}))
        mapa[rid] = {"archivo": f"doc{i}.pdf", "sha256": rid, "tokens_estimados": 1000}
    nube.escribir_bytes(f"{capa2._pref_bedrock(m, 'entrada')}/t1.jsonl", ("\n".join(lineas) + "\n").encode())
    nube.escribir_json(f"{capa2._pref_bedrock(m, 'mapas')}/t1.json", mapa)


def _cola(nube: Nube) -> list:
    msgs = nube.sqs.receive_message(QueueUrl=nube.cfg.cola_tareas, MaxNumberOfMessages=10).get("Messages", [])
    return [json.loads(x["Body"]) for x in msgs]


def test_escalamiento_segunda_opinion_y_luego_consolida(nube, tmp_path, monkeypatch):
    esc = _perfil_escalamiento(monkeypatch, muestra=1.0)      # todos los folios suben
    nube.bedrock_rt = RuntimePorModelo()
    _preparar_con_mensaje(nube, 3)
    _enviar(nube, _tarea(), tmp_path)
    assert nube.bedrock_rt.modelos == [esc["rapido"]["modelo"]] * 3
    tareas = _cola(nube)
    assert [t["tipo"] for t in tareas] == ["capa2_enviar"] and tareas[0]["escalada"]  # aún no consolida
    _enviar(nube, tareas[0], tmp_path)
    assert nube.bedrock_rt.modelos[3:] == [esc["profundo"]["modelo"]] * 3
    entrada = nube.s3.get_object(Bucket=BUCKET, Key=tareas[0]["entrada"])["Body"].read().decode()
    assert "SEGUNDA OPINIÓN" in entrada
    assert [t["tipo"] for t in _cola(nube)] == ["consolidar"]
    _enviar(nube, tareas[0], tmp_path)                        # reintento: ni paga ni consolida otra vez
    assert len(nube.bedrock_rt.modelos) == 6 and _cola(nube) == []


def test_escalamiento_sin_dudas_consolida_directo(nube, tmp_path, monkeypatch):
    esc = _perfil_escalamiento(monkeypatch, muestra=0.0)
    nube.bedrock_rt = RuntimePorModelo()
    _preparar_con_mensaje(nube, 3)
    _enviar(nube, _tarea(), tmp_path)
    assert set(nube.bedrock_rt.modelos) == {esc["rapido"]["modelo"]}
    assert [t["tipo"] for t in _cola(nube)] == ["consolidar"]


def test_motivo_para_escalar():
    esc = {"puntos_dificiles": [26, 38], "muestra_control": 0}
    assert capa2._motivo_escalar(esc, "r1", []) == ""
    assert "confianza" in capa2._motivo_escalar(esc, "r1", [{"punto": 25, "confianza": "media"}])
    assert "confianza" in capa2._motivo_escalar(esc, "r1", [{"punto": 25}])           # sin calificar = dudoso
    assert "26" in capa2._motivo_escalar(esc, "r1", [{"punto": 26, "confianza": "alta"}])
    assert capa2._motivo_escalar(esc, "r1", [{"punto": 25, "confianza": "Alta"}]) == ""


def test_escalamiento_parcial_no_deja_pendientes_a_los_que_no_subieron(nube, tmp_path, monkeypatch):
    _perfil_escalamiento(monkeypatch, muestra=0.5)
    nube.bedrock_rt = RuntimePorModelo()
    _preparar_con_mensaje(nube, 10)
    _enviar(nube, _tarea(), tmp_path)
    t2 = _cola(nube)[0]
    subieron = len(nube.s3.get_object(Bucket=BUCKET, Key=t2["entrada"])["Body"].read().decode().splitlines())
    assert 0 < subieron < 10
    _enviar(nube, t2, tmp_path)
    errores = [o["Key"] for o in nube.listar(f"resultados/{LOTE}/{VER}/") if "/errores/" in o["Key"]]
    assert errores and all(nube.leer_json(k) == [] for k in errores)


def test_perfil_con_modelo_unico(nube, tmp_path, monkeypatch):
    from auditor import perfil as PF
    monkeypatch.setattr(PF, "_ACTIVO", PF.cargar("general-opus@2026-11-06"))
    nube.bedrock_rt = RuntimePorModelo()
    _preparar_con_mensaje(nube, 2)
    _enviar(nube, _tarea(), tmp_path)
    assert nube.bedrock_rt.modelos == ["global.anthropic.claude-opus-4-6-v1"] * 2
    assert [t["tipo"] for t in _cola(nube)] == ["consolidar"]
