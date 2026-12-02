"""Pruebas de verificación de seguridad, aislamiento multi-empresa y contratos API móvil."""
from __future__ import annotations

import base64
import io
import uuid
from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from PIL import Image
from rest_framework import status
from rest_framework.test import APIClient

from aplicaciones.contratos.models import ContratoEmpresa, PlanSuscripcion
from aplicaciones.cuentas.models import AuditoriaAccion, Empresa, Usuario
from aplicaciones.operaciones.models import Instalacion, PuntoControl, Turno
from aplicaciones.rondas.models import NovedadRonda, RegistroRonda


def _crear_imagen_base64(formato: str = "JPEG") -> str:
    buffer = io.BytesIO()
    img = Image.new("RGB", (16, 16), color=(13, 148, 136))
    img.save(buffer, format=formato)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


class ApiMovilSeguridadYContratoTests(TestCase):
    """Valida aislamiento por empresa, HMAC-SHA256, fotos Pillow, GPS, auditoría e idempotencia."""

    def setUp(self) -> None:
        self.cliente = APIClient()
        hoy = timezone.localdate()
        ahora = timezone.now()

        self.plan = PlanSuscripcion.objects.create(
            codigo="PRO",
            nombre="Plan Profesional",
            max_instalaciones=10,
            max_puntos_control=200,
            max_guardias=50,
        )
        self.empresa_a = Empresa.objects.create(
            razon_social="Seguridad Norte SpA",
            rut_identificador="76.111.111-1",
            correo_contacto="ops@norte.cl",
        )
        self.empresa_b = Empresa.objects.create(
            razon_social="Seguridad Sur SpA",
            rut_identificador="76.222.222-2",
            correo_contacto="ops@sur.cl",
        )
        self.contrato_a = ContratoEmpresa.objects.create(
            empresa=self.empresa_a,
            plan=self.plan,
            estado=ContratoEmpresa.Estado.ACTIVO,
            fecha_inicio=hoy - timedelta(days=5),
            fecha_vencimiento=hoy + timedelta(days=60),
        )
        self.contrato_b = ContratoEmpresa.objects.create(
            empresa=self.empresa_b,
            plan=self.plan,
            estado=ContratoEmpresa.Estado.ACTIVO,
            fecha_inicio=hoy - timedelta(days=5),
            fecha_vencimiento=hoy + timedelta(days=60),
        )

        self.guardia_a = Usuario.objects.create_user(
            username="guardia_a",
            password="PasswordSegura123!",
            empresa=self.empresa_a,
            rol=Usuario.Rol.GUARDIA,
        )
        self.instalacion_a = Instalacion.objects.create(
            empresa=self.empresa_a,
            codigo="INST-A1",
            nombre="Bodega Norte",
            latitud_referencia=Decimal("-33.366500"),
            longitud_referencia=Decimal("-70.728900"),
            radio_geocerca_metros=100,
        )
        self.instalacion_b = Instalacion.objects.create(
            empresa=self.empresa_b,
            codigo="INST-B1",
            nombre="Bodega Sur",
        )
        self.punto_a = PuntoControl.objects.create(
            empresa=self.empresa_a,
            instalacion=self.instalacion_a,
            codigo_interno="PTO-01",
            nombre="Portón Principal",
            latitud=Decimal("-33.366500"),
            longitud=Decimal("-70.728900"),
            requiere_foto=True,
        )
        self.turno_a = Turno.objects.create(
            empresa=self.empresa_a,
            instalacion=self.instalacion_a,
            guardia=self.guardia_a,
            inicio_programado=ahora - timedelta(hours=1),
            fin_programado=ahora + timedelta(hours=7),
            estado=Turno.Estado.EN_CURSO,
        )
        self.cliente.force_authenticate(user=self.guardia_a)

    def test_precarga_no_expone_codigo_qr_firmado_y_entrega_hash(self) -> None:
        resp = self.cliente.get(reverse("rondas:movil_precarga"))
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        punto_json = resp.data["instalaciones"][0]["puntos_control"][0]
        self.assertNotIn("payload_qr_firmado", punto_json)
        self.assertNotIn("codigo_qr_firmado", punto_json)
        self.assertEqual(punto_json["hash_qr_esperado"], self.punto_a.hash_qr_esperado)

    def test_bloqueo_cuando_empresa_inactiva_o_contrato_suspendido(self) -> None:
        self.contrato_a.estado = ContratoEmpresa.Estado.SUSPENDIDO
        self.contrato_a.save(update_fields=["estado"])
        resp = self.cliente.get(reverse("rondas:movil_precarga"))
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

        self.contrato_a.estado = ContratoEmpresa.Estado.ACTIVO
        self.contrato_a.save(update_fields=["estado"])
        self.empresa_a.activa = False
        self.empresa_a.save(update_fields=["activa"])
        resp2 = self.cliente.get(reverse("rondas:movil_precarga"))
        self.assertEqual(resp2.status_code, status.HTTP_403_FORBIDDEN)

    def test_sincronizar_idempotente_con_foto_geocerca_y_auditoria_qr_invalido(self) -> None:
        ahora = timezone.now()
        uuid_marcaje = str(uuid.uuid4())
        uuid_qr_falso = str(uuid.uuid4())
        uuid_novedad = str(uuid.uuid4())
        foto_b64 = _crear_imagen_base64("JPEG")

        cuerpo = {
            "dispositivo_id": "pwa-test-01",
            "enviado_en_dispositivo": ahora.isoformat(),
            "marcajes": [
                {
                    "uuid_cliente": uuid_marcaje,
                    "turno_id": str(self.turno_a.id),
                    "instalacion_id": str(self.instalacion_a.id),
                    "punto_control_id": str(self.punto_a.id),
                    "qr_escaneado": self.punto_a.codigo_qr_firmado,
                    "latitud": "-33.366510",
                    "longitud": "-70.728910",
                    "precision_gps_metros": 5.0,
                    "capturado_sin_conexion": True,
                    "evidencia_base64": foto_b64,
                    "evidencia_mime": "image/jpeg",
                    "registrado_en_dispositivo": ahora.isoformat(),
                },
                {
                    "uuid_cliente": uuid_qr_falso,
                    "turno_id": str(self.turno_a.id),
                    "instalacion_id": str(self.instalacion_a.id),
                    "punto_control_id": str(self.punto_a.id),
                    "qr_escaneado": f"{self.empresa_a.id}|{self.instalacion_a.id}|{self.punto_a.id}|{'0' * 32}",
                    "latitud": "-33.366510",
                    "longitud": "-70.728910",
                    "capturado_sin_conexion": True,
                    "evidencia_base64": foto_b64,
                    "evidencia_mime": "image/jpeg",
                    "registrado_en_dispositivo": ahora.isoformat(),
                },
            ],
            "novedades": [
                {
                    "uuid_cliente": uuid_novedad,
                    "turno_id": str(self.turno_a.id),
                    "instalacion_id": str(self.instalacion_a.id),
                    "registro_ronda_uuid_cliente": uuid_marcaje,
                    "severidad": "ALTA",
                    "titulo": "Puerta sin seguro",
                    "descripcion": "Se encontró pestillo dañado.",
                    "evidencia_base64": foto_b64,
                    "evidencia_mime": "image/jpeg",
                    "registrado_en_dispositivo": ahora.isoformat(),
                }
            ],
        }

        resp1 = self.cliente.post(reverse("rondas:movil_sincronizar"), cuerpo, format="json")
        self.assertEqual(resp1.status_code, status.HTTP_200_OK)
        self.assertEqual(resp1.data["resumen"]["marcajes_creados"], 2)
        self.assertEqual(resp1.data["resumen"]["novedades_creadas"], 1)
        self.assertEqual(resp1.data["marcajes"][0]["estado_validacion"], "VALIDO")
        self.assertEqual(resp1.data["marcajes"][1]["estado_validacion"], "QR_INVALIDO")

        # Verificar persistencia de fotos en RegistroRonda y NovedadRonda
        reg = RegistroRonda.objects.get(uuid_cliente=uuid_marcaje)
        nov = NovedadRonda.objects.get(uuid_cliente=uuid_novedad)
        self.assertTrue(bool(reg.evidencia_fotografica.name))
        self.assertTrue(bool(nov.evidencia_fotografica.name))
        self.assertEqual(nov.registro_ronda_id, reg.id)

        # Verificar auditoría del QR inválido
        self.assertTrue(
            AuditoriaAccion.objects.filter(
                empresa=self.empresa_a,
                accion="QR_INVALIDO_DETECTADO",
                entidad_id=uuid_qr_falso,
            ).exists()
        )

        # Reenvío idempotente del mismo lote
        resp2 = self.cliente.post(reverse("rondas:movil_sincronizar"), cuerpo, format="json")
        self.assertEqual(resp2.status_code, status.HTTP_200_OK)
        self.assertEqual(resp2.data["resumen"]["marcajes_duplicados"], 2)
        self.assertEqual(resp2.data["resumen"]["novedades_duplicadas"], 1)

    def test_autenticacion_jwt_y_rutas_panel_y_pwa(self) -> None:
        cliente_anon = APIClient()
        resp_tok = cliente_anon.post(
            reverse("cuentas:token_obtener"),
            {"username": "guardia_a", "password": "PasswordSegura123!"},
            format="json",
        )
        self.assertEqual(resp_tok.status_code, status.HTTP_200_OK)
        self.assertIn("access", resp_tok.data)
        self.assertIn("refresh", resp_tok.data)

        resp_ref = cliente_anon.post(
            reverse("cuentas:token_refrescar"),
            {"refresh": resp_tok.data["refresh"]},
            format="json",
        )
        self.assertEqual(resp_ref.status_code, status.HTTP_200_OK)
        self.assertIn("access", resp_ref.data)

        supervisor_a = Usuario.objects.create_user(
            username="sup_panel_a",
            password="PasswordSegura123!",
            empresa=self.empresa_a,
            rol=Usuario.Rol.SUPERVISOR,
        )
        # Guardia no accede al panel de supervisión
        self.client.force_login(self.guardia_a)
        self.assertEqual(self.client.get(reverse("panel:supervision")).status_code, 403)

        # Supervisor accede a panel, parcial HTMX y reporte
        self.client.force_login(supervisor_a)
        self.assertEqual(self.client.get(reverse("panel:supervision")).status_code, 200)
        self.assertEqual(self.client.get(reverse("panel:rondas_vivo")).status_code, 200)
        self.assertEqual(self.client.get(reverse("panel:reporte_empresa")).status_code, 200)

        # Archivos estáticos PWA servidos desde /pwa/
        resp_manifest = self.client.get(reverse("pwa:manifest"))
        self.assertEqual(resp_manifest.status_code, 200)
        resp_manifest.close()

        resp_sw = self.client.get(reverse("pwa:service_worker"))
        self.assertEqual(resp_sw.status_code, 200)
        self.assertEqual(resp_sw["Service-Worker-Allowed"], "/pwa/")
        resp_sw.close()

    def test_ronda_libre_sin_turno_precarga_sincroniza_y_mantiene_aislamiento(self) -> None:
        # Guardia sin turnos asignados en Empresa A
        guardia_libre = Usuario.objects.create_user(
            username="guardia_libre_a",
            password="PasswordSegura123!",
            empresa=self.empresa_a,
            rol=Usuario.Rol.GUARDIA,
        )
        punto_b = PuntoControl.objects.create(
            empresa=self.empresa_b,
            instalacion=self.instalacion_b,
            codigo_interno="PTO-B1",
            nombre="Acceso Sur",
        )
        self.cliente.force_authenticate(user=guardia_libre)

        # Precarga sin turnos devuelve todas las instalaciones activas de Empresa A (y nunca de B)
        resp_pre = self.cliente.get(reverse("rondas:movil_precarga"))
        self.assertEqual(resp_pre.status_code, status.HTTP_200_OK)
        self.assertEqual(resp_pre.data["turnos_activos"], [])
        ids_inst = [inst["id"] for inst in resp_pre.data["instalaciones"]]
        self.assertIn(str(self.instalacion_a.id), ids_inst)
        self.assertNotIn(str(self.instalacion_b.id), ids_inst)

        # Sincronizar marcaje + novedad con turno_id: null (y un intento cross-tenant a Empresa B)
        ahora = timezone.now()
        uuid_marcaje_libre = str(uuid.uuid4())
        uuid_marcaje_ajeno = str(uuid.uuid4())
        uuid_novedad_libre = str(uuid.uuid4())
        uuid_novedad_ajena = str(uuid.uuid4())
        foto_b64 = _crear_imagen_base64("JPEG")

        cuerpo = {
            "dispositivo_id": "pwa-libre-01",
            "enviado_en_dispositivo": ahora.isoformat(),
            "marcajes": [
                {
                    "uuid_cliente": uuid_marcaje_libre,
                    "turno_id": None,
                    "instalacion_id": str(self.instalacion_a.id),
                    "punto_control_id": str(self.punto_a.id),
                    "qr_escaneado": self.punto_a.codigo_qr_firmado,
                    "latitud": "-33.366505",
                    "longitud": "-70.728905",
                    "capturado_sin_conexion": True,
                    "evidencia_base64": foto_b64,
                    "evidencia_mime": "image/jpeg",
                    "registrado_en_dispositivo": ahora.isoformat(),
                },
                {
                    "uuid_cliente": uuid_marcaje_ajeno,
                    "turno_id": None,
                    "instalacion_id": str(self.instalacion_b.id),
                    "punto_control_id": str(punto_b.id),
                    "qr_escaneado": punto_b.codigo_qr_firmado,
                    "registrado_en_dispositivo": ahora.isoformat(),
                },
            ],
            "novedades": [
                {
                    "uuid_cliente": uuid_novedad_libre,
                    "turno_id": None,
                    "instalacion_id": str(self.instalacion_a.id),
                    "registro_ronda_uuid_cliente": uuid_marcaje_libre,
                    "severidad": "MEDIA",
                    "titulo": "Luminaria parpadeando",
                    "descripcion": "Detectada en ronda libre sin turno.",
                    "registrado_en_dispositivo": ahora.isoformat(),
                },
                {
                    "uuid_cliente": uuid_novedad_ajena,
                    "turno_id": None,
                    "instalacion_id": str(self.instalacion_b.id),
                    "severidad": "ALTA",
                    "titulo": "Intento ajeno",
                    "descripcion": "No debe crearse en Empresa B.",
                    "registrado_en_dispositivo": ahora.isoformat(),
                },
            ],
        }

        resp_sync = self.cliente.post(reverse("rondas:movil_sincronizar"), cuerpo, format="json")
        self.assertEqual(resp_sync.status_code, status.HTTP_200_OK)
        self.assertEqual(resp_sync.data["resumen"]["marcajes_creados"], 1)
        self.assertEqual(resp_sync.data["resumen"]["marcajes_rechazados"], 1)
        self.assertEqual(resp_sync.data["resumen"]["novedades_creadas"], 1)
        self.assertEqual(resp_sync.data["resumen"]["novedades_rechazadas"], 1)

        reg = RegistroRonda.objects.por_empresa(self.empresa_a).get(uuid_cliente=uuid_marcaje_libre)
        nov = NovedadRonda.objects.por_empresa(self.empresa_a).get(uuid_cliente=uuid_novedad_libre)
        self.assertIsNone(reg.turno_id)
        self.assertEqual(reg.estado_validacion, RegistroRonda.EstadoValidacion.VALIDO)
        self.assertIsNone(nov.turno_id)
        self.assertEqual(nov.registro_ronda_id, reg.id)
        self.assertEqual(RegistroRonda.objects.por_empresa(self.empresa_b).count(), 0)
        self.assertEqual(NovedadRonda.objects.por_empresa(self.empresa_b).count(), 0)
