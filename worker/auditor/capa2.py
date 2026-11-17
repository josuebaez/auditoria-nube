"""Capa 2: lectura con Claude (Bloques 3 y 4 + puntos visuales) en Bedrock.

Tres tareas encadenadas:

  capa2_preparar  (una por grupo de PDF)  extrae texto, quita boilerplate,
                  aplica reglas deterministas (pto 41), renderiza solo las
                  páginas visuales nuevas y escribe los registros JSONL
                  (uno por folio, con todos sus archivos).
  capa2_enviar    (una por lote/versión)  junta los registros y crea los
                  trabajos de inferencia por lotes de Bedrock (o llama bajo
                  demanda si son menos del mínimo de la cuota).
  capa2_recoger   (una por trabajo)       la encola el despachador cuando el
                  trabajo termina: valida cada hallazgo (cinco preguntas y
                  cita literal) y registra el gasto.

Cuando la última tarea de una etapa termina, el propio trabajador encola la
siguiente (tabla de control, etapa_disparar_una_vez).
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
import math
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import extraccion as EX
from . import fuentes as FU
from . import geometria as GEO
from . import imagenes as IM
from .nube import Nube
from .perfil import P
from .paquete import PaqueteRechazado, materializar, prefijo_capa2, prefijo_resultados
from .referencias import Referencias

TOKENS_POR_IMAGEN = 1500
SATURADA_INTENTOS = 20  # rechazos por saturación (gratuitos) que se toleran por llamada
TOPE_DIARIO = "tokens per day"  # Bedrock agotó el cupo diario de la cuenta: no tiene caso insistir hoy
ENVIO_MAX_MINUTOS = 200  # el trabajo de Batch muere a las 4 h; se cierra antes con lo que haya
CHARS_POR_TOKEN = 3.5


class CorteGasto(Exception):
    """El cliente alcanzó su límite: la tarea se pausa, no se reintenta sola."""


# ---------------------------------------------------------------- utilidades
def sistema() -> str:
    return P().sistema()


def costo_usd(precios: Dict[str, float], tok_in: int, tok_out: int, tok_cache: int, lotes: bool) -> float:
    usd = (tok_in * precios["entrada"] + tok_out * precios["salida"]
           + tok_cache * precios.get("cache_lectura", 0)) / 1e6
    return usd * (precios.get("descuento_lotes", 0.5) if lotes else 1.0)


def _escalamiento() -> Dict[str, Any]:
    """Escalamiento de modelos del perfil (vacío si no está activo): un modelo rápido revisa todos
    los folios y uno profundo da la segunda opinión solo en los que lo ameritan."""
    e = P().get("escalamiento") or {}
    return e if e.get("activo") else {}


def _modelo(nube: Nube, tarea: Dict[str, Any]) -> Tuple[str, Dict[str, float], int]:
    """Modelo, precios y llamadas por minuto de la tarea: con escalamiento, el rápido en la primera
    revisión y el profundo en la segunda (tarea «escalada»); sin él, el de la configuración."""
    esc = _escalamiento()
    if not esc:
        n = P().get("modelo_unico")  # un perfil puede fijar otro modelo para toda la revisión
        if not n:
            return nube.cfg.modelo_id, nube.cfg.precios, nube.cfg.llamadas_minuto
    else:
        n = esc["profundo" if tarea.get("escalada") else "rapido"]
    return (n["modelo"], {**nube.cfg.precios, **(n.get("precios") or {})},
            int(n.get("llamadas_minuto", nube.cfg.llamadas_minuto)))


def _pref_bedrock(m: Dict[str, Any], carpeta: str, intento: Optional[str] = None) -> str:
    """Carpeta temporal (7 días) de los envíos a Claude: una por intento, salvo los textos (por contenido)."""
    base = f"bedrock/{carpeta}/{m['lote']}/{m['version']}"
    return f"{base}/{intento}" if intento else base


def _nombre_job(cliente: str, lote: str, version: str, corrida: str, n: int) -> str:
    """Nombre fijo por corrida (task_id de capa2_enviar) y trozo: si `enviar` se reintenta,
    vuelve a calcular los mismos nombres y reconoce los trabajos que ya creó."""
    fin = f"-{hashlib.sha256(corrida.encode()).hexdigest()[:8]}-{n:03d}"
    base = re.sub(r"-+", "-", re.sub(r"[^a-zA-Z0-9\-]", "-", f"aud-{cliente}-{lote}-{version}"))
    return base[:63 - len(fin)].rstrip("-") + fin


def _crear_job(nube: Nube, nombre: str, key_in: str, salida: str, lote: str, modelo: str) -> str:
    """Crea el trabajo por lotes una sola vez. Si la tarea murió entre crearlo en Bedrock y
    registrarlo en la tabla, el reintento lo encuentra por nombre en vez de crear otro (y cobrar
    otra vez). clientRequestToken cubre además dos intentos simultáneos."""
    r = nube.bedrock.list_model_invocation_jobs(nameContains=nombre)
    for j in r.get("invocationJobSummaries", []):
        if j.get("jobName") == nombre:
            return j["jobArn"]
    return nube.bedrock.create_model_invocation_job(
        jobName=nombre, roleArn=nube.cfg.bedrock_rol_arn, modelId=modelo,
        clientRequestToken=nombre,
        inputDataConfig={"s3InputDataConfig": {"s3Uri": f"s3://{nube.cfg.bucket}/{key_in}",
                                               "s3InputFormat": "JSONL"}},
        outputDataConfig={"s3OutputDataConfig": {"s3Uri": f"s3://{nube.cfg.bucket}/{salida}"}},
        timeoutDurationInHours=72,
        tags=[{"key": "Cliente", "value": nube.cfg.cliente}, {"key": "Lote", "value": lote[:200]}],
    )["jobArn"]


def _docs(info: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Documentos de un registro del mapa: uno por folio con todos sus archivos, o uno solo
    (formato anterior, respuestas guardadas antes del cambio)."""
    return info["documentos"] if "documentos" in info else ([info] if info else [])


def _doc_de(nombre: Any, docs: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """A qué archivo del folio pertenece un hallazgo, por el «archivo» que escribió Claude."""
    if len(docs) == 1:
        return docs[0]
    n = str(nombre or "").strip().lower()
    if not n:
        return None
    for d in docs:
        if d["archivo"].lower() == n:
            return d
    for d in docs:  # sin carpeta del proveedor o sin «.pdf»
        a = d["archivo"].lower()
        if a.rsplit("/", 1)[-1] == n.rsplit("/", 1)[-1] or Path(a).stem.rsplit("/", 1)[-1] == Path(n).stem.rsplit("/", 1)[-1]:
            return d
    return None


def _avanzar_etapa(nube: Nube, m: Dict[str, Any], etapa: str, task_id: str) -> Optional[Dict[str, Any]]:
    """Cuenta la tarea (una vez por task_id); si fue la última, encola la siguiente etapa (una sola vez)."""
    av = nube.etapa_avanzar(m["lote"], m["version"], etapa, task_id)
    if av["total"] and av["hechas"] >= av["total"] and nube.etapa_disparar_una_vez(m["lote"], m["version"], etapa):
        sig = nube.etapa_siguiente(m["lote"], m["version"], etapa)
        if sig:
            nube.encolar(sig)
            return sig
    return None


def _leer_json_o(nube: Nube, key: str, defecto: Any) -> Any:
    try:
        return nube.leer_json(key)
    except Exception:  # noqa: BLE001 - no existe (p. ej. la versión previa no pasó por la capa 2)
        return defecto


def _texto_respuesta(model_output: Dict[str, Any]) -> str:
    return "".join(b.get("text", "") for b in model_output.get("content", []) if b.get("type") == "text")


def _json_de(texto: str) -> Dict[str, Any]:
    t = texto.strip()
    t = re.sub(r"^```(json)?|```$", "", t, flags=re.M).strip()
    i, j = t.find("{"), t.rfind("}")
    if i < 0 or j < i:
        raise ValueError("la respuesta no trae JSON")
    try:
        return json.loads(t[i:j + 1])
    except ValueError:
        # Respuesta cortada por el tope de tokens: los hallazgos van antes que los descartados, así
        # que se rescatan cerrando el JSON en el último descartado completo (o antes de la lista).
        k = t.find('"descartados"', i)
        if k < 0:
            raise
        cabeza, cola = t[i:k].rstrip().rstrip(","), t[k:]
        ultimo = cola.rfind("},")
        for intento in ([cabeza + ", " + cola[:ultimo + 1] + "]}"] if ultimo > 0 else []) + [cabeza + "}"]:
            try:
                datos = json.loads(intento)
            except ValueError:
                continue
            datos["_cortada"] = True
            return datos
        raise


# ----------------------------------------------------------------- preparar
def registros_por_folio(grupos: Dict[str, List[Dict[str, Any]]], sis: str,
                        perfil: Any) -> Tuple[List[str], Dict[str, Dict[str, Any]]]:
    """Un registro (una llamada a Claude) por folio con todos sus archivos. `grupos`: folio →
    [{"doc": entrada del mapa, "contenido": bloques del mensaje, "tokens": estimado}].
    Folios con muchos archivos se parten en llamadas de hasta `max_archivos_por_llamada`; la salida
    crece con los archivos (cada uno trae sus hallazgos y descartados) hasta un techo."""
    tope = max(1, int(perfil.get("max_archivos_por_llamada", 6)))
    tok_base = int(perfil.get("max_tokens_salida", 2500))
    tok_extra = int(perfil.get("tokens_salida_por_archivo_extra", 2500))
    tok_techo = int(perfil.get("max_tokens_salida_llamada", 16000))
    registros: List[str] = []
    mapa: Dict[str, Dict[str, Any]] = {}
    for partes in grupos.values():
        for i in range(0, len(partes), tope):
            trozo = partes[i:i + tope]
            docs = [p["doc"] for p in trozo]
            # Un solo archivo conserva el id de antes (su sha): las copias exactas se siguen juntando.
            rid = (docs[0]["sha256"][:24] if len(docs) == 1
                   else hashlib.sha256("|".join(d["sha256"] for d in docs).encode()).hexdigest()[:24])
            contenido: List[Dict[str, Any]] = []
            if len(docs) > 1:
                contenido.append({"type": "text", "text": (
                    f"FOLIO {docs[0]['folio'] or '(sin folio)'}: {len(docs)} archivos del mismo CFDI. Revisa "
                    f"cada uno y pon en cada hallazgo y descartado el ARCHIVO exacto al que pertenece:\n"
                    + "\n".join(f"- {d['archivo']}" for d in docs))})
            for p in trozo:
                contenido += p["contenido"]
            registros.append(json.dumps({"recordId": rid, "modelInput": {
                "anthropic_version": "bedrock-2023-05-31",
                "max_tokens": min(tok_techo, tok_base + tok_extra * (len(docs) - 1)),
                "temperature": 0,
                "system": sis,
                "messages": [{"role": "user", "content": contenido}],
            }}, ensure_ascii=False))
            mapa[rid] = {"documentos": docs, "perfil": perfil.ref,
                         "tokens_estimados": int(len(sis) / CHARS_POR_TOKEN) + sum(p["tokens"] for p in trozo)}
    return registros, mapa


def registros_lectura(grupos: Dict[str, List[Dict[str, Any]]], perfil: Any) -> Tuple[List[str], Dict[str, Dict[str, Any]]]:
    """Lectura fina: una llamada más por documento, solo con su texto (sin imágenes), para los puntos de
    redacción que se pierden cuando el modelo revisa todo el catálogo a la vez. Lleva la lista de
    archivos del folio para que el pto 30 sepa qué documentos existen de verdad."""
    lf = perfil.lectura_fina
    sis = perfil.sistema("lectura")
    max_tok = int(lf.get("max_tokens_salida", 6000))
    registros: List[str] = []
    mapa: Dict[str, Dict[str, Any]] = {}
    for partes in grupos.values():
        del_folio = "\n".join(f"- {p['doc']['archivo']}" for p in partes)
        for p in partes:
            d = p["doc"]
            rid = hashlib.sha256(f"{d['sha256']}|lectura".encode()).hexdigest()[:24]
            usuario = re.sub(r"PÁGINAS QUE VIENEN COMO IMAGEN:[^\n]*\n\n", "", p["usuario"])
            texto = f"ARCHIVOS QUE INTEGRAN EL FOLIO (no hay otros):\n{del_folio}\n\n{usuario}"
            registros.append(json.dumps({"recordId": rid, "modelInput": {
                "anthropic_version": "bedrock-2023-05-31", "max_tokens": max_tok, "temperature": 0,
                "system": sis, "messages": [{"role": "user", "content": [{"type": "text", "text": texto}]}],
            }}, ensure_ascii=False))
            mapa[rid] = {"documentos": [{**d, "paginas_imagen": []}], "perfil": perfil.ref, "pasada": "lectura",
                         "tokens_estimados": int((len(sis) + len(texto)) / CHARS_POR_TOKEN)}
    return registros, mapa


def preparar(nube: Nube, tarea: Dict[str, Any], dir_tarea: Path) -> Dict[str, Any]:
    paq = materializar(nube, tarea["manifiesto"], tarea["archivos"], dir_tarea)
    m = paq.manifiesto
    refs = Referencias(paq.datos, paq.periodo)
    perfil = P()
    cfg_r = perfil.get("render")
    max_chars = int(perfil.get("max_caracteres_por_pdf", 26000))
    reglas_perfil = perfil.reglas
    fuentes = FU.cargar(perfil, paq.datos)
    cfg_img = IM.config(perfil)
    inventarios: Dict[str, List[Dict[str, Any]]] = {}  # imágenes de cada PDF (consolidar las compara)
    intento = tarea.get("intento")
    pref_c2 = prefijo_capa2(nube, m, intento)

    # Páginas con imagen ya revisadas en la versión previa: no se vuelven a pagar, y consolidar
    # conserva sus hallazgos visuales (visuales_omitidas). Las de documentos que la IA no alcanzó
    # a analizar no cuentan como revisadas.
    vistos: Dict[str, List[Tuple[str, Any]]] = {}  # digest → [(archivo, página)] donde se revisó
    if m.get("version_previa"):
        pref_prev = f"resultados/{m['lote']}/{m['version_previa']}"
        pendientes_prev = set(_leer_json_o(nube, f"{pref_prev}/consolidado/pendientes_ia.json", []))
        c2_prev = prefijo_capa2(nube, {"lote": m["lote"], "version": m["version_previa"]})
        for o in nube.listar(f"{c2_prev}/digests/"):
            d = _leer_json_o(nube, o["Key"], {})
            if isinstance(d, list):  # formato anterior: lista sin archivo ni página
                d = {"": d}
            for archivo, paginas in d.items():
                if archivo in pendientes_prev:
                    continue
                pares = paginas.items() if isinstance(paginas, dict) else ((None, x) for x in paginas)
                for pagina, dg in pares:
                    vistos.setdefault(dg, []).append((archivo, int(pagina) if str(pagina).isdigit() else None))

    sis = sistema()
    reglas: List[Dict[str, Any]] = []
    # {archivo: {página: digest}}: si la IA no analiza el archivo, sus imágenes se vuelven a mandar.
    digests_nuevos: Dict[str, Dict[str, str]] = {}
    omitidas: List[Dict[str, Any]] = []  # páginas que no se mandan porque ya se revisaron
    # Bitácora de visualizaciones (prueba de render que pide el catálogo): por documento, qué páginas
    # con imagen o diagrama se mandaron, cuáles ya estaban revisadas y cuáles no se revisaron (tope).
    bitacora: Dict[str, Dict[str, Any]] = {}
    paginas_render = 0
    # Una llamada a Claude por folio con todos sus archivos (ENTREGABLE y complementos): la cuota
    # de la cuenta limita las llamadas por minuto, no los tokens. Las tareas de preparación nunca
    # parten un folio (oficina.py), así que aquí están todos sus archivos.
    grupos: Dict[str, List[Dict[str, Any]]] = {}
    por_sha: Dict[str, Dict[str, Any]] = {}
    marcas = GEO.marcas(paq.datos / "assets")  # proveedor_id → huellas de sus logos fuente

    for nombre, ruta in sorted(paq.pdfs.items()):
        info = m["archivos"][nombre]
        try:
            doc = EX.extraer(ruta, nombre)
        except Exception as e:  # noqa: BLE001 - PDF dañado: lo reporta la capa 1 (pto 16)
            reglas.append({"origen": "regla", "punto": 16, "archivo": nombre, "pagina": "documento",
                           "defecto": "PDF ilegible", "cita": "", "detectado": f"El PDF no abre: {e}",
                           "contraste": "Apertura del archivo", "porque": "Un PDF ilegible no sustenta nada.",
                           "accion": "Regenerar el PDF dañado."})
            bitacora[nombre] = {"ilegible": True}
            continue
        nube.escribir_bytes(f"{_pref_bedrock(m, 'textos')}/{info['sha256']}.json.gz",
                            gzip.compress(json.dumps(doc.dict(), ensure_ascii=False).encode("utf-8")),
                            "application/gzip")
        ficha = refs.ficha(nombre, info.get("proveedor", ""))
        if fuera_de_alcance(ficha):  # REP o factura cancelada: no se audita (el hallazgo lo pone consolidar)
            bitacora[nombre] = {"fuera_de_alcance": True}
            continue
        for h in EX.aplicar_reglas(doc, reglas_perfil):
            reglas.append({**h, "archivo": nombre})
        # Geometría de la página y logo contra los logos fuente del cliente (puntos 11, 12, 17, 18, 27).
        try:
            reglas += GEO.revisar(ruta, nombre, marcas, ficha.get("proveedor_id", ""))
        except Exception as e:  # noqa: BLE001 - no detiene la revisión del documento
            print(f"aviso: no se pudo medir la geometría de {nombre}: {e}", flush=True)
        if cfg_img["activo"]:
            try:
                inventarios[nombre] = IM.inventario(ruta, cfg_img)
            except Exception as e:  # noqa: BLE001 - no detiene la revisión del documento
                print(f"aviso: no se pudieron leer las imágenes de {nombre}: {e}", flush=True)
        if info["sha256"] in por_sha:  # copia exacta de otro documento (otro folio): la IA lo revisa una sola vez
            por_sha[info["sha256"]].setdefault("copias", []).append(nombre)
            bitacora[nombre] = {"copia_de": por_sha[info["sha256"]]["archivo"]}
            continue
        contexto_fuentes, con_fuentes = "", []
        for fnombre, fuente in fuentes.items():
            if not fuente.hay_datos:
                continue
            f = fuente.ficha(ficha.get("folio", ""), ficha.get("uuid", ""))
            if f:
                con_fuentes.append(fnombre)
                contexto_fuentes += f"\n\nGOBERNANZA ESPEJO DEL FOLIO ({fnombre}):\n{fuente.texto_contexto(f)}"
            else:
                contexto_fuentes += f"\n\nSIN GOBERNANZA ESPEJO para este folio ({fnombre}): no evalúes sus puntos."

        visuales = EX.paginas_visuales(doc, int(cfg_r["min_dibujos_para_diagrama"]))
        visuales = EX.priorizar_visuales(ruta, visuales, int(cfg_r["min_dibujos_para_diagrama"]))
        imagenes: List[Tuple[int, bytes]] = []
        if visuales:
            renders = EX.render(ruta, visuales[: int(cfg_r["max_paginas_por_pdf"]) * 2],
                                int(cfg_r["dpi"]), int(cfg_r["calidad_jpeg"]))
            for n, jpg in renders.items():
                d = EX.digest(jpg)
                if d in vistos:
                    # La misma imagen puede estar en varios documentos: se prefiere la de este mismo.
                    de = next((x for x in vistos[d] if x[0] == nombre), vistos[d][0])
                    omitidas.append({"archivo": nombre, "pagina": n, "de_archivo": de[0], "de_pagina": de[1]})
                    continue
                imagenes.append((n, jpg))
                digests_nuevos.setdefault(nombre, {})[str(n)] = d
                if len(imagenes) >= int(cfg_r["max_paginas_por_pdf"]):
                    break
        paginas_render += len(imagenes)
        enviadas = [n for n, _ in imagenes]
        ya_revisadas = [o["pagina"] for o in omitidas if o["archivo"] == nombre]
        bitacora[nombre] = {"visuales": visuales, "enviadas": enviadas, "ya_revisadas": ya_revisadas,
                            "sin_revisar_por_tope": [p for p in visuales if p not in enviadas and p not in ya_revisadas]}

        texto = doc.texto_limpio(max_chars)
        datos_espejo = "\n".join(f"- {k}: {v}" for k, v in ficha.items() if v)
        usuario = (f"ARCHIVO: {nombre}\n"
                   f"PROVEEDOR (carpeta): {info.get('proveedor', '')}\n"
                   f"PÁGINAS: {len(doc.paginas)}\n\n"
                   f"DATOS DEL ESPEJO DEL FOLIO (Gobernanza normal, contraste):\n"
                   f"{datos_espejo or '- (sin datos de espejo)'}{contexto_fuentes}\n\n"
                   f"PÁGINAS QUE VIENEN COMO IMAGEN: "
                   f"{', '.join(str(n) for n, _ in imagenes) or 'ninguna (no reportes puntos visuales)'}\n\n"
                   f"TEXTO DEL DOCUMENTO (sin encabezados ni pies repetidos):\n{texto}")
        contenido: List[Dict[str, Any]] = []
        logo = GEO.miniatura(paq.datos / "assets", ficha.get("proveedor_id", "")) if 1 in enviadas else None
        if logo:
            contenido.append({"type": "text", "text": "LOGO FUENTE DEL PROVEEDOR (referencia para el pto 18: "
                                                      "forma y colores que debe tener el de la portada):"})
            contenido.append({"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                                          "data": base64.b64encode(logo).decode()}})
        for n, jpg in imagenes:
            contenido.append({"type": "text", "text": f"Imagen de la página {n} de {nombre}:"})
            contenido.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                          "data": base64.b64encode(jpg).decode()}})
        contenido.append({"type": "text", "text": usuario})

        doc_mapa = {"archivo": nombre, "sha256": info["sha256"], "proveedor": info.get("proveedor", ""),
                    "folio": ficha.get("folio", ""), "paginas_imagen": [n for n, _ in imagenes],
                    "con_fuentes": con_fuentes}
        por_sha[info["sha256"]] = doc_mapa
        llave = ficha.get("uuid") or ficha.get("folio")
        clave = f"{info.get('proveedor', '')}|{llave}" if llave else f"|{nombre}"
        grupos.setdefault(clave, []).append({"doc": doc_mapa, "contenido": contenido, "usuario": usuario,
                                             "tokens": int(len(usuario) / CHARS_POR_TOKEN)
                                             + TOKENS_POR_IMAGEN * len(imagenes)})

    registros, mapa = registros_por_folio(grupos, sis, perfil)
    if perfil.lectura_fina:
        r_lf, m_lf = registros_lectura(grupos, perfil)
        registros += r_lf
        mapa.update(m_lf)

    tid = tarea["task_id"]
    if registros:
        nube.escribir_bytes(f"{_pref_bedrock(m, 'entrada', intento)}/{tid}.jsonl",
                            ("\n".join(registros) + "\n").encode("utf-8"), "application/x-ndjson")
    nube.escribir_json(f"{_pref_bedrock(m, 'mapas', intento)}/{tid}.json", mapa)
    nube.escribir_bytes(f"{pref_c2}/reglas/{tid}.jsonl",
                        "".join(json.dumps(h, ensure_ascii=False) + "\n" for h in reglas).encode("utf-8"),
                        "application/x-ndjson")
    nube.escribir_json(f"{pref_c2}/digests/{tid}.json", digests_nuevos)
    nube.escribir_json(f"{pref_c2}/visuales_omitidas/{tid}.json", omitidas)
    nube.escribir_json(f"{pref_c2}/imagenes/{tid}.json", inventarios)
    nube.escribir_json(f"{pref_c2}/bitacora/{tid}.json", bitacora)
    # Qué documentos pasaron por la segunda revisión en esta versión (los lee consolidar).
    nube.escribir_json(f"{pref_c2}/archivos/{tid}.json", sorted(paq.pdfs))

    siguiente = _avanzar_etapa(nube, m, "capa2_preparar", tid)
    return {"salidas": [f"{_pref_bedrock(m, 'entrada', intento)}/{tid}.jsonl"],
            "metricas": {"pdfs": len(paq.pdfs), "registros": len(registros), "hallazgos_regla": len(reglas),
                         "paginas_imagen": paginas_render,
                         "tokens_estimados": sum(x["tokens_estimados"] for x in mapa.values())},
            "siguiente": siguiente}


# ------------------------------------------------------------------- enviar
def _mapas(nube: Nube, m: Dict[str, Any], intento: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
    """Mapa recordId → documento. Si el mismo PDF exacto quedó en dos grupos de preparación, el
    primero es el que se revisa y los demás se anotan como copias."""
    mapa: Dict[str, Dict[str, Any]] = {}
    for o in nube.listar(f"{_pref_bedrock(m, 'mapas', intento)}/"):
        for rid, info in nube.leer_json(o["Key"]).items():
            if rid not in mapa:
                mapa[rid] = info
                continue
            # Mismo recordId = los mismos PDF (en el mismo orden): los del otro grupo son copias.
            for previo, nuevo in zip(_docs(mapa[rid]), _docs(info)):
                copias = previo.setdefault("copias", [])
                for a in [nuevo["archivo"], *nuevo.get("copias", [])]:
                    if a != previo["archivo"] and a not in copias:
                        copias.append(a)
    return mapa


TOPE_BYTES_TROZO = 900 * 2**20  # Bedrock acepta hasta 1 GB por archivo de entrada


def repartir(tamanos: List[int], max_reg: int, min_reg: int, max_bytes: int) -> List[Tuple[int, int]]:
    """Corta la lista de registros (por su tamaño en bytes) en el menor número de trozos parejos
    (mismo número de registros, ±1) tal que ninguno pase de `max_reg` registros ni de `max_bytes`.
    Devuelve [(inicio, fin)]. Con el reparto parejo ningún trozo queda por debajo de `min_reg`
    mientras el total alcance (por eso «cortar hasta llenar» no sirve)."""
    total = len(tamanos)
    if not total:
        return []
    acum = [0]
    for t in tamanos:
        acum.append(acum[-1] + t)
    n = max(math.ceil(total / max_reg), math.ceil(acum[-1] / max_bytes), 1)
    while True:
        base, sobra = divmod(total, n)
        cortes, inicio = [], 0
        for i in range(n):
            fin = inicio + base + (1 if i < sobra else 0)
            cortes.append((inicio, fin))
            inicio = fin
        if all(acum[b] - acum[a] <= max_bytes for a, b in cortes) or base <= max(1, min_reg):
            if base < min_reg and n > 1:
                print(f"aviso: registros muy pesados; trozos de {base} registros (mínimo de Bedrock {min_reg})",
                      flush=True)
            return cortes
        n += 1  # algún trozo se pasó de tamaño (registros con muchas imágenes): uno más


def _sin_repetidos(lineas, vistos: set):
    """Cada documento se manda a la IA una sola vez aunque aparezca en dos grupos (copia exacta)."""
    for linea in lineas:
        rid = json.loads(linea)["recordId"]
        if rid not in vistos:
            vistos.add(rid)
            yield linea


def enviar(nube: Nube, tarea: Dict[str, Any], dir_tarea: Path) -> Dict[str, Any]:
    from .paquete import leer_manifiesto  # evita bajar PDF: aquí no se necesitan
    m = leer_manifiesto(nube, tarea["manifiesto"])
    corrida = tarea["task_id"]
    intento = tarea.get("intento")
    mapa = _mapas(nube, m, intento)
    if tarea.get("escalada"):
        # Segunda opinión: solo los folios que la primera revisión mandó al modelo profundo.
        entradas = [tarea["entrada"]]
        rids = {json.loads(x)["recordId"] for x in nube.s3.get_object(Bucket=nube.cfg.bucket, Key=tarea["entrada"])
                ["Body"].read().decode("utf-8").splitlines() if x.strip()}
        mapa = {r: v for r, v in mapa.items() if r in rids}
    else:
        entradas = [o["Key"] for o in nube.listar(f"{_pref_bedrock(m, 'entrada', intento)}/")
                    if o["Key"].endswith(".jsonl")]
    total = len(mapa)
    if not total:
        nube.etapa_definir(m["lote"], m["version"], "capa2_recoger", 0, {}, corrida=corrida)
        sig = _encolar_consolidar(nube, m, tarea)
        return {"salidas": [], "metricas": {"registros": 0}, "siguiente": sig}

    modelo, precios, _ = _modelo(nube, tarea)
    tok_est = sum(v["tokens_estimados"] for v in mapa.values())
    # La segunda opinión va siempre por llamada directa: son pocos folios y su recoger cuenta como
    # el de la primera revisión (la etapa espera a ambas antes de consolidar).
    lotes = total >= nube.cfg.bedrock_min and not tarea.get("escalada")
    n_docs = sum(len(_docs(v)) for v in mapa.values())
    est = costo_usd(precios, tok_est, n_docs * 1200, 0, lotes)
    # Si es un reintento de una corrida que ya mandó algo a Claude, el gasto ya se autorizó:
    # volver a revisarlo dejaría la corrida a medias (unos trabajos enviados, otros no).
    if lotes:
        ya_autorizada = nube.job_obtener(_nombre_job(nube.cfg.cliente, m["lote"], m["version"], corrida, 0)) is not None
    else:
        ya_autorizada = nube.existe(_salida_bajo_demanda(nube, m, corrida, intento))
    if not ya_autorizada:
        gasto = nube.gasto()
        if nube.cfg.limite_mensual and gasto["mes"] + est > nube.cfg.limite_mensual:
            raise CorteGasto(f"gasto del mes USD {gasto['mes']:.2f} + estimado USD {est:.2f} "
                             f"supera el límite USD {nube.cfg.limite_mensual:.2f}")
        if nube.cfg.limite_diario and gasto["dia"] + est > nube.cfg.limite_diario:
            raise CorteGasto(f"gasto del día USD {gasto['dia']:.2f} + estimado USD {est:.2f} "
                             f"supera el límite diario USD {nube.cfg.limite_diario:.2f}")

    dir_tarea.mkdir(parents=True, exist_ok=True)
    if not lotes:
        return _bajo_demanda(nube, m, tarea, entradas, dir_tarea, total)

    # Juntar todos los registros (sin repetidos) en un archivo y medirlos.
    todo = dir_tarea / "todo.jsonl"
    tamanos: List[int] = []
    rids: set = set()
    with todo.open("wb") as out:
        for key in entradas:
            local = nube.bajar(key, dir_tarea / "in" / Path(key).name)
            with local.open("rb") as f:
                for linea in _sin_repetidos((x for x in f if x.strip()), rids):
                    linea = linea if linea.endswith(b"\n") else linea + b"\n"
                    out.write(linea)
                    tamanos.append(len(linea))
            local.unlink()
    # Repartirlos en trozos parejos que respeten los dos topes de Bedrock (registros y tamaño):
    # cortar «hasta llenar» dejaba un último trozo chico, y Bedrock rechaza los de menos del mínimo.
    trozos: List[Path] = []
    with todo.open("rb") as f:
        for i, (a, b) in enumerate(repartir(tamanos, nube.cfg.bedrock_max, nube.cfg.bedrock_min, TOPE_BYTES_TROZO)):
            trozos.append(dir_tarea / f"trozo_{i:03d}.jsonl")
            with trozos[-1].open("wb") as t:
                for _ in range(b - a):
                    t.write(f.readline())
    todo.unlink()

    nombres, ya_enviados = [], 0
    tarea_consolidar = _tarea_consolidar(m, tarea)
    nube.etapa_definir(m["lote"], m["version"], "capa2_recoger", len(trozos), tarea_consolidar, corrida=corrida)
    for i, trozo in enumerate(trozos):
        nombre = _nombre_job(nube.cfg.cliente, m["lote"], m["version"], corrida, i)
        nombres.append(nombre)
        if (nube.job_obtener(nombre) or {}).get("arn"):  # lo envió un intento anterior
            ya_enviados += 1
            trozo.unlink()
            continue
        key_in = f"{_pref_bedrock(m, 'jobs', intento)}/{nombre}/entrada.jsonl"
        nube.subir(trozo, key_in, "application/x-ndjson")
        # Qué documentos lleva el trabajo: recoger marca como "no analizados" los que no tengan respuesta.
        key_ids = nube.escribir_json(f"{_pref_bedrock(m, 'jobs', intento)}/{nombre}/ids.json",
                                     [json.loads(x)["recordId"] for x in trozo.open("rb") if x.strip()])
        salida = f"{_pref_bedrock(m, 'salida', intento)}/{nombre}/"
        n_reg = sum(1 for _ in trozo.open("rb"))
        arn = _crear_job(nube, nombre, key_in, salida, m["lote"], modelo)
        recoger = {"tipo": "capa2_recoger", "task_id": f"recoger-{nombre}", "cliente": nube.cfg.cliente,
                   "lote": m["lote"], "version": m["version"], "manifiesto": tarea["manifiesto"],
                   "job": nombre, "salida": salida, "ids": key_ids, "lotes": True, "perfil": tarea.get("perfil"),
                   "intento": intento}
        nube.job_registrar(nombre, arn, recoger, n_reg,
                           est * n_reg / max(1, total))
        trozo.unlink()
    if len(nombres) > ya_enviados:
        nube.metricas({"RegistrosEnviadosLotes": total})
    return {"salidas": nombres, "metricas": {"registros": total, "trabajos_bedrock": len(nombres),
                                             "trabajos_ya_enviados": ya_enviados,
                                             "costo_estimado_usd": round(est, 2), "modo": "lotes"}}


def _tarea_consolidar(m: Dict[str, Any], tarea: Dict[str, Any]) -> Dict[str, Any]:
    # Un nombre por intento: si se repite la segunda revisión, su consolidación no se descarta como
    # «ya terminada» (antes se llamaba igual en todos los intentos y el Excel no se rehacía).
    corrida = tarea.get("intento") or tarea.get("task_id", "")
    return {"tipo": "consolidar", "task_id": f"consolidar-{m['lote']}-{m['version']}-{corrida}",
            "cliente": m["cliente"], "lote": m["lote"], "version": m["version"],
            "manifiesto": tarea["manifiesto"], "opciones": tarea.get("opciones", {}),
            "perfil": tarea.get("perfil"), "intento": tarea.get("intento")}


def _encolar_consolidar(nube: Nube, m: Dict[str, Any], tarea: Dict[str, Any]) -> Dict[str, Any]:
    t = _tarea_consolidar(m, tarea)
    nube.encolar(t)
    return t


def _salida_bajo_demanda(nube: Nube, m: Dict[str, Any], corrida: str, intento: Optional[str] = None) -> str:
    nombre = _nombre_job(nube.cfg.cliente, m["lote"], m["version"], corrida, 999)
    return f"{_pref_bedrock(m, 'salida', intento)}/{nombre}/bajo_demanda.jsonl.out"


def _bajo_demanda(nube: Nube, m: Dict[str, Any], tarea: Dict[str, Any], entradas: List[str],
                  dir_tarea: Path, total: int) -> Dict[str, Any]:
    """Menos registros que el mínimo de lotes: se llama al modelo directamente."""
    corrida = tarea["task_id"]
    intento = tarea.get("intento")
    nombre = _nombre_job(nube.cfg.cliente, m["lote"], m["version"], corrida, 999)
    salida = f"{_pref_bedrock(m, 'salida', intento)}/{nombre}/"
    key_out = _salida_bajo_demanda(nube, m, corrida, intento)
    if not nube.existe(key_out):  # si un intento anterior ya guardó las respuestas, no se vuelve a pagar
        lineas: List[str] = []
        for key in entradas:
            lineas += [x for x in nube.s3.get_object(Bucket=nube.cfg.bucket, Key=key)["Body"].read()
                       .decode("utf-8").splitlines() if x.strip()]
        lineas = list(_sin_repetidos(lineas, set()))
        # Cada respuesta se guarda en cuanto llega: si la máquina o el trabajo mueren a media corrida,
        # el reintento solo pide las que faltan y lo ya pagado no se pierde.
        partes = f"{key_out}.partes/"
        guardadas = {o["Key"] for o in nube.listar(partes)}
        limite = time.time() + float(P().get("envio_max_minutos", ENVIO_MAX_MINUTOS)) * 60
        tope_diario = threading.Event()
        modelo, _, por_minuto = _modelo(nube, tarea)
        # Otro modelo que el de la configuración lleva su propio contador: cada modelo tiene su cuota.
        cupo = "" if modelo == nube.cfg.modelo_id else modelo

        def _pendiente(reg: Dict[str, Any], motivo: str) -> str:
            # Rechazada o sin intentar: no se cobró; queda pendiente para la versión siguiente.
            return json.dumps({"recordId": reg["recordId"], "error": {"errorMessage": motivo}}, ensure_ascii=False)

        def _uno(linea: str) -> str:
            reg = json.loads(linea)
            parte = partes + hashlib.sha1(reg["recordId"].encode("utf-8")).hexdigest() + ".json"
            if parte in guardadas:
                return nube.s3.get_object(Bucket=nube.cfg.bucket, Key=parte)["Body"].read().decode("utf-8")
            for intento in range(SATURADA_INTENTOS):
                if tope_diario.is_set():
                    return _pendiente(reg, "sin enviar: se agotó el cupo diario de tokens de la cuenta")
                if time.time() > limite:
                    return _pendiente(reg, "sin enviar: se acabó el tiempo de la tarea")
                nube.turno_modelo(cupo, por_minuto)
                try:
                    r = nube.bedrock_rt.invoke_model(modelId=modelo, body=json.dumps(reg["modelInput"]),
                                                     contentType="application/json", accept="application/json")
                    salida = json.dumps({"recordId": reg["recordId"], "modelOutput": json.loads(r["body"].read())},
                                        ensure_ascii=False)
                except Exception as e:  # noqa: BLE001
                    # Saturada: Bedrock la rechazó sin procesarla (no se cobra); se repite con otro
                    # turno, salvo que sea el tope diario. Cualquier otro error no se reintenta: la
                    # llamada pudo haberse cobrado.
                    if "ThrottlingException" in str(e):
                        if TOPE_DIARIO in str(e).lower():
                            tope_diario.set()
                            return _pendiente(reg, str(e))
                        if intento + 1 < SATURADA_INTENTOS:
                            time.sleep(60 - time.time() % 60)
                            continue
                        return _pendiente(reg, str(e))
                    salida = json.dumps({"recordId": reg["recordId"], "error": {"errorMessage": str(e)}},
                                        ensure_ascii=False)
                nube.escribir_bytes(parte, salida.encode("utf-8"), "application/json")
                return salida
            raise AssertionError("inalcanzable")

        # Las llamadas esperan turno (nube.turno_modelo): la cuota es de la cuenta, no de la máquina.
        with ThreadPoolExecutor(max_workers=int(P().get("llamadas_simultaneas", 8))) as ex:
            resultados = list(ex.map(_uno, lineas))
        nube.escribir_bytes(key_out, ("\n".join(resultados) + "\n").encode("utf-8"), "application/x-ndjson")
    if not tarea.get("escalada"):  # la segunda opinión no abre etapa: cuenta como la primera revisión
        nube.etapa_definir(m["lote"], m["version"], "capa2_recoger", 1, _tarea_consolidar(m, tarea), corrida=corrida)
    rec = recoger(nube, {"tipo": "capa2_recoger", "task_id": f"recoger-{nombre}", "lote": m["lote"],
                         "version": m["version"], "manifiesto": tarea["manifiesto"], "job": nombre,
                         "salida": salida, "lotes": False, "registrado": False, "intento": intento,
                         "cliente": nube.cfg.cliente, "perfil": tarea.get("perfil"),
                         "escalada": tarea.get("escalada", False), "entrada": tarea.get("entrada"),
                         "cuenta_como": tarea.get("cuenta_como")},
                  dir_tarea)
    rec["metricas"].update({"registros": total, "modo": "bajo_demanda"})
    return rec


# ------------------------------------------------------------------ recoger
def _cargar_texto(nube: Nube, m: Dict[str, Any], sha: str, cache: Dict[str, Any]) -> Optional[EX.Documento]:
    if sha in cache:
        return cache[sha]
    try:
        raw = nube.s3.get_object(Bucket=nube.cfg.bucket, Key=f"{_pref_bedrock(m, 'textos')}/{sha}.json.gz")["Body"].read()
        cache[sha] = EX.Documento.desde_dict(json.loads(gzip.decompress(raw)))
    except Exception:  # noqa: BLE001
        cache[sha] = None
    return cache[sha]


def validar(h: Dict[str, Any], doc: Optional[EX.Documento], paginas_imagen: List[int],
            con_fuentes: Optional[List[str]] = None) -> Tuple[bool, str]:
    """Las cinco preguntas + cita literal verificable."""
    perfil = P()
    try:
        punto = int(h.get("punto"))
    except (TypeError, ValueError):
        return False, "sin punto del catálogo"
    if punto not in perfil.puntos_modelo:
        return False, f"el punto {punto} no corresponde a la lectura con modelo en {perfil.ref}"
    req = perfil.puntos[punto].get("requiere_fuente")
    if req and req not in (con_fuentes or []):
        return False, f"el punto {punto} requiere {req} y este folio no la tiene"
    if punto == 25:
        corr = h.get("correccion")
        if corr and str(corr).split() == str(h.get("cita") or "").split():
            return False, "la corrección es igual a la cita"
        _completar_gramatica(h)
    if _firma_sin_datos(h):
        return False, "firmas sin nombre, cargo ni rúbrica: no son hallazgo (catálogo)"
    for campo, motivo in (("detectado", "qué se detectó"), ("contraste", "contra qué dato"),
                          ("porque", "por qué incumple")):
        if not str(h.get(campo) or "").strip():
            return False, f"sin «{motivo}» (control de falsos positivos)"
    pagina = h.get("pagina")
    if isinstance(pagina, str) and pagina.isdigit():
        pagina = int(pagina)
    if pagina in (None, ""):
        return False, "sin página"
    if punto in perfil.puntos_visuales and punto not in (30, 41):
        if not paginas_imagen:
            return False, "punto visual sin página renderizada"
        if isinstance(pagina, int) and pagina not in paginas_imagen:
            return False, f"punto visual en pág. {pagina}, que no se revisó como imagen"
        h["pagina"] = pagina
        # p. ej. pto 17 «portada sin cliente ni folio»: el mismo control de campos vacíos que el pto 36
        if isinstance(pagina, int) and _dato_presente(h, doc):
            return False, "el campo señalado sin valor sí tiene su dato en la página"
        return True, ""
    cita = str(h.get("cita") or "").strip()
    if not cita:
        if pagina == "documento":
            h["pagina"] = "documento"
            return True, ""
        return False, "sin cita textual"
    if doc is None:
        return False, "no hay texto extraído para verificar la cita"
    real = EX.verificar_cita(cita, pagina, doc.paginas_por_clave())
    if real is None and isinstance(pagina, int) and pagina in paginas_imagen:
        real = pagina  # la cita está dentro de una imagen o diagrama (p. ej. pto 30-b)
    if real is None:
        return False, "la cita no aparece en el documento"
    h["pagina"] = real if pagina != "documento" else "documento"
    if isinstance(h["pagina"], int) and _dato_presente(h, doc):
        return False, "el campo señalado sin valor sí tiene su dato en la página"
    return True, ""


def fuera_de_alcance(ficha: Dict[str, Any]) -> bool:
    """REP (complemento de pago) o factura cancelada: el catálogo no los audita."""
    return bool(ficha.get("cancelado")) or str(ficha.get("tipo_comprobante") or "").upper() == "P"


def _completar_gramatica(h: Dict[str, Any]) -> None:
    """Pto 25 en formato corto: el modelo da cita y corrección; lo demás se arma aquí (ahorra salida)."""
    cita, corr = str(h.get("cita") or "").strip(), str(h.get("correccion") or "").strip()
    if not (cita and corr):
        return
    gram = str(h.get("tipo") or "").lower().startswith("gram")
    pag = h.get("pagina")
    for k, v in (("detectado", f"«{cita}» → «{corr}»."), ("contraste", "Texto del propio documento."),
                 ("porque", "Error gramatical (pto 25)." if gram else "Redacción poco clara (pto 25)."),
                 ("defecto", "error gramatical" if gram else "redacción poco clara"),
                 ("accion", f"Cambiar «{cita}» por «{corr}» (pág. {pag}).")):
        if not str(h.get(k) or "").strip():
            h[k] = v


RE_FIRMA = re.compile(r"\bENTREGA\b.*\b(CARGO|FECHA)\b", re.S)
SOLO_FIRMA = {"lugar de recepcion", "cargo", "fecha", "firma", "nombre", "recibe de conformidad", "entrega",
              "nombre y firma", "nombre cargo y firma"}


def _firma_sin_datos(h: Dict[str, Any]) -> bool:
    """El bloque de firmas con líneas para llenar a mano (ENTREGA / CARGO / FECHA / LUGAR DE
    RECEPCIÓN): el catálogo dice que las firmas sin nombre, cargo ni rúbrica no son hallazgo."""
    if int(h.get("punto") or 0) not in (36, 38, 41):
        return False
    cita = str(h.get("cita") or "")
    return bool(RE_FIRMA.search(cita.upper())) or EX.clave_busqueda(cita) in SOLO_FIRMA


ETIQUETAS_DATO = ["rfc del cliente", "proveedor", "rfc", "cliente", "folio", "periodo", "monto", "subtotal",
                  "total", "concepto", "uuid", "importe", "fecha", "partidas"]
FORMA_DATO = {"monto": r"\$\s?[\d,]+\.\d{2}", "total": r"\$\s?[\d,]+\.\d{2}", "subtotal": r"\$\s?[\d,]+\.\d{2}",
              "importe": r"\$?\s?[\d,]+\.\d{2}", "rfc": r"^[A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3}$",
              "rfc del cliente": r"^[A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3}$", "folio": r"^\d{1,6}$", "uuid": r"^[0-9A-Fa-f]{8}-",
              "fecha": r"\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4}|\d{1,2} de [a-z]+ de \d{4}", "partidas": r"^\d+$",
              "periodo": r"(?i)(enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|octubre|noviembre|diciembre)"}
RE_VACIO = re.compile(r"sin valor|vac[ií]|sin datos|ausente|no trae|sin (?:su )?dato", re.I)
RE_NO_REVISABLE = re.compile(r"descripci|cantidad|nombre|firma|cargo|lugar|unidad|precio|sello|columna|rengl", re.I)


def _dato_presente(h: Dict[str, Any], doc: Optional[EX.Documento]) -> bool:
    """«Campo sin valor» que el código comprueba: cada etiqueta señalada está en la página con un
    valor con la forma de ese dato al lado (en la tabla, a la derecha; en la portada, arriba). Solo
    entonces se descarta; lo que el código no sabe revisar (descripción, cantidad, firmas) se queda."""
    defecto = str(h.get("defecto") or "")
    if doc is None or not RE_VACIO.search(defecto) or RE_NO_REVISABLE.search(defecto):
        return False
    pag = h["pagina"]
    if not (1 <= pag <= len(doc.paginas)):
        return False
    lineas = [x.strip() for x in doc.paginas[pag - 1].texto.splitlines() if x.strip()]
    clave = EX.clave_busqueda
    etiquetas = {e.replace(" ", "") for e in ETIQUETAS_DATO} | {"entrega", "recibedeconformidad", "cargo",
                                                                "lugarderecepcion", "nombre", "firma"}

    def es_etiqueta(t: str) -> bool:
        return clave(t).replace(" ", "") in etiquetas

    def valor(e: str) -> Optional[str]:
        for i, ln in enumerate(lineas):
            if clave(ln).replace(" ", "") == e.replace(" ", ""):
                j = i - 1 if re.fullmatch(r"(?:\S ){2,}\S", ln) else i + 1
                if 0 <= j < len(lineas) and not es_etiqueta(lineas[j]) and len(lineas[j]) > 1:
                    if e in FORMA_DATO and not re.search(FORMA_DATO[e], lineas[j].strip()):
                        return ""
                    return lineas[j]
                return ""
        return None

    texto = defecto + " " + str(h.get("cita") or "")
    es = [e for e in ETIQUETAS_DATO
          if re.search(r"(?<![a-záéíóúñ])" + r"\s?".join(e.replace(" ", "")) + r"(?![a-záéíóúñ])", texto, re.I)]
    es = [e for e in es if not any(e != o and e in o for o in es)]
    return bool(es) and all(valor(e) for e in es)


def recoger(nube: Nube, tarea: Dict[str, Any], dir_tarea: Path) -> Dict[str, Any]:
    from .paquete import leer_manifiesto
    m = leer_manifiesto(nube, tarea["manifiesto"])
    intento = tarea.get("intento")
    pref_c2 = prefijo_capa2(nube, m, intento)
    mapa = _mapas(nube, m, intento)
    lotes = bool(tarea.get("lotes", True))
    estado = tarea.get("estado_bedrock", "")
    salidas = [o["Key"] for o in nube.listar(tarea["salida"]) if o["Key"].endswith(".jsonl.out")]
    # Documentos que llevaba el trabajo: los que no tengan respuesta quedan como "no analizados" en vez
    # de perderse. Bajo demanda se mandan todos los del mapa.
    esperados = set(_leer_json_o(nube, tarea["ids"], [])) if tarea.get("ids") else (set() if lotes else set(mapa))
    if tarea.get("escalada"):  # la segunda opinión solo llevaba los folios escalados; los demás ya se recogieron
        esperados = {json.loads(x)["recordId"] for x in nube.s3.get_object(Bucket=nube.cfg.bucket, Key=tarea["entrada"])
                     ["Body"].read().decode("utf-8").splitlines() if x.strip()}
    if not salidas and not esperados:
        raise PaqueteRechazado(f"el trabajo {tarea['job']} terminó en «{estado}» sin archivos de salida")

    hallazgos, descartados, errores = [], [], []
    criterios: Dict[str, str] = {}
    tok_in = tok_out = tok_cache = 0
    textos: Dict[str, Any] = {}
    respondidos: set = set()
    modelo, precios, _ = _modelo(nube, tarea)
    # Primera revisión con escalamiento: los folios dudosos no se escriben aquí, se mandan al modelo
    # profundo junto con lo que encontró el rápido (rid → propuesta y motivo).
    esc = {} if tarea.get("escalada") else _escalamiento()
    escalados: Dict[str, Dict[str, Any]] = {}
    for key in salidas:
        cuerpo = nube.s3.get_object(Bucket=nube.cfg.bucket, Key=key)["Body"].read().decode("utf-8")
        for linea in cuerpo.splitlines():
            if not linea.strip():
                continue
            r = json.loads(linea)
            respondidos.add(r.get("recordId"))
            docs = _docs(mapa.get(r.get("recordId"), {})) or [{"archivo": r.get("recordId")}]
            # Las copias exactas (otros folios) reciben el mismo resultado: se revisó y se pagó una vez.
            todos = [a for d in docs for a in [d["archivo"], *d.get("copias", [])]]
            if r.get("error") or "modelOutput" not in r:
                errores += [{"archivo": a, "error": r.get("error")} for a in todos]
                continue
            out = r["modelOutput"]
            u = out.get("usage", {})
            tok_in += int(u.get("input_tokens", 0))
            tok_out += int(u.get("output_tokens", 0))
            tok_cache += int(u.get("cache_read_input_tokens", 0) or 0)
            try:
                datos = _json_de(_texto_respuesta(out))
            except Exception as e:  # noqa: BLE001
                errores += [{"archivo": a, "error": f"respuesta no es JSON: {e}"} for a in todos]
                continue
            # Cada hallazgo se valida contra el texto del archivo al que Claude lo atribuye; si no dice
            # de cuál (o no es del folio) no se puede verificar la cita y se descarta.
            validos: Dict[str, List[Dict[str, Any]]] = {d["archivo"]: [] for d in docs}
            invalidos: Dict[str, List[Dict[str, Any]]] = {d["archivo"]: [] for d in docs}
            propuestos: List[Dict[str, Any]] = []  # hallazgos que pasaron la validación, tal como vinieron
            for h in datos.get("hallazgos", []) or []:
                d = _doc_de(h.get("archivo"), docs)
                if d is None:
                    invalidos[docs[0]["archivo"]].append({
                        "punto": h.get("punto"), "candidato": h.get("detectado", ""),
                        "motivo": f"validación automática: el archivo «{h.get('archivo') or ''}» no es de este folio"})
                    continue
                doc = _cargar_texto(nube, m, d.get("sha256", ""), textos)
                ok, motivo = validar(h, doc, d.get("paginas_imagen", []), d.get("con_fuentes", []))
                if ok:
                    propuestos.append(h)
                    validos[d["archivo"]].append({k: h.get(k) for k in ("punto", "pagina", "defecto", "cita",
                                                                         "detectado", "contraste", "porque", "accion",
                                                                         "tipo", "correccion") if k in h})
                else:
                    invalidos[d["archivo"]].append({"punto": h.get("punto"), "candidato": h.get("detectado", ""),
                                                    "motivo": f"validación automática: {motivo}"})
            for x in datos.get("descartados", []) or []:
                d = _doc_de(x.get("archivo"), docs) or docs[0]
                invalidos[d["archivo"]].append({"punto": x.get("punto"), "candidato": x.get("candidato", ""),
                                                "motivo": x.get("motivo", "")})
            motivo_esc = _motivo_escalar(esc, r["recordId"], propuestos) if esc else ""
            if motivo_esc:
                escalados[r["recordId"]] = {"motivo": motivo_esc, "hallazgos": propuestos,
                                            "archivos": [d["archivo"] for d in docs]}
                continue
            criterio = datos.get("criterio_materialidad")
            for d in docs:
                c = criterio.get(d["archivo"]) if isinstance(criterio, dict) else criterio
                for a in [d["archivo"], *d.get("copias", [])]:
                    base = {"origen": "capa2", "modelo": modelo, "archivo": a,
                            "proveedor": d.get("proveedor", "") if a == d["archivo"] else "",
                            "folio": d.get("folio", "") if a == d["archivo"] else ""}
                    if a != d["archivo"]:
                        base["revision_compartida_con"] = d["archivo"]
                    if c:
                        criterios[a] = str(c).upper()
                    hallazgos += [{**base, **h} for h in validos[d["archivo"]]]
                    descartados += [{**base, **x} for x in invalidos[d["archivo"]]]
    for rid in sorted(esperados - respondidos):
        for d in _docs(mapa.get(rid, {})) or [{"archivo": rid}]:
            for a in [d["archivo"], *d.get("copias", [])]:
                errores.append({"archivo": a, "error": f"el trabajo terminó en «{estado or 'desconocido'}» "
                                                       f"sin respuesta para este documento"})

    job = tarea["job"]
    nube.escribir_bytes(f"{pref_c2}/hallazgos/{job}.jsonl",
                        "".join(json.dumps(h, ensure_ascii=False) + "\n" for h in hallazgos).encode("utf-8"))
    nube.escribir_bytes(f"{pref_c2}/descartados/{job}.jsonl",
                        "".join(json.dumps(h, ensure_ascii=False) + "\n" for h in descartados).encode("utf-8"))
    nube.escribir_json(f"{pref_c2}/criterios/{job}.json", criterios)
    # Respaldo de lo que respondió Claude (bedrock/ se borra a los 7 días; resultados/ dura un año):
    # permite rehacer el Excel o revisar una respuesta sin volver a pagar.
    for key in salidas:
        nube.copiar(key, f"{pref_c2}/respuestas/{job}/{Path(key).name}")
    nube.escribir_json(f"{pref_c2}/respuestas/mapa.json", mapa)
    # Siempre se escribe (aunque quede vacío): si se vuelven a procesar las respuestas guardadas y ya
    # no hay errores, no debe quedar el archivo de la vez anterior.
    nube.escribir_json(f"{pref_c2}/errores/{job}.json", errores)

    usd = costo_usd(precios, tok_in, tok_out, tok_cache, lotes)
    # En un reintento el gasto ya está sumado: tampoco se repite la métrica (la usa la alarma de gasto diario).
    # Documentos mandados a la IA (las copias no cuentan; un registro lleva todos los de un folio).
    pdfs = sum(len(_docs(mapa.get(r, {}))) or 1 for r in respondidos | esperados)
    if nube.gasto_sumar(usd, tok_in, tok_out, tok_cache, pdfs, clave=job):
        nube.metricas({"CostoModeloUSD": usd, "TokensEntrada": tok_in, "TokensSalida": tok_out,
                       "PDFsCapa2": pdfs, "HallazgosCapa2": len(hallazgos),
                       "ErroresModelo": len(errores)})
    if tarea.get("registrado", True):
        nube.job_marcar(job, "recogido")
    n_escalados = len(escalados)
    if escalados:
        # La etapa no avanza todavía: la segunda opinión cuenta por esta tarea cuando termine.
        siguiente = _escalar(nube, m, tarea, job, dict(escalados))
    else:
        siguiente = _avanzar_etapa(nube, m, "capa2_recoger", tarea.get("cuenta_como") or tarea["task_id"])
    return {"salidas": [f"{pref_c2}/hallazgos/{job}.jsonl"],
            "metricas": {"hallazgos": len(hallazgos), "descartados": len(descartados), "errores": len(errores),
                         "tokens_entrada": tok_in, "tokens_salida": tok_out, "costo_usd": round(usd, 4),
                         "modelo": modelo, "escalados": n_escalados},
            "siguiente": siguiente}


def _motivo_escalar(esc: Dict[str, Any], rid: str, propuestos: List[Dict[str, Any]]) -> str:
    """Por qué un folio necesita la segunda opinión del modelo profundo ("" si no la necesita)."""
    dudosos = [h for h in propuestos if str(h.get("confianza") or "").strip().lower() != "alta"]
    if dudosos:
        return f"{len(dudosos)} hallazgo(s) sin confianza alta"
    dificiles = {int(p) for p in esc.get("puntos_dificiles", [])}
    puntos = sorted({int(h["punto"]) for h in propuestos if int(h["punto"]) in dificiles})
    if puntos:
        return "hallazgos en puntos de criterio: " + ", ".join(map(str, puntos))
    # Muestra de control: también suben folios sin dudas, para medir lo que se le escapa al rápido.
    if int(hashlib.sha256(rid.encode()).hexdigest()[:8], 16) / 0xFFFFFFFF < float(esc.get("muestra_control", 0)):
        return "muestra de control"
    return ""


def _escalar(nube: Nube, m: Dict[str, Any], tarea: Dict[str, Any], job: str,
             escalados: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """Arma los registros de la segunda opinión (el mismo mensaje del folio + lo que propuso el
    modelo rápido) y encola su envío al modelo profundo."""
    intento = tarea.get("intento")
    pref_c2 = prefijo_capa2(nube, m, intento)
    nube.escribir_json(f"{pref_c2}/escalamiento/{job}.json", escalados)
    lineas: List[str] = []
    for o in nube.listar(f"{_pref_bedrock(m, 'entrada', intento)}/"):
        if not o["Key"].endswith(".jsonl"):
            continue
        for x in nube.s3.get_object(Bucket=nube.cfg.bucket, Key=o["Key"])["Body"].read().decode("utf-8").splitlines():
            if not x.strip():
                continue
            reg = json.loads(x)
            e = escalados.pop(reg["recordId"], None)
            if e is None:
                continue
            propuesta = [{k: h.get(k) for k in ("archivo", "punto", "pagina", "defecto", "cita", "detectado",
                                                 "contraste", "porque", "accion", "confianza")} for h in e["hallazgos"]]
            reg["modelInput"]["messages"][0]["content"].append({"type": "text", "text": (
                "SEGUNDA OPINIÓN. Una primera revisión rápida (sin confirmar) propuso estos hallazgos:\n"
                + json.dumps(propuesta, ensure_ascii=False, indent=1)
                + "\nRevisa el folio completo con el mismo catálogo y criterios. En «hallazgos» pon solo los que "
                  "confirmes (corrige cita, página o acción si hace falta) y los que la primera revisión no vio; "
                  "los propuestos que no se sostengan van a «descartados» con su motivo.")})
            lineas.append(json.dumps(reg, ensure_ascii=False))
    key = f"{_pref_bedrock(m, 'escalada', intento)}/{job}.jsonl"
    nube.escribir_bytes(key, ("\n".join(lineas) + "\n").encode("utf-8"), "application/x-ndjson")
    t = {"tipo": "capa2_enviar", "task_id": f"escalar-{job}", "cliente": nube.cfg.cliente, "lote": m["lote"],
         "version": m["version"], "manifiesto": tarea["manifiesto"], "perfil": tarea.get("perfil"),
         "opciones": tarea.get("opciones", {}), "intento": intento, "escalada": True, "entrada": key,
         "cuenta_como": tarea.get("cuenta_como") or tarea["task_id"]}
    nube.encolar(t)
    return t
