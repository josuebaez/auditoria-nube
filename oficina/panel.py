#!/usr/bin/env python3
"""Panel web del monitor: lo mismo que monitor.py, en el navegador y más visual.

    python panel.py            abre http://localhost:8765 y se actualiza cada 30 s (Ctrl+C para cerrar)
    python panel.py --demo     con datos de ejemplo, sin tocar AWS
    python panel.py --puerto 8800 --sin-navegador

Solo escucha en esta PC (127.0.0.1): nadie más en la red lo ve. Lee AWS con el perfil de la
oficina, igual que monitor.py; consultar cuesta lo mismo que dejar abierto el monitor.
"""
from __future__ import annotations

import argparse
import json
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from comun import consola_utf8
import monitor as MON

AQUI = Path(__file__).resolve().parent


def _demo() -> dict:
    d = MON.demo()
    ahora = MON.AHORA()
    d["vigia"] = {"ultima_pasada": ahora.isoformat(timespec="seconds"), "raiz": "G:/Mi unidad/AUDITORIA_NUBE",
                  "lotes": [
                      {"cliente": "empresa-b", "lote": "1Q_SEP_2026", "version": "v02", "fase": "capa2", "listos": 26,
                       "nuevos": 0, "esperando": 0, "sin_factura": 0, "ultima": "1Q_SEP_2026/v02: segunda revisión / Excel en curso",
                       "hora": ahora.isoformat(timespec="seconds")},
                      {"cliente": "empresa-b", "lote": "2Q_SEP_2026", "version": "v01", "fase": "listo", "listos": 9,
                       "nuevos": 3, "esperando": 2, "sin_factura": 1, "ultima": "2Q_SEP_2026: 3 PDF nuevos; se juntan hasta 5",
                       "hora": ahora.isoformat(timespec="seconds")}]}
    return d


def _recargable(con_ce: bool):
    """Recolector que se vuelve a armar si cambian infra.json u oficina.yaml (p. ej. tras un
    terraform apply o un alta): límites y empresas nuevas sin reiniciar el panel."""
    from comun import Oficina
    archivos = [AQUI / "infra.json", AQUI / "oficina.yaml"]
    estado = {"firma": None, "rec": None}

    def obtener() -> dict:
        firma = tuple(p.stat().st_mtime if p.exists() else 0 for p in archivos)
        if firma != estado["firma"]:
            estado["rec"], estado["firma"] = MON.Recolector(Oficina(), con_ce), firma
        return estado["rec"].todo()

    return obtener


class Datos:
    """Una consulta a AWS cada `cada` segundos como mucho, aunque haya varias pestañas abiertas."""

    def __init__(self, obtener, cada: int):
        self.obtener, self.cada = obtener, cada
        self._d, self._t, self._lock = None, 0.0, threading.Lock()

    def __call__(self) -> bytes:
        with self._lock:
            if self._d is None or time.time() - self._t >= self.cada:
                self._d = json.dumps(self.obtener(), ensure_ascii=False, default=str).encode("utf-8")
                self._t = time.time()
            return self._d


def servidor(datos: Datos, intervalo: int):
    html = (AQUI / "panel.html").read_text(encoding="utf-8").replace("__INTERVALO__", str(intervalo))

    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path.startswith("/datos"):
                try:
                    cuerpo, tipo, cod = datos(), "application/json; charset=utf-8", 200
                except Exception as e:  # noqa: BLE001  el panel muestra el error en vez de caerse
                    cuerpo, tipo, cod = json.dumps({"error": str(e)}).encode(), "application/json", 500
            elif self.path in ("/", "/index.html"):
                cuerpo, tipo, cod = html.encode("utf-8"), "text/html; charset=utf-8", 200
            else:
                cuerpo, tipo, cod = b"", "text/plain", 404
            self.send_response(cod)
            self.send_header("Content-Type", tipo)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(cuerpo)

        def log_message(self, *_):  # sin ruido en la consola
            pass

    return H


def main() -> None:
    consola_utf8()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--puerto", type=int, default=8765)
    ap.add_argument("--intervalo", type=int, default=30)
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--sin-navegador", dest="sin_navegador", action="store_true")
    ap.add_argument("--cost-explorer", dest="ce", action="store_true")
    a = ap.parse_args()

    if a.demo:
        obtener = _demo
    else:
        obtener = _recargable(a.ce)
    srv = ThreadingHTTPServer(("127.0.0.1", a.puerto), servidor(Datos(obtener, max(10, a.intervalo - 5)), a.intervalo))
    url = f"http://localhost:{a.puerto}"
    print(f"Panel en {url}  (Ctrl+C para cerrar)", flush=True)
    if not a.sin_navegador:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
