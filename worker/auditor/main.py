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


def _al_terminar(signum, frame):  # noqa: ARG001
    # AWS avisa ~2 min antes de recuperar una instancia Spot (SIGTERM al contenedor).
    global _DETENER
    _DETENER = True
    print("Señal de término recibida: se termina la tarea en curso y no se toma otra.", flush=True)


def procesar(nube: Nube, msg: Dict[str, Any]) -> None:
    tarea = json.loads(msg["Body"])
    tid = tarea.get("task_id") or f"sin-id-{msg['MessageId']}"
    tipo = tarea.get("tipo", "")
    intento = int(msg.get("Attributes", {}).get("ApproximateReceiveCount", "1"))
    base = {"cliente": nube.cfg.cliente, "task_id": tid, "tipo": tipo, "lote": tarea.get("lote"),
            "version": tarea.get("version"), "intento": intento}
    print(f"→ {tipo} {tid} (intento {intento})", flush=True)

    if nube.tarea_estado(tid) == "terminada":
        print(f"  ya estaba terminada; se descarta el duplicado", flush=True)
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
        procesar(nube, msg)
        vacio_desde = time.time()
    return 0


if __name__ == "__main__":
    sys.exit(main())
