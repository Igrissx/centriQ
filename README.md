# CentriQ — Arquitectura Base y Plan de Ejecución Swarm

Plataforma **SaaS multi-empresa** de control de rondas de seguridad con códigos QR firmados (`HMAC-SHA256`) y aplicación móvil **PWA Offline-First**.

---

## 1. Stack Tecnológico y Principios

- **Backend:** Monolito modular en Python 3.12 + Django 5.1 + Django REST Framework + SimpleJWT + PostgreSQL (base de datos compartida con aislamiento lógico estricto por `empresa_id`).
- **Tareas Asíncronas:** Celery + Redis + `django-celery-beat` (alertas de rondas atrasadas, vencimiento de contratos y correos transaccionales).
- **Paneles Web (SuperAdmin y Supervisión):** Django Templates + HTML5 + CSS personalizado (**sin Bootstrap**) + HTMX + SweetAlert2.
- **PWA Guardia (Móvil Offline-First):** JavaScript ES6 modular + Service Worker + IndexedDB + cámara `html5-qrcode` + GPS + compresión local de fotografías.
- **Identidad Visual:**
  - Primario (Verde Esmeralda): `#0D9488`
  - Fondo Modo Nocturno (PWA Guardia): `#0F172A` (superficies `#1E293B`)
  - Fondo Modo Claro (Paneles Web): `#F8FAFC`
  - Estados: `#10B981` (A tiempo), `#F59E0B` (Sin conexión / Pendiente / Por vencer), `#EF4444` (Atraso crítico / Novedad grave / Contrato vencido).

---

## 2. Estructura de Carpetas

```text
CentriQ/
├── AGENTS.md                                    # Constitución global del proyecto
├── manage.py                                    # CLI administrativa de Django
├── requirements.txt                             # Dependencias Python 3.12
├── .env.example                                 # Plantilla de variables de entorno
├── README.md                                    # Documentación técnica y plan Swarm
├── .agents/
│   ├── rules/seguridad-centriq.md               # Reglas estrictas de seguridad (Strict Mode)
│   └── skills/                                  # Roles especializados (@arquitecto, @backend, @movil, @interfaz, @alertas, @seguridad)
├── nucleo/                                      # Configuración central Django, DRF, PostgreSQL y Celery
│   ├── __init__.py
│   ├── asgi.py
│   ├── celery.py
│   ├── settings.py
│   ├── urls.py
│   └── wsgi.py
├── aplicaciones/
│   ├── comun/                                   # Clases base multi-empresa y criptografía QR
│   │   ├── modelos_base.py                      # ModeloBaseTemporal, ModeloBaseEmpresa, GestorEmpresa
│   │   └── seguridad_qr.py                      # Firma y verificación HMAC-SHA256
│   ├── cuentas/                                 # Empresa, Usuario, AuditoriaAccion
│   ├── contratos/                               # PlanSuscripcion, ContratoEmpresa, validación contractual
│   ├── operaciones/                             # Instalacion, PuntoControl, Turno
│   ├── rondas/                                  # RegistroRonda, NovedadRonda, API REST móvil v1
│   │   ├── contratos_api.py                     # TypedDicts (fuente única de verdad de contratos JSON)
│   │   ├── serializadores.py                    # Serializadores DRF de validación estricta
│   │   ├── servicios.py                         # Precarga y sincronización idempotente
│   │   ├── vistas.py                            # GET /precarga/ y POST /sincronizar/
│   │   └── urls.py
│   └── notificaciones/                          # AvisoSistema y tareas periódicas Celery
├── plantillas/                                  # Django Templates (paneles web)
├── estaticos/                                   # CSS propio y JS de paneles web
└── pwa/                                         # PWA Guardia Offline-First desacoplada
```

---

## 3. Esquema Relacional Multi-Empresa (PostgreSQL)

Todas las entidades operativas heredan de `ModeloBaseEmpresa` (PK `UUID`, `empresa` obligatorio, `GestorEmpresa` con `.por_empresa()` y `.de_usuario()`). El grafo de dependencias es acíclico: `cuentas` → `contratos`, `cuentas` → `operaciones` → `rondas`, y `cuentas` → `notificaciones`.

| Aplicación | Modelo | Aislamiento | Índices / Restricciones Clave |
| :--- | :--- | :--- | :--- |
| `cuentas` | `Empresa` | Raíz Tenant | `rut_identificador` único, `(activa, razon_social)` |
| `cuentas` | `Usuario` | `empresa` (nulo solo `SuperAdmin`) | `CheckConstraint` empresa obligatoria, `GestorUsuario` con `.por_empresa()`, `(empresa, rol, is_active)` |
| `cuentas` | `AuditoriaAccion` | `empresa` (nullable global) | Admin inmutable, `(empresa, -creado_en)`, `(empresa, accion, resultado)`, `(empresa, entidad, entidad_id)` |
| `contratos` | `PlanSuscripcion` | Catálogo global | `codigo` único, `(activo, codigo)` |
| `contratos` | `ContratoEmpresa` | `empresa` | `(empresa, estado)`, `(estado, fecha_vencimiento)`, check `fecha_vencimiento >= fecha_inicio` |
| `operaciones` | `Instalacion` | `empresa` | Único `(empresa, codigo)`, `(empresa, activa)` |
| `operaciones` | `PuntoControl` | `empresa` | Único `(empresa, instalacion, codigo_interno)`, `codigo_qr_firmado` único (`HMAC-SHA256`, regenerado si cambia `instalacion`/`empresa`) |
| `operaciones` | `Turno` | `empresa` | `(empresa, guardia, estado)`, `(empresa, instalacion, inicio_programado)`, check `fin > inicio` |
| `rondas` | `RegistroRonda` | `empresa` | Único `(empresa, uuid_cliente)`, foto opcional/requerida, `(empresa, -registrado_en_dispositivo)`, `(empresa, turno, punto_control)`, `(empresa, instalacion, -registrado_en_dispositivo)`, `(empresa, estado_validacion, -sincronizado_en_servidor)` |
| `rondas` | `NovedadRonda` | `empresa` | Único `(empresa, uuid_cliente)`, `(empresa, severidad, estado)`, `(empresa, instalacion, -registrado_en_dispositivo)` |
| `notificaciones` | `AvisoSistema` | `empresa` | `UniqueConstraint` parcial `(empresa, huella_deduplicacion)` no vacía, `(empresa, leido, -creado_en)`, `(empresa, tipo, nivel)` |

---

## 4. Contratos JSON Exactos — API REST Móvil (`/api/v1/movil/`)

Autenticación obligatoria mediante `Authorization: Bearer <access_token_jwt>` y rol operativo (`GUARDIA`, `SUPERVISOR` o `ADMIN_EMPRESA`). Los errores siguen el formato estándar DRF (`{"detail": "..."}`). Si la empresa está inactiva o el `ContratoEmpresa` está `SUSPENDIDO` o `VENCIDO`, ambos endpoints responden `403 Forbidden`.

### 4.1 `GET /api/v1/movil/precarga/`

Descarga los turnos asignados al guardia autenticado, las instalaciones y la huella unidireccional **`hash_qr_esperado`** (`SHA-256` del código QR firmado) para operar sin internet **sin exponer nunca la firma HMAC-SHA256** al dispositivo.

**Respuesta `200 OK`:**

```json
{
  "version_esquema": "1.1",
  "generado_en": "2026-12-01T18:30:00-03:00",
  "empresa": {
    "id": "8e1f0a21-5f93-4e2c-9a0b-3f1d7c4b2e11",
    "nombre": "Seguridad Austral SpA",
    "zona_horaria": "America/Santiago",
    "estado_contrato": "ACTIVO",
    "permite_operacion": true
  },
  "guardia": {
    "id": "1c4a9b10-2d3e-4f5a-8b6c-7d8e9f0a1b2c",
    "usuario": "j.perez",
    "nombre_completo": "Juan Pérez",
    "rol": "GUARDIA"
  },
  "turnos_activos": [
    {
      "id": "5b2c3d4e-1111-4222-8333-444455556666",
      "instalacion_id": "9a8b7c6d-1111-4222-8333-abcdef123456",
      "inicio_programado": "2026-12-01T20:00:00-03:00",
      "fin_programado": "2026-12-02T08:00:00-03:00",
      "intervalo_ronda_minutos": 60,
      "tolerancia_atraso_minutos": 15,
      "estado": "EN_CURSO"
    }
  ],
  "instalaciones": [
    {
      "id": "9a8b7c6d-1111-4222-8333-abcdef123456",
      "codigo": "BOD-NORTE",
      "nombre": "Bodega Logística Norte",
      "direccion": "Av. Industrial 1450, Quilicura",
      "latitud_referencia": -33.366512,
      "longitud_referencia": -70.728945,
      "radio_geocerca_metros": 150,
      "tolerancia_atraso_minutos": 15,
      "puntos_control": [
        {
          "id": "f1e2d3c4-aaaa-4bbb-8ccc-111122223333",
          "codigo_interno": "PTO-01",
          "nombre": "Portón Acceso Principal",
          "ubicacion_detalle": "Garita Norte, pilar izquierdo",
          "orden_secuencial": 1,
          "latitud": -33.366480,
          "longitud": -70.728910,
          "requiere_foto": false,
          "hash_qr_esperado": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        }
      ]
    }
  ]
}
```

### 4.2 `POST /api/v1/movil/sincronizar/`

Ingesta en lote (máx. 200 ítems) e **idempotente por `(empresa, uuid_cliente)`** con savepoint por ítem. Valida firma `HMAC-SHA256`, geocerca Haversine (`FUERA_GEOCERCA`), atrasos (`ATRASADO`), evidencia fotográfica sanitizada con Pillow (máx. 2 MB, EXIF eliminado) y audita QR inválidos o anomalías temporales en `AuditoriaAccion`.

**Solicitud (`application/json`):**

```json
{
  "dispositivo_id": "android-pwa-9f8e7d6c",
  "enviado_en_dispositivo": "2026-12-01T21:15:40-03:00",
  "marcajes": [
    {
      "uuid_cliente": "11111111-2222-4333-8444-555555555555",
      "turno_id": "5b2c3d4e-1111-4222-8333-444455556666",
      "instalacion_id": "9a8b7c6d-1111-4222-8333-abcdef123456",
      "punto_control_id": "f1e2d3c4-aaaa-4bbb-8ccc-111122223333",
      "qr_escaneado": "8e1f0a21-5f93-4e2c-9a0b-3f1d7c4b2e11|9a8b7c6d-1111-4222-8333-abcdef123456|f1e2d3c4-aaaa-4bbb-8ccc-111122223333|a1b2c3d4e5f60718293a4b5c6d7e8f90",
      "latitud": -33.366490,
      "longitud": -70.728905,
      "precision_gps_metros": 8.5,
      "capturado_sin_conexion": true,
      "observacion": "Perímetro despejado",
      "evidencia_base64": null,
      "evidencia_mime": null,
      "registrado_en_dispositivo": "2026-12-01T21:04:12-03:00"
    }
  ],
  "novedades": [
    {
      "uuid_cliente": "66666666-7777-4888-8999-000000000000",
      "turno_id": "5b2c3d4e-1111-4222-8333-444455556666",
      "instalacion_id": "9a8b7c6d-1111-4222-8333-abcdef123456",
      "registro_ronda_uuid_cliente": "11111111-2222-4333-8444-555555555555",
      "categoria": "INFRAESTRUCTURA",
      "severidad": "ALTA",
      "titulo": "Luminaria apagada en sector portón",
      "descripcion": "El foco LED del acceso norte parpadea y se apaga.",
      "latitud": -33.366490,
      "longitud": -70.728905,
      "evidencia_base64": null,
      "evidencia_mime": null,
      "registrado_en_dispositivo": "2026-12-01T21:05:00-03:00"
    }
  ]
}
```

**Respuesta `200 OK`:**

```json
{
  "sincronizado_en_servidor": "2026-12-01T21:15:42-03:00",
  "resumen": {
    "marcajes_creados": 1,
    "marcajes_duplicados": 0,
    "marcajes_rechazados": 0,
    "novedades_creadas": 1,
    "novedades_duplicadas": 0,
    "novedades_rechazadas": 0
  },
  "marcajes": [
    {
      "uuid_cliente": "11111111-2222-4333-8444-555555555555",
      "estado": "CREADO",
      "id_servidor": "aa11bb22-cc33-4dd4-8ee5-ff6677889900",
      "estado_validacion": "VALIDO",
      "motivo_rechazo": null
    }
  ],
  "novedades": [
    {
      "uuid_cliente": "66666666-7777-4888-8999-000000000000",
      "estado": "CREADO",
      "id_servidor": "bb22cc33-dd44-4ee5-8ff6-001122334455",
      "estado_validacion": "ABIERTA",
      "motivo_rechazo": null
    }
  ]
}
```

---

## 5. Puesta en Marcha Local

```powershell
# 1. Activar entorno virtual
.\.venv\Scripts\Activate.ps1

# 2. Copiar plantilla de variables de entorno y completar credenciales
Copy-Item .env.example .env

# 3. Aplicar migraciones (PostgreSQL o DB_ENGINE=sqlite en .env para pruebas rápidas)
python manage.py migrate

# 4. Crear SuperAdministrador inicial
python manage.py createsuperuser

# 5. Ejecutar servidor de desarrollo
python manage.py runserver

# 6. Ejecutar Celery Worker y Beat (requiere Redis)
celery -A nucleo worker -l info --pool=solo
celery -A nucleo beat -l info
```

---

## 6. Plan de Tareas para Repartir en Swarm

| Agente / Skill | Fase | Tareas Concretas | Criterio de Terminado (DoD) |
| :--- | :---: | :--- | :--- |
| **`@backend`** (`centriq-django-saas`) | 1 | 1. Implementar endpoints JWT (`/api/v1/auth/token/`, refresh) y CRUD de `Empresa`, `ContratoEmpresa`, `Instalacion`, `PuntoControl` y `Turno` con `validar_contrato_operativo`.<br>2. Completar en `rondas/servicios.py` la sanitización/guardado de `evidencia_base64` (Pillow, máx. 2 MB), cálculo de geocerca Haversine (`FUERA_GEOCERCA`) y evaluación de atraso (`ATRASADO`).<br>3. Generar descarga imprimible de etiquetas QR firmadas (`HMAC-SHA256`). | Servicios tipados, bloqueo automático ante contrato `Suspendido`/`Vencido`, 100% de consultas filtradas por `empresa` y pruebas unitarias verdes. |
| **`@movil`** (`centriq-pwa-sin-conexion`) | 1 | 1. Crear `pwa/manifest.webmanifest`, `pwa/sw.js` (App Shell offline) y modo nocturno `#0F172A` / `#1E293B` con acento `#0D9488`.<br>2. Implementar capa `IndexedDB` por `empresa_id` para precarga (`/api/v1/movil/precarga/`) y cola de marcajes/novedades con `uuid_cliente` (UUIDv4).<br>3. Integrar escáner `html5-qrcode`, captura GPS, compresión de foto en canvas y sincronización automática al evento `online` + botón manual.<br>4. Purgar IndexedDB y Cache Storage al cerrar sesión. | Operación completa en modo avión: escanear QR, registrar novedad con foto, recargar sin red, reconectar y sincronizar sin duplicados. |
| **`@interfaz`** (`centriq-diseno-paneles`) | 1 | 1. Prototipar pantallas en StitchMCP según Manual de Marca CentriQ (`#0D9488`, `#F8FAFC`, semáforos `#10B981`/`#F59E0B`/`#EF4444`).<br>2. Construir `plantillas/base.html` y sistema CSS propio (PROHIBIDO Bootstrap) con HTMX (`hx-headers` con `X-CSRFToken`) y SweetAlert2.<br>3. Implementar Panel SuperAdmin (Empresas, Planes y Contratos) y Panel Supervisión (mapa/tabla en vivo de rondas, novedades y bandeja de avisos). | Vistas Django Templates + HTMX funcionales, responsivas, accesibles y con estados de carga, vacío y error. |
| **`@alertas`** (`centriq-alertas-pruebas`) | 2 | 1. Implementar `notificaciones/tareas.py`: detección de rondas atrasadas por turno/tolerancia y detección de contratos por vencer/vencidos (con actualización automática de estado y `huella_deduplicacion`).<br>2. Implementar envío de correos transaccionales HTML y emisión de `AvisoSistema` en panel.<br>3. Construir suite de pruebas automatizadas (unitarias, integración multi-empresa y resiliencia de reintento/idempotencia offline). | Tareas Celery Beat probadas, deduplicación sin tormentas de alertas y suite de pruebas pasando sin errores. |
| **`@seguridad`** (`centriq-seguridad`) | 2 (Gate) | 1. Auditar aislamiento multi-empresa (IDOR) en todas las vistas, serializers, tareas Celery y archivos `media/evidencias/`.<br>2. Verificar resistencia de firma `HMAC-SHA256` en QR (payload manipulado, QR de otra empresa, QR expirado/inactivo).<br>3. Auditar sanitización de imágenes, protección CSRF en peticiones HTMX, ausencia de secretos hardcodeados y limpieza offline en logout de PWA. | Informe de auditoría sin hallazgos Críticos/Altos abiertos y pruebas de penetración cross-tenant verdes. |
