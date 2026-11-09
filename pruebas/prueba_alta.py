"""Alta de empresas nuevas (alta.py): clave de Terraform, nombres parecidos y bloque en tfvars.

    python -m pytest pruebas/prueba_alta.py -v
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "oficina"))

import alta  # noqa: E402

TFVARS = '''proyecto = "auditoria"

clientes = {
  empresa-b = {
    nombre             = "EMPRESA B"
    limite_mensual_usd = 20
  }
}

max_vcpus_spot = 2
'''


def test_clave_valida_para_terraform():
    assert alta.clave_para("PEDRO", set()) == "pedro"
    assert alta.clave_para("Comercializadora Ñandú, S.A. de C.V.", set()) == "comercializadora"
    assert alta.clave_para("2026 Grupo", set()) == "e2026-grupo"
    assert alta.clave_para("PEDRO", {"pedro"}) == "pedro2"


def test_nombres_parecidos_avisan_errores_de_dedo():
    existentes = ["ACME", "NORTEÑA", "SOLARIS"]
    assert alta.parecidas("SOLARISS", existentes) == ["SOLARIS"]
    assert alta.parecidas("NORTENA", existentes) == ["NORTEÑA"]
    assert alta.parecidas("PEDRO", existentes) == []


def test_bloque_se_agrega_dentro_de_clientes():
    t = alta.con_cliente(TFVARS, alta.bloque("pedro", "PEDRO"))
    assert t.index("pedro = {") < t.index("max_vcpus_spot")
    assert t.count("{") == t.count("}")
    assert '  pedro = {\n    nombre             = "PEDRO"' in t
