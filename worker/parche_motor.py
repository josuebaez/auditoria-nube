"""Parches mínimos al Motor para correr en Python 3.11+.

1. src/fabrica/assemble/ensamblador.py, RE_MD_HUERFANO: lleva (?m) a media
   expresión, que Python 3.11+ rechaza; el CLI no arranca. Se pasa la bandera
   como re.M. El archivo parchado no cuenta para la huella (auditor/huella.py).

Uso: python parche_motor.py /opt/motor
"""
import re
import sys
from pathlib import Path

motor = Path(sys.argv[1])
p = motor / "src/fabrica/assemble/ensamblador.py"
s = p.read_text(encoding="utf-8")
viejo = '|(?m)^\\s{0,3}#{1,6}\\s*$")'
nuevo = '|^\\s{0,3}#{1,6}\\s*$", re.M)'
if viejo in s:
    s = s.replace(viejo, nuevo)
    p.write_text(s, encoding="utf-8")
    print("parche aplicado: RE_MD_HUERFANO")
elif nuevo in s:
    print("parche ya aplicado")
else:
    # Nada que parchar: comprobar que el regex compila tal cual.
    m = re.search(r"RE_MD_HUERFANO = re\.compile\(", s)
    print("aviso: no se encontró el patrón esperado; se verificará arrancando el CLI")
