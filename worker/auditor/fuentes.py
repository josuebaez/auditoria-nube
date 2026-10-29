"""Fuentes extra por folio que declara el perfil (p. ej. la gobernanza espejo).

La oficina las mete al paquete en  datos/fuentes/<nombre>/*.xlsx . Aquí se
leen con los alias de columnas del perfil, se agrupan por folio (+ UUID) y se
entregan como contexto al modelo y como columnas extra de la hoja FOLIOS.
"""
from __future__ import annotations

import collections
import fnmatch
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional

from openpyxl import load_workbook


def _n(t: Any) -> str:
    t = unicodedata.normalize("NFKD", str(t or "").strip().lower())
    return " ".join("".join(c for c in t if not unicodedata.combining(c)).split())


class Fuente:
    def __init__(self, nombre: str, cfg: Dict[str, Any], carpeta: Path):
        self.nombre, self.cfg = nombre, cfg
        self.filas: List[Dict[str, str]] = []
        self.por_llave: Dict[str, Dict[str, str]] = {}
        self.archivos: List[str] = []
        if carpeta.exists():
            for p in sorted(carpeta.glob("*.xls*")):
                self.archivos.append(p.name)
                self._leer(p)
        self._agrupar()

    @property
    def hay_datos(self) -> bool:
        return bool(self.filas)

    def _leer(self, ruta: Path) -> None:
        wb = load_workbook(ruta, read_only=True, data_only=True)
        hojas = self.cfg.get("hojas") or ["*"]
        elegida = None
        for patron in hojas:
            for h in wb.sheetnames:
                if fnmatch.fnmatch(_n(h), _n(patron)) or (patron == "*"):
                    elegida = wb[h]
                    break
            if elegida is not None:
                break
        if elegida is None:
            return
        alias = {campo: {_n(a) for a in lista} for campo, lista in self.cfg.get("columnas", {}).items()}
        filas = list(elegida.iter_rows(values_only=True))
        # Encabezado: la primera fila (de las 15 primeras) donde aparezca la columna folio.
        idx_enc = next((i for i, f in enumerate(filas[:15])
                        if any(_n(c) in alias.get("folio", set()) for c in f)), None)
        if idx_enc is None:
            return
        enc = [_n(c) for c in filas[idx_enc]]
        mapa = {campo: enc.index(next(a for a in enc if a in nombres))
                for campo, nombres in alias.items() if any(a in nombres for a in enc)}
        for f in filas[idx_enc + 1:]:
            fila = {campo: ("" if f[i] is None else str(f[i]).strip()) for campo, i in mapa.items() if i < len(f)}
            if fila.get("folio") or fila.get("uuid"):
                fila["_archivo"] = ruta.name
                self.filas.append(fila)
        wb.close()

    def _agrupar(self) -> None:
        """Varias partidas por folio → una ficha; textos distintos se unen con « | »."""
        grupos: Dict[str, List[Dict[str, str]]] = collections.defaultdict(list)
        for f in self.filas:
            grupos[self._llave(f.get("folio", ""), f.get("uuid", ""))].append(f)
        for k, fs in grupos.items():
            ficha: Dict[str, str] = {}
            for campo in {c for f in fs for c in f}:
                valores = list(dict.fromkeys(f[campo] for f in fs if f.get(campo)))
                ficha[campo] = " | ".join(valores)
            self.por_llave[k] = ficha

    @staticmethod
    def _llave(folio: str, uuid: str) -> str:
        return f"{_n(folio)}#{_n(uuid)[:36]}"

    def ficha(self, folio: str, uuid: str = "") -> Optional[Dict[str, str]]:
        if not self.por_llave:
            return None
        f = self.por_llave.get(self._llave(folio, uuid))
        if f is None and folio:  # el espejo puede traer el UUID vacío o distinto formato
            cand = [v for k, v in self.por_llave.items() if k.split("#")[0] == _n(folio)]
            f = cand[0] if len(cand) == 1 else None
        return f

    def texto_contexto(self, ficha: Dict[str, str]) -> str:
        etiquetas = {"concepto_espejo": "Concepto espejo", "giro": "Giro del cliente", "caratula": "Carátula esperada",
                     "alcance": "Alcance", "terminos_omitir": "Términos a omitir", "tipo_documental": "Tipo documental",
                     "estatus": "Estatus", "supuestos": "Supuestos por validar (NO afirmarlos como hecho)",
                     "tratamiento_marca": "Tratamiento de marca/proyecto (NO en la narrativa)",
                     "concepto_real": "Concepto real (Gobernanza normal)"}
        return "\n".join(f"- {etiquetas.get(k, k)}: {v}" for k, v in ficha.items()
                         if not k.startswith("_") and k not in ("folio", "uuid") and v)


def cargar(perfil, datos: Path) -> Dict[str, Fuente]:
    return {nombre: Fuente(nombre, cfg, datos / "fuentes" / nombre)
            for nombre, cfg in (perfil.get("fuentes") or {}).items()}
