# Cómo usa Hermes estas herramientas

Hermes corre en la PC de la oficina y llama a `oficina.py` con `--json`; lee
la salida y decide el siguiente paso. Solo **un** proceso debe leer la cola de
resultados a la vez (Hermes o `ciclo.py`, no los dos).

## Herramientas (comandos)

| Para qué | Comando |
|---|---|
| Subir una versión de un lote | `python oficina.py subir --cliente C --lote L --version vNN --pdfs RUTA --periodo P [--version-previa vMM] [--fuente espejo_conceptos=RUTA.xlsx] --json` |
| Auditar con la capa 1 (sin modelo) | `python oficina.py encolar --cliente C --lote L --version vNN --capa 1 --json` |
| Auditar con la capa 2 (Claude) y consolidar | `python oficina.py encolar --cliente C --lote L --version vNN --capa 2 --archivos todos --json` |
| Leer resultados y bajar archivos | `python oficina.py resultados --json` |
| Ver avance de un lote | `python oficina.py estado --cliente C --lote L --version vNN --json` |
| Ver tareas fallidas / reintentar | `python oficina.py fallidas --cliente C [--reintentar] --json` |
| Reanudar una tarea pausada por gasto | `python oficina.py reanudar --cliente C --task-id ID --json` |
| Gasto de Claude | `python oficina.py costos --json` |
| Tablero completo en JSON | `python monitor.py --json` |
| Ver perfiles (catálogos) publicados y vigentes | `python oficina.py perfil listar --json` |

`encolar` acepta `--perfil general` (versión vigente) o `--perfil general@2026-10-15`.
Hermes no publica perfiles: eso lo hace una persona después de validarlos.

## Ciclo de decisión sugerido

1. Al llegar un lote: `subir` v01 → `encolar --capa 1`.
2. Cada pocos minutos: `resultados`. Cuando `estado` diga `capa1 total == hechas`:
   - Si hay hallazgos en `<carpeta_resultados>/C/L/vNN/capa1/*.xlsx`: correr la
     reparación local del Motor (`cli.py reparar --hallazgos <xlsx>`) y
     clasificar con Claude Code los no reparables. Después `subir` vNN+1 con
     `--version-previa vNN` y `encolar --capa 1` (solo sube y audita lo que cambió).
   - Si la capa 1 está limpia o se llegó al tope de vueltas (3): `encolar --capa 2 --archivos todos`.
   Si el lote ya pasó por la capa 2 en una versión anterior, encolar la capa 2 **sin**
   `--archivos todos`: solo van los cambiados y los que la IA no alcanzó a analizar
   (`pendientes_version_previa` en la salida). Con `todos` se paga otra vez por todos.
3. La consolidación se encadena sola. Cuando llegue un resultado `tipo=consolidar,
   estado=ok`, el Excel oficial ya está en `<carpeta_resultados>/C/L/vNN/`.
4. Resultados especiales:
   - `estado=rechazada`: no se reintenta; leer `motivo` (p. ej. versión del Motor distinta).
   - `estado=pausada_por_gasto`: avisar a una persona; tras subir el límite, `reanudar`.
   - `estado=error, reintentara=true`: SQS lo reintenta solo; si llega a fallidas, avisar.

Si Hermes no está disponible, `python ciclo.py ...` hace este mismo ciclo.
