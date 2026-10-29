#!/usr/bin/env python3
"""Un lote a lo largo de tres versiones, con el código real (solo el Motor y Claude son simulados).

    pip install pytest "moto[s3,sqs,dynamodb]" rich -r worker/requirements.txt
    python -m pytest pruebas/prueba_versiones.py -v

Escenario (5 PDF de un proveedor; la página 2 de cada uno lleva una foto con su pie):
  v01  El Motor marca el punto 13 en los 5. El 105 es copia exacta del 104 (otro folio).
  v02  Se corrigen el 101 y el 102; el 103, el 104 y su copia no. Capa 1 de lo cambiado y
       segunda revisión con «todos» (como ciclo.py). Claude marca una foto cortada en el 103.
  v03  El 103 cambia solo en la página 1. Capa 1 y segunda revisión de lo cambiado.

Comprueba que lo no corregido se mantiene, que la copia exacta se paga una vez y recibe el
mismo resultado, y que una foto que no cambió no se vuelve a pagar ni pierde su hallazgo.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path

import boto3
import pymupdf
import pytest
from moto import mock_aws

RAIZ = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(RAIZ / "worker"), str(RAIZ / "oficina"), str(RAIZ / "pruebas")]
os.environ.update(AWS_DEFAULT_REGION="us-east-1", AWS_ACCESS_KEY_ID="x", AWS_SECRET_ACCESS_KEY="x")

import prueba_local as PL  # noqa: E402  (datos del Motor y texto de los PDF)

CLIENTE, BUCKET, PERIODO, LOTE = "demo", "auditoria-demo-000", "2026-09-demo", "L1"
DEFECTO = " Nota: este parrafo quedo sin justificar."


def nombre(i: int) -> str:
    return f"PROV A/PROV A - ENTREGABLE - {100 + i} - abcd{i:04d}.pdf"


def crear_pdf(ruta: Path, defecto: bool = True, extra: str = "") -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    d = pymupdf.open()
    p = d.new_page()
    p.insert_textbox(pymupdf.Rect(72, 72, 540, 400), PL.TEXTO + (DEFECTO if defecto else "") + extra, fontsize=10)
    p.insert_text((480, 780), "Pagina 1 de 2")
    p = d.new_page()
    p.insert_text((72, 72), "Evidencia fotografica del servicio")
    foto = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 60, 40), False)
    foto.set_rect(foto.irect, (200, 40, 40))
    p.insert_image(pymupdf.Rect(72, 100, 372, 300), pixmap=foto)
    p.insert_text((72, 330), "Figura 1. Equipo de climatizacion revisado")
    p.insert_text((480, 780), "Pagina 2 de 2")
    d.save(str(ruta))


def motor_simulado(nube, tarea, dir_tarea):
    """Capa 1: el «Motor» marca el punto 13 donde quedó la nota sin justificar."""
    from auditor.paquete import materializar, prefijo_resultados
    paq = materializar(nube, tarea["manifiesto"], tarea["archivos"], dir_tarea)
    hs = []
    for n, ruta in paq.pdfs.items():
        with pymupdf.open(str(ruta)) as d:
            hs += [{"punto": 13, "archivo": n, "pagina": i, "regla": "Formato no justificado",
                    "detectado": "Párrafo sin justificar", "extra": {"cita": "sin justificar"}}
                   for i, p in enumerate(d, 1) if "sin justificar" in p.get_text()]
    pref = prefijo_resultados(paq.manifiesto)
    nube.escribir_bytes(f"{pref}/capa1/{tarea['task_id']}.jsonl", "".join(json.dumps(h) + "\n" for h in hs).encode())
    nube.escribir_json(f"{pref}/capa1/archivos/{tarea['task_id']}.json", sorted(paq.pdfs))
    nube.etapa_avanzar(paq.lote, paq.version, "capa1", tarea["task_id"])
    return {"salidas": []}


class Claude:
    """Claude simulado: anota cada llamada y marca una foto cortada en el folio 103."""

    def __init__(self):
        self.llamadas = []

    def __call__(self, **kw):
        texto = json.loads(kw["body"])["messages"][0]["content"][-1]["text"]
        archivo = re.search(r"^ARCHIVO: (.+)$", texto, re.M).group(1)
        imagenes = re.search(r"^PÁGINAS QUE VIENEN COMO IMAGEN: (.+)$", texto, re.M).group(1)
        self.llamadas.append((archivo, imagenes))
        hallazgos = []
        if "- 103 -" in archivo and imagenes.startswith("2"):
            hallazgos.append({"punto": 27, "pagina": 2, "defecto": "foto cortada", "cita": "",
                              "detectado": "La foto de la página 2 sale cortada por la derecha.",
                              "contraste": "Diseño esperado del catálogo", "porque": "Una imagen cortada no se ve completa.",
                              "accion": "Volver a insertar la foto completa en la página 2."})
        cuerpo = {"content": [{"type": "text", "text": json.dumps({"criterio_materialidad": "SERVICIOS",
                                                                   "hallazgos": hallazgos})}],
                  "usage": {"input_tokens": 3000, "output_tokens": 200}}

        class _B:
            def read(self):
                return json.dumps(cuerpo).encode()
        return {"body": _B()}


@pytest.fixture(scope="module")
def corrida(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("versiones")
    pdfs = tmp / "pdfs"
    with mock_aws():
        s3, sqs, ddb = boto3.client("s3"), boto3.client("sqs"), boto3.client("dynamodb")
        s3.create_bucket(Bucket=BUCKET)
        q = sqs.create_queue(QueueName="tareas")["QueueUrl"]
        res = sqs.create_queue(QueueName="resultados")["QueueUrl"]
        ddb.create_table(TableName="control", BillingMode="PAY_PER_REQUEST",
                         KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
                         AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"},
                                               {"AttributeName": "sk", "AttributeType": "S"}])
        motor = tmp / "motor"
        (motor / "src" / "fabrica").mkdir(parents=True)
        (motor / "cli.py").write_text("# motor simulado\n")
        PL.crear_datos(tmp / "datos", PERIODO)
        (tmp / "infra.json").write_text(json.dumps({
            "proyecto": "auditoria", "region": "us-east-1", "tabla_control": "control", "cola_resultados": res,
            "precios_modelo": {"entrada": 2, "salida": 10, "cache_lectura": 0.2, "descuento_lotes": 0.5},
            "clientes": {CLIENTE: {"nombre": "CLIENTE DEMO", "bucket": BUCKET, "cola_tareas": q, "dlq_tareas": q,
                                   "limite_mensual_usd": 100, "limite_diario_usd": 50, "rol_trabajo": "x"}}}))
        (tmp / "oficina.yaml").write_text(f"motor_dir: '{motor}'\nfabrica_data: '{tmp / 'datos'}'\n"
                                          f"carpeta_resultados: '{tmp / 'nas'}'\n")
        os.environ.update(AUDITORIA_INFRA=str(tmp / "infra.json"), AUDITORIA_CONFIG=str(tmp / "oficina.yaml"),
                          CLIENTE=CLIENTE, CLIENTE_NOMBRE="CLIENTE DEMO", BUCKET=BUCKET, COLA_TAREAS=q,
                          COLA_RESULTADOS=res, TABLA_CONTROL="control", MOTOR_DIR=str(motor),
                          TRABAJO_DIR=str(tmp / "trabajo"), LIMITE_MENSUAL_USD="100", LIMITE_DIARIO_USD="50",
                          BEDROCK_MIN_REGISTROS="100")

        import oficina as OF
        from ciclo import _ns
        from comun import Oficina
        from auditor import main as W
        from auditor.nube import Cfg, Nube
        of = Oficina()
        OF.cmd_perfil(of, _ns(accion="publicar", archivo=str(OF.CARPETA_PERFILES / "general-2026-10-15.yaml"),
                              vigente=True, forzar=False))
        nube = Nube(Cfg.desde_entorno())
        claude = Claude()
        nube.bedrock_rt.invoke_model = claude
        manejadores = dict(W.MANEJADORES)
        W.MANEJADORES["capa1"] = motor_simulado

        def drenar():
            while msg := sqs.receive_message(QueueUrl=q, MaxNumberOfMessages=1,
                                             AttributeNames=["All"]).get("Messages"):
                W.procesar(nube, msg[0])

        def version(v, previa, capa2=None):
            OF.cmd_subir(of, _ns(cliente=CLIENTE, lote=LOTE, version=v, pdfs=str(pdfs), periodo=PERIODO,
                                 version_previa=previa, fuente=None))
            OF.cmd_encolar(of, _ns(cliente=CLIENTE, lote=LOTE, version=v, capa="1"))
            drenar()
            antes = len(claude.llamadas)
            if capa2:  # grupos de 2: el 104 y su copia quedan en tareas de preparación distintas
                OF.cmd_encolar(of, _ns(cliente=CLIENTE, lote=LOTE, version=v, capa="2", archivos=capa2, grupo=2))
                drenar()
            return claude.llamadas[antes:]

        for i in range(1, 5):
            crear_pdf(pdfs / nombre(i))
        shutil.copyfile(pdfs / nombre(4), pdfs / nombre(5))
        out = {"llamadas": {}}
        out["llamadas"]["v01"] = version("v01", None)
        for i in (1, 2):                                   # reparación: solo se corrigen el 101 y el 102
            crear_pdf(pdfs / nombre(i), defecto=False)
        out["llamadas"]["v02"] = version("v02", "v01", capa2="todos")
        crear_pdf(pdfs / nombre(3), extra=" Se agrego la bitacora de visitas.")  # cambia solo la pág. 1
        out["llamadas"]["v03"] = version("v03", "v02", capa2="auto")

        def consolidado(v):
            pref = f"resultados/{LOTE}/{v}/consolidado/"
            hs = [json.loads(x) for x in s3.get_object(Bucket=BUCKET, Key=pref + "hallazgos.jsonl")["Body"]
                  .read().decode().splitlines() if x]
            criterios = {}
            for o in s3.list_objects_v2(Bucket=BUCKET, Prefix=f"resultados/{LOTE}/{v}/capa2/criterios/")["Contents"]:
                criterios.update(json.loads(s3.get_object(Bucket=BUCKET, Key=o["Key"])["Body"].read()))
            return hs, criterios
        out["v02"], out["v03"] = consolidado("v02"), consolidado("v03")
        W.MANEJADORES.clear()
        W.MANEJADORES.update(manejadores)
        yield out


def _puntos(hs, i):
    return sorted({h["punto"] for h in hs if h["archivo"] == nombre(i)})


def test_lo_no_corregido_se_mantiene(corrida):
    hs, _ = corrida["v02"]
    for i in (1, 2):
        assert 13 not in _puntos(hs, i), f"{100 + i} se corrigió: el punto 13 no debe salir"
    for i in (3, 4, 5):
        assert 13 in _puntos(hs, i), f"{100 + i} no se corrigió: el punto 13 debe mantenerse"


def test_lo_no_corregido_se_mantiene_varias_versiones(corrida):
    hs, _ = corrida["v03"]
    assert [13 in _puntos(hs, i) for i in range(1, 6)] == [False, False, True, True, True]


def test_copia_exacta_se_paga_una_vez_y_recibe_el_resultado(corrida):
    archivos = [a for a, _ in corrida["llamadas"]["v02"]]
    assert len(archivos) == 4 and nombre(5) not in archivos  # 5 documentos, 4 llamadas
    _, criterios = corrida["v02"]
    assert criterios.get(nombre(4)) == criterios.get(nombre(5)) == "SERVICIOS"


def test_foto_sin_cambio_no_se_paga_otra_vez_y_conserva_su_hallazgo(corrida):
    hs, _ = corrida["v02"]
    assert 27 in _puntos(hs, 3)
    llamadas = corrida["llamadas"]["v03"]
    assert [a for a, _ in llamadas] == [nombre(3)]           # solo lo que cambió
    assert llamadas[0][1].startswith("ninguna")             # la foto (pág. 2) no se volvió a mandar
    hs, _ = corrida["v03"]
    foto = [h for h in hs if h["archivo"] == nombre(3) and h["punto"] == 27]
    assert foto and foto[0]["pagina"] == 2                  # y su hallazgo se conserva


def test_otras_fotos_iguales_no_heredan_el_hallazgo(corrida):
    hs, _ = corrida["v03"]
    assert all(27 not in _puntos(hs, i) for i in (1, 2, 4, 5))


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
