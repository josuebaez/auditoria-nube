"""Audita un lote REAL de PDF ya generados, de punta a punta y SIN AWS.

    python pruebas/prueba_lote_real.py --motor RUTA_MOTOR --pdfs CARPETA_LOTE \
        --gobernanza GOBERNANZA.xlsx [--cliente empresa-b --lote AGOSTO --version v01] [--proveedores 2]

- El plan y el universo que el Motor necesita se arman con la hoja
  «RELACIÓN FACTURAS» de la Gobernanza: cada PDF «PROV - ROL - FOLIO - xxxx.pdf»
  se liga a su factura por proveedor (carpeta) y folio; «xxxx» (8 primeros del md5 del UUID)
  se usa como comprobación.
- Capa 1 corre el Motor real; imágenes y firmas son código real.
- Claude se SIMULA sin hallazgos: no cuesta nada y no inventa errores.
- S3, SQS y DynamoDB los simula moto. El Motor se copia a un temporal para no
  escribir en la carpeta original.

Deja los Excel y la bitácora en pruebas/salida_real/.
"""
import argparse
import json
import os
import shutil
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(RAIZ / "worker"), str(RAIZ / "oficina")]
os.environ.update(AWS_DEFAULT_REGION="us-east-1", AWS_ACCESS_KEY_ID="x", AWS_SECRET_ACCESS_KEY="x")

import boto3  # noqa: E402
from moto import mock_aws  # noqa: E402

import gobernanza as GOB  # noqa: E402

SAL = RAIZ / "pruebas" / "salida_real"


RESPUESTA = {"content": [{"type": "text", "text": json.dumps(
    {"criterio_materialidad": "SERVICIOS", "hallazgos": [], "descartados": []})}],
    "usage": {"input_tokens": 0, "output_tokens": 0}}


def claude_sin_hallazgos(**kw):
    class B:
        def read(self):
            return json.dumps(RESPUESTA).encode()
    return {"body": B()}


class BedrockLotesSimulado:
    """Bedrock por lotes: al crear el trabajo lo «termina» al instante y deja la salida donde la
    deja Bedrock (<salida>/<id del trabajo>/<archivo de entrada>.out), una respuesta por registro."""

    def __init__(self, s3):
        self.s3, self.trabajos = s3, {}

    def list_model_invocation_jobs(self, nameContains=""):
        return {"invocationJobSummaries": [{"jobName": n, "jobArn": a} for n, a in self.trabajos.items()
                                           if nameContains in n]}

    def create_model_invocation_job(self, jobName, inputDataConfig, outputDataConfig, **_):
        b, k = inputDataConfig["s3InputDataConfig"]["s3Uri"][5:].split("/", 1)
        _, sal = outputDataConfig["s3OutputDataConfig"]["s3Uri"][5:].split("/", 1)
        lineas = self.s3.get_object(Bucket=b, Key=k)["Body"].read().decode("utf-8").splitlines()
        out = "".join(json.dumps({"recordId": json.loads(x)["recordId"], "modelOutput": RESPUESTA}) + "\n"
                      for x in lineas if x.strip())
        self.s3.put_object(Bucket=b, Key=f"{sal.rstrip('/')}/{jobName}/{Path(k).name}.out", Body=out.encode())
        self.trabajos[jobName] = f"arn:aws:bedrock:us-east-1:1:model-invocation-job/{jobName}"
        return {"jobArn": self.trabajos[jobName]}

    def get_model_invocation_job(self, jobIdentifier):
        return {"status": "Completed"}


@mock_aws
def main(a):
    shutil.rmtree(SAL, ignore_errors=True)
    tmp = SAL / "_tmp"
    tmp.mkdir(parents=True)
    pdfs = Path(a.pdfs).resolve()
    if a.proveedores:   # subconjunto: las N carpetas más chicas
        sub = tmp / "pdfs"
        for d in sorted((d for d in pdfs.iterdir() if d.is_dir()), key=lambda d: len(list(d.glob("*.pdf"))))[:a.proveedores]:
            shutil.copytree(d, sub / d.name)
        pdfs = sub
    motor = tmp / "motor"
    shutil.copytree(Path(a.motor).resolve(), motor, ignore=shutil.ignore_patterns(".pytest_cache", ".claude", "tests", ".git"))
    import subprocess   # el mismo parche que se aplica en la imagen del trabajador
    subprocess.run([sys.executable, str(RAIZ / "worker" / "parche_motor.py"), str(motor)], check=True)

    periodo = "2026-08"
    n_plan, n_ops, sin = GOB.armar_datos(pdfs.rglob("*.pdf"), GOB.leer_gobernanza(Path(a.gobernanza)), tmp / "datos", periodo)
    print(f"plan: {n_plan} PDF ligados a {n_ops} facturas · sin ligar: {len(sin)} {sin[:5]}")

    s3, sqs, ddb = boto3.client("s3"), boto3.client("sqs"), boto3.client("dynamodb")
    bucket = f"auditoria-{a.cliente}-000"
    s3.create_bucket(Bucket=bucket)
    q = sqs.create_queue(QueueName="tareas")["QueueUrl"]
    dlq = sqs.create_queue(QueueName="tareas-dlq")["QueueUrl"]
    res = sqs.create_queue(QueueName="resultados")["QueueUrl"]
    ddb.create_table(TableName="control", BillingMode="PAY_PER_REQUEST",
                     KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
                     AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"},
                                           {"AttributeName": "sk", "AttributeType": "S"}])
    infra = {"proyecto": "auditoria", "region": "us-east-1", "tabla_control": "control", "cola_resultados": res,
             "precios_modelo": {"entrada": 3, "salida": 15, "cache_lectura": 0.3, "descuento_lotes": 0.5},
             "clientes": {a.cliente: {"nombre": a.cliente.upper(), "bucket": bucket, "cola_tareas": q,
                                      "dlq_tareas": dlq, "limite_mensual_usd": 100, "limite_diario_usd": 50,
                                      "rol_trabajo": "x"}}}
    (tmp / "infra.json").write_text(json.dumps(infra))
    (tmp / "oficina.yaml").write_text(f"motor_dir: '{motor}'\nfabrica_data: '{tmp / 'datos'}'\n"
                                      f"carpeta_resultados: '{SAL / 'resultados'}'\n"
                                      f"bitacora_resultados: '{SAL / 'bitacora.jsonl'}'\n")
    os.environ.update(AUDITORIA_INFRA=str(tmp / "infra.json"), AUDITORIA_CONFIG=str(tmp / "oficina.yaml"))

    import oficina as OF
    from ciclo import _ns
    from comun import Oficina
    of = Oficina()
    OF.cmd_perfil(of, _ns(accion="publicar", archivo=str(OF.CARPETA_PERFILES / "general-2026-10-15.yaml"),
                          vigente=True, forzar=False))
    print("subir:", OF.cmd_subir(of, _ns(cliente=a.cliente, lote=a.lote, version=a.version, pdfs=str(pdfs),
                                         periodo=periodo, version_previa=None, fuente=[], datos=None, motor=None)))

    from auditor.huella import huella_motor
    (motor / ".huella").write_text(huella_motor(motor))
    os.environ.update(CLIENTE=a.cliente, CLIENTE_NOMBRE=a.cliente.upper(), BUCKET=bucket, COLA_TAREAS=q,
                      COLA_RESULTADOS=res, TABLA_CONTROL="control", MOTOR_DIR=str(motor),
                      TRABAJO_DIR=str(tmp / "trabajo"), LIMITE_MENSUAL_USD="100", LIMITE_DIARIO_USD="50",
                      BEDROCK_MIN_REGISTROS=str(a.bedrock_min))
    from auditor import main as W
    from auditor.nube import Cfg, Nube
    nube = Nube(Cfg.desde_entorno())
    nube.bedrock_rt.invoke_model = claude_sin_hallazgos
    nube.bedrock = BedrockLotesSimulado(s3)
    # El vigilante real (Lambda) revisa los lotes de Bedrock y encola la recolección.
    os.environ.update(CLIENTES=json.dumps({a.cliente: {"cola_tareas": q}}), JOB_QUEUE="x",
                      TABLA_CONTROL="control")
    sys.path.insert(0, str(RAIZ / "infra" / "lambda"))
    import despachador
    despachador.bedrock = nube.bedrock

    def drenar():
        n = 0
        while True:
            m = sqs.receive_message(QueueUrl=q, MaxNumberOfMessages=1, AttributeNames=["All"]).get("Messages")
            if not m:
                if despachador._revisar_lotes_claude(a.cliente, {"cola_tareas": q}):
                    continue   # lotes de Claude terminados: su recolección ya está en la cola
                return n
            print(f"  · tarea {json.loads(m[0]['Body']).get('tipo')}", flush=True)
            W.procesar(nube, m[0])
            n += 1

    for capa in ("1", "2"):
        print(f"capa {capa}:", OF.cmd_encolar(of, _ns(cliente=a.cliente, lote=a.lote, version=a.version,
                                                      capa=capa, perfil=None)))
        print("  tareas:", drenar())
    for r in OF.cmd_resultados(of, _ns()):
        print(f"  {r['tipo']:<15} {r['estado']:<10} {r.get('motivo') or ''}"[:300])
    print("salidas:")
    for x in sorted((SAL / "resultados").rglob("*")):
        if x.is_file():
            print("  ", x.relative_to(SAL))
    pref = f"resultados/{a.lote}/{a.version}/"
    for k in [o["Key"] for o in s3.list_objects_v2(Bucket=bucket, Prefix=pref).get("Contents", [])]:
        if k.endswith((".log",)):
            (SAL / "registros").mkdir(exist_ok=True)
            (SAL / "registros" / Path(k).name).write_bytes(s3.get_object(Bucket=bucket, Key=k)["Body"].read())


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--motor", required=True)
    ap.add_argument("--pdfs", required=True)
    ap.add_argument("--gobernanza", required=True)
    ap.add_argument("--cliente", default="empresa-b")
    ap.add_argument("--lote", default="AGOSTO")
    ap.add_argument("--version", default="v01")
    ap.add_argument("--proveedores", type=int, default=0, help="solo las N carpetas más chicas (prueba rápida)")
    ap.add_argument("--bedrock-min", type=int, default=100,
                    help="documentos a partir de los cuales se usan lotes de Bedrock (el real es 100)")
    main(ap.parse_args())
