"""Ciclo del trabajador.

Toma tareas de la cola de su cliente hasta que la cola queda vacía un rato y
termina (AWS Batch apaga la máquina cuando no hay trabajos). Cada tarea:

  1. Idempotencia: si la tabla de control dice que ya terminó, se descarta.
  2. Latido: extiende la visibilidad del mensaje mientras trabaja.
  3. Ejecuta según el tipo y publica el resultado en la cola de resultados.
  4. Errores:
       - PaqueteRechazado / CorteGasto → no se reintenta: se publica y se borra.
       - Cualquier otro → no se borra; SQS lo reintenta y tras N intentos va a
         la cola de fallidos.

Tipos: capa1 | capa2_preparar | capa2_enviar | capa2_recoger | consolidar
"""
from __future__ import annotations

import json
import shutil
import signal
import sys
import time
import traceback
from typing import Any, Callable, Dict

from . import capa1, capa2, consolidar, perfil
from .nube import Cfg, Nube
from .paquete import PaqueteRechazado

MANEJADORES: Dict[str, Callable] = {
    "capa1": capa1.ejecutar,
    "capa2_preparar": capa2.preparar,
    "capa2_enviar": capa2.enviar,
    "capa2_recoger": capa2.recoger,
    "consolidar": consolidar.ejecutar,
}

_DETENER = False
_EN_CURSO: Dict[str, Any] = {}  # {"nube": Nube, "msg": mensaje} de la tarea que se está ejecutando


class Detenido(BaseException):
    """La máquina se va a apagar: la tarea en curso ya se devolvió a la cola. Hereda de
    BaseException para que ningún «except Exception» de las tareas la detenga."""


def _al_terminar(signum, frame):  # noqa: ARG001
    # Con ECS_ENABLE_SPOT_INSTANCE_DRAINING (infra/computo.tf), al aviso de AWS de que va a
    # recuperar la máquina Spot, ECS manda SIGTERM y da ~30 s antes de matar el contenedor: no
    # alcanza para terminar la tarea. Se devuelve a la cola para que otra máquina la tome ya, en
    # vez de esperar a que venza su visibilidad. Repetirla es seguro (las tareas son idempotentes).
    global _DETENER
    _DETENER = True
    en_curso = dict(_EN_CURSO)
    if not en_curso:
        print("Señal de término recibida: no hay tarea en curso; el trabajador termina.", flush=True)
        return
    try:
        nube, msg = en_curso["nube"], en_curso["msg"]
        nube.sqs.change_message_visibility(QueueUrl=nube.cfg.cola_tareas, ReceiptHandle=msg["ReceiptHandle"],
                                           VisibilityTimeout=0)
        print("Señal de término recibida: la tarea en curso vuelve a la cola.", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"Señal de término recibida; no se pudo devolver la tarea ({e}): volverá al vencer su visibilidad.",
              flush=True)
    raise Detenido()


def procesar(nube: Nube, msg: Dict[str, Any]) -> None:
    tarea = json.loads(msg["Body"])
    tid = tarea.get("task_id") or f"sin-id-{msg['MessageId']}"
    tipo = tarea.get("tipo", "")
    intento = int(msg.get("Attributes", {}).get("ApproximateReceiveCount", "1"))
    base = {"cliente": nube.cfg.cliente, "task_id": tid, "tipo": tipo, "lote": tarea.get("lote"),
            "version": tarea.get("version"), "intento": intento}
    print(f"→ {tipo} {tid} (intento {intento})", flush=True)

    if nube.tarea_estado(tid) == "terminada":
        print("  ya estaba terminada; se descarta el duplicado", flush=True)
        nube.borrar(msg)
        return
    if tipo not in MANEJADORES:
        nube.publicar_resultado({**base, "estado": "rechazada", "motivo": f"tipo desconocido: {tipo!r}"})
        nube.borrar(msg)
        return

    try:
        ref = tarea.get("perfil") or perfil.POR_OMISION
        perfil.activar(perfil.cargar(ref, nube))
        base["perfil"] = ref
    except Exception as e:  # noqa: BLE001
        nube.tarea_marcar(tid, "rechazada", motivo=str(e))
        nube.publicar_resultado({**base, "estado": "rechazada", "motivo": f"perfil: {e}"})
        nube.borrar(msg)
        return

    nube.tarea_marcar(tid, "en_proceso", intento=str(intento))
    dir_tarea = nube.cfg.trabajo_dir / tid
    t0 = time.time()
    _EN_CURSO.update(nube=nube, msg=msg)
    try:
        with nube.latido(msg):
            res = MANEJADORES[tipo](nube, tarea, dir_tarea)
        res = res or {}
        nube.tarea_marcar(tid, "terminada", segundos=f"{time.time() - t0:.1f}")
        nube.publicar_resultado({**base, "estado": "ok", "segundos": round(time.time() - t0, 1), **res})
        nube.borrar(msg)
        print(f"  ok en {time.time() - t0:.0f} s", flush=True)
    except capa2.CorteGasto as e:
        nube.tarea_marcar(tid, "pausada_por_gasto", motivo=str(e))
        nube.publicar_resultado({**base, "estado": "pausada_por_gasto", "motivo": str(e), "tarea": tarea})
        nube.borrar(msg)
        print(f"  pausada por gasto: {e}", flush=True)
    except PaqueteRechazado as e:
        nube.tarea_marcar(tid, "rechazada", motivo=str(e))
        nube.publicar_resultado({**base, "estado": "rechazada", "motivo": str(e)})
        nube.borrar(msg)
        print(f"  rechazada: {e}", flush=True)
    except Exception as e:  # noqa: BLE001
        detalle = traceback.format_exc()[-4000:]
        nube.tarea_marcar(tid, "error", motivo=str(e)[:500])
        nube.publicar_resultado({**base, "estado": "error", "motivo": str(e)[:500], "detalle": detalle,
                                 "reintentara": True})
        print(f"  error (se reintentará): {detalle}", flush=True)
    finally:
        _EN_CURSO.clear()
        shutil.rmtree(dir_tarea, ignore_errors=True)


def main() -> int:
    signal.signal(signal.SIGTERM, _al_terminar)
    cfg = Cfg.desde_entorno()
    nube = Nube(cfg)
    print(f"Trabajador de auditoría · cliente {cfg.cliente} · modelo {cfg.modelo_id}", flush=True)
    vacio_desde = time.time()
    while not _DETENER:
        msg = nube.recibir()
        if msg is None:
            if time.time() - vacio_desde > cfg.inactividad_s:
                print("Cola vacía: el trabajador termina.", flush=True)
                return 0
            continue
        try:
            procesar(nube, msg)
        except Detenido:
            return 0  # la tarea ya volvió a la cola; AWS apaga la máquina
        vacio_desde = time.time()
    return 0


if __name__ == "__main__":
    sys.exit(main())
