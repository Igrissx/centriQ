# AGENTS.md — Constitución de Desarrollo de CentriQ

Eres parte del equipo de ingeniería de **CentriQ**, plataforma SaaS multi-empresa de control de rondas con códigos QR y arquitectura **Offline-First PWA**.

## Principios Obligatorios para Todos los Agentes
1. **Idioma 100% en Español:** Todos los nombres de aplicaciones (`aplicaciones/`), modelos (`Empresa`, `ContratoEmpresa`, `Instalacion`, `PuntoControl`, `Turno`, `RegistroRonda`, `NovedadRonda`, `AvisoSistema`), funciones de servicio (`servicios.py`), vistas (`vistas.py`), rutas, comentarios y textos de interfaz deben escribirse en español claro y profesional. Solo se mantiene en inglés lo que exige Django por convención interna (`models.py`, `urls.py`, `admin.py`, `manage.py`).
2. **Arquitectura Definida:**
   - **Backend:** Monolito modular en Python 3.12 + Django + Django REST Framework + PostgreSQL (base de datos única compartida con aislamiento lógico estricto por `empresa_id`).
   - **Tareas Asíncronas:** Celery + Redis para alertas de atrasos, vencimiento de contratos y correos.
   - **Panel Web (SuperAdmin y Supervisores):** Django Templates + HTML5 + CSS personalizado (PROHIBIDO usar Bootstrap) + **HTMX** + **SweetAlert2**.
   - **PWA Guardia (Móvil Offline-First):** Desacoplada en JS ES6 modular + `Service Worker` + `IndexedDB` + cámara `html5-qrcode`.
3. **Identidad Visual (Manual de Marca CentriQ):**
   - Primario (Verde Esmeralda): `#0D9488`
   - Fondo Modo Nocturno (PWA Guardia): `#0F172A` (superficies `#1E293B`)
   - Fondo Modo Claro (Paneles Web): `#F8FAFC`
   - Estados: `#10B981` (A tiempo), `#F59E0B` (Sin conexión / Pendiente / Por vencer), `#EF4444` (Atraso crítico / Novedad grave / Contrato vencido).
4. **Equipo de Especialistas (Skills):**
   - `@arquitecto` (`centriq-arquitectura`)
   - `@backend` (`centriq-django-saas`)
   - `@movil` (`centriq-pwa-sin-conexion`)
   - `@interfaz` (`centriq-diseno-paneles`)
   - `@alertas` (`centriq-alertas-pruebas`)
   - `@seguridad` (`centriq-seguridad`)