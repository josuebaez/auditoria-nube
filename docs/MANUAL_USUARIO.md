# Manual de usuario

Este manual es para quien opera la auditoría día a día: subir un lote, seguir su
avance y revisar el Excel de resultados. No hace falta saber de programación ni
de AWS.

---

## 1. ¿Qué hace el sistema?

Revisa los expedientes en PDF que sustentan cada factura (entregables y
complementos) y entrega un **Excel de auditoría** con lo que hay que corregir.

La revisión se hace en dos pasadas:

| Pasada | Quién revisa | Qué revisa |
|---|---|---|
| **Primera revisión** (capa 1) | El Motor, con sus reglas fijas | La forma del documento, las cuentas contra el espejo y errores conocidos. Es rápida y no cuesta casi nada. |
| **Segunda revisión** (capa 2) | Un modelo de inteligencia artificial | Lo que necesita "leer y juzgar": redacción, coherencia con el concepto de la factura, imágenes y diagramas. |

Las dos pasadas se hacen **en la nube** (en servidores de Amazon). La
computadora de la oficina solo envía los PDF y recibe los resultados, así que
no se queda trabada mientras se audita.

### Cómo viaja un lote

```
 OFICINA                              NUBE
 ───────                              ────
 1. Se suben los PDF del lote  ───►   2. Primera revisión
                                          │
 3. Se reciben los hallazgos   ◄───────────┘
    y se reparan en la oficina
    con el Motor
                                │
 4. Se sube la versión corregida ───► 5. Primera revisión otra vez
    (solo los PDF que cambiaron)         (hasta que salga limpio)
                                          │
                                      6. Segunda revisión (IA)
                                      7. Se arma el Excel oficial
 8. El Excel llega a la NAS    ◄───────────┘
```

Cada vez que se corrige y se vuelve a subir, se crea una **versión** nueva del
lote (v01, v02, v03…). Solo se vuelven a revisar los PDF que cambiaron.

---

## 2. Palabras que vas a ver

| Palabra | Qué significa |
|---|---|
| **Cliente** | La empresa para la que se audita (por ejemplo, `empresa-a`). Cada cliente tiene su propio espacio separado en la nube. |
| **Lote** | Un grupo de PDF que se audita junto (por ejemplo, `S4`). |
| **Versión** | Cada vuelta de corrección de un lote: `v01`, `v02`… |
| **Periodo** | El mes de trabajo del Motor al que pertenece el lote. |
| **Hallazgo** | Algo que hay que corregir en un PDF. |
| **Masivo** | Un mismo error que se repite en 4 o más archivos del mismo proveedor. |
| **Falso positivo** | Algo que parecía error pero no lo es. El sistema lo descarta y deja constancia de por qué. |
| **Perfil** | La versión del catálogo de auditoría que se usó (por ejemplo, `general@2026-10-15`). |
| **Gobernanza espejo** | El Excel `CONCEPTOS_ESPEJO_*.xlsx` con lo que debe decir cada folio. Si se sube, se revisan más puntos. |
| **Corte de gasto** | Freno automático: si un cliente llega a su límite de gasto del día o del mes, la nube deja de trabajar para él hasta que alguien lo autorice. |

---

## 3. Antes de empezar

Quien instaló el sistema ya dejó lista la computadora de la oficina. Solo
necesitas abrir una terminal (la ventana de comandos) en la carpeta
`auditoria-nube/oficina` y comprobar que hay conexión:

```
python monitor.py --una-vez
```

Si aparece un tablero con los clientes, todo está bien. Si sale un error, avisa
a soporte técnico.

> **Asistente automático (Hermes).** En la oficina puede estar trabajando un
> asistente que hace estos pasos solo. Si está encendido, **no** uses el
> comando `resultados` a mano al mismo tiempo, porque los dos se quitarían los
> resultados entre sí.

---

## 4. Auditar un lote

### Opción fácil: un solo comando

Hace todo el ciclo solo: sube, revisa, repara, vuelve a subir, pasa a la
segunda revisión y baja el Excel.

```
python ciclo.py --cliente empresa-a --lote S4 --pdfs D:/lotes/S4 --periodo 2026-09-empresa-a
```

Cambia `empresa-a`, `S4`, la carpeta y el periodo por los de tu lote. Puede tardar;
deja la ventana abierta hasta que termine.

### Opción paso a paso

Úsala si quieres revisar cada etapa antes de seguir.

**Paso 1. Subir los PDF**

```
python oficina.py subir --cliente empresa-a --lote S4 --version v01 --pdfs D:/lotes/S4 --periodo 2026-09-empresa-a
```

Si tienes la gobernanza espejo, agrégala al final:

```
--fuente espejo_conceptos="D:/gob/CONCEPTOS_ESPEJO_S4.xlsx"
```

**Paso 2. Pedir la primera revisión**

```
python oficina.py encolar --cliente empresa-a --lote S4 --version v01 --capa 1
```

**Paso 3. Esperar y bajar los resultados**

```
python oficina.py resultados --esperar --minutos 20
```

Los archivos llegan a la carpeta de resultados (normalmente en la NAS), dentro
de `cliente/lote/versión/`.

**Paso 4. Corregir y volver a subir (si hubo hallazgos)**

Repara con el Motor como siempre. Después sube la versión siguiente indicando
cuál fue la anterior, para que solo se revise lo que cambió:

```
python oficina.py subir --cliente empresa-a --lote S4 --version v02 --version-previa v01 --pdfs D:/lotes/S4 --periodo 2026-09-empresa-a
python oficina.py encolar --cliente empresa-a --lote S4 --version v02 --capa 1
```

Se recomienda un máximo de 3 vueltas.

**Paso 5. Pedir la segunda revisión (IA)**

Cuando la primera revisión salga limpia, o después de 3 vueltas:

```
python oficina.py encolar --cliente empresa-a --lote S4 --version v02 --capa 2 --archivos todos
```

El Excel oficial se arma solo al terminar. Bájalo con:

```
python oficina.py resultados --esperar --minutos 30
```

---

## 5. Seguir el avance

```
python monitor.py
```

Abre un tablero que se actualiza cada 30 segundos y muestra:

- **Clientes:** tareas pendientes, en proceso y fallidas; cuánto se ha gastado
  hoy y en el mes contra el límite.
- **Máquinas:** cuántos servidores están encendidos y cuánto llevan costando.
- **Lotes en curso:** qué tan avanzada va cada etapa.
- **Alertas:** cualquier cosa que necesite atención.

Para salir: `Ctrl + C`.

Para ver un solo lote:

```
python oficina.py estado --cliente empresa-a --lote S4 --version v02
```

---

## 6. Cómo leer el Excel de auditoría

| Hoja | Qué contiene |
|---|---|
| **HALLAZGOS** | Una fila por archivo con algo que corregir. Las primeras columnas identifican el archivo (cliente inicial, cliente final, folio, nombre). Después vienen los grupos **Visuales, Cruce de información, Aritmética, Redacción y Otros**, cada uno con *detalle*, *acción correctiva* e *imagen*. |
| **IMÁGENES** | Problemas con fotografías o imágenes (punto 20). No se repiten en HALLAZGOS. |
| **MASIVOS** | Errores que se repiten en 4 o más archivos de un mismo proveedor. Conviene corregirlos de una sola vez. |
| **FOLIOS** | Todos los folios del lote, si son de bienes, servicios o mixtos, y cuántos hallazgos tiene cada uno. |
| **CONTROL DE FALSOS POSITIVOS** | Lo que se descartó y por qué. Sirve para confirmar que no se omitió nada. Aquí también aparecen los documentos que la IA **no alcanzó a analizar** (ver sección 7). |
| **COMPARATIVO** | Desde la versión 2: qué se **corrigió**, qué **persiste**, qué es **nuevo** y qué cambió de lugar. Si dice **NUEVO (catálogo)**, el hallazgo aparece porque se actualizó el catálogo, no porque el documento empeoró. |
| **INFO** | Con qué catálogo y versión se auditó. |

### Excel de revisión (para la revisora)

Junto al Excel oficial llega `REVISION_<CLIENTE>_<LOTE>_<VERSIÓN>.xlsx`. Es
editable y no modifica el oficial. Solo se editan las celdas amarillas.

| Hoja | Para qué |
|---|---|
| **INSTRUCCIONES** | Cómo llenarlo. |
| **POR REVISAR** | Casos que el sistema no puede decidir solo: imágenes repetidas, firmas repetidas dentro de un documento y firmas encimadas. Muestra las dos imágenes lado a lado. En **DICTAMEN** se elige *Es error* o *No es error*. |
| **NUEVOS** | Para anotar errores que el sistema no detectó: se elige el archivo y el punto del catálogo en listas, y se escribe la página, qué está mal y qué corregir. El folio se llena solo. |

**Subir el Excel ya llenado.** Cuando la revisora termina, quien opera el
sistema lo sube:

```
python oficina.py revision --cliente empresa-a --lote S4 --version v02 --archivo "D:/revision/REVISION_ASES_MATERIAL_S4_V02.xlsx"
```

- Primero se revisa que esté bien llenado. Si una fila tiene un problema (por
  ejemplo, en NUEVOS falta "qué está mal"), dice cuál y **no sube nada**.
- Las decisiones se aplican en la siguiente versión. Para aplicarlas ya en la
  misma versión, se agrega `--reconsolidar` y llega un Excel nuevo.
- **Es error**: sigue como hallazgo y ya no se vuelve a preguntar. **No es
  error**: se quita y queda anotado en CONTROL DE FALSOS POSITIVOS. Los de
  **NUEVOS** aparecen en el Excel oficial como hallazgos.
- Cada decisión vale mientras el documento no cambie. Si cambia, el sistema
  vuelve a preguntar (por ejemplo: "¿el error sigue?").
- Lo que se deje sin dictamen se vuelve a preguntar en la siguiente versión.

**Cómo se revisan las imágenes repetidas:** se compara cada imagen contra
todas las del lote (cualquier proveedor, folio o documento, incluso dentro del
mismo documento) y se reconoce aunque esté en otro tamaño. No cuentan la
portada ni los logos del encabezado o pie. La misma firma en distintos
documentos es normal y no se marca; sí se marca si se repite dentro de un
mismo documento o si dos firmas se enciman.

**Colores:**

- **Fila azul claro:** el archivo tiene al menos un error masivo.
- **Texto rojo con `[MASIVO]`:** ese detalle es un error masivo.

> **Importante:** abre el Excel con Microsoft Excel. LibreOffice borra el texto
> en rojo.

---

## 7. Cuando algo sale mal

| Lo que ves | Qué significa | Qué hacer |
|---|---|---|
| **rechazada** | La tarea no se puede hacer tal como está. El motivo viene en el mensaje. | Lee el motivo. Lo más común: *"versión del Motor distinta"*, que significa que el Motor de la oficina y el de la nube no son iguales. Avisa a soporte técnico. |
| **pausada_por_gasto** | El cliente llegó a su límite de gasto. | Avisa al responsable. Cuando autorice, reanuda la tarea con `python oficina.py reanudar --cliente empresa-a --task-id <id>`. |
| **error** con *"se reintentará"* | Falló algo pasajero. | Nada; el sistema lo vuelve a intentar solo. |
| En el Excel: **"No analizado por la IA"** | La IA no alcanzó a revisar ese documento (estaba saturada, tardó demasiado o su respuesta llegó incompleta). | Nada. Al pedir la segunda revisión de la siguiente versión, ese documento se incluye solo, aunque no se haya modificado. Mientras no se revise, sigue apareciendo como pendiente; nunca aparece como limpio. |
| Tareas en **fallidas** | Se intentó varias veces y no funcionó. | Revisa con `python oficina.py fallidas --cliente empresa-a`. Si ya se resolvió la causa, agrega `--reintentar`. |
| Correo de **alerta** de AWS | Algo necesita atención (gasto, tareas atoradas, resultados sin leer). | Abre el monitor y revisa la sección de alertas. |
| Correo de *"resultados esperando más de 1 hora"* | La computadora de la oficina o el asistente no están recogiendo resultados. | Verifica que la PC esté encendida y corre `python oficina.py resultados`. |

---

## 8. Gasto

- El costo casi completo es el de la **segunda revisión** (la IA). La primera
  revisión y los servidores cuestan poco.
- Cuando no hay lotes, la nube cuesta alrededor de **5 dólares al mes**.
- Cada cliente tiene un **límite diario y mensual**. Antes de mandar un lote a
  la IA, el sistema calcula cuánto costará; si se pasa del límite, se detiene
  y avisa por correo.
- Para ver lo gastado:

```
python oficina.py costos
```

---

## 9. Respaldo

Cada noche a las 21:30 se copia a la NAS todo lo que no se puede volver a
generar (la información del Motor y del panel). Se guardan 7 respaldos
diarios, 4 semanales y 12 mensuales. No tienes que hacer nada; si un respaldo
falla, llega un aviso.

---

## 10. Preguntas frecuentes

**¿Puedo volver a subir el mismo lote?**
Sí. Los PDF que ya estaban no se vuelven a subir; el sistema los reconoce por
su contenido.

**¿Por qué un hallazgo nuevo aparece en un archivo que no cambió?**
Revisa la hoja COMPARATIVO. Si dice *NUEVO (catálogo)*, es porque se actualizó
el catálogo de auditoría.

**¿La IA puede inventar errores?**
Cada hallazgo debe traer una cita textual del documento, y el sistema
comprueba que esa cita exista en el PDF. Si no existe, el hallazgo se descarta
y queda anotado en CONTROL DE FALSOS POSITIVOS.

**Si un error no se corrigió, ¿sigue apareciendo en la versión siguiente?**
Sí. Aunque el documento no se vuelva a revisar (porque no cambió), sus
hallazgos se mantienen hasta que se corrijan. En los documentos que sí
cambiaron pueden aparecer hallazgos nuevos.

**¿Las imágenes se revisan en cada versión?**
Se revisan la primera vez. Si la página con la imagen no cambia (ni la imagen,
ni su pie, ni el texto de esa página), no se vuelve a pagar y sus hallazgos se
mantienen. Si cambia algo, se revisa de nuevo.

**¿Qué pasa si el mismo PDF está en dos folios?**
La IA lo revisa una sola vez y el resultado aparece en los dos folios. Además,
el catálogo lo marca en el punto 33 (informe repetido entre folios).

**¿Por qué la IA no vuelve a intentar sola un documento que no alcanzó a analizar?**
Para no gastar de más. Queda anotado en el Excel y se revisa en la siguiente
versión; así solo se paga una vez más por ese documento.

**¿Pido la segunda revisión con `--archivos todos` o sin esa opción?**
La primera vez que un lote pasa por la segunda revisión, con `todos`. Si el
mismo lote vuelve a pasar en una versión posterior, **sin** esa opción: así
solo se revisan (y se pagan) los documentos que cambiaron y los que quedaron
pendientes. Con `todos` se vuelve a pagar por todos.

**¿Qué pasa si se apaga la computadora de la oficina?**
La nube sigue trabajando. Los resultados esperan hasta 14 días a que la
oficina los recoja.

**¿Los datos de un cliente se pueden mezclar con los de otro?**
No. Cada cliente tiene su propio espacio, su propia fila de tareas y sus
propios permisos.
