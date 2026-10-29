"""Prueba de punta a punta SIN AWS (moto simula S3, SQS, DynamoDB y CloudWatch).

    pip install "moto[s3,sqs,dynamodb,cloudwatch]" pymupdf openpyxl pyyaml boto3 reportlab
    python pruebas/prueba_local.py --motor RUTA_DEL_MOTOR

Recorre: oficina.py subir → encolar capa 1 y capa 2 → trabajador (capa1,
capa2_preparar, capa2_enviar bajo demanda con un Claude simulado,
capa2_recoger, consolidar) → oficina.py resultados. Deja el Excel en
pruebas/salida/.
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

SAL = RAIZ / "pruebas" / "salida"
TEXTO = ("Reporte de servicios de mantenimiento preventivo a equipos de climatización del cliente "
         "durante el periodo facturado. Se revisaron compresores, filtros y ductos en las sucursales. "
         "El presente entregable documenta las actividades realizadas por el personal técnico. ")


def crear_pdfs(carpeta: Path, n: int = 5, solo: int = 0, extra: str = ""):
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas
    for i in range(1, n + 1):
        if solo and i != solo:
            continue
        p = carpeta / "PROV A" / f"PROV A - ENTREGABLE - {100 + i} - abcd{i:04d}.pdf"
        p.parent.mkdir(parents=True, exist_ok=True)
        c = canvas.Canvas(str(p), pagesize=letter)
        for pag in (1, 2):
            c.drawString(72, 750, "PROV A · Reporte de servicios")
            y = 700
            for linea in [(TEXTO + extra)[k:k + 90] for k in range(0, len(TEXTO + extra), 90)]:
                c.drawString(72, y, linea)
                y -= 16
            if pag == 2:
                c.drawString(72, y - 20, "Responsable: [NOMBRE DEL CLIENTE]")
                c.rect(72, 300, 200, 120, fill=1)
            c.drawString(500, 40, f"Página {pag} de 2")
            c.showPage()
        c.save()


def crear_datos(datos: Path, periodo: str, n: int = 5):
    t = datos / "meses" / periodo / "trabajo"
    t.mkdir(parents=True, exist_ok=True)
    (datos / "config").mkdir(parents=True, exist_ok=True)
    (datos / "config" / "parametros.yaml").write_text("{}\n")
    (datos / "credenciales").mkdir(exist_ok=True)
    (datos / "credenciales" / "NO_DEBE_SUBIR.txt").write_text("secreto")
    plan, uni = [], []
    for i in range(1, n + 1):
        oid = f"op{i}"
        plan.append({"operacion_id": oid, "rol": "ENTREGABLE", "proveedor_id": "prov-a",
                     "nombre_archivo": f"PROV A - ENTREGABLE - {100 + i} - abcd{i:04d}.pdf"})
        uni.append({"operacion_id": oid, "folio": str(100 + i), "uuid": f"ABCD{i:04d}-0000-0000-0000-000000000000",
                    "concepto": "Mantenimiento preventivo de climatización", "subtotal": "10000.00",
                    "iva": "1600.00", "total": "11600.00", "emisor_nombre": "PROV A SA DE CV",
                    "receptor_nombre": "CLIENTE FINAL SA DE CV", "fecha": "2026-09-15"})
    (t / "plan.jsonl").write_text("".join(json.dumps(x) + "\n" for x in plan))
    (t / "universe.jsonl").write_text("".join(json.dumps(x) + "\n" for x in uni))


def crear_espejo(ruta: Path):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "Conceptos Especiales"
    ws.append(["RELACIÓN DE CONCEPTOS ESPEJO"])
    ws.append(["Folio", "UUID", "Concepto espejo", "Carátula del entregable", "Supuestos por validar",
               "Tratamiento de marca/proyecto", "Estatus espejo"])
    for i in (1, 2, 3):
        ws.append([str(100 + i), f"ABCD{i:04d}-0000-0000-0000-000000000000",
                   "Mantenimiento integral de sistemas HVAC", "Reporte de mantenimiento HVAC",
                   "iguala mensual", "Plaza Sol", "Validar antes de generar" if i == 3 else "Activo"])
    wb.save(ruta)


def claude_simulado(**kw):
    body = json.loads(kw["body"])
    texto = body["messages"][0]["content"][-1]["text"]
    archivo = texto.split("\n")[0].replace("ARCHIVO: ", "")
    resp = {"criterio_materialidad": "SERVICIOS", "hallazgos": [
        {"punto": 30, "pagina": 1, "defecto": "se autonombra entregable", "cita": "El presente entregable documenta",
         "detectado": "El documento se autonombra «entregable».", "contraste": "Catálogo pto 30",
         "porque": "No debe autonombrarse entregable.", "accion": "Reemplazar «entregable» por «reporte» en pág. 1."},
        {"punto": 42, "pagina": 1, "defecto": "concepto espejo en portada", "cita": "Reporte de servicios",
         "detectado": "La portada no lleva el concepto literal.", "contraste": "Gobernanza: «Mantenimiento preventivo»",
         "porque": "Pto 42.", "accion": "Poner el concepto literal de la Gobernanza en la portada."},
        {"punto": 38, "pagina": 2, "defecto": "cita inventada", "cita": "texto que no existe en el pdf de ninguna forma",
         "detectado": "x", "contraste": "y", "porque": "z", "accion": "w"},
    ], "descartados": [{"punto": 37, "candidato": "personalización", "motivo": "menciona sucursales"}]}
    import io

    class B:
        def read(self):
            return json.dumps({"content": [{"type": "text", "text": json.dumps(resp)}],
                               "usage": {"input_tokens": 5200, "output_tokens": 450}}).encode()
    return {"body": B()}


@mock_aws
def main(motor: Path):
    shutil.rmtree(SAL, ignore_errors=True)
    SAL.mkdir(parents=True)
    tmp = SAL / "_tmp"
    periodo, cliente = "2026-09-demo", "demo"
    crear_pdfs(tmp / "pdfs")
    crear_datos(tmp / "datos", periodo)

    s3, sqs, ddb = boto3.client("s3"), boto3.client("sqs"), boto3.client("dynamodb")
    bucket = "auditoria-demo-000"
    s3.create_bucket(Bucket=bucket)
    q = sqs.create_queue(QueueName="tareas")["QueueUrl"]
    dlq = sqs.create_queue(QueueName="tareas-dlq")["QueueUrl"]
    res = sqs.create_queue(QueueName="resultados")["QueueUrl"]
    ddb.create_table(TableName="control", BillingMode="PAY_PER_REQUEST",
                     KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
                     AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"},
                                           {"AttributeName": "sk", "AttributeType": "S"}])
    s3.create_bucket(Bucket="auditoria-otro-000")
    infra = {"proyecto": "auditoria", "region": "us-east-1", "tabla_control": "control", "cola_resultados": res,
             "precios_modelo": {"entrada": 2, "salida": 10, "cache_lectura": 0.2, "descuento_lotes": 0.5},
             "clientes": {cliente: {"nombre": "CLIENTE DEMO", "bucket": bucket, "cola_tareas": q, "dlq_tareas": dlq,
                                    "limite_mensual_usd": 100, "limite_diario_usd": 50, "rol_trabajo": "x",
                                    "perfil": "cliente-demo"},
                          "otro": {"nombre": "OTRO", "bucket": "auditoria-otro-000", "cola_tareas": q,
                                   "dlq_tareas": dlq, "limite_mensual_usd": 10, "limite_diario_usd": 5,
                                   "rol_trabajo": "x"}}}
    (tmp / "infra.json").write_text(json.dumps(infra))
    (tmp / "oficina.yaml").write_text(f"motor_dir: '{motor}'\nfabrica_data: '{tmp / 'datos'}'\n"
                                      f"carpeta_resultados: '{SAL / 'resultados'}'\n"
                                      f"bitacora_resultados: '{SAL / 'bitacora.jsonl'}'\n")
    os.environ.update(AUDITORIA_INFRA=str(tmp / "infra.json"), AUDITORIA_CONFIG=str(tmp / "oficina.yaml"))

    import oficina as OF
    from comun import Oficina
    from ciclo import _ns
    of = Oficina()
    # --- perfiles: uno «viejo» (sin el pto 30) para la v01 y el general para la v02
    viejo = tmp / "prueba-viejo.yaml"
    viejo.write_text("id: prueba-viejo\nversion: '1'\nextiende: general@2026-10-15\n"
                     "puntos:\n  30: {retirado: true}\n", encoding="utf-8")
    print("perfil validar:", OF.cmd_perfil(of, _ns(accion="validar", archivo=str(viejo), vigente=False, forzar=False)))
    print("perfil publicar:", OF.cmd_perfil(of, _ns(accion="publicar", archivo=str(viejo), vigente=True, forzar=False))["publicado_en"])
    general = OF.CARPETA_PERFILES / "general-2026-10-15.yaml"
    OF.cmd_perfil(of, _ns(accion="publicar", archivo=str(general), vigente=True, forzar=False))
    r = OF.cmd_perfil(of, _ns(accion="publicar", archivo=str(general), vigente=True, forzar=False))
    assert r["ya_estaba_en"] and not r["publicado_en"], "republicar igual no debe reescribir"

    # Perfil propio del cliente (a partir de la plantilla)
    import yaml
    plantilla = yaml.safe_load((OF.CARPETA_PERFILES / "clientes" / "cliente-ejemplo-1.yaml").read_text(encoding="utf-8"))
    plantilla.update(id="cliente-demo", solo_clientes=[cliente])
    plantilla["agregar"]["reglas"][0]["patron"] = r"\bcompresores\b"
    propio = tmp / "cliente-demo-1.yaml"
    propio.write_text(yaml.safe_dump(plantilla, allow_unicode=True), encoding="utf-8")
    ev = OF.cmd_perfil(of, _ns(accion="validar", archivo=str(propio), vigente=False, forzar=False))
    print("perfil cliente validar:", {k: ev[k] for k in ("perfil", "extiende", "clientes", "problemas", "reglas_activas")})
    assert ev["extiende"] == "general@2026-10-15" and ev["reglas_activas"] == 5 and not ev["problemas"]
    r = OF.cmd_perfil(of, _ns(accion="publicar", archivo=str(propio), vigente=True, forzar=False))
    assert r["publicado_en"] == [cliente], r

    # Cliente nuevo después de publicar: sincronizar le copia lo general, no lo ajeno
    s3.create_bucket(Bucket="auditoria-nuevo-000")
    of.infra["clientes"]["nuevo"] = {**of.infra["clientes"]["otro"], "bucket": "auditoria-nuevo-000"}
    sinc = OF.cmd_perfil(of, _ns(accion="sincronizar"))
    print("sincronizar:", sinc)
    assert any(x.startswith("general@") for x in sinc["copiados"]["nuevo"])
    assert not any("cliente-demo" in x for v in sinc["copiados"].values() for x in v)
    assert not OF.cmd_perfil(of, _ns(accion="sincronizar"))["copiados"], "la segunda vez no debe copiar nada"
    del of.infra["clientes"]["nuevo"]
    print("perfiles:", json.dumps(OF.cmd_perfil(of, _ns(accion="listar"))["clientes"], ensure_ascii=False))

    crear_espejo(tmp / "CONCEPTOS_ESPEJO_PROVA_2026-09.xlsx")
    fuente = [f"espejo_conceptos={tmp / 'CONCEPTOS_ESPEJO_PROVA_2026-09.xlsx'}"]
    print("subir v01:", OF.cmd_subir(of, _ns(cliente=cliente, lote="L1", version="v01", pdfs=str(tmp / "pdfs"),
                                             periodo=periodo, version_previa=None, fuente=fuente)))
    tar = s3.get_object(Bucket=bucket, Key="paquetes/L1/v01/referencias.tar.gz")["Body"].read()
    import tarfile, io
    nombres = tarfile.open(fileobj=io.BytesIO(tar)).getnames()
    assert not any("credenciales" in n for n in nombres), "¡las credenciales viajaron!"
    assert any(n.startswith("fuentes/espejo_conceptos/") for n in nombres), "falta la fuente espejo"

    # Trabajador
    from auditor.huella import huella_motor
    (motor / ".huella").write_text(huella_motor(motor))
    os.environ.update(CLIENTE=cliente, CLIENTE_NOMBRE="CLIENTE DEMO", BUCKET=bucket, COLA_TAREAS=q,
                      COLA_RESULTADOS=res, TABLA_CONTROL="control", MOTOR_DIR=str(motor),
                      TRABAJO_DIR=str(tmp / "trabajo"), LIMITE_MENSUAL_USD="100", LIMITE_DIARIO_USD="50")
    from auditor import main as W
    from auditor.nube import Cfg, Nube
    nube = Nube(Cfg.desde_entorno())
    nube.bedrock_rt.invoke_model = claude_simulado

    def drenar():
        n = 0
        while True:
            m = sqs.receive_message(QueueUrl=q, MaxNumberOfMessages=1, AttributeNames=["All"]).get("Messages")
            if not m:
                return n
            W.procesar(nube, m[0])
            n += 1

    for ver, perfil in (("v01", "prueba-viejo"), ("v02", None)):   # v02: perfil del cliente
        if ver == "v02":   # cambia un PDF; los demás se arrastran de la v01
            crear_pdfs(tmp / "pdfs", solo=1, extra=" Se agregó la bitácora de visitas.")
            print("subir v02:", OF.cmd_subir(of, _ns(cliente=cliente, lote="L1", version="v02", pdfs=str(tmp / "pdfs"),
                                                     periodo=periodo, version_previa="v01", fuente=fuente)))
        print(f"[{ver}] capa 1:", OF.cmd_encolar(of, _ns(cliente=cliente, lote="L1", version=ver, capa="1", perfil=perfil)))
        print(f"[{ver}] tareas:", drenar())
        print(f"[{ver}] capa 2:", OF.cmd_encolar(of, _ns(cliente=cliente, lote="L1", version=ver, capa="2", perfil=perfil)))
        print(f"[{ver}] tareas:", drenar())
    resultados = OF.cmd_resultados(of, _ns())
    for r in resultados:
        print(f"  {r['tipo']:<15} {r['estado']:<10} {r.get('perfil','')} {r.get('motivo') or ''}"[:200])
    print("costos:", json.dumps(OF.cmd_costos(of, _ns(cliente=cliente, cost_explorer=False)), ensure_ascii=False))
    xlsx = list((SAL / "resultados").rglob("AUDITORIA_*.xlsx"))
    print("Excel:", sorted(str(x.relative_to(SAL)) for x in xlsx))
    return resultados


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--motor", required=True)
    main(Path(ap.parse_args().motor).resolve())
