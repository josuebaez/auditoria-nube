"""Huella del Motor: identifica exactamente qué código y catálogos se usan.

La oficina calcula la huella de su Motor local y la escribe en el manifiesto
del paquete; el trabajador la compara con la de su imagen y se niega a
auditar si no coinciden (evita hallazgos falsos por versiones distintas).
La oficina usa este mismo archivo (oficina.py lo importa de aquí): hay una sola huella.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

INCLUIR = ("src/fabrica", "catalogs", "cli.py", "reglamento")
EXCLUIR_SUFIJOS = (".pyc", ".bak", ".lab", ".DS_Store")
EXCLUIR_PARTES = ("__pycache__", "__MACOSX")
# Archivos que el trabajador parcha al construir la imagen (ver parche_motor.py)
# y que, por eso, no cuentan para la huella.
PARCHADOS = ("src/fabrica/assemble/ensamblador.py",)


def huella_motor(motor_dir: Path) -> str:
    motor_dir = Path(motor_dir)
    h = hashlib.sha256()
    archivos = []
    for raiz in INCLUIR:
        p = motor_dir / raiz
        if p.is_file():
            archivos.append(p)
        elif p.is_dir():
            archivos.extend(x for x in p.rglob("*") if x.is_file())
    for f in sorted(archivos, key=lambda x: x.relative_to(motor_dir).as_posix()):
        rel = f.relative_to(motor_dir).as_posix()
        if rel.endswith(EXCLUIR_SUFIJOS) or any(parte in rel.split("/") for parte in EXCLUIR_PARTES):
            continue
        if rel in PARCHADOS:
            continue
        h.update(rel.encode())
        h.update(b"\0")
        h.update(f.read_bytes())
        h.update(b"\0")
    return "sha256:" + h.hexdigest()[:24]


if __name__ == "__main__":
    import sys
    print(huella_motor(Path(sys.argv[1] if len(sys.argv) > 1 else ".")))
