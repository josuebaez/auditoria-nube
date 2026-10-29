# Respaldo diario de la PC de la oficina

`respaldo.py` copia a la NAS, cada noche, todo lo que no se puede volver a
generar: el estado del Motor (bases SQLite, configuración, registro, planes,
universos y catálogos congelados), la base del panel con su historial y la
configuración de la oficina. No copia PDF, caché ni credenciales.

Las bases SQLite se copian con la API de respaldo de SQLite, así que la copia
es correcta aunque el Motor o el panel estén trabajando. Cada respaldo se
verifica (integridad de cada base y huella de cada archivo) antes de darse por
bueno, y se conservan 7 diarios, 4 semanales y 12 mensuales.

## Configurar

En `oficina.yaml` llenar `fabrica_data`, `carpeta_panel` y la sección
`respaldo` (destino en la NAS y, si se quiere aviso por WhatsApp, el webhook).
Probar sin escribir nada:

    python respaldo.py --probar

## Programarlo a las 21:30

**Windows (Programador de tareas)**, en una terminal como administrador:

    schtasks /Create /TN "Auditoria - respaldo diario" /SC DAILY /ST 21:30 ^
      /TR "\"C:\Program Files\Python312\python.exe\" \"D:\fabrica\auditoria-nube\oficina\respaldo.py\"" ^
      /RU <usuario-con-acceso-a-la-NAS> /RP *

La tarea debe correr con un usuario que tenga permiso de escritura en la
carpeta de la NAS (las rutas `\\NAS\...` no funcionan con la cuenta SYSTEM).
En la tarea, activar «Ejecutar aunque el usuario no haya iniciado sesión» y
«Ejecutar la tarea lo antes posible si se omitió una ejecución programada».

**Linux (cron)**:

    30 21 * * *  cd /ruta/auditoria-nube/oficina && /usr/bin/python3 respaldo.py >> respaldo.log 2>&1

## Revisar y restaurar

    python respaldo.py --listar
    python respaldo.py --restaurar \\NAS-UGREEN\auditoria\respaldos\respaldo_2026-10-28_2130.zip --en D:\restaurado

La restauración siempre va a una carpeta nueva y verifica cada archivo. Con el
Motor y el panel detenidos, se copian después a su lugar a mano.

Conviene probar una restauración una vez al mes: un respaldo que nunca se ha
restaurado no está comprobado.
