# Perfiles de auditoría: cómo se actualiza el catálogo

La auditoría tiene dos partes que se complementan:

| Parte | Qué es | Cómo se actualiza |
|---|---|---|
| **QA determinista de la skill** | Bloque 1 (forma), Bloque 2 (aritmética y cruce contra la Gobernanza) y los cruces exactos de los Bloques 3 a 5 (fechas, tipo de sociedad, otro cliente del lote, RFC, título del CFDI, etiquetas sin valor, concepto real y confidencialidad contra el espejo), sin modelo (`worker/auditor/forma.py`). La geometría de la página (texto o imagen fuera de la hoja, textos encimados, logo de otro proveedor contra los logos fuente del cliente en `<cliente>/_LOGOS` de Drive) en `worker/auditor/geometria.py`. | Se edita el código y se reconstruye la imagen. |
| **Perfil** | Lo que viene de los catálogos y skills de auditoría: puntos, reglas, exclusiones, instrucciones para Claude, fuentes extra y formato del Excel. | Se edita un `.yaml`, se valida y se publica. **No hace falta reconstruir la imagen.** |

Cada perfil tiene `id` y `version` (p. ej. `general@2026-10-15`). Al encolar un
lote se fija la versión: un lote nunca cambia de catálogo a media corrida, y
el Excel dice en la hoja INFO con qué perfil se auditó.

## Cuando llega un catálogo o skill nuevo

1. **Copiar el perfil vigente** con una versión nueva:
   `general-2026-10-15.yaml` → `general-2026-11-03.yaml` y cambiar `version`.
2. **Pasar cada cambio del catálogo al lugar que le corresponde:**

   | El cambio es… | Va en | Costo por PDF |
   |---|---|---|
   | Un patrón de texto fijo (palabra, frase, placeholder, formato) | `reglas:` (regex) | Cero |
   | Un criterio que requiere leer y juzgar | `puntos:` con `modelo: true` y una `desc` clara | Unos tokens más |
   | Algo que se ve en la página (imagen, diagrama, desborde) | `puntos:` con `modelo: true, visual: true` | Imagen solo en páginas con figuras |
   | Algo que ya NO se marca | `exclusiones:` | Cero |
   | Un punto que se retira | `puntos: {N: {retirado: true}}` | — |
   | Un dato de contraste nuevo por folio (otra gobernanza, una lista) | `fuentes:` + `requiere_fuente:` en los puntos | Lo que mida el texto agregado |
   | Cambio del formato del Excel | `formato:` / `grupos:` | — |
   | Un punto de forma o aritmética (Bloques 1 y 2) o un cruce exacto contra la Gobernanza | `worker/auditor/forma.py` (código) | Cero |
   | Un punto que se mide en la página (márgenes, encimados, logo) | `worker/auditor/geometria.py` (código) | Cero |

   Regla del catálogo: **lo determinista lo hace código**. Si un error se puede
   detectar con un patrón, va a `reglas:` aunque también se le pueda pedir al modelo.

3. **Validar** (consistencia + costo de las instrucciones):

   ```bash
   python oficina/oficina.py perfil validar --archivo worker/auditor/perfiles/general-2026-11-03.yaml
   ```

   Devuelve los problemas (columnas inexistentes, regex inválidos, puntos que
   piden una fuente no declarada) y `usd_instrucciones_por_1000_pdf_lotes`:
   cuánto cuestan las instrucciones por cada 1,000 PDF.

4. **Probar contra un lote ya auditado** (banco de pruebas): auditar con el
   perfil nuevo una versión ya revisada por la revisora y comparar.

   ```bash
   python oficina/oficina.py encolar --cliente C --lote L --version vNN --capa 2 --archivos todos \
          --perfil general@2026-11-03
   ```

   En el Excel, la hoja COMPARATIVO marca **NUEVO (catálogo)** lo que aparece
   porque el catálogo creció (no porque el documento cambió).

5. **Publicar** y marcar como vigente:

   ```bash
   python oficina/oficina.py perfil publicar --archivo worker/auditor/perfiles/general-2026-11-03.yaml --vigente
   ```

   Las versiones publicadas no se sobrescriben (`--forzar` solo si aún no se
   usó en ningún lote). Desde ese momento, `encolar --perfil general` usa la
   versión nueva; los lotes ya encolados siguen con la suya.

## Perfiles por cliente

Cada cliente usa el perfil `general` salvo que tenga uno propio. Un perfil de
cliente **hereda todo del general y solo declara lo suyo**. Plantilla:
`perfiles/clientes/cliente-ejemplo-1.yaml`.

1. Copiarla como `perfiles/clientes/cliente-<clave>-1.yaml` y ajustar `id`
   (`cliente-<clave>`), `version` y `solo_clientes: [<clave>]`.
2. Dejar solo lo distinto:
   - `puntos:` para afinar la descripción de un punto o retirarlo (`{retirado: true}`);
   - `agregar:` para **sumar** exclusiones, reglas o instrucciones a las del general
     (si se escriben `exclusiones:` o `reglas:` fuera de `agregar:`, **reemplazan** las del general);
   - `formato:` si ese cliente pide otro Excel.
3. Validar y publicar (solo se publica en el bucket de ese cliente):

   ```bash
   python oficina/oficina.py perfil validar  --archivo worker/auditor/perfiles/clientes/cliente-empresa-a-1.yaml
   python oficina/oficina.py perfil publicar --archivo worker/auditor/perfiles/clientes/cliente-empresa-a-1.yaml --vigente
   ```

4. En `infra/terraform.tfvars`, en el bloque del cliente: `perfil = "cliente-empresa-a"`,
   y `terraform apply` + regenerar `oficina/infra.json`.

Al encolar sin `--perfil`, se usa el del cliente. Orden de prioridad:
`--perfil` > `perfil` del cliente en `terraform.tfvars` > `perfil_por_omision` de
`oficina.yaml` > `general`.

**Herencia fija.** `extiende: general` (sin versión) se fija a la versión vigente
del general **al publicar**. Cuando salga un general nuevo, los perfiles de cliente
siguen con el anterior hasta que se publique una versión nueva de cada uno; así
un cambio general nunca altera a un cliente sin revisarlo. `perfil listar` muestra
qué versión usará cada cliente.

`general-con-capturas` es el mismo mecanismo aplicado a un auditor: hereda todo y
solo cambia el formato a capturas insertadas.

`general-escalamiento` (prueba) hereda de `general-con-capturas` y audita con dos
modelos. Un modelo rápido revisa todos los folios y califica su confianza en cada
hallazgo. Un modelo profundo da la segunda opinión, con lo que propuso el rápido,
solo en los folios con hallazgos de confianza no alta, con hallazgos en los
`puntos_dificiles` o en la `muestra_control`. Lo que decide el profundo reemplaza
lo del rápido en esos folios. Cada hallazgo guarda qué modelo lo decidió, y en
`resultados/<lote>/<versión>/capa2/.../escalamiento/` queda por qué subió cada folio.

## Clientes nuevos

Después de agregar un cliente en `terraform.tfvars` y correr `terraform apply`:

```bash
python oficina/oficina.py perfil sincronizar
```

Copia a los buckets que no las tengan las versiones publicadas y el puntero de
vigente. Nunca sobrescribe una versión y no copia perfiles de otros clientes
(respeta `solo_clientes`). Se puede correr las veces que sea: si todo está al
día, no hace nada. Volver a publicar un perfil idéntico tampoco reescribe nada.

## Fuentes extra (gobernanza espejo)

El perfil `general` declara la fuente `espejo_conceptos`. Se sube con el paquete:

```bash
python oficina/oficina.py subir ... --fuente espejo_conceptos="D:/gob/CONCEPTOS_ESPEJO_*.xlsx"
```

Los alias de columnas están en `fuentes.espejo_conceptos.columnas`. Si el
archivo trae otros encabezados, se agregan ahí (no hace falta tocar código).
Sin la fuente, los puntos 42 a 45 no se evalúan y se anota en CONTROL DE
FALSOS POSITIVOS.

## Catálogo del 9-nov-2026 (perfil `general@2026-11-10`)

- **Pto 46, templetes y esqueletos únicos:** `worker/auditor/moldes.py`, por código y sin modelo,
  sobre todo el lote y entre proveedores. Grupos de 3 o menos → HALLAZGOS; de 4 o más → MASIVOS.
  Pares y porcentajes en `PTO46_GRUPOS.csv`. Parámetros en `moldes:` del perfil.
- **Pto 25:** ortografía (tildes) por código en la hoja ORTOGRAFÍA (`ortografia.activo`); gramática
  (columna I) y redacción (J) por el modelo en formato corto (cita + corrección).
- **Pto 18:** el logo debe respetar sus colores; el código marca el logo del proveedor en otro color y
  el modelo recibe la miniatura del logo fuente para las variantes que el código no confirma.
- **Alcance:** los REP (tipo «Pago» en la Gobernanza) y las facturas canceladas no se auditan ni se
  mandan al modelo; su documento es el hallazgo 47 (retirarlo).
- **Pto 24:** la retención de IVA se compara cuando la Gobernanza trae la columna «IVA Retenido».
  Exento, no objeto y tasa 0 % no se distinguen mientras la Gobernanza no traiga el tipo de IVA.
- Pto 40 retirado (lo de Producción va a 28, 35, 38 o 39); pto 14 tipo «D» sin entregable no es
  hallazgo; un hallazgo va en un solo lugar (HALLAZGOS o MASIVOS); hojas RESUMEN y CIERRE DE
  HALLAZGOS; los grupos de columnas sin hallazgos no salen.

## Pendientes del catálogo del 15-oct-2026

- El catálogo y la skill no coinciden en dos cosas (resuelto según la skill, que
  dice prevalecer; confirmar): columnas H e I, y masivos dentro de la fila.
- Leyenda «imagen generada por modelo»: la regla está desactivada hasta saber si es
  hallazgo su presencia o su ausencia.
- Equivalencias de los puntos 36 a 42 del Motor (`equivalencias_motor`): solo aplican con `usar_motor: true`.
- Puntos 6, 7 (firmas) y 13 (formato justificado): el QA determinista no los evalúa.
