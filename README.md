# Auditoría en la nube

Sistema para auditar en la nube de Amazon (AWS) los expedientes en PDF que
sustentan cada factura (entregables y complementos), y entregar un Excel de
auditoría listo para corregir.

- **La oficina** prepara los PDF con el Motor v3, los repara y recibe los
  resultados.
- **La nube** solo audita. Enciende las máquinas que hacen falta cuando llega
  un lote y las apaga solas al terminar. Sin lotes cuesta unos 5 dólares al mes.

## Cómo audita

Se audita solo con los criterios de la skill de auditoría (catálogo general y
control de falsos positivos). El Motor ya no participa: sus reglas son las de
fabricar los documentos y daban falsos positivos (se puede volver a activar con
`usar_motor: true` en el perfil y `motor: true` en el vigía).

1. **Revisión determinista:** código propio revisa lo que la skill pide sin
   modelo: forma (Bloque 1), cuentas y tratamiento de IVA contra la Gobernanza
   (Bloque 2) y los patrones fijos del catálogo. Es gratuita.
2. **Revisión con Claude:** un modelo de inteligencia artificial (Claude, en
   Amazon Bedrock) lee cada folio completo y revisa lo que necesita criterio:
   redacción, coherencia con el concepto, imágenes y diagramas. Cada hallazgo
   debe traer una cita textual que se comprueba contra el PDF; lo que no se
   puede comprobar se descarta.
3. **Corrección:** se reparan los hallazgos y se sube una versión nueva. Solo se
   vuelve a revisar lo que cambió.
4. **Excel oficial:** hallazgos, imágenes, errores masivos, folios, falsos
   positivos y comparativo entre versiones. Llega solo a la NAS.

## Manuales

| Documento | Para quién |
|---|---|
| [Manual de usuario](docs/MANUAL_USUARIO.md) | Quien opera la auditoría: subir lotes, seguir el avance y leer el Excel. |
| [Manual técnico](docs/MANUAL_TECNICO.md) | Quien instala y mantiene el sistema: piezas de la nube, instalación, actualizaciones, gasto, seguridad y solución de problemas. |
| [Catálogos de auditoría](worker/auditor/perfiles/README.md) | Cómo actualizar el catálogo sin tocar el código. |
| [Respaldo](oficina/RESPALDO.md) | Respaldo nocturno de la PC de la oficina a la NAS. |

## Contenido del repositorio

```
infra/      Receta de la nube (Terraform): almacenes, filas de tareas, máquinas,
            vigilante, permisos, presupuestos con freno automático y alarmas.
worker/     Lo que lleva cada máquina: Motor v3, primera y segunda revisión,
            y armado del Excel.
oficina/    Programas de la PC de la oficina: subir, encolar, recibir
            resultados, monitor, ciclo automático y respaldo.
pruebas/    Prueba completa que simula AWS en la PC, sin gastar.
docs/       Manuales.
```

## Inicio rápido

Con el sistema ya instalado (ver el manual técnico), desde `oficina/`:

```bash
python monitor.py --una-vez        # comprobar la conexión
python ciclo.py --cliente empresa-a --lote S4 --pdfs D:/lotes/S4 --periodo 2026-09-empresa-a
```

`ciclo.py` hace el ciclo completo y deja el Excel en la carpeta de resultados.

## Control de gasto

Cada cliente tiene un límite diario y mensual. El sistema calcula el costo
antes de mandar un lote a la inteligencia artificial y se detiene si se pasa.
Además, AWS bloquea el acceso del cliente al llegar al 100% de su presupuesto
mensual, y hay un presupuesto para toda la cuenta.

## Archivos que no se suben

Configuración con datos reales (`terraform.tfvars`, `oficina.yaml`,
`infra.json`), el estado de Terraform y la carpeta del Motor quedan fuera del
repositorio (ver `.gitignore`).
