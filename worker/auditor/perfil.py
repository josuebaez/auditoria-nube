"""Perfiles de auditoría: el catálogo, las reglas y el formato, versionados.

La auditoría interna del Motor (capa 1) no cambia. Lo que crece con cada
catálogo o skill nuevo vive en un PERFIL:

  · puntos del catálogo (nombre, columna, descripción, si los lee el modelo,
    si son visuales, si requieren una fuente extra como la gobernanza espejo)
  · reglas deterministas (regex) que se aplican sin modelo
  · exclusiones vigentes de la revisora (lo que ya NO se marca)
  · instrucciones extra para el modelo
  · formato del Excel (capturas insertadas o referencia de página, masivos
    en la fila o fuera de ella, grupos de columnas)
  · fuentes extra por folio (p. ej. CONCEPTOS_ESPEJO_*.xlsx) y cómo leerlas

Un perfil se identifica como  <id>@<version>  (p. ej. general@2026-10-15) y
puede extender a otro (`extiende: general@2026-10-15`). La oficina los publica
en S3 (perfiles/<id>/<version>/perfil.yaml) y fija la versión al encolar, así
un lote nunca cambia de catálogo a media corrida. Los perfiles de esta carpeta
se empaquetan en la imagen como respaldo.
"""
from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

CARPETA = Path(__file__).parent / "perfiles"
_ACTIVO: Optional["Perfil"] = None
_CACHE: Dict[str, Dict[str, Any]] = {}

PLANTILLA_SISTEMA = """Eres auditor de materialidad fiscal en México (art. 69-B del CFF). Revisas los
archivos PDF de UN folio del expediente (ENTREGABLE y/o complementos) que sustentan un CFDI:
pueden venir uno o varios, cada uno empieza con «ARCHIVO:». Revisa cada archivo por separado;
los demás del mismo folio te sirven de contexto.
Catálogo aplicado: {id}@{version}.

El código ya revisó la forma (Bloque 1), la aritmética contra el espejo (Bloque 2)
y los patrones de texto fijos. Tú revisas SOLO estos puntos:

{puntos}

Puntos visuales ({visuales}): revísalos únicamente en las páginas que vienen como
imagen. Si no hay imágenes, no los reportes.
{fuentes}
NO SE MARCAN como hallazgo (ajustes vigentes):
{exclusiones}
"""

# Segunda llamada por documento, solo con texto: lo que la auditora encuentra leyendo frase por frase
# y que se pierde cuando el modelo revisa todos los puntos a la vez con imágenes.
PLANTILLA_LECTURA = """Eres corrector de estilo y auditor de materialidad fiscal en México (art. 69-B del
CFF). Recibes el texto de UN archivo PDF del expediente que sustenta un CFDI. Otra revisión ya cubre
el diseño, las imágenes, los datos contra el CFDI y la personalización; tú haces SOLO la lectura fina.
Catálogo aplicado: {id}@{version}.

Lee el documento completo, página por página y frase por frase, sin saltarte ninguna, y revisa
SOLO estos puntos:

{puntos}

{guia}
Reporta CADA caso por separado (una frase, un hallazgo), aunque haya varios en la misma página o el
mismo defecto se repita en otra. Un error evidente no se excusa con «ante la duda».

NO SE MARCAN como hallazgo (ajustes vigentes):
{exclusiones}
"""

PLANTILLA_RESPUESTA = """
CONTROL DE FALSOS POSITIVOS. Un hallazgo solo existe si respondes las cinco
preguntas con evidencia: qué detectaste (punto del catálogo), en qué archivo, en
qué página, contra qué dato lo comparas (espejo/gobernanza del folio, otra página,
CFDI) y por qué incumple. Si falta una, va a "descartados", no a "hallazgos".

Reglas de redacción:
- "archivo": el nombre exacto que viene en «ARCHIVO:» del documento donde está el defecto.
- "cita": copia LITERAL del texto de ESE archivo (máx. 200 caracteres). Se verifica
  automáticamente contra su texto; una cita inventada o de otro archivo se descarta.
- "pagina": número entero, o "documento" si el defecto es transversal.
- "accion": verbo imperativo + qué + dónde + el cambio puntual (de «X» a «Y» o qué
  agregar). Prohibido «revisar», «corregir redacción» o «ajustar» sin decir cómo.
- Pto 20: la acción describe en lenguaje propio qué debe mostrar la imagen correcta,
  SIN copiar el término literal del CFDI.
- "defecto": etiqueta corta y estable del tipo de defecto (máx. 8 palabras), igual
  para el mismo defecto en otros archivos (agrupa masivos).
- "descartados": solo candidatos concretos que estuviste a punto de marcar (máx. 8 por
  archivo), con "motivo" en una frase de máx. 20 palabras. No listes puntos que no aplican.
{instrucciones}
Responde SOLO con un objeto JSON, sin texto antes ni después (todos los archivos del
folio en el mismo objeto; el criterio de materialidad es el del CFDI):
{{"criterio_materialidad": "BIENES" | "SERVICIOS" | "MIXTO",
  "hallazgos": [{{"archivo": "...", "punto": 26, "pagina": 3, "defecto": "...", "cita": "...",
    "detectado": "...", "contraste": "...", "porque": "...", "accion": "..."}}],
  "descartados": [{{"archivo": "...", "punto": 37, "candidato": "...", "motivo": "..."}}]}}
"""
PLANTILLA_SISTEMA += PLANTILLA_RESPUESTA
PLANTILLA_LECTURA += PLANTILLA_RESPUESTA


def _fusionar(base: Dict[str, Any], extra: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _fusionar(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _leer_local(ref: str) -> Optional[Dict[str, Any]]:
    pid, _, ver = ref.partition("@")
    for p in sorted(CARPETA.rglob("*.yaml")):
        d = yaml.safe_load(p.read_text(encoding="utf-8"))
        if d.get("id") == pid and (not ver or str(d.get("version")) == ver):
            return d
    return None


@dataclass
class Perfil:
    datos: Dict[str, Any]
    puntos: Dict[int, Dict[str, Any]] = field(init=False)

    def __post_init__(self) -> None:
        self.puntos = {int(k): dict(v or {}) for k, v in self.datos.get("puntos", {}).items()
                       if v is not None and not (v or {}).get("retirado")}

    # ------------------------------------------------------------ atributos
    @property
    def ref(self) -> str:
        return f"{self.datos['id']}@{self.datos['version']}"

    @property
    def grupos(self) -> Dict[str, str]:
        """Grupos de columnas de HALLAZGOS por letra, en orden (un perfil hijo puede agregar uno)."""
        return dict(sorted((self.datos.get("grupos") or {}).items()))

    @property
    def puntos_modelo(self) -> List[int]:
        return sorted(k for k, v in self.puntos.items() if v.get("modelo"))

    @property
    def puntos_visuales(self) -> List[int]:
        return sorted(k for k, v in self.puntos.items() if v.get("visual"))

    def puntos_que_requieren(self, fuente: str) -> List[int]:
        return sorted(k for k, v in self.puntos.items() if v.get("requiere_fuente") == fuente)

    def get(self, clave: str, defecto: Any = None) -> Any:
        return self.datos.get(clave, defecto)

    def formato(self, clave: str, defecto: Any = None) -> Any:
        return (self.datos.get("formato") or {}).get(clave, defecto)

    @property
    def equivalencias_motor(self) -> Dict[int, int]:
        return {int(k): int(v) for k, v in (self.datos.get("equivalencias_motor") or {}).items()}

    @property
    def omitir_capa1(self) -> set:
        return {int(x) for x in self.datos.get("omitir_capa1", [])}

    @property
    def reglas(self) -> List[Dict[str, Any]]:
        out = []
        for r in self.datos.get("reglas", []) or []:
            if r.get("activa", True) and int(r.get("punto", 0)) in self.puntos:
                out.append({**r, "_re": re.compile(r["patron"], re.I if r.get("ignorar_mayusculas", True) else 0)})
        return out

    def columna(self, punto: int) -> str:
        return self.puntos.get(punto, {}).get("col", "K")

    def nombre(self, punto: int) -> str:
        return self.puntos.get(punto, {}).get("nombre", f"Punto {punto}")

    @property
    def lectura_fina(self) -> Dict[str, Any]:
        """Segunda llamada por documento, solo texto (`lectura_fina: {activo, puntos, quitar_de_principal,
        guia, max_tokens_salida}`). Vacío si el perfil no la activa."""
        lf = self.datos.get("lectura_fina") or {}
        return lf if lf.get("activo") else {}

    # -------------------------------------------------------------- prompt
    def sistema(self, pasada: str = "principal") -> str:
        lf = self.lectura_fina
        if pasada == "lectura":
            puntos = [k for k in self.puntos_modelo if k in {int(x) for x in lf.get("puntos", [])}]
        else:
            fuera = {int(x) for x in lf.get("quitar_de_principal", [])}
            puntos = [k for k in self.puntos_modelo if k not in fuera]
        lineas = []
        for k in puntos:
            p = self.puntos[k]
            marca = " (visual)" if p.get("visual") else ""
            if p.get("requiere_fuente"):
                marca += f" (solo si hay {p['requiere_fuente']})"
            desc = " ".join(str(p.get("desc", "")).split())
            lineas.append(f"  {k}. {p['nombre']}{marca}" + (f" — {desc}" if desc else ""))
        fuentes = ""
        for nombre, f in (self.datos.get("fuentes") or {}).items():
            if f.get("instrucciones"):
                fuentes += f"\nFUENTE «{nombre}»:\n{f['instrucciones'].strip()}\n"
        excl = "\n".join(f"{i}. {x}" for i, x in enumerate(self.datos.get("exclusiones", []), start=1))
        extra = (self.datos.get("instrucciones") or "").strip()
        if pasada == "lectura":
            return PLANTILLA_LECTURA.format(
                id=self.datos["id"], version=self.datos["version"], puntos="\n".join(lineas),
                guia=(str(lf.get("guia") or "").strip() + "\n") if lf.get("guia") else "",
                exclusiones=excl or "(ninguna)", instrucciones=("\n" + extra + "\n") if extra else "")
        texto = PLANTILLA_SISTEMA.format(
            id=self.datos["id"], version=self.datos["version"], puntos="\n".join(lineas),
            visuales=", ".join(str(x) for x in self.puntos_visuales) or "ninguno",
            fuentes=fuentes, exclusiones=excl or "(ninguna)",
            instrucciones=("\n" + extra + "\n") if extra else "")
        if (self.datos.get("escalamiento") or {}).get("activo"):  # el ruteo lee la confianza de cada hallazgo
            texto = texto.replace('"accion": "..."}', '"accion": "...", "confianza": "alta"}')
        return texto

    # ------------------------------------------------------------ validar
    def problemas(self) -> List[str]:
        """Revisión de consistencia antes de publicar."""
        p = []
        for k in ("id", "version", "grupos", "puntos"):
            if not self.datos.get(k):
                p.append(f"falta «{k}»")
        letras = set(self.grupos)
        for n, v in self.puntos.items():
            if "nombre" not in v:
                p.append(f"pto {n}: sin nombre")
            if v.get("col", "K") not in letras:
                p.append(f"pto {n}: columna {v.get('col')} no está en grupos")
            if v.get("requiere_fuente") and v["requiere_fuente"] not in (self.datos.get("fuentes") or {}):
                p.append(f"pto {n}: requiere la fuente {v['requiere_fuente']}, que el perfil no define")
        for r in self.datos.get("reglas", []) or []:
            try:
                re.compile(r["patron"])
            except Exception as e:  # noqa: BLE001
                p.append(f"regla del pto {r.get('punto')}: regex inválido ({e})")
            if str(r.get("punto")) not in {str(k) for k in self.datos.get("puntos", {})}:
                p.append(f"regla con punto {r.get('punto')} que no está en el catálogo")
        for x in self.lectura_fina.get("puntos", []):
            if int(x) not in self.puntos_modelo:
                p.append(f"lectura_fina: el pto {x} no es de lectura con modelo")
        for k in (self.datos.get("agregar") or {}):
            if k not in AGREGABLES:
                p.append(f"agregar.{k} no se admite (solo {', '.join(AGREGABLES)})")
        if self.formato("imagenes", "referencia") not in ("insertar", "referencia"):
            p.append("formato.imagenes debe ser «insertar» o «referencia»")
        return p


AGREGABLES = ("exclusiones", "reglas", "instrucciones")


def resolver(datos: Dict[str, Any], buscar) -> Dict[str, Any]:
    """Aplica `extiende` recursivamente. `buscar(ref)` devuelve el dict del padre.

    Reglas de herencia:
      · diccionarios (puntos, formato, fuentes, render…) se fusionan llave por llave;
      · listas y textos del hijo REEMPLAZAN a los del padre;
      · `agregar:` SUMA al padre sin reemplazarlo:
            agregar:
              exclusiones: ["…"]        # se agregan a las del padre
              reglas: [{punto: 41, …}]  # se agregan a las del padre
              instrucciones: "…"        # se agrega al final del texto del padre
    """
    # Llaves como texto (las del YAML son números; las del JSON publicado, texto) para fusionar bien.
    datos = json.loads(json.dumps(datos, ensure_ascii=False))
    padre_ref = datos.get("extiende")
    agregar = datos.get("agregar") or {}
    base: Dict[str, Any] = {}
    if padre_ref:
        padre = buscar(padre_ref)
        if padre is None:
            raise ValueError(f"no encontré el perfil base {padre_ref}")
        base = resolver(padre, buscar)
    hijo = {k: v for k, v in datos.items() if k not in ("extiende", "agregar")}
    out = _fusionar(base, hijo) if base else copy.deepcopy(hijo)
    if padre_ref:
        out["hereda_de"] = padre_ref
    for clave in AGREGABLES:
        extra = agregar.get(clave)
        if not extra:
            continue
        if clave == "instrucciones":
            out[clave] = ((out.get(clave) or "").rstrip() + "\n" + str(extra).strip()).strip()
        else:
            out[clave] = list(out.get(clave) or []) + list(extra)
    return out


def cargar(ref: str, nube=None) -> Perfil:
    """Primero S3 (lo que publicó la oficina), luego los perfiles de la imagen."""
    if ref in _CACHE:
        return Perfil(_CACHE[ref])

    def buscar(r: str) -> Optional[Dict[str, Any]]:
        pid, _, ver = r.partition("@")
        if nube is not None and ver:
            try:
                return nube.leer_json(f"perfiles/{pid}/{ver}/perfil.json")
            except Exception:  # noqa: BLE001
                pass
        return _leer_local(r)

    base = buscar(ref)
    if base is None:
        raise ValueError(f"perfil {ref} no publicado ni incluido en la imagen")
    datos = resolver(base, buscar)
    _CACHE[ref] = datos
    return Perfil(datos)


def activar(p: Perfil) -> None:
    global _ACTIVO
    _ACTIVO = p


def P() -> Perfil:
    """Perfil de la tarea en curso (lo fija main.procesar)."""
    global _ACTIVO
    if _ACTIVO is None:
        _ACTIVO = cargar(POR_OMISION)
    return _ACTIVO


POR_OMISION = "general@2026-10-15"
