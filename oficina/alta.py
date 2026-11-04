#!/usr/bin/env python3
"""Alta oficial de empresas nuevas: su propio espacio y su límite de gasto en AWS, con una sola
confirmación (s/n).

    python alta.py --pendientes     las que el vigía está auditando como provisionales (la ventana
                                    que abre el vigía y el acceso directo «Dar de alta empresas»)
    python alta.py PEDRO            una carpeta de AUDITORIA_NUBE en particular

Por cada empresa: agrega su bloque a infra/terraform.tfvars, prepara el plan de Terraform y
muestra qué se va a crear. Si el plan borraría o reemplazaría algo, no deja continuar. Con «s»
aplica el plan, actualiza infra.json, publica los catálogos en su almacén y la agrega al vigía
(oficina.yaml). Con «n» no cambia nada y la empresa sigue como provisional.

Usa el perfil de AWS «instalacion» (administrador) de esta PC.
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

from comun import Oficina, consola_utf8

AQUI = Path(__file__).resolve().parent
INFRA = AQUI.parent / "infra"
TFVARS = INFRA / "terraform.tfvars"
LIMITES = {"limite_mensual_usd": 20, "limite_diario_usd": 10, "max_trabajadores": 1}
ROJO, AMARILLO, VERDE, NORMAL = "\033[91m", "\033[93m", "\033[92m", "\033[0m"


def _plano(s: str) -> str:
    return re.sub(r"[^A-Z0-9]+", " ", unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().upper()).strip()


def clave_para(carpeta: str, existentes: set) -> str:
    """Clave de Terraform: minúsculas, empieza con letra, hasta 16 caracteres, sin repetir."""
    base = re.sub(r"[^a-z0-9]+", "-", _plano(carpeta).lower()).strip("-")[:16].strip("-") or "empresa"
    if not base[0].isalpha():
        base = ("e" + base)[:16]
    clave, n = base, 2
    while clave in existentes:
        clave = f"{base[:14]}{n}"
        n += 1
    return clave


def parecidas(carpeta: str, conocidas: list) -> list:
    """Empresas ya dadas de alta con un nombre muy parecido (¿error de dedo?)."""
    p = _plano(carpeta)
    return [c for c in conocidas if c != carpeta and difflib.SequenceMatcher(None, p, _plano(c)).ratio() >= 0.8]


def _entorno() -> dict:
    env = dict(os.environ, AWS_PROFILE="instalacion")
    extra = [Path(env.get("LOCALAPPDATA", "")) / "Microsoft/WinGet/Links"]
    env["PATH"] = os.pathsep.join([env.get("PATH", "")] + [str(p) for p in extra])
    return env


def _terraform() -> str:
    t = shutil.which("terraform", path=_entorno()["PATH"])
    if not t:
        sys.exit("No encuentro terraform en esta PC.")
    return t


def bloque(clave: str, nombre: str) -> str:
    return (f"  {clave} = {{\n    nombre             = {json.dumps(nombre, ensure_ascii=False)}\n"
            f"    limite_mensual_usd = {LIMITES['limite_mensual_usd']}\n"
            f"    limite_diario_usd  = {LIMITES['limite_diario_usd']}\n"
            f"    max_trabajadores   = {LIMITES['max_trabajadores']}\n    correos_alerta     = []\n  }}\n")


def con_cliente(texto: str, nuevo: str) -> str:
    """terraform.tfvars con `nuevo` agregado al final del mapa `clientes = { … }`."""
    m = re.search(r"^clientes\s*=\s*\{", texto, re.M)
    if not m:
        raise ValueError("no encontré «clientes = {» en terraform.tfvars")
    nivel, i = 0, m.end() - 1
    while i < len(texto):
        nivel += {"{": 1, "}": -1}.get(texto[i], 0)
        if nivel == 0:
            inicio_linea = texto.rfind("\n", 0, i) + 1
            return texto[:inicio_linea] + nuevo + texto[inicio_linea:]
        i += 1
    raise ValueError("terraform.tfvars: el mapa «clientes» no cierra")


def resumen_plan(plan: Path) -> dict:
    r = subprocess.run([_terraform(), "show", "-json", plan.name], cwd=INFRA, env=_entorno(),
                       capture_output=True, text=True, encoding="utf-8", check=True)
    cuenta = {"crear": 0, "cambiar": 0, "borrar": []}
    for rc in json.loads(r.stdout).get("resource_changes", []):
        acc = rc["change"]["actions"]
        if "delete" in acc:
            cuenta["borrar"].append(rc["address"])
        elif "create" in acc:
            cuenta["crear"] += 1
        elif "update" in acc:
            cuenta["cambiar"] += 1
    return cuenta


def agregar_al_vigia(clave: str, carpeta: str, perfil: str) -> None:
    ruta = AQUI / "oficina.yaml"
    lineas = ruta.read_text(encoding="utf-8-sig").splitlines()
    i = next(n for n, l in enumerate(lineas) if l.rstrip() == "vigia:")
    j = next(n for n in range(i + 1, len(lineas)) if lineas[n].strip() == "clientes:")
    k = j + 1
    while k < len(lineas) and lineas[k].startswith("    "):
        k += 1
    lineas.insert(k, f"    {clave}: {{carpeta: {json.dumps(carpeta, ensure_ascii=False)}, perfil: {perfil}}}")
    ruta.write_text("\n".join(lineas) + "\n", encoding="utf-8")


def dar_de_alta(of: Oficina, carpeta: str, raiz: Path, conocidas: list) -> str:
    """Devuelve 'hecha', 'no' o 'error'."""
    clave = clave_para(carpeta, set(of.infra["clientes"]))
    pdfs = [p for p in (raiz / carpeta).rglob("*.pdf") if not any(x.startswith(("_", ".")) for x in p.relative_to(raiz / carpeta).parts[:-1])]
    periodos = [d.name for d in (raiz / carpeta).iterdir() if d.is_dir() and not d.name.startswith(("_", "."))]
    print(f"\n=== Alta oficial de la empresa {carpeta} ===")
    print(f"  Carpeta en Drive:  {raiz / carpeta}  ({len(periodos)} periodo(s), {len(pdfs)} PDF)")
    print(f"  Clave en AWS:      {clave}")
    print(f"  Límite de gasto:   {LIMITES['limite_diario_usd']} USD/día · {LIMITES['limite_mensual_usd']} USD/mes")
    for p in parecidas(carpeta, conocidas):
        print(f"  {AMARILLO}¡Ojo! Se parece mucho a «{p}», que ya está dada de alta. ¿Es un error de dedo?{NORMAL}")

    original = TFVARS.read_text(encoding="utf-8")
    plan = INFRA / "alta.plan"
    try:
        TFVARS.write_text(con_cliente(original, bloque(clave, carpeta)), encoding="utf-8")
        print("\n  Preparando el plan de Terraform (1-2 min)…", flush=True)
        r = subprocess.run([_terraform(), "plan", "-no-color", "-input=false", f"-out={plan.name}"], cwd=INFRA,
                           env=_entorno(), capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode != 0:
            print(f"{ROJO}  El plan falló:{NORMAL}\n" + (r.stderr or r.stdout)[-1500:])
            TFVARS.write_text(original, encoding="utf-8")
            return "error"
        c = resumen_plan(plan)
        print(f"  Se creará en AWS:  {c['crear']} recursos (almacén, fila de tareas, permisos, alarmas y presupuesto)")
        print(f"  Se cambiará:       {c['cambiar']} recursos (permisos de la oficina, presupuesto de la cuenta)")
        if c["borrar"]:
            print(f"{ROJO}  Se BORRARÍA o REEMPLAZARÍA: {', '.join(c['borrar'])}")
            print(f"  No se continúa: revisar con calma (terraform plan en la carpeta infra).{NORMAL}")
            TFVARS.write_text(original, encoding="utf-8")
            return "error"
        print("  Se borrará:        nada")
        resp = input(f"\n¿Dar de alta a {carpeta}? [s/n]: ").strip().lower()
        if resp not in ("s", "si", "sí", "y", "yes"):
            TFVARS.write_text(original, encoding="utf-8")
            print("  No se cambió nada. Sigue auditándose como provisional.")
            return "no"
        print("\n  Aplicando en AWS (2-3 min)…", flush=True)
        r = subprocess.run([_terraform(), "apply", "-no-color", "-input=false", plan.name], cwd=INFRA, env=_entorno(),
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode != 0:
            print(f"{ROJO}  Falló el apply:{NORMAL}\n" + (r.stderr or r.stdout)[-1500:])
            return "error"  # terraform.tfvars se queda con el bloque: el siguiente apply lo completa
        salida = subprocess.run([_terraform(), "output", "-json", "config_oficina"], cwd=INFRA, env=_entorno(),
                                capture_output=True, text=True, encoding="utf-8", check=True).stdout
        (AQUI / "infra.json").write_text(salida, encoding="utf-8")
        subprocess.run([sys.executable, "oficina.py", "perfil", "sincronizar"], cwd=AQUI, capture_output=True)
        perfil = (of.cfg.get("vigia", {}).get("provisional") or {}).get("perfil", "general")
        agregar_al_vigia(clave, carpeta, perfil)
        print(f"{VERDE}  Listo: {carpeta} ya tiene su propio espacio y límite. Sus periodos nuevos se auditan ahí;")
        print(f"  los que empezaron como provisionales terminan en el espacio provisional.{NORMAL}")
        return "hecha"
    finally:
        plan.unlink(missing_ok=True)


def main() -> None:
    consola_utf8()
    os.system("")  # colores ANSI en la consola de Windows
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("carpeta", nargs="?", help="carpeta de la empresa en AUDITORIA_NUBE")
    ap.add_argument("--pendientes", action="store_true", help="todas las que están como provisionales")
    a = ap.parse_args()

    candado = AQUI / "alta.lock"
    if candado.exists() and time.time() - candado.stat().st_mtime < 12 * 3600:
        print("Ya hay una ventana de alta abierta.")
        time.sleep(4)
        return
    candado.write_text(str(os.getpid()))
    try:
        of = Oficina()
        raiz = Path(os.path.expandvars(str(of.cfg["vigia"]["raiz"])))
        ruta_estado = AQUI / "vigia_estado.json"
        estado = json.loads(ruta_estado.read_text(encoding="utf-8")) if ruta_estado.exists() else {}
        registro = estado.get("_provisionales", {})
        conocidas = [c["carpeta"] for c in (of.cfg["vigia"].get("clientes") or {}).values()]
        if a.carpeta:
            empresas = [a.carpeta]
        else:
            empresas = [n for n, r in registro.items() if r.get("alta") in ("pendiente", "no")]
        empresas = [e for e in empresas if e not in conocidas]
        if not empresas:
            print("No hay empresas pendientes de alta.")
        for carpeta in empresas:
            if not (raiz / carpeta).is_dir():
                print(f"No existe {raiz / carpeta}")
                continue
            res = dar_de_alta(of, carpeta, raiz, conocidas)
            of = Oficina()  # infra.json y oficina.yaml pudieron cambiar
            conocidas = [c["carpeta"] for c in (of.cfg["vigia"].get("clientes") or {}).values()]
            # El vigía también escribe este archivo: se relee justo antes de guardar.
            estado = json.loads(ruta_estado.read_text(encoding="utf-8")) if ruta_estado.exists() else {}
            r = estado.setdefault("_provisionales", {}).setdefault(carpeta, {"lotes": []})
            r["alta"] = {"hecha": "hecha", "no": "no"}.get(res, r.get("alta", "pendiente"))
            r["preguntado"] = True
            ruta_estado.write_text(json.dumps(estado, ensure_ascii=False, indent=1), encoding="utf-8")
    finally:
        candado.unlink(missing_ok=True)
        input("\nPresiona Enter para cerrar esta ventana…")


if __name__ == "__main__":
    main()
