# Manual técnico

Este manual es para quien instala, actualiza o da mantenimiento al sistema.
Explica cada pieza en lenguaje sencillo y da los pasos exactos. Para el uso
diario, ver el [Manual de usuario](MANUAL_USUARIO.md).

---

## 1. La idea en una página

El sistema separa el trabajo en dos lugares:

- **La oficina** (una PC con el Motor v3) prepara los PDF, los repara y recibe
  los resultados.
- **La nube** (una cuenta de Amazon Web Services, AWS) solo audita.

En la nube **no hay un servidor encendido todo el tiempo**. Cuando llega
trabajo, se encienden las máquinas necesarias; cuando se acaba, se apagan
solas. Así, sin lotes, el costo es de unos 5 dólares al mes.

```
              ┌────────────────────────── NUBE (AWS) ──────────────────────────┐
              │                                                                 │
 OFICINA      │  Almacén de       Fila de       Vigilante       Máquinas        │
 ───────      │  archivos         tareas        (cada minuto)   temporales      │
 oficina.py ──┼─► (bucket S3) ──► (cola SQS) ──► enciende ─────► revisan los PDF │
              │                                  máquinas         │             │
              │                                                   ▼             │
              │                                  Modelo de IA ◄── segunda       │
              │                                  (Bedrock)        revisión      │
              │                                                   │             │
 NAS ◄────────┼──── Fila de resultados ◄──── Excel oficial ◄──────┘             │
              │                                                                 │
              │  Libreta de control (DynamoDB): avance, gasto y cortes          │
              │  Alarmas y presupuestos: avisan por correo                      │
              └─────────────────────────────────────────────────────────────────┘
```

---

## 2. Qué hay en cada carpeta

| Carpeta | Para qué sirve |
|---|---|
| `infra/` | La "receta" de la nube. Con un comando crea todo en AWS: almacenes, filas, máquinas, permisos, alarmas y presupuestos. Usa la herramienta **Terraform**. |
| `infra/lambda/` | El **vigilante** (despachador): un pequeño programa que corre cada minuto y decide cuántas máquinas encender. |
| `worker/` | Lo que lleva dentro cada máquina: el Motor v3 y el código de las dos revisiones y del Excel. Se empaqueta como una **imagen Docker** (una caja cerrada con todo lo necesario para correr). |
| `worker/auditor/perfiles/` | Los **catálogos de auditoría** en archivos de texto (`.yaml`). Se pueden actualizar sin reconstruir la imagen. |
| `oficina/` | Los programas de la PC de la oficina: subir, encolar, recibir resultados, monitor, ciclo automático y respaldo. |
| `pruebas/` | Una prueba completa que simula AWS en la propia PC, sin gastar. |
| `docs/` | Estos manuales. |

---

## 3. Las piezas de la nube, en palabras simples

| Pieza (nombre en AWS) | Qué es | Detalle |
|---|---|---|
| **Almacén por cliente** (S3) | Una carpeta privada en la nube, una por cliente. | Guarda los PDF, los datos de referencia del Motor y los resultados. Está cifrada, no es pública y solo acepta conexiones seguras. Los PDF se borran a los 14 días; los resultados, al año. |
| **Fila de tareas por cliente** (SQS) | Una lista de pendientes. | La oficina deja tareas; las máquinas las toman. Si una tarea falla 4 veces, pasa a una fila de **fallidas** para revisión. |
| **Fila de resultados** (SQS) | Buzón de salida. | Las máquinas avisan ahí qué terminaron; la oficina lo lee. Guarda los mensajes 14 días. |
| **Libreta de control** (DynamoDB) | Una tabla que lleva la cuenta de todo. | Qué tareas terminaron, avance de cada etapa, gasto del día y del mes, trabajos enviados a la IA y cortes de gasto. |
| **Vigilante** (Lambda + EventBridge) | Un programa que corre cada minuto. | Cuenta las tareas pendientes, enciende máquinas hasta el tope del cliente, revisa si la IA ya terminó y aplica el corte de gasto. |
| **Máquinas temporales** (AWS Batch con EC2 Spot) | Servidores que existen solo mientras hay trabajo. | Usan "Spot": capacidad sobrante de Amazon, mucho más barata, que Amazon puede reclamar. Si no hay Spot, se usan máquinas normales como respaldo. Si una máquina se pierde, su tarea vuelve a la fila y otra la retoma. |
| **Modelo de IA** (Amazon Bedrock) | El servicio de Amazon que da acceso al modelo Claude. | Se usa "por lotes": se le manda un paquete grande de PDF y responde horas después a mitad de precio. Con menos de 100 PDF se llama directo. |
| **Registro de imágenes** (ECR) | Donde se guarda la imagen Docker de las máquinas. | Conserva las 20 más recientes. |
| **Red privada** (VPC) | La red donde viven las máquinas. | No acepta ninguna conexión de entrada; las máquinas solo salen a servicios de AWS. |
| **Alarmas** (CloudWatch + SNS) | Avisos por correo. | Tareas fallidas, tareas atoradas más de 2 horas, gasto diario alto, vigilante con errores, resultados sin leer más de 1 hora. |
| **Presupuestos** (AWS Budgets) | Topes de gasto de AWS. | Uno por cliente y uno para toda la cuenta. Al 100% del cliente se bloquea su acceso a la IA. |
| **Usuario de la oficina** (IAM) | La identidad con la que la PC se conecta a AWS. | Tiene solo los permisos necesarios. |

### Separación entre clientes

Cada cliente tiene su propio almacén, su propia fila, su propio rol de
permisos y su propio presupuesto. La máquina que trabaja para un cliente
**no puede** leer ni escribir nada de otro.

---

## 4. Cómo fluye un lote (detalle)

| # | Dónde | Qué pasa | Programa |
|---|---|---|---|
| 1 | Oficina | Se sube la versión: solo los PDF nuevos (se reconocen por su contenido) y los datos de referencia del Motor (plan, universo, registro). Las credenciales y la caché **nunca** salen de la oficina. | `oficina.py subir` |
| 2 | Oficina | Se crean las tareas de la primera revisión, en grupos de PDF por proveedor. | `oficina.py encolar --capa 1` |
| 3 | Nube | El vigilante ve las tareas y enciende máquinas. | `infra/lambda/despachador.py` |
| 4 | Nube | Primera revisión: el Motor corre `cli.py auditar` sin IA. | `worker/auditor/capa1.py` |
| 5 | Oficina | Se bajan los hallazgos, se repara con el Motor y se sube la versión siguiente (solo lo que cambió). | `ciclo.py` o el asistente Hermes |
| 6 | Nube | Segunda revisión: se saca el texto de cada PDF (sin encabezados ni pies repetidos), se convierten a imagen solo las páginas con figuras, y todo se manda a la IA por lotes. | `worker/auditor/capa2.py` |
| 7 | Nube | Validación: cada hallazgo debe traer qué, dónde, contra qué y por qué, y una cita textual que se comprueba contra el PDF. Lo que no cumple va a CONTROL DE FALSOS POSITIVOS. | `capa2.recoger` |
| 8 | Nube | Se arma el Excel oficial. | `worker/auditor/consolidar.py` |
| 9 | Oficina | El Excel baja a la NAS. | `oficina.py resultados` |

Los pasos 6, 7 y 8 se encadenan solos: cuando termina la última tarea de una
etapa, la máquina deja en la fila la tarea de la siguiente.

### Dónde queda cada cosa (y por cuánto tiempo)

```
resultados/<lote>/<versión>/                     1 año
  manifiesto.json                                lista de documentos de la versión (copia)
  capa1/                                         resultados del Motor
  capa2/vigente.json                             qué intento de la segunda revisión cuenta
  capa2/<fecha_hora>/                            un intento: hallazgos, descartes, errores,
                                                 imágenes, bitácora y respuestas de la IA
  consolidado/                                   Excel oficial, Excel de revisión, bitácora…
  revision/                                      Excel de revisión llenado y sus decisiones
bedrock/…/<lote>/<versión>/<fecha_hora>/         7 días: lo que se manda a la IA (pesado,
                                                 se puede regenerar desde los PDF)
paquetes/<lote>/                                 14 días: PDF y paquetes de referencia
```

Cada vez que se encola la segunda revisión se crea un intento nuevo, con fecha
y hora. Repetirla no mezcla ni reenvía lo del intento anterior, que se
conserva. Las respuestas de la IA se copian a `capa2/<fecha_hora>/respuestas/`
para revisarlas o rehacer un Excel sin volver a pagar.

### Qué pasa entre versiones

Solo se vuelve a revisar lo que cambió, para no gastar de más. Lo demás se
resuelve así:

- **Hallazgos del Motor que no se corrigieron:** si un documento no cambió, se
  toma su resultado de la versión más reciente en que el Motor sí lo revisó
  (aunque esa versión no haya tenido Excel). Lo no corregido se mantiene; lo
  corregido desaparece. Para seguir la cadena de versiones, `oficina.py subir`
  guarda una copia del manifiesto en `resultados/<lote>/<versión>/`, que dura
  un año.
- **Imágenes:** la IA revisa las páginas que traen imagen o diagrama (hasta
  `render.max_paginas_por_pdf` por documento, a `render.dpi`; se ajustan en el
  perfil). Se compara la página completa, con la imagen, su pie y el texto.
  Si no cambió, no se vuelve a mandar y se conservan sus hallazgos visuales
  (`capa2/visuales_omitidas/`). Si cambió algo, se revisa de nuevo.
- **Copias exactas** (el mismo PDF en dos folios): la IA revisa una y el
  resultado se aplica a las dos, con la marca `revision_compartida_con`. Se
  paga una sola vez. El punto 33 (informe repetido entre folios) las sigue
  marcando, como pide el catálogo.

### Imágenes repetidas y firmas (código, sin IA)

`worker/auditor/imagenes.py`. Al preparar la segunda revisión se saca una
huella de cada imagen de cada PDF: una exacta y otra "por parecido", que
reconoce la misma foto reescalada o recomprimida. Al consolidar se comparan
contra todo el lote. Para los documentos que no cambiaron se usa su
inventario de la versión anterior. Resultados:

- **Imagen repetida** (punto 20): la misma foto en cualquier otro lugar del
  lote, incluso en el mismo documento.
- **Firma repetida** (punto 6): la misma firma dos veces en un documento.
- **Firmas encimadas** (punto 27).

No cuentan la portada, las franjas de encabezado y pie (logos) ni las imágenes
diminutas. Una imagen se considera firma si cerca tiene palabras como
"Firma", "Responsable", "Elaboró", etc. Todo se ajusta en el perfil, en la
sección `imagenes_repetidas`.

Los casos salen en el Excel oficial (con las cinco preguntas del control de
falsos positivos respondidas: la otra imagen es el dato de contraste) y en la
hoja POR REVISAR del **Excel de revisión** (`consolidado/REVISION_*.xlsx`), donde la
revisora decide si es error. Ese Excel también tiene la hoja NUEVOS, para
errores que el sistema no detectó.

### Excel de revisión: cómo se aplican las decisiones

`oficina.py revision` valida el Excel llenado contra
`consolidado/por_revisar.json` y el manifiesto de esa versión, y guarda
`resultados/<lote>/<versión>/revision/revision.json` (más una copia del Excel).
Cada dictamen y cada hallazgo de la revisora lleva la huella (sha256) del
documento. Al consolidar, `revisiones()` junta las revisiones de la cadena de
versiones (la más reciente manda) y `aplicar_revision()` las aplica:

| Caso | Mismo documento | El documento cambió |
|---|---|---|
| Imagen o firma, "No es error" | Se quita; va a CONTROL DE FALSOS POSITIVOS | Se recalcula y, si sigue, se pregunta |
| Imagen o firma, "Es error" | Se queda (marcado "Confirmado por la revisora"); no se pregunta | Se recalcula y, si sigue, se pregunta |
| Hallazgo de NUEVOS | En el Excel oficial (origen "revisora") | A POR REVISAR: "¿el error sigue?" |

### Bitácora de visualizaciones

`consolidado/BITACORA_VISUALIZACIONES.json` es la prueba de revisión visual
que pide el catálogo. Trae una entrada por documento, con sus páginas con
imagen o diagrama, `generada: true/false` y el motivo: revisada como imagen,
sin cambios desde una versión anterior, copia exacta, PDF ilegible, no
analizado por la IA o fuera del tope de `render.max_paginas_por_pdf`. Si el
tope deja páginas sin revisar, también se avisa en CONTROL DE FALSOS
POSITIVOS.

### Documentos que la IA no alcanzó a analizar

No se reintentan dentro de la misma versión (para no gastar de más). En cambio:

- Si la IA no responde por un documento, o falla un paquete completo, esos
  documentos quedan como **"No analizado por la IA"** en el Excel y el lote
  se termina igual.
- La lista queda en `resultados/<lote>/<versión>/consolidado/pendientes_ia.json`.
- Al pedir la segunda revisión de la versión siguiente (sin `--archivos todos`),
  `oficina.py encolar` suma esos documentos aunque no hayan cambiado.
- Si por alguna razón no se revisan, el aviso se arrastra: un documento
  pendiente nunca aparece como limpio.
- El detalle técnico de cada error queda en `resultados/<lote>/<versión>/capa2/errores/`.

### La huella del Motor

Cada vez que la oficina sube un paquete, calcula una **huella**: un código
único que resume exactamente qué versión del Motor y de sus catálogos tiene.
La imagen de las máquinas lleva la huella de su propio Motor. Si no coinciden,
la máquina **rechaza** la tarea. Así se evita auditar con un Motor distinto al
que generó los documentos.

> Consecuencia práctica: **cada vez que se actualiza el Motor en la oficina,
> hay que reconstruir la imagen** (sección 7).

---

## 5. Instalación desde cero

### 5.1 Lo que se necesita

- Una cuenta de AWS con permisos de administrador (solo para la instalación).
- En la PC desde donde se instala: **Terraform 1.10 o superior**, **AWS CLI v2**,
  **Docker** y **Python 3.10 o superior**.

### 5.2 Preparar la cuenta de AWS (una sola vez, en la consola web)

1. **Bedrock → Model access:** habilitar los modelos de Anthropic en la región
   que se va a usar. Puede pedir llenar un formulario de caso de uso.
2. **Bedrock → Model catalog → Claude Sonnet 5.5:** copiar el identificador del
   modelo (o del "perfil de inferencia") que acepte **trabajos por lotes**, y
   confirmar el precio por lotes. Ese identificador va en `modelo_id`.
3. **Service Quotas → Amazon Bedrock:** revisar cuántos registros acepta un
   trabajo por lotes y pedir aumento si hace falta (el pico previsto es de
   50,000 PDF).
4. Después de la sección 5.3: **Billing → Cost allocation tags → activar
   `Cliente`**. Sin esto, los presupuestos por cliente marcan 0.

### 5.3 Crear la nube

**Primero, el lugar donde Terraform guarda su estado** (una sola vez). El
estado es la "lista" de todo lo que Terraform creó. Se guarda en un almacén de
la nube privado, cifrado y con historial, no en la PC ni en OneDrive:

```bash
cd infra/estado
terraform init
terraform apply
terraform output -raw backend_hcl > ../backend.hcl
cd ..
```

**Después, la nube:**

```bash
cp terraform.tfvars.example terraform.tfvars
```

Editar `terraform.tfvars`:

| Campo | Qué poner |
|---|---|
| `region` / `bedrock_region` | Región de AWS. Por ahora, `us-east-1` para las dos. |
| `correos_operacion` | Correos que reciben todas las alertas. |
| `modelo_id` | El identificador del paso 5.2. |
| `precios_modelo` | Precios vigentes del modelo (USD por millón de tokens). |
| `clientes` | Un bloque por cliente: nombre, límite mensual y diario en USD, máximo de máquinas simultáneas, correos propios y perfil de catálogo. |
| `max_vcpus_spot` | Capacidad total. 64 = 16 máquinas de 4 procesadores. |

Después:

```bash
terraform init -backend-config=backend.hcl
terraform apply
```

Terraform muestra lo que va a crear y pide confirmar con `yes`. Mostrará el
aviso "Aún no hay imagen del trabajador": es normal hasta el paso 5.4. Al
terminar, llega un correo de AWS a cada dirección de alertas: **hay que
aceptarlo** o no llegarán avisos.

### 5.4 Construir la imagen de las máquinas

```bash
cd worker
./build_push.sh /ruta/Motor_v3.zip
cd ../infra
terraform apply
```

La imagen se etiqueta con la huella del Motor más una huella corta del código
del trabajador (`<motor>-w<trabajador>`). El script guarda la etiqueta en
`infra/imagen.auto.tfvars`, y Terraform la toma sola en cada `apply`. Las
etiquetas no se pueden reescribir: si la imagen ya existe, no se vuelve a subir.

### 5.5 Preparar la PC de la oficina

```bash
aws iam create-access-key --user-name auditoria-oficina
aws configure --profile auditoria          # pegar la llave del paso anterior
cd oficina
pip install -r requirements.txt
cd ../infra && terraform output -json config_oficina > ../oficina/infra.json
cd ../oficina && cp oficina.example.yaml oficina.yaml
```

Editar `oficina.yaml`:

| Campo | Qué poner |
|---|---|
| `motor_dir` | Carpeta del Motor v3 en esta PC. |
| `fabrica_data` | Carpeta de datos del Motor (`FABRICA_DATA`). |
| `carpeta_resultados` | Dónde se guardan los Excel (normalmente la NAS). |
| `comando_reparar` | Comando de reparación del Motor (para `ciclo.py`). |
| `respaldo` | Destino en la NAS y aviso si falla. |

Comprobar la conexión:

```bash
python monitor.py --una-vez
```

Si el Motor de la oficina corre en Python 3.11 o superior, aplicarle también
el parche: `python ../worker/parche_motor.py <carpeta-del-motor>`. No cambia
la huella.

### 5.6 Publicar el catálogo y hacer un lote piloto

```bash
python oficina.py perfil publicar --archivo ../worker/auditor/perfiles/general-2026-10-15.yaml --vigente
python ciclo.py --cliente empresa-a --lote PILOTO --pdfs D:/lotes/piloto --periodo <periodo>
```

Usar un lote pequeño y ya revisado a mano, para comparar.

---

## 6. Tareas de mantenimiento

### Agregar un cliente

1. Agregar su bloque en `infra/terraform.tfvars`.
2. `terraform apply`
3. `terraform output -json config_oficina > ../oficina/infra.json`
4. `python oficina/oficina.py perfil sincronizar` (copia los catálogos a su almacén).

### Cambiar límites de gasto o el número de máquinas

Editar el bloque del cliente en `terraform.tfvars`, `terraform apply` y volver
a generar `infra.json`.

### Actualizar el catálogo de auditoría

No requiere reconstruir nada. Guía completa en
[worker/auditor/perfiles/README.md](../worker/auditor/perfiles/README.md).

```bash
python oficina/oficina.py perfil validar  --archivo worker/auditor/perfiles/<nuevo>.yaml
python oficina/oficina.py perfil publicar --archivo worker/auditor/perfiles/<nuevo>.yaml --vigente
python oficina/oficina.py perfil listar
```

Cada lote queda amarrado al catálogo con que se encoló; un lote nunca cambia
de catálogo a media corrida.

### Actualizar el Motor o el código de las máquinas

1. Actualizar el Motor en la oficina (o el código de `worker/`).
2. `./worker/build_push.sh <Motor>`
3. `cd infra && terraform apply`

Si cambió el Motor y no se hace, las máquinas rechazarán los paquetes nuevos con
el motivo *"versión del Motor distinta"*. Si solo cambió el código de `worker/`,
las máquinas siguen con el código anterior hasta que se haga.

### Cuando AWS reclama una máquina Spot

AWS avisa unos 2 minutos antes. La máquina devuelve su tarea a la fila en ese
momento y otra la retoma; repetir una tarea es seguro (no cobra ni cuenta
doble). En el registro se ve: *"Señal de término recibida: la tarea en curso
vuelve a la cola"*.

### Quitar un corte de gasto

```bash
python oficina/oficina.py corte --cliente empresa-a --ver
python oficina/oficina.py corte --cliente empresa-a --desactivar
python oficina/oficina.py reanudar --cliente empresa-a --task-id <id>
```

### Auditar lo que se sube a Google Drive (vigía)

`oficina/vigia.py` revisa una carpeta de **Google Drive para escritorio** y audita
solo los PDF nuevos o cambiados. Cada periodo es un lote y cada tanda es una
versión (v01, v02…): primera revisión, segunda revisión y Excel, sin intervenir.

```
<raiz>/<carpeta del cliente>/GOBERNANZA_*.xlsx          (o dentro del periodo)
<raiz>/<carpeta del cliente>/<PERIODO>/<PROVEEDOR>/*.pdf
```

El plan y el universo del Motor se arman con la hoja «RELACIÓN FACTURAS» de la
Gobernanza (`oficina/gobernanza.py`): cada PDF se liga a su factura por
proveedor y folio. Antes de mandar un PDF, el vigía comprueba que ya no esté
sincronizándose, que su folio tenga ENTREGABLE y que tenga factura. Lo que no
cumple queda en `<carpeta_resultados>/<cliente>/<lote>/VIGIA_PENDIENTES.txt`.
Para gastar poco junta documentos (`min_pdfs`, `max_espera_horas`). La
configuración va en la sección `vigia` de `oficina.yaml` (ver
`oficina.example.yaml`).

```bash
python oficina/vigia.py --simular   # qué haría, sin subir nada
python oficina/vigia.py             # una pasada
```

Cuando un lote termina, los Excel se copian a Drive en
`<carpeta del cliente>/_RESULTADOS/<lote>/<VERSIÓN>/` (con `VIGIA_PENDIENTES.txt`). Las
carpetas que empiezan con «_» no se toman como periodos.
Windows avisa en la esquina de la pantalla cuando el vigía empieza a auditar,
cuando un Excel está listo y si un lote falla. `monitor.py` tiene la sección
**Vigía de Drive**: qué encontró en cada periodo, en qué etapa va y cuándo fue
su última pasada (en rojo si lleva más de una hora sin correr).

**Empresas nuevas.** Si aparece en Drive la carpeta de una empresa que no está en
`vigia.clientes`, el vigía la audita de inmediato como la empresa **provisional**
(`vigia.provisional`, cliente `nuevas` en `terraform.tfvars`, con límite bajo); sus lotes
llevan el nombre de la empresa al inicio (`PEDRO_SEP_2026`). Avisa y abre una ventana
con `alta.py --pendientes`, que prepara el alta oficial (su propio espacio y límite en
AWS), muestra el plan de Terraform y pregunta **s/n**. Si el plan borraría algo, no
deja continuar; si el nombre se parece mucho al de una empresa existente, advierte un
posible error de dedo. Con «s» aplica, actualiza `infra.json`, publica los catálogos y
agrega la empresa al vigía; los periodos que empezaron como provisionales terminan ahí y
los nuevos usan su propio espacio. Con «n» sigue como provisional; el acceso directo
**Dar de alta empresas** del escritorio vuelve a preguntar. Sin `vigia.provisional`,
las carpetas nuevas no se auditan: solo se avisa.

Programarlo cada 30 minutos en el Programador de tareas de Windows (acción:
`py`, argumentos: `vigia.py`, iniciar en: la carpeta `oficina`). Su bitácora
queda en `oficina/vigia.log`. En Drive para escritorio conviene usar el modo
**Replicar archivos** en la carpeta de auditoría, para que los PDF estén en la PC.

### Reintentar tareas fallidas

```bash
python oficina/oficina.py fallidas --cliente empresa-a
python oficina/oficina.py fallidas --cliente empresa-a --reintentar
```

---

## 7. Control de gasto

Hay tres frenos, del más rápido al más lento:

1. **Freno propio, en tiempo real.** Cada vez que la IA termina un trabajo, se
   suma su costo real en la libreta de control. Antes de mandar un lote, se
   calcula su costo estimado; si con eso se pasa del límite diario o mensual
   del cliente, la tarea queda **pausada por gasto** y se avisa por correo. El
   vigilante tampoco enciende máquinas para ese cliente.
2. **Presupuesto de AWS por cliente.** Al llegar al 100% del mes, AWS bloquea
   automáticamente el acceso del cliente a la IA.
3. **Presupuesto de toda la cuenta.** Suma de los límites de todos los clientes
   más 10%. Avisa al 50% y al 100% del gasto real, y al 90% del gasto
   proyectado.

> El cobro de la IA puede llegar sin la etiqueta del cliente, y las máquinas se
> comparten entre clientes. Por eso el freno 1 es el que realmente controla el
> gasto por cliente; el 2 es un respaldo.

### Costos fijos

Sin lotes, unos **5 dólares al mes** (alarmas, almacenamiento de la imagen,
registros). El vigilante y la libreta de control quedan dentro de la capa
gratuita de AWS. Casi todo el costo variable es la IA.

---

## 8. Monitoreo y avisos

| Herramienta | Uso |
|---|---|
| `python oficina/panel.py` | **Panel en el navegador** (http://localhost:8765, solo esta PC): gasto contra límites, costo por documento, avance de cada periodo del vigía de Drive, alertas, etapas y máquinas. Se actualiza cada 30 s; `--demo` para verlo sin AWS. |
| `python oficina/monitor.py` | Tablero en vivo en la terminal: clientes, máquinas, lotes, trabajos de IA, vigía y alertas. |
| `python oficina/monitor.py --demo` | Tablero con datos de ejemplo, sin conectarse a AWS. |
| `python oficina/oficina.py costos` | Gasto de la IA por cliente. Con `--cost-explorer`, lo facturado por AWS (cuesta 1 centavo de dólar por consulta). |
| Correos de alerta | Ver la tabla de alarmas en la sección 3. |
| Registros (logs) | En AWS CloudWatch, grupo `/aws/batch/auditoria` (máquinas) y `/aws/lambda/auditoria-despachador` (vigilante). Se guardan 30 días. El registro de cada tarea de la primera revisión también queda en el almacén, en `resultados/<lote>/<versión>/capa1/registros/`. |

---

## 9. Respaldo de la PC de la oficina

`oficina/respaldo.py` copia cada noche a la NAS lo que no se puede volver a
generar: bases de datos del Motor y del panel (copiadas de forma segura aunque
estén en uso), configuración, planes, universos y catálogos congelados. No
copia PDF, caché ni credenciales. Verifica cada respaldo y conserva 7
diarios, 4 semanales y 12 mensuales.

Cómo programarlo y cómo restaurar: [oficina/RESPALDO.md](../oficina/RESPALDO.md).
Conviene probar una restauración una vez al mes.

---

## 10. Seguridad

- **Nada es público.** Los almacenes bloquean el acceso público, están cifrados
  y solo aceptan conexiones seguras.
- **Las máquinas no aceptan conexiones de entrada.** Solo salen hacia AWS.
- **Permisos mínimos.** Cada pieza tiene solo los permisos que usa; la máquina
  de un cliente no ve nada de otro.
- **Las credenciales del Motor no salen de la oficina.** El paquete excluye
  `credenciales/`, `cache/` y sesiones.
- **Archivos que no se suben al repositorio** (están en `.gitignore`):
  `terraform.tfvars`, `imagen.auto.tfvars`, el estado de Terraform (vive en su
  almacén de la nube; ver 5.3), `oficina.yaml`, `infra.json`, la bitácora de
  resultados y la carpeta del Motor.
- **Llave de acceso de la oficina:** no se guarda en Terraform. Se crea a mano
  y se recomienda rotarla periódicamente, o mejor, usar IAM Identity Center.

---

## 11. Pruebas

Todo lo necesario para las pruebas se instala con:

```bash
pip install -r pruebas/requirements.txt
```

**Revisión automática:** en cada cambio que se sube a GitHub se corren solas
las pruebas simuladas y la validación de Terraform (pestaña *Actions* del
repositorio). Si algo falla, GitHub lo marca en rojo.

Prueba completa con el Motor real:

```bash
python pruebas/prueba_local.py --motor <carpeta-del-motor>
```

Simula AWS completo en la PC y recorre dos versiones de un lote: publicar
catálogos, subir, primera revisión con el Motor real, segunda revisión con una
IA simulada, Excel y comparativo. No gasta nada.

Prueba de reintentos (no necesita el Motor): comprueba que, si una máquina se
cae a media tarea, al reintentar no se manda ni se cobra dos veces a la IA, el
gasto no se anota doble y el avance de cada etapa no se cuenta doble (si se
contara doble, el Excel se armaría antes de que terminaran todas las tareas).

```bash
pip install -r pruebas/requirements.txt
python -m pytest pruebas/prueba_reintentos.py -v
```

Prueba de documentos no analizados (tampoco necesita el Motor): comprueba que
un documento sin respuesta de la IA nunca aparece como limpio, que un paquete
fallido no detiene el lote y que la siguiente versión lo vuelve a mandar.

```bash
python -m pytest pruebas/prueba_pendientes.py -v
```

Prueba de versiones (tampoco necesita el Motor; lo simula): recorre un lote en
tres versiones y comprueba que lo no corregido se mantiene, que una copia
exacta se paga una vez, que una foto sin cambios no se vuelve a pagar ni
pierde su hallazgo, que se detectan imágenes repetidas y firmas, y que el
Excel de revisión sale completo. Con `PRUEBA_SALIDA=<carpeta>` deja ahí los
Excel de ejemplo.

```bash
python -m pytest pruebas/prueba_versiones.py -v
```

También conviene correr, después de cambiar algo en `infra/`:

```bash
cd infra && terraform validate
```

---

## 12. Solución de problemas

| Síntoma | Causa probable | Solución |
|---|---|---|
| Tareas rechazadas por *"versión del Motor distinta"* | Se actualizó el Motor en la oficina pero no la imagen. | Sección 6, *Actualizar el Motor*. |
| *"el Motor no encontró plan.jsonl/universe.jsonl"* | El `--periodo` no coincide con la carpeta del Motor. | Revisar `meses/<periodo>/trabajo/` dentro de `fabrica_data`. |
| Tareas que no avanzan y no se encienden máquinas | El vigilante falló, o el cliente está en corte de gasto. | Ver la alarma *despachador-errores* y `oficina.py corte --ver`. |
| Máquinas "RUNNABLE" que no arrancan | No hay capacidad Spot o se llegó al tope de procesadores. | Esperar, o subir `max_vcpus_spot` / `max_vcpus_bajo_demanda`. |
| Presupuestos por cliente en 0 | La etiqueta `Cliente` no está activada en facturación. | Paso 4 de la sección 5.2. |
| No llegan correos de alerta | No se aceptó el correo de confirmación de AWS. | Reenviar la suscripción desde la consola de SNS. |
| Excel sin texto rojo | Se abrió o guardó con LibreOffice. | Volver a bajarlo y abrirlo con Excel. |

---

## 13. Pendiente de confirmar en AWS real

- El formato exacto de las respuestas de los trabajos por lotes de Bedrock para
  Claude Sonnet 5.5.
- Las cuotas de Bedrock de la cuenta y los tiempos reales de los lotes.
- El funcionamiento de los presupuestos y del corte automático (requieren
  facturación real).
- **Región:** Bedrock exige que el almacén esté en la misma región que el
  trabajo por lotes. Mientras no se confirme Claude en Querétaro
  (`mx-central-1`), todo debe ir en `us-east-1`.
- Los nombres de los campos del espejo en el Motor
  (`worker/auditor/referencias.py`, sección `CAMPOS`).
- Las equivalencias de los puntos 36 a 42 del Motor con el catálogo de la
  revisora (`equivalencias_motor` en el perfil).
- Las diferencias entre el catálogo del 15-oct y la skill (columnas H e I y
  masivos en la fila).
