# --------------------------------------------------------------------------
# Generales
# --------------------------------------------------------------------------
variable "proyecto" {
  description = "Prefijo de todos los recursos."
  type        = string
  default     = "auditoria"
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,20}$", var.proyecto))
    error_message = "Solo minúsculas, números y guiones (3 a 21 caracteres)."
  }
}

variable "region" {
  description = "Región de la infraestructura (colas, buckets, trabajadores). mx-central-1 es Querétaro."
  type        = string
  default     = "us-east-1"
}

variable "bedrock_region" {
  description = "Región donde se llama a Claude en Bedrock. Vacío = la misma que var.region."
  type        = string
  default     = ""
}

variable "correos_operacion" {
  description = "Correos que reciben todas las alertas (presupuestos, colas de fallidos, cortes)."
  type        = list(string)
}

# --------------------------------------------------------------------------
# Clientes: un bucket, una cola, un rol y un presupuesto por cliente
# --------------------------------------------------------------------------
variable "clientes" {
  description = <<-EOT
    Clientes del servicio. La llave es un identificador corto en minúsculas
    (se usa en nombres de recursos). Ejemplo:
      empresa-a = {
        nombre             = "EMPRESA A"
        limite_mensual_usd = 6000
        limite_diario_usd  = 500
        max_trabajadores   = 12
        correos_alerta     = []
        perfil             = "general"        # opcional
      }
  EOT
  type = map(object({
    nombre             = string
    limite_mensual_usd = number
    limite_diario_usd  = number
    max_trabajadores   = number
    correos_alerta     = list(string)
    # Perfil de auditoría por omisión de este cliente (sin «@versión» = la vigente).
    # Ej.: "general" o un perfil propio "cliente-empresa-a" que extiende al general.
    perfil = optional(string, "general")
  }))
  validation {
    condition     = alltrue([for k in keys(var.clientes) : can(regex("^[a-z][a-z0-9-]{1,15}$", k))])
    error_message = "La llave de cada cliente: minúsculas, números y guiones, 2 a 16 caracteres."
  }
}

# --------------------------------------------------------------------------
# Modelo
# --------------------------------------------------------------------------
variable "modelo_id" {
  description = "ID del modelo o perfil de inferencia de Bedrock que admite lotes. Confirmar en la consola de Bedrock."
  type        = string
  default     = "anthropic.claude-sonnet-5-5"
}

variable "precios_modelo" {
  description = "USD por millón de tokens, para el cálculo de gasto en tiempo real. Verificar contra la página de precios."
  type = object({
    entrada         = number
    salida          = number
    cache_lectura   = number
    descuento_lotes = number
  })
  default = {
    entrada         = 2.0
    salida          = 10.0
    cache_lectura   = 0.20
    descuento_lotes = 0.5
  }
}

variable "modelo_llamadas_por_minuto" {
  description = "Cuota de llamadas por minuto al modelo en la cuenta (Service Quotas de Bedrock). Las máquinas se la reparten; 0 = sin control."
  type        = number
  default     = 10
}

variable "bedrock_min_registros" {
  description = "Mínimo de registros por trabajo de lotes de Bedrock (cuota de la cuenta). Por debajo se usa bajo demanda."
  type        = number
  default     = 100
}

variable "bedrock_max_registros" {
  description = "Máximo de registros por trabajo de lotes (se divide en varios trabajos si se excede)."
  type        = number
  default     = 20000
}

# --------------------------------------------------------------------------
# Cómputo
# --------------------------------------------------------------------------
variable "imagen_tag" {
  description = "Etiqueta de la imagen del trabajador en ECR. worker/build_push.sh la guarda en imagen.auto.tfvars, así cualquier terraform apply posterior la conserva."
  type        = string
  default     = "sin-imagen"
}

variable "tipos_instancia" {
  description = "Tipos de instancia permitidos. Varios tipos mejoran la disponibilidad de Spot."
  type        = list(string)
  default     = ["c6i.xlarge", "c6a.xlarge", "c5.xlarge", "m6i.xlarge", "m6a.xlarge"]
}

variable "usar_spot" {
  description = "false en cuentas que no permiten Spot (p. ej. el plan Free): solo máquinas bajo demanda."
  type        = bool
  default     = true
}

variable "max_vcpus_spot" {
  description = "Tope de vCPU en Spot para todos los clientes juntos."
  type        = number
  default     = 64
}

variable "max_vcpus_bajo_demanda" {
  description = "Tope de vCPU bajo demanda (respaldo si no hay Spot)."
  type        = number
  default     = 8
}

variable "vcpus_por_trabajo" {
  type    = number
  default = 4
}

variable "memoria_mib_por_trabajo" {
  type    = number
  default = 7168
}

variable "mensajes_por_trabajador" {
  description = "Tareas en cola por cada trabajador que se lanza (el despachador redondea hacia arriba)."
  type        = number
  default     = 2
}

variable "visibilidad_segundos" {
  description = "Plazo de visibilidad inicial de las tareas; el trabajador lo extiende mientras trabaja."
  type        = number
  default     = 900
}

variable "max_intentos" {
  description = "Intentos antes de mandar una tarea a la cola de fallidos."
  type        = number
  default     = 4
}

# --------------------------------------------------------------------------
# Retención y red
# --------------------------------------------------------------------------
variable "retencion_paquetes_dias" {
  type    = number
  default = 14
}

variable "retencion_resultados_dias" {
  type    = number
  default = 365
}

variable "cidr_vpc" {
  type    = string
  default = "10.40.0.0/16"
}

variable "habilitar_corte_presupuesto" {
  description = "Si es true, al 100% del presupuesto mensual de un cliente se bloquea su acceso a Claude automáticamente."
  type        = bool
  default     = true
}
