# Reglas Estrictas de Seguridad — CentriQ (Strict Mode)

Todo código generado o modificado en este repositorio DEBE cumplir estas reglas sin excepción:

1. **Aislamiento Multi-Empresa (Zero-Trust Tenant):**
   - Ninguna consulta ORM puede ejecutarse sin filtrar explícitamente por `empresa` (`request.user.empresa`), salvo en vistas protegidas exclusivamente para el rol `SuperAdministrador`.
   - Prohibido confiar en IDs enviados por el cliente sin validar que pertenecen a la `Empresa` activa del usuario.
2. **Validación de Contratos SaaS:**
   - Si el `ContratoEmpresa` está en estado `Suspendido` o `Vencido`, bloquear automáticamente la creación de instalaciones, puntos QR, guardias y el registro de nuevas rondas.
3. **Integridad Criptográfica de Códigos QR:**
   - Prohibido generar QR con IDs planos (ej. `punto_1`). Todo QR debe contener un payload firmado con `HMAC-SHA256` (`empresa_id|instalacion_id|punto_id|firma`).
4. **Resiliencia e Idempotencia Offline:**
   - Todo marcaje móvil debe incluir un `uuid_cliente` (UUIDv4) generado en el dispositivo y ser procesado de forma idempotente en el backend para evitar duplicados ante reconexiones.
   - Registrar siempre dos marcas de tiempo: `registrado_en_dispositivo` y `sincronizado_en_servidor`.
5. **Secretos y Protección Web:**
   - Prohibido hardcodear claves `SECRET_KEY`, llaves `HMAC`, contraseñas de correo o credenciales de Redis/PostgreSQL; usar variables de entorno (`.env`).
   - Mantener protección `CSRF` activa en todas las peticiones `HTMX` (`hx-post`, `hx-put`, `hx-delete`) y sanitizar archivos de imagen subidos como evidencia.