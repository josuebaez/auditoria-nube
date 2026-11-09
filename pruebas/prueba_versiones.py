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


def imagen(semilla: int, w: int = 60, h: int = 40) -> "pymupdf.Pixmap":
    """Una «foto» con dibujo propio (degradados): misma semilla = misma foto a cualquier tamaño."""
    import math
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, w, h), False)
    for y in range(h):
        for x in range(w):
            u, v = x / w, y / h
            a = int(127 + 120 * math.sin(6 * u + semilla) * math.cos(5 * v + semilla * 1.7))
            pix.set_pixel(x, y, (a, (a * 3 + semilla * 40) % 256, 255 - a))
    return pix


FOTO = {1: 11, 2: 22, 3: 33, 4: 22}        # el 104 usa la foto del 102 (en otro tamaño)
FIRMA_A, FIRMA_B, LOGO, PORTADA = 101, 202, 303, 404


def crear_pdf(ruta: Path, i: int, defecto: bool = True, extra: str = "") -> None:
    """Portada con imagen (no cuenta), logo en el encabezado (no cuenta), foto con su pie y firmas."""
    ruta.parent.mkdir(parents=True, exist_ok=True)
    d = pymupdf.open()
    p = d.new_page()
    p.insert_image(pymupdf.Rect(150, 450, 450, 650), pixmap=imagen(PORTADA))   # portada igual en todos
    p.insert_textbox(pymupdf.Rect(72, 72, 540, 400), PL.TEXTO + (DEFECTO if defecto else "") + extra, fontsize=10)
    p.insert_text((480, 780), "Pagina 1 de 2")
    p = d.new_page()
    p.insert_image(pymupdf.Rect(40, 20, 140, 60), pixmap=imagen(LOGO))         # logo del encabezado
    p.insert_text((72, 90), "Evidencia fotografica del servicio")
    foto = imagen(FOTO[i])
    if i == 4:   # la foto del 102, agrandada (otro archivo de imagen, misma foto)
        foto = pymupdf.Pixmap(foto, 120, 80)
    p.insert_image(pymupdf.Rect(72, 100, 372, 300), pixmap=foto)
    p.insert_text((72, 330), "Figura 1. Equipo de climatizacion revisado")
    p.insert_image(pymupdf.Rect(72, 560, 232, 610), pixmap=imagen(FIRMA_A, 80, 25))  # la misma en todos
    p.insert_text((72, 625), "Firma del responsable")
    if i == 1:   # dos firmas distintas, encimadas
        p.insert_image(pymupdf.Rect(150, 570, 310, 620), pixmap=imagen(FIRMA_B, 80, 25))
    if i == 3:   # la misma firma dos veces en el documento
        p.insert_image(pymupdf.Rect(330, 560, 490, 610), pixmap=imagen(FIRMA_A, 80, 25))
        p.insert_text((330, 625), "Firma de quien recibe")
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
        if "- 103 -" in archivo and "2" in imagenes.replace(" ", "").split(","):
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


def revisora(ruta: Path, con_error: bool) -> None:
    """Lo que haría la revisora en el Excel de revisión de la v02."""
    from openpyxl import load_workbook
    wb = load_workbook(ruta)
    for fila in wb["POR REVISAR"].iter_rows(min_row=2):
        archivo, punto = fila[2].value, str(fila[4].value or "")
        if archivo == nombre(1) and punto.startswith("27"):
            fila[9].value, fila[10].value = "No es error", "Son firma y sello; así va el formato."
        if archivo == nombre(2) and punto.startswith("20"):
            fila[9].value = "Es error"
    nv = wb["NUEVOS"]
    for fila, valores in ((2, (nombre(4), 2, "37 · Personalización", "La bitácora no distingue sucursales.",
                                "Agregar en la pág. 2 la sucursal de cada visita.")),
                          (3, (nombre(3), 1, "38 · Evidencia específica", "No trae los horarios de visita.",
                               "Agregar en la pág. 1 el horario de cada visita."))):
        for col, v in zip((1, 3, 4, 5, 6), valores):
            nv.cell(row=fila, column=col, value=v)
    # Fila mal llenada (sin «qué está mal» ni acción): con ella no se debe subir nada.
    nv.cell(row=4, column=1).value = nombre(1) if con_error else None
    nv.cell(row=4, column=4).value = "37 · Personalización" if con_error else None
    wb.save(ruta)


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
        # Este escenario prueba que lo del Motor persiste entre versiones: el perfil lo activa.
        perfil = tmp / "general-2026-10-15.yaml"
        perfil.write_text((OF.CARPETA_PERFILES / perfil.name).read_text(encoding="utf-8") + "\nusar_motor: true\n",
                          encoding="utf-8")
        OF.cmd_perfil(of, _ns(accion="publicar", archivo=str(perfil), vigente=True, forzar=False))
        from auditor import perfil as PF
        PF._CACHE.clear()  # otras pruebas pudieron dejar el perfil sin el Motor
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
            crear_pdf(pdfs / nombre(i), i)
        shutil.copyfile(pdfs / nombre(4), pdfs / nombre(5))
        out = {"llamadas": {}}
        out["llamadas"]["v01"] = version("v01", None)
        for i in (1, 2):                                   # reparación: solo se corrigen el 101 y el 102
            crear_pdf(pdfs / nombre(i), i, defecto=False)
        out["llamadas"]["v02"] = version("v02", "v01", capa2="todos")
        crear_pdf(pdfs / nombre(3), 3, extra=" Se agrego la bitacora de visitas.")  # cambia solo la pág. 1
        # La revisora llena el Excel de revisión de la v02 y se sube (primero con un error de llenado).
        rev = tmp / "REVISION_CLIENTE_DEMO_L1_V02_llenado.xlsx"
        s3.download_file(BUCKET, f"resultados/{LOTE}/v02/consolidado/REVISION_CLIENTE_DEMO_L1_V02.xlsx", str(rev))
        revisora(rev, con_error=True)
        args = dict(cliente=CLIENTE, lote=LOTE, version="v02", archivo=str(rev), reconsolidar=False, perfil=None)
        out["revision_mal"] = OF.cmd_revision(of, _ns(**args))
        out["revision_subida_con_error"] = "Contents" in s3.list_objects_v2(Bucket=BUCKET,
                                                                           Prefix=f"resultados/{LOTE}/v02/revision/")
        revisora(rev, con_error=False)
        out["revision"] = OF.cmd_revision(of, _ns(**args))
        out["llamadas"]["v03"] = version("v03", "v02", capa2="auto")
        out["por_revisar_v03"] = json.loads(s3.get_object(
            Bucket=BUCKET, Key=f"resultados/{LOTE}/v03/consolidado/por_revisar.json")["Body"].read())
        out["por_revisar_v02"] = json.loads(s3.get_object(
            Bucket=BUCKET, Key=f"resultados/{LOTE}/v02/consolidado/por_revisar.json")["Body"].read())

        def consolidado(v):
            pref = f"resultados/{LOTE}/{v}/consolidado/"
            hs = [json.loads(x) for x in s3.get_object(Bucket=BUCKET, Key=pref + "hallazgos.jsonl")["Body"]
                  .read().decode().splitlines() if x]
            criterios = {}
            c2 = prefijo_capa2(nube, {"lote": LOTE, "version": v})
            for o in s3.list_objects_v2(Bucket=BUCKET, Prefix=f"{c2}/criterios/")["Contents"]:
                criterios.update(json.loads(s3.get_object(Bucket=BUCKET, Key=o["Key"])["Body"].read()))
            return hs, criterios
        from auditor.paquete import prefijo_capa2
        out["v02"], out["v03"] = consolidado("v02"), consolidado("v03")
        # Se repite la segunda revisión de la v03: otro intento, en su propia carpeta.
        out["intento_v03_1"] = prefijo_capa2(nube, {"lote": LOTE, "version": "v03"})
        out["encolar_v03_2"] = OF.cmd_encolar(of, _ns(cliente=CLIENTE, lote=LOTE, version="v03", capa="2",
                                                       archivos="auto", grupo=2))
        drenar()
        out["intento_v03_2"] = prefijo_capa2(nube, {"lote": LOTE, "version": "v03"})
        out["v03_bis"] = consolidado("v03")
        out["resumen_v03_bis"] = json.loads(s3.get_object(
            Bucket=BUCKET, Key=f"resultados/{LOTE}/v03/consolidado/resumen.json")["Body"].read())
        out["claves_capa2_v03"] = [o["Key"] for p in s3.get_paginator("list_objects_v2").paginate(
            Bucket=BUCKET, Prefix=f"resultados/{LOTE}/v03/capa2/") for o in p.get("Contents", [])]
        out["bitacora"] = {v: json.loads(s3.get_object(Bucket=BUCKET, Key=f"resultados/{LOTE}/{v}/consolidado/"
                                                       "BITACORA_VISUALIZACIONES.json")["Body"].read())
                           for v in ("v02", "v03")}
        destino = Path(os.environ.get("PRUEBA_SALIDA") or tmp / "excel")  # para ver los Excel de ejemplo
        destino.mkdir(parents=True, exist_ok=True)
        for o in s3.list_objects_v2(Bucket=BUCKET, Prefix=f"resultados/{LOTE}/")["Contents"]:
            if o["Key"].endswith(".xlsx") and "/consolidado/" in o["Key"]:
                s3.download_file(BUCKET, o["Key"], str(destino / Path(o["Key"]).name))
        out["excel"] = destino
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
    enviadas = llamadas[0][1].replace(" ", "").split(",")
    assert "2" not in enviadas and "1" in enviadas          # la foto (pág. 2) no se volvió a mandar; la 1 cambió
    hs, _ = corrida["v03"]
    foto = [h for h in hs if h["archivo"] == nombre(3) and h["punto"] == 27]
    assert foto and foto[0]["pagina"] == 2                  # y su hallazgo se conserva


def test_otras_fotos_iguales_no_heredan_el_hallazgo(corrida):
    hs, _ = corrida["v03"]
    de_la_ia = [h for h in hs if h["punto"] == 27 and h["origen"] == "capa2"]
    assert {h["archivo"] for h in de_la_ia} == {nombre(3)}


# ------------------------------------------------- imágenes repetidas y firmas
def _casos(hs, origen="imagenes"):
    return {(h["archivo"], h["punto"]) for h in hs if h.get("origen") == origen}


def test_imagen_repetida_en_el_lote_aunque_cambie_de_tamano(corrida):
    hs, _ = corrida["v02"]
    repetidas = {a for a, p in _casos(hs) if p == 20}
    # 104 usa la foto del 102 en otro tamaño; 105 es copia del 104. Portada y logo no cuentan.
    assert repetidas == {nombre(2), nombre(4), nombre(5)}


def test_firmas(corrida):
    hs, _ = corrida["v02"]
    casos = _casos(hs)
    assert (nombre(3), 6) in casos                     # la misma firma dos veces en el 103
    assert (nombre(1), 27) in casos                    # dos firmas encimadas en el 101
    # La misma firma en todos los documentos es normal: no se marca en los demás.
    assert not {(a, p) for a, p in casos if p == 6} - {(nombre(3), 6)}


def test_imagenes_se_comparan_contra_todo_el_lote_en_versiones_siguientes(corrida):
    # En la v03 solo se preparó el 103; el resto del lote se compara con su inventario anterior.
    hs, _ = corrida["v03"]
    assert {a for a, p in _casos(hs) if p == 20} == {nombre(2), nombre(4), nombre(5)}


def test_bitacora_de_visualizaciones(corrida):
    por_archivo = {e["archivo"]: e for e in corrida["bitacora"]["v02"]}
    assert set(por_archivo) == {nombre(i) for i in range(1, 6)}
    assert all(e["generada"] for e in por_archivo.values())           # todas las páginas con imagen revisadas
    # El 105 (copia del 104) quedó en otro grupo de preparación: la copia se detecta al juntar los
    # envíos (se paga una vez) y su bitácora queda como revisada.
    assert por_archivo[nombre(5)]["generada"]
    v03 = {e["archivo"]: e for e in corrida["bitacora"]["v03"]}
    pag2 = next(p for p in v03[nombre(3)]["paginas"] if p["pagina"] == 2)
    assert pag2["generada"] and "versión anterior" in pag2["motivo"]  # la foto sin cambios ya estaba revisada


def test_bitacora_avisa_paginas_fuera_del_tope():
    from auditor.consolidar import bitacora_visualizaciones
    m = {"archivos": {"a.pdf": {}}}
    bit = {"a.pdf": {"visuales": [2, 3, 4, 5], "enviadas": [2, 3, 4], "ya_revisadas": []}}
    e = bitacora_visualizaciones(m, bit, [], tope=3)[0]
    assert e["generada"] is False
    assert [p["pagina"] for p in e["paginas"] if not p["generada"]] == [5]


# --------------------------------------------------------- una carpeta por intento
def test_cada_intento_en_su_carpeta_y_se_conserva(corrida):
    uno, dos = corrida["intento_v03_1"], corrida["intento_v03_2"]
    assert uno != dos and re.search(r"/capa2/\d{4}-\d{2}-\d{2}_\d{6}", dos)
    assert corrida["encolar_v03_2"]["intento"] == dos.rsplit("/", 1)[1]
    claves = corrida["claves_capa2_v03"]
    for pref in (uno, dos):   # los dos intentos guardan sus hallazgos y las respuestas de la IA
        assert any(k.startswith(f"{pref}/hallazgos/") for k in claves)
        assert any(k.startswith(f"{pref}/respuestas/") and k.endswith(".jsonl.out") for k in claves)


def test_repetir_la_segunda_revision_rehace_el_excel_sin_duplicar(corrida):
    # El Excel se rehízo con el segundo intento (antes su consolidación se descartaba como «ya hecha»)…
    assert corrida["resumen_v03_bis"]["intento_capa2"] == corrida["intento_v03_2"].rsplit("/", 1)[1]

    # …y sale igual que con el primero: nada duplicado ni perdido.
    def resumen(hs):
        return sorted((h["archivo"], h["punto"], h["origen"], str(h.get("pagina"))) for h in hs)
    assert resumen(corrida["v03_bis"][0]) == resumen(corrida["v03"][0])


# ------------------------------------------------------ Excel de revisión subido
def test_revision_mal_llenada_no_se_sube(corrida):
    r = corrida["revision_mal"]
    assert r["subido"] is False and any("NUEVOS fila 4" in e for e in r["errores"])
    assert corrida["revision_subida_con_error"] is False


def test_revision_subida(corrida):
    r = corrida["revision"]
    assert r["subido"], r
    assert (r["es_error"], r["no_es_error"], r["nuevos"]) == (1, 1, 2)


def test_no_es_error_se_quita_mientras_el_documento_no_cambie(corrida):
    hs, _ = corrida["v03"]
    assert (nombre(1), 27) not in _casos(hs)                     # firmas del 101: la revisora dijo que no
    from openpyxl import load_workbook
    control = load_workbook(corrida["excel"] / "AUDITORIA_CLIENTE_DEMO_L1_V03.xlsx")["CONTROL DE FALSOS POSITIVOS"]
    assert any("La revisora dictaminó que no es error" in str(r[3]) for r in control.iter_rows(values_only=True))


def test_es_error_se_mantiene_y_no_se_vuelve_a_preguntar(corrida):
    hs, _ = corrida["v03"]
    foto = [h for h in hs if h["archivo"] == nombre(2) and h["punto"] == 20]
    assert foto and "Confirmado por la revisora" in foto[0]["detectado"]
    preguntas = {(c["archivo"], c["punto"]) for c in corrida["por_revisar_v03"]}
    assert (nombre(2), 20) not in preguntas
    assert (nombre(4), 20) in preguntas and (nombre(5), 20) in preguntas   # sin dictamen: se sigue preguntando


def test_hallazgos_de_la_revisora(corrida):
    hs, _ = corrida["v03"]
    revisora = {(h["archivo"], h["punto"]) for h in hs if h["origen"] == "revisora"}
    assert (nombre(4), 37) in revisora                           # el 104 no cambió: sigue en el Excel oficial
    assert (nombre(3), 38) not in revisora                       # el 103 cambió: se pregunta si sigue
    pregunta = [c for c in corrida["por_revisar_v03"] if c["tipo"] == "revisora"]
    assert [(c["archivo"], c["punto"]) for c in pregunta] == [(nombre(3), 38)]


def test_logotipo_repetido_del_motor_no_es_hallazgo():
    from auditor.consolidar import logos_del_motor
    inv = {"a.pdf": [{"pagina": 3}], "b.pdf": []}
    hs = [{"origen": "capa1", "punto": "20", "archivo": "a.pdf", "pagina": "1", "detectado": "imagen idéntica (md5 x)"},
          {"origen": "capa1", "punto": "20", "archivo": "a.pdf", "pagina": "3", "detectado": "imagen idéntica (md5 y)"},
          {"origen": "capa1", "punto": "20", "archivo": "b.pdf", "pagina": "2", "detectado": "imagen idéntica (md5 x)"},
          {"origen": "capa1", "punto": "20", "archivo": "c.pdf", "pagina": "1", "detectado": "imagen idéntica (md5 x)"},
          {"origen": "capa1", "punto": "1", "archivo": "a.pdf", "pagina": "1", "detectado": "página casi vacía"}]
    quedan, fuera = logos_del_motor(hs, inv)
    assert [(h["archivo"], h["pagina"]) for h in quedan] == [("a.pdf", "3"), ("c.pdf", "1"), ("a.pdf", "1")]
    assert len(fuera) == 2 and all("Logotipo" in d["motivo"] for d in fuera)


def test_los_documentos_de_un_folio_van_en_la_misma_tarea():
    import oficina as OF
    nombres = [f"PROVDOS/provdos - {rol} - {f} - u{f}.pdf" for f in range(10, 20) for rol in ("Complemento1", "Complemento2", "ENTREGABLE")]
    m = {"archivos": {n: {"proveedor": "PROVDOS"} for n in nombres}}
    grupos = OF._agrupar(m, nombres, 7)
    assert sorted(sum(grupos, [])) == sorted(nombres)
    assert all(len(g) <= 7 for g in grupos)
    for g in grupos:   # cada folio completo en un solo grupo
        assert all(sum(1 for n in g if f" - {f} - " in n) in (0, 3) for f in range(10, 20))


def test_plan_del_motor_sin_extension_se_encuentra(tmp_path):
    from auditor.referencias import Referencias
    t = tmp_path / "meses" / "p" / "trabajo"
    t.mkdir(parents=True)
    (t / "plan.jsonl").write_text(json.dumps({"operacion_id": "o1", "rol": "ENTREGABLE",
                                              "nombre": "provdos - ENTREGABLE - 1 - abcd1234"}) + "\n")
    (t / "universe.jsonl").write_text(json.dumps({"operacion_id": "o1", "folio": "1", "concepto": "X"}) + "\n")
    f = Referencias(tmp_path, "p").ficha("PROVDOS/provdos - ENTREGABLE - 1 - abcd1234.pdf")
    assert f["folio"] == "1" and f["concepto"] == "X" and f["rol"] == "ENTREGABLE"


def test_excel_de_revision(corrida):
    from openpyxl import load_workbook
    ruta = corrida["excel"] / "REVISION_CLIENTE_DEMO_L1_V02.xlsx"
    wb = load_workbook(ruta)
    assert wb.sheetnames[:3] == ["INSTRUCCIONES", "POR REVISAR", "NUEVOS"]
    assert wb["LISTAS"].sheet_state == "hidden"
    ws = wb["POR REVISAR"]
    filas = [r for r in ws.iter_rows(min_row=2, values_only=True) if r[0]]
    assert len(filas) == len(corrida["por_revisar_v02"]) == 6   # 5 casos; la firma del 103 aparece 2 veces
    assert len(ws._images) >= len(filas)                                # miniaturas de ambas imágenes
    assert any('"Es error,No es error"' in dv.formula1 for dv in ws.data_validations.dataValidation)
    assert wb["NUEVOS"]["B2"].value.startswith("=IFERROR(VLOOKUP(A2")   # el folio se llena solo


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
