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
from aplicaciones.rondas.models import (
    EjecucionRonda,
    FotoNovedad,
    MarcajeRonda,
    NovedadRonda,
    RegistroRonda,
    RondaEjecutada,
)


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

    def test_rondas_consecutivas_mismo_dia_alias_completada_recalculo_y_no_degradacion(self) -> None:
        self.assertIs(RondaEjecutada, EjecucionRonda)
        self.assertIs(MarcajeRonda, RegistroRonda)

        punto_a2 = PuntoControl.objects.create(
            empresa=self.empresa_a,
            instalacion=self.instalacion_a,
            codigo_interno="PTO-02",
            nombre="Bodega Trasera",
            orden_secuencial=2,
            latitud=Decimal("-33.366600"),
            longitud=Decimal("-70.728800"),
            requiere_foto=False,
        )

        ahora = timezone.now()
        foto_b64 = _crear_imagen_base64("JPEG")

        # Ronda 1: 2 puntos + 1 novedad (sin ejecucion_ronda_uuid_cliente -> debe heredar de registro_ronda)
        uuid_ronda_1 = str(uuid.uuid4())
        uuid_m1 = str(uuid.uuid4())
        uuid_m2 = str(uuid.uuid4())
        uuid_nov_1 = str(uuid.uuid4())

        inicio_r1 = ahora - timedelta(minutes=15)
        fin_r1 = ahora - timedelta(minutes=10)  # 300 segundos exactos

        lote_r1 = {
            "dispositivo_id": "pwa-consecutiva-01",
            "enviado_en_dispositivo": ahora.isoformat(),
            "rondas": [
                {
                    "uuid_cliente": uuid_ronda_1,
                    "instalacion_id": str(self.instalacion_a.id),
                    "turno_id": str(self.turno_a.id),
                    "estado": "COMPLETADA",  # alias normalizado a FINALIZADA
                    "iniciada_en_dispositivo": inicio_r1.isoformat(),
                    "finalizada_en_dispositivo": fin_r1.isoformat(),
                    "puntos_esperados": 2,
                    "puntos_marcados": 0,  # servidor debe recalcular a 2
                }
            ],
            "marcajes": [
                {
                    "uuid_cliente": uuid_m1,
                    "ejecucion_ronda_uuid_cliente": uuid_ronda_1,
                    "turno_id": str(self.turno_a.id),
                    "instalacion_id": str(self.instalacion_a.id),
                    "punto_control_id": str(self.punto_a.id),
                    "qr_escaneado": self.punto_a.codigo_qr_firmado,
                    "latitud": "-33.366500",
                    "longitud": "-70.728900",
                    "precision_gps_metros": 8.0,
                    "evidencia_base64": foto_b64,
                    "evidencia_mime": "image/jpeg",
                    "registrado_en_dispositivo": (inicio_r1 + timedelta(minutes=1)).isoformat(),
                },
                {
                    "uuid_cliente": uuid_m2,
                    "ejecucion_ronda_uuid_cliente": uuid_ronda_1,
                    "turno_id": str(self.turno_a.id),
                    "instalacion_id": str(self.instalacion_a.id),
                    "punto_control_id": str(punto_a2.id),
                    "qr_escaneado": punto_a2.codigo_qr_firmado,
                    "latitud": "-33.366600",
                    "longitud": "-70.728800",
                    "precision_gps_metros": 6.5,
                    "registrado_en_dispositivo": (inicio_r1 + timedelta(minutes=4)).isoformat(),
                },
            ],
            "novedades": [
                {
                    "uuid_cliente": uuid_nov_1,
                    "turno_id": str(self.turno_a.id),
                    "instalacion_id": str(self.instalacion_a.id),
                    "registro_ronda_uuid_cliente": uuid_m2,
                    "severidad": "ALTA",
                    "titulo": "Candado abierto",
                    "descripcion": "Se detectó candado suelto en bodega trasera.",
                    "registrado_en_dispositivo": (inicio_r1 + timedelta(minutes=4, seconds=20)).isoformat(),
                }
            ],
        }

        resp1 = self.cliente.post(reverse("rondas:movil_sincronizar"), lote_r1, format="json")
        self.assertEqual(resp1.status_code, status.HTTP_200_OK)
        self.assertEqual(resp1.data["resumen"]["rondas_creadas"], 1)
        self.assertEqual(resp1.data["resumen"]["marcajes_creados"], 2)
        self.assertEqual(resp1.data["resumen"]["novedades_creadas"], 1)

        ronda1 = EjecucionRonda.objects.por_empresa(self.empresa_a).get(uuid_cliente=uuid_ronda_1)
        self.assertEqual(ronda1.estado, EjecucionRonda.Estado.FINALIZADA)
        self.assertEqual(ronda1.get_estado_display(), "Completada")
        self.assertEqual(ronda1.duracion_segundos, 300)
        self.assertEqual(ronda1.puntos_marcados, 2)
        self.assertEqual(ronda1.cantidad_puntos_escaneados, 2)
        self.assertEqual(ronda1.cantidad_puntos_objetivo, 2)
        self.assertEqual(ronda1.fecha_hora_inicio, ronda1.iniciada_en_dispositivo)
        self.assertEqual(ronda1.fecha_hora_termino, ronda1.finalizada_en_dispositivo)
        self.assertTrue(ronda1.tiene_novedad)

        nov1 = NovedadRonda.objects.por_empresa(self.empresa_a).get(uuid_cliente=uuid_nov_1)
        self.assertEqual(nov1.ejecucion_ronda_id, ronda1.id)

        # Reenvío tardío con estado EN_CURSO no debe degradar la ronda FINALIZADA
        lote_tardio = {
            "dispositivo_id": "pwa-consecutiva-01",
            "enviado_en_dispositivo": ahora.isoformat(),
            "rondas": [
                {
                    "uuid_cliente": uuid_ronda_1,
                    "instalacion_id": str(self.instalacion_a.id),
                    "turno_id": str(self.turno_a.id),
                    "estado": "EN_CURSO",
                    "iniciada_en_dispositivo": inicio_r1.isoformat(),
                    "finalizada_en_dispositivo": None,
                }
            ],
            "marcajes": [],
            "novedades": [],
        }
        resp_tardio = self.cliente.post(reverse("rondas:movil_sincronizar"), lote_tardio, format="json")
        self.assertEqual(resp_tardio.status_code, status.HTTP_200_OK)
        self.assertEqual(resp_tardio.data["rondas"][0]["estado"], "DUPLICADO_IDEMPOTENTE")
        ronda1.refresh_from_db()
        self.assertEqual(ronda1.estado, EjecucionRonda.Estado.FINALIZADA)
        self.assertIsNotNone(ronda1.finalizada_en_dispositivo)
        self.assertEqual(ronda1.duracion_segundos, 300)

        # Ronda 2 consecutiva el mismo día en la misma instalación por el mismo guardia (sin novedad)
        uuid_ronda_2 = str(uuid.uuid4())
        uuid_m3 = str(uuid.uuid4())
        inicio_r2 = ahora - timedelta(minutes=5)
        fin_r2 = ahora - timedelta(minutes=2)
        lote_r2 = {
            "dispositivo_id": "pwa-consecutiva-01",
            "enviado_en_dispositivo": ahora.isoformat(),
            "rondas": [
                {
                    "uuid_cliente": uuid_ronda_2,
                    "instalacion_id": str(self.instalacion_a.id),
                    "turno_id": str(self.turno_a.id),
                    "estado": "INCOMPLETA",
                    "iniciada_en_dispositivo": inicio_r2.isoformat(),
                    "finalizada_en_dispositivo": fin_r2.isoformat(),
                    "puntos_esperados": 2,
                }
            ],
            "marcajes": [
                {
                    "uuid_cliente": uuid_m3,
                    "ejecucion_ronda_uuid_cliente": uuid_ronda_2,
                    "turno_id": str(self.turno_a.id),
                    "instalacion_id": str(self.instalacion_a.id),
                    "punto_control_id": str(punto_a2.id),
                    "qr_escaneado": punto_a2.codigo_qr_firmado,
                    "registrado_en_dispositivo": (inicio_r2 + timedelta(minutes=1)).isoformat(),
                }
            ],
            "novedades": [],
        }
        resp2 = self.cliente.post(reverse("rondas:movil_sincronizar"), lote_r2, format="json")
        self.assertEqual(resp2.status_code, status.HTTP_200_OK)
        self.assertEqual(EjecucionRonda.objects.por_empresa(self.empresa_a).count(), 2)
        ronda2 = EjecucionRonda.objects.por_empresa(self.empresa_a).get(uuid_cliente=uuid_ronda_2)
        self.assertFalse(ronda2.tiene_novedad)
        self.assertEqual(ronda2.puntos_marcados, 1)
        self.assertEqual(ronda2.duracion_segundos, 180)

    def test_panel_filtros_novedad_superadmin_y_detalle_ronda_anti_idor(self) -> None:
        ahora = timezone.now()
        supervisor_a = Usuario.objects.create_user(
            username="sup_detalle_a",
            password="PasswordSegura123!",
            empresa=self.empresa_a,
            rol=Usuario.Rol.SUPERVISOR,
        )
        superadmin = Usuario.objects.create_user(
            username="superadmin_panel",
            password="PasswordSegura123!",
            empresa=None,
            rol=Usuario.Rol.SUPER_ADMINISTRADOR,
            is_superuser=True,
            is_staff=True,
        )
        guardia_b = Usuario.objects.create_user(
            username="guardia_b_panel",
            password="PasswordSegura123!",
            empresa=self.empresa_b,
            rol=Usuario.Rol.GUARDIA,
        )
        punto_a2 = PuntoControl.objects.create(
            empresa=self.empresa_a,
            instalacion=self.instalacion_a,
            codigo_interno="PTO-02",
            nombre="Sector Carga",
            orden_secuencial=2,
        )

        ronda_a_con_nov = EjecucionRonda.objects.create(
            empresa=self.empresa_a,
            uuid_cliente=uuid.uuid4(),
            instalacion=self.instalacion_a,
            guardia=self.guardia_a,
            estado=EjecucionRonda.Estado.FINALIZADA,
            iniciada_en_dispositivo=ahora - timedelta(minutes=20),
            finalizada_en_dispositivo=ahora - timedelta(minutes=10),
            duracion_segundos=600,
            puntos_esperados=2,
            puntos_marcados=1,
            tiene_novedad=True,
        )
        marcaje_a = RegistroRonda.objects.create(
            empresa=self.empresa_a,
            uuid_cliente=uuid.uuid4(),
            ejecucion_ronda=ronda_a_con_nov,
            instalacion=self.instalacion_a,
            punto_control=self.punto_a,
            guardia=self.guardia_a,
            qr_escaneado=self.punto_a.codigo_qr_firmado,
            latitud=Decimal("-33.366510"),
            longitud=Decimal("-70.728910"),
            precision_gps_metros=10.5,
            registrado_en_dispositivo=ahora - timedelta(minutes=18),
        )
        NovedadRonda.objects.create(
            empresa=self.empresa_a,
            uuid_cliente=uuid.uuid4(),
            ejecucion_ronda=ronda_a_con_nov,
            registro_ronda=marcaje_a,
            instalacion=self.instalacion_a,
            guardia=self.guardia_a,
            titulo="Luz apagada",
            descripcion="Foco exterior sin energía.",
            severidad=NovedadRonda.Severidad.MEDIA,
            registrado_en_dispositivo=ahora - timedelta(minutes=17),
        )

        ronda_a_sin_nov = EjecucionRonda.objects.create(
            empresa=self.empresa_a,
            uuid_cliente=uuid.uuid4(),
            instalacion=self.instalacion_a,
            guardia=self.guardia_a,
            estado=EjecucionRonda.Estado.FINALIZADA,
            iniciada_en_dispositivo=ahora - timedelta(minutes=5),
            finalizada_en_dispositivo=ahora - timedelta(minutes=1),
            duracion_segundos=240,
            puntos_esperados=2,
            puntos_marcados=2,
            tiene_novedad=False,
        )
        ronda_b = EjecucionRonda.objects.create(
            empresa=self.empresa_b,
            uuid_cliente=uuid.uuid4(),
            instalacion=self.instalacion_b,
            guardia=guardia_b,
            estado=EjecucionRonda.Estado.FINALIZADA,
            iniciada_en_dispositivo=ahora - timedelta(minutes=15),
            finalizada_en_dispositivo=ahora - timedelta(minutes=8),
            duracion_segundos=420,
            puntos_esperados=1,
            puntos_marcados=1,
            tiene_novedad=False,
        )

        # Supervisor A: filtros novedad=con / novedad=sin y bloqueo anti-IDOR de ?empresa=B
        self.client.force_login(supervisor_a)
        resp_con = self.client.get(
            reverse("panel:rondas_vivo"),
            {"novedad": "con", "empresa": str(self.empresa_b.id)},
        )
        self.assertEqual(resp_con.status_code, 200)
        ids_con = [r.id for r in resp_con.context["ejecuciones_ronda"]]
        self.assertEqual(ids_con, [ronda_a_con_nov.id])
        self.assertFalse(resp_con.context["es_superadmin"])
        self.assertEqual(resp_con.context["resumen"]["rondas_con_novedad"], 1)

        resp_sin = self.client.get(reverse("panel:rondas_vivo"), {"novedad": "sin"})
        self.assertEqual(resp_sin.status_code, 200)
        ids_sin = [r.id for r in resp_sin.context["ejecuciones_ronda"]]
        self.assertEqual(ids_sin, [ronda_a_sin_nov.id])

        # Detalle de ronda propia -> 200 con datos_mapa completos y puntos_faltantes
        resp_det_a = self.client.get(reverse("panel:detalle_ronda", args=[ronda_a_con_nov.id]))
        self.assertEqual(resp_det_a.status_code, 200)
        self.assertEqual(resp_det_a.context["ronda"].id, ronda_a_con_nov.id)
        self.assertTrue(resp_det_a.context["tiene_coordenadas_mapa"])
        self.assertEqual([p.id for p in resp_det_a.context["puntos_faltantes"]], [punto_a2.id])
        datos_mapa = resp_det_a.context["datos_mapa"]
        self.assertEqual(datos_mapa["ronda_id"], str(ronda_a_con_nov.id))
        self.assertEqual(len(datos_mapa["marcajes"]), 1)
        self.assertEqual(datos_mapa["marcajes"][0]["orden"], 1)
        self.assertTrue(datos_mapa["marcajes"][0]["tiene_gps"])
        self.assertTrue(datos_mapa["marcajes"][0]["tiene_novedad"])
        self.assertEqual(len(datos_mapa["marcajes"][0]["novedades"]), 1)

        # Anti-IDOR: Supervisor A intentando ver ronda de Empresa B -> 404
        resp_det_b_idor = self.client.get(reverse("panel:detalle_ronda", args=[ronda_b.id]))
        self.assertEqual(resp_det_b_idor.status_code, 404)

        # Guardia intentando ver detalle -> 403
        self.client.force_login(self.guardia_a)
        resp_det_guardia = self.client.get(reverse("panel:detalle_ronda", args=[ronda_a_con_nov.id]))
        self.assertEqual(resp_det_guardia.status_code, 403)

        # SuperAdmin: puede filtrar por empresa B y abrir detalle de ronda B
        self.client.force_login(superadmin)
        resp_sa_list = self.client.get(
            reverse("panel:supervision"), {"empresa": str(self.empresa_b.id)}
        )
        self.assertEqual(resp_sa_list.status_code, 200)
        self.assertTrue(resp_sa_list.context["es_superadmin"])
        self.assertEqual(
            [r.id for r in resp_sa_list.context["ejecuciones_ronda"]],
            [ronda_b.id],
        )

        resp_sa_det_b = self.client.get(reverse("panel:detalle_ronda", args=[ronda_b.id]))
        self.assertEqual(resp_sa_det_b.status_code, 200)
        self.assertFalse(resp_sa_det_b.context["tiene_coordenadas_mapa"])


class ModoDispositivoApiMovilTests(TestCase):
    """Pruebas integrales del Modo Dispositivo por Instalación, PIN hash y sincronización multi-guardia."""

    def setUp(self) -> None:
        self.cliente = APIClient()
        hoy = timezone.localdate()

        self.plan = PlanSuscripcion.objects.create(
            codigo="PRO_DISP",
            nombre="Plan Dispositivos",
            max_instalaciones=10,
            max_puntos_control=100,
            max_guardias=50,
        )
        self.empresa_a = Empresa.objects.create(
            razon_social="Seguridad Dispositivo Alfa SpA",
            rut_identificador="76.810.001-1",
            correo_contacto="disp@alfa.cl",
        )
        self.empresa_b = Empresa.objects.create(
            razon_social="Seguridad Dispositivo Beta SpA",
            rut_identificador="76.810.002-2",
            correo_contacto="disp@beta.cl",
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
        self.supervisor_a = Usuario.objects.create_user(
            username="sup_disp_a",
            password="PasswordSegura123!",
            empresa=self.empresa_a,
            rol=Usuario.Rol.SUPERVISOR,
        )
        self.inst_a1 = Instalacion.objects.create(
            empresa=self.empresa_a,
            codigo="DISP-A1",
            nombre="Edificio Central",
            latitud_referencia=Decimal("-33.437200"),
            longitud_referencia=Decimal("-70.650600"),
            radio_geocerca_metros=150,
        )
        self.inst_a2 = Instalacion.objects.create(
            empresa=self.empresa_a,
            codigo="DISP-A2",
            nombre="Bodega Periférica",
        )
        self.inst_b1 = Instalacion.objects.create(
            empresa=self.empresa_b,
            codigo="DISP-B1",
            nombre="Planta Beta",
        )
        self.punto_a1 = PuntoControl.objects.create(
            empresa=self.empresa_a,
            instalacion=self.inst_a1,
            codigo_interno="QR-01",
            nombre="Acceso Principal",
            latitud=Decimal("-33.437200"),
            longitud=Decimal("-70.650600"),
            requiere_foto=False,
        )
        self.guardia_1 = Usuario.objects.create_user(
            username="grd_pin_1",
            password=None,
            empresa=self.empresa_a,
            rol=Usuario.Rol.GUARDIA,
            first_name="Juan",
            last_name="Pérez",
            rut_documento="17.123.456-7",
            pin_ronda="1712",
        )
        self.guardia_2 = Usuario.objects.create_user(
            username="grd_pin_2",
            password=None,
            empresa=self.empresa_a,
            rol=Usuario.Rol.GUARDIA,
            first_name="María",
            last_name="González",
            rut_documento="19.876.543-2",
            pin_ronda="1987",
        )
        self.guardia_restringido = Usuario.objects.create_user(
            username="grd_pin_rest",
            password=None,
            empresa=self.empresa_a,
            rol=Usuario.Rol.GUARDIA,
            first_name="Solo",
            last_name="Bodega",
            rut_documento="15.555.555-5",
            pin_ronda="1555",
        )
        self.guardia_restringido.instalaciones_asignadas.set([self.inst_a2])
        self.guardia_b = Usuario.objects.create_user(
            username="grd_pin_b",
            password=None,
            empresa=self.empresa_b,
            rol=Usuario.Rol.GUARDIA,
            first_name="Guardia",
            last_name="Beta",
            rut_documento="16.111.222-3",
            pin_ronda="1611",
        )

    def test_calcular_pin_hash_formula_canonica(self) -> None:
        import hashlib

        from aplicaciones.cuentas.servicios import calcular_pin_hash

        esperado = hashlib.sha256(
            f"centriq-pin-v1:{str(self.empresa_a.id).lower()}:1712".encode("utf-8")
        ).hexdigest()
        obtenido = calcular_pin_hash(self.empresa_a.id, "1712")
        self.assertEqual(obtenido, esperado)
        self.assertEqual(len(obtenido), 64)

    def test_vincular_codigo_precarga_sin_secretos_sincronizar_revocar_y_contrato(self) -> None:
        from aplicaciones.cuentas.servicios import calcular_pin_hash
        from aplicaciones.operaciones.servicios import (
            crear_dispositivo_instalacion_empresa,
            revocar_dispositivo_instalacion_empresa,
        )

        # 1. Generar código de vinculación desde servicio y canjear vía API pública
        dispositivo, codigo = crear_dispositivo_instalacion_empresa(
            self.empresa_a,
            instalacion_id=self.inst_a1.id,
            nombre_dispositivo="Celular Garita 1",
            actor=self.supervisor_a,
        )
        url_vincular = reverse("rondas:movil_vincular_dispositivo")
        resp_vinc = self.cliente.post(
            url_vincular,
            {"codigo_vinculacion": codigo, "nombre_dispositivo": "Samsung Garita 1"},
            format="json",
        )
        self.assertEqual(resp_vinc.status_code, status.HTTP_200_OK)
        token_disp = resp_vinc.data["token_dispositivo"]
        self.assertTrue(len(token_disp) >= 32)
        self.assertEqual(resp_vinc.data["empresa"]["sal_pin"], str(self.empresa_a.id).lower())
        self.assertEqual(resp_vinc.data["instalacion"]["id"], str(self.inst_a1.id))
        self.assertTrue(
            AuditoriaAccion.objects.filter(
                empresa=self.empresa_a,
                accion="DISPOSITIVO_VINCULADO",
                entidad_id=str(dispositivo.id),
            ).exists()
        )

        # Reutilizar código ya canjeado -> 400
        resp_reuso = self.cliente.post(
            url_vincular, {"codigo_vinculacion": codigo}, format="json"
        )
        self.assertEqual(resp_reuso.status_code, status.HTTP_400_BAD_REQUEST)

        # 2. GET /api/v1/movil/precarga/ con X-Dispositivo-Token
        url_precarga = reverse("rondas:movil_precarga")
        resp_prec = self.cliente.get(
            url_precarga, HTTP_X_DISPOSITIVO_TOKEN=token_disp
        )
        self.assertEqual(resp_prec.status_code, status.HTTP_200_OK)
        self.assertEqual(resp_prec.data["modo"], "DISPOSITIVO")
        self.assertEqual(resp_prec.data["version_esquema"], "2.0")
        self.assertIsNone(resp_prec.data["guardia"])
        self.assertEqual(resp_prec.data["instalacion"]["id"], str(self.inst_a1.id))
        self.assertEqual(len(resp_prec.data["instalaciones"]), 1)

        # Verificar que guardias incluye a guardia_1 y guardia_2, excluye a guardia_restringido y guardia_b
        ids_guardias = {g["id"] for g in resp_prec.data["guardias"]}
        self.assertEqual(ids_guardias, {str(self.guardia_1.id), str(self.guardia_2.id)})
        for g_item in resp_prec.data["guardias"]:
            self.assertNotIn("pin_ronda", g_item)
            self.assertNotIn("rut_documento", g_item)
            if g_item["id"] == str(self.guardia_1.id):
                self.assertEqual(
                    g_item["pin_hash"], calcular_pin_hash(self.empresa_a.id, "1712")
                )

        # También funciona con Authorization: Dispositivo <token>
        resp_prec_alias = self.cliente.get(
            url_precarga, HTTP_AUTHORIZATION=f"Dispositivo {token_disp}"
        )
        self.assertEqual(resp_prec_alias.status_code, status.HTTP_200_OK)

        # 3. POST /api/v1/movil/sincronizar/ con dos guardias distintos + rechazo de guardia ajeno/restringido
        ahora = timezone.now()
        ronda_uuid_1 = str(uuid.uuid4())
        marcaje_uuid_1 = str(uuid.uuid4())
        novedad_uuid_2 = str(uuid.uuid4())
        ronda_uuid_ajeno = str(uuid.uuid4())
        ronda_uuid_otra_inst = str(uuid.uuid4())

        payload_sync = {
            "dispositivo_id": str(dispositivo.id),
            "enviado_en_dispositivo": ahora.isoformat(),
            "guardia_id": str(self.guardia_1.id),
            "rondas": [
                {
                    "uuid_cliente": ronda_uuid_1,
                    "instalacion_id": str(self.inst_a1.id),
                    "guardia_id": str(self.guardia_1.id),
                    "estado": "FINALIZADA",
                    "iniciada_en_dispositivo": (ahora - timedelta(minutes=10)).isoformat(),
                    "finalizada_en_dispositivo": ahora.isoformat(),
                    "puntos_esperados": 1,
                    "puntos_marcados": 1,
                },
                {
                    "uuid_cliente": ronda_uuid_ajeno,
                    "instalacion_id": str(self.inst_a1.id),
                    "guardia_id": str(self.guardia_b.id),
                    "estado": "FINALIZADA",
                    "iniciada_en_dispositivo": ahora.isoformat(),
                },
                {
                    "uuid_cliente": ronda_uuid_otra_inst,
                    "instalacion_id": str(self.inst_a2.id),
                    "guardia_id": str(self.guardia_1.id),
                    "estado": "FINALIZADA",
                    "iniciada_en_dispositivo": ahora.isoformat(),
                },
            ],
            "marcajes": [
                {
                    "uuid_cliente": marcaje_uuid_1,
                    "ejecucion_ronda_uuid_cliente": ronda_uuid_1,
                    "instalacion_id": str(self.inst_a1.id),
                    "punto_control_id": str(self.punto_a1.id),
                    "qr_escaneado": self.punto_a1.codigo_qr_firmado,
                    "registrado_en_dispositivo": (ahora - timedelta(minutes=5)).isoformat(),
                },
            ],
            "novedades": [
                {
                    "uuid_cliente": novedad_uuid_2,
                    "guardia_id": str(self.guardia_2.id),
                    "instalacion_id": str(self.inst_a1.id),
                    "categoria": "INFRAESTRUCTURA",
                    "severidad": "ALTA",
                    "titulo": "Luminaria apagada",
                    "descripcion": "Poste sector acceso principal sin energía.",
                    "registrado_en_dispositivo": ahora.isoformat(),
                },
            ],
        }
        url_sync = reverse("rondas:movil_sincronizar")
        resp_sync = self.cliente.post(
            url_sync,
            payload_sync,
            format="json",
            HTTP_X_DISPOSITIVO_TOKEN=token_disp,
        )
        self.assertEqual(resp_sync.status_code, status.HTTP_200_OK)
        self.assertEqual(resp_sync.data["resumen"]["rondas_creadas"], 1)
        self.assertEqual(resp_sync.data["resumen"]["rondas_rechazadas"], 2)
        self.assertEqual(resp_sync.data["resumen"]["marcajes_creados"], 1)
        self.assertEqual(resp_sync.data["resumen"]["novedades_creadas"], 1)

        ronda_bd = EjecucionRonda.objects.get(uuid_cliente=ronda_uuid_1)
        self.assertEqual(ronda_bd.guardia_id, self.guardia_1.id)
        self.assertEqual(ronda_bd.dispositivo_id, dispositivo.id)
        marcaje_bd = RegistroRonda.objects.get(uuid_cliente=marcaje_uuid_1)
        self.assertEqual(marcaje_bd.guardia_id, self.guardia_1.id)
        novedad_bd = NovedadRonda.objects.get(uuid_cliente=novedad_uuid_2)
        self.assertEqual(novedad_bd.guardia_id, self.guardia_2.id)

        # 4. Contrato suspendido -> 403 en precarga y sincronizar
        self.contrato_a.estado = ContratoEmpresa.Estado.SUSPENDIDO
        self.contrato_a.save(update_fields=["estado"])
        self.assertEqual(
            self.cliente.get(url_precarga, HTTP_X_DISPOSITIVO_TOKEN=token_disp).status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.cliente.post(
                url_sync, payload_sync, format="json", HTTP_X_DISPOSITIVO_TOKEN=token_disp
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.contrato_a.estado = ContratoEmpresa.Estado.ACTIVO
        self.contrato_a.save(update_fields=["estado"])

        # 5. Dispositivo revocado -> 401 en precarga y sincronizar
        revocar_dispositivo_instalacion_empresa(
            self.empresa_a, dispositivo_id=dispositivo.id, actor=self.supervisor_a
        )
        self.assertEqual(
            self.cliente.get(url_precarga, HTTP_X_DISPOSITIVO_TOKEN=token_disp).status_code,
            status.HTTP_401_UNAUTHORIZED,
        )
        self.assertEqual(
            self.cliente.post(
                url_sync, payload_sync, format="json", HTTP_X_DISPOSITIVO_TOKEN=token_disp
            ).status_code,
            status.HTTP_401_UNAUTHORIZED,
        )

    def test_vinculacion_directa_supervisor_y_shell_pwa_sin_sesion(self) -> None:
        url_vincular = reverse("rondas:movil_vincular_dispositivo")

        # Anónimo sin código -> 401
        resp_anon = self.cliente.post(
            url_vincular, {"instalacion_id": str(self.inst_a1.id)}, format="json"
        )
        self.assertEqual(resp_anon.status_code, status.HTTP_401_UNAUTHORIZED)

        # Supervisor autenticado vincula directo -> 200
        self.cliente.force_authenticate(user=self.supervisor_a)
        resp_dir = self.cliente.post(
            url_vincular,
            {"instalacion_id": str(self.inst_a1.id), "nombre_dispositivo": "Tablet Recepción"},
            format="json",
        )
        self.assertEqual(resp_dir.status_code, status.HTTP_200_OK)
        self.assertTrue(resp_dir.data["token_dispositivo"])

        # Cross-tenant: supervisor A intentando vincular instalación de Empresa B -> 403
        resp_cross = self.cliente.post(
            url_vincular, {"instalacion_id": str(self.inst_b1.id)}, format="json"
        )
        self.assertEqual(resp_cross.status_code, status.HTTP_403_FORBIDDEN)

        # GET /pwa/ sin sesión Django -> 200 (modo dispositivo sin login)
        resp_pwa = self.client.get(reverse("pwa:ronda"))
        self.assertEqual(resp_pwa.status_code, 200)


class EvidenciasMultimediaYSinNovedadTests(TestCase):
    """Valida múltiples fotos, audio móvil, marcaje S/N, idempotencia y aislamiento multi-empresa."""

    def setUp(self) -> None:
        import tempfile

        self._tmp_media = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp_media.cleanup)
        self._override = self.settings(MEDIA_ROOT=self._tmp_media.name)
        self._override.enable()
        self.addCleanup(self._override.disable)

        self.cliente = APIClient()
        hoy = timezone.localdate()
        ahora = timezone.now()

        self.plan = PlanSuscripcion.objects.create(
            codigo="PRO-MM",
            nombre="Plan Multimedia",
            max_instalaciones=10,
            max_puntos_control=200,
            max_guardias=50,
        )
        self.empresa_a = Empresa.objects.create(
            razon_social="Seguridad Alfa SpA",
            rut_identificador="76.555.111-1",
            correo_contacto="ops@alfa.cl",
        )
        self.empresa_b = Empresa.objects.create(
            razon_social="Seguridad Beta SpA",
            rut_identificador="76.555.222-2",
            correo_contacto="ops@beta.cl",
        )
        ContratoEmpresa.objects.create(
            empresa=self.empresa_a,
            plan=self.plan,
            estado=ContratoEmpresa.Estado.ACTIVO,
            fecha_inicio=hoy - timedelta(days=5),
            fecha_vencimiento=hoy + timedelta(days=60),
        )
        ContratoEmpresa.objects.create(
            empresa=self.empresa_b,
            plan=self.plan,
            estado=ContratoEmpresa.Estado.ACTIVO,
            fecha_inicio=hoy - timedelta(days=5),
            fecha_vencimiento=hoy + timedelta(days=60),
        )
        self.guardia_a = Usuario.objects.create_user(
            username="guardia_mm_a",
            password="PasswordSegura123!",
            empresa=self.empresa_a,
            rol=Usuario.Rol.GUARDIA,
        )
        self.supervisor_a = Usuario.objects.create_user(
            username="sup_mm_a",
            password="PasswordSegura123!",
            empresa=self.empresa_a,
            rol=Usuario.Rol.SUPERVISOR,
        )
        self.supervisor_b = Usuario.objects.create_user(
            username="sup_mm_b",
            password="PasswordSegura123!",
            empresa=self.empresa_b,
            rol=Usuario.Rol.SUPERVISOR,
        )
        self.inst_a = Instalacion.objects.create(
            empresa=self.empresa_a,
            codigo="INST-MM-A",
            nombre="Planta Alfa",
        )
        self.inst_b = Instalacion.objects.create(
            empresa=self.empresa_b,
            codigo="INST-MM-B",
            nombre="Planta Beta",
        )
        self.punto_a1 = PuntoControl.objects.create(
            empresa=self.empresa_a,
            instalacion=self.inst_a,
            codigo_interno="P-01",
            nombre="Acceso Norte",
            requiere_foto=False,
        )
        self.punto_a2 = PuntoControl.objects.create(
            empresa=self.empresa_a,
            instalacion=self.inst_a,
            codigo_interno="P-02",
            nombre="Bodega Sur",
            requiere_foto=False,
        )
        self.ahora = ahora
        self.cliente.force_authenticate(user=self.guardia_a)

    @staticmethod
    def _audio_b64(cabecera: bytes, relleno: int = 32) -> str:
        return base64.b64encode(cabecera + (b"\x00" * relleno)).decode("ascii")

    def test_sincronizar_multiples_fotos_audio_sin_novedad_e_idempotencia(self) -> None:
        url = reverse("rondas:movil_sincronizar")
        ronda_uuid = str(uuid.uuid4())
        marcaje_sn_uuid = str(uuid.uuid4())
        marcaje_nov_uuid = str(uuid.uuid4())
        novedad_uuid = str(uuid.uuid4())
        foto1_uuid = str(uuid.uuid4())
        foto2_uuid = str(uuid.uuid4())

        payload = {
            "dispositivo_id": "pwa-test-mm",
            "enviado_en_dispositivo": self.ahora.isoformat(),
            "rondas": [
                {
                    "uuid_cliente": ronda_uuid,
                    "instalacion_id": str(self.inst_a.id),
                    "estado": "FINALIZADA",
                    "iniciada_en_dispositivo": (self.ahora - timedelta(minutes=10)).isoformat(),
                    "finalizada_en_dispositivo": self.ahora.isoformat(),
                    "puntos_esperados": 2,
                    "puntos_marcados": 2,
                }
            ],
            "marcajes": [
                {
                    "uuid_cliente": marcaje_sn_uuid,
                    "ejecucion_ronda_uuid_cliente": ronda_uuid,
                    "instalacion_id": str(self.inst_a.id),
                    "punto_control_id": str(self.punto_a1.id),
                    "qr_escaneado": self.punto_a1.codigo_qr_firmado,
                    "sin_novedad": True,
                    "registrado_en_dispositivo": (self.ahora - timedelta(minutes=8)).isoformat(),
                },
                {
                    "uuid_cliente": marcaje_nov_uuid,
                    "ejecucion_ronda_uuid_cliente": ronda_uuid,
                    "instalacion_id": str(self.inst_a.id),
                    "punto_control_id": str(self.punto_a2.id),
                    "qr_escaneado": self.punto_a2.codigo_qr_firmado,
                    "sin_novedad": True,  # Debe forzarse a False al asociarse la novedad
                    "registrado_en_dispositivo": (self.ahora - timedelta(minutes=4)).isoformat(),
                },
            ],
            "novedades": [
                {
                    "uuid_cliente": novedad_uuid,
                    "ejecucion_ronda_uuid_cliente": ronda_uuid,
                    "registro_ronda_uuid_cliente": marcaje_nov_uuid,
                    "instalacion_id": str(self.inst_a.id),
                    "severidad": "ALTA",
                    "titulo": "Luminaria dañada",
                    "descripcion": "Se detectó foco apagado con evidencia fotográfica y audio.",
                    "fotos": [
                        {
                            "uuid_cliente": foto2_uuid,
                            "orden": 2,
                            "evidencia_base64": _crear_imagen_base64("PNG"),
                            "evidencia_mime": "image/png",
                        },
                        {
                            "uuid_cliente": foto1_uuid,
                            "orden": 1,
                            "evidencia_base64": _crear_imagen_base64("JPEG"),
                            "evidencia_mime": "image/jpeg",
                        },
                    ],
                    "audio_base64": "data:audio/webm;codecs=opus;base64,"
                    + self._audio_b64(b"\x1a\x45\xdf\xa3"),
                    "audio_mime": "audio/webm;codecs=opus",
                    "registrado_en_dispositivo": (self.ahora - timedelta(minutes=3)).isoformat(),
                }
            ],
        }

        resp1 = self.cliente.post(url, payload, format="json")
        self.assertEqual(resp1.status_code, status.HTTP_200_OK)
        self.assertEqual(resp1.data["resumen"]["marcajes_creados"], 2)
        self.assertEqual(resp1.data["resumen"]["novedades_creadas"], 1)

        reg_sn = RegistroRonda.objects.get(empresa=self.empresa_a, uuid_cliente=marcaje_sn_uuid)
        reg_nov = RegistroRonda.objects.get(empresa=self.empresa_a, uuid_cliente=marcaje_nov_uuid)
        self.assertTrue(reg_sn.sin_novedad)
        self.assertFalse(reg_nov.sin_novedad)

        nov = NovedadRonda.objects.get(empresa=self.empresa_a, uuid_cliente=novedad_uuid)
        self.assertTrue(bool(nov.audio_novedad))
        self.assertTrue(nov.audio_novedad.name.endswith(".webm"))
        self.assertIn(f"evidencias/{self.empresa_a.id}/audios/", nov.audio_novedad.name)

        fotos_db = list(FotoNovedad.objects.por_empresa(self.empresa_a).filter(novedad=nov))
        self.assertEqual(len(fotos_db), 2)
        self.assertEqual([f.orden for f in fotos_db], [1, 2])
        self.assertEqual(str(fotos_db[0].uuid_cliente), foto1_uuid)
        self.assertEqual(str(fotos_db[1].uuid_cliente), foto2_uuid)
        self.assertEqual(len(nov.galeria_fotos), 2)
        self.assertEqual([g["orden"] for g in nov.galeria_fotos], [1, 2])

        # Reenvío idempotente: no duplica novedad, fotos ni marcajes
        resp2 = self.cliente.post(url, payload, format="json")
        self.assertEqual(resp2.status_code, status.HTTP_200_OK)
        self.assertEqual(resp2.data["resumen"]["marcajes_duplicados"], 2)
        self.assertEqual(resp2.data["resumen"]["novedades_duplicadas"], 1)
        self.assertEqual(NovedadRonda.objects.por_empresa(self.empresa_a).count(), 1)
        self.assertEqual(FotoNovedad.objects.por_empresa(self.empresa_a).count(), 2)

        # Detalle de ronda: precarga fotos y audio y bloquea IDOR desde Empresa B
        ronda_obj = EjecucionRonda.objects.get(empresa=self.empresa_a, uuid_cliente=ronda_uuid)
        url_detalle = reverse("panel:detalle_ronda", args=[ronda_obj.id])

        self.client.force_login(self.supervisor_a)
        resp_det = self.client.get(url_detalle)
        self.assertEqual(resp_det.status_code, 200)
        self.assertContains(resp_det, "S/N — Sin novedad")
        self.assertContains(resp_det, "reproductor-audio-novedad")
        self.assertContains(resp_det, nov.audio_novedad.url)
        self.assertEqual(len(resp_det.context["datos_mapa"]["marcajes"]), 2)
        self.assertTrue(resp_det.context["datos_mapa"]["marcajes"][0]["sin_novedad"])
        self.assertFalse(resp_det.context["datos_mapa"]["marcajes"][1]["sin_novedad"])
        nov_mapa = resp_det.context["datos_mapa"]["marcajes"][1]["novedades"][0]
        self.assertEqual(len(nov_mapa["fotos_urls"]), 2)
        self.assertIsNotNone(nov_mapa["audio_url"])

        # Anti-IDOR desde Empresa B -> 404
        self.client.force_login(self.supervisor_b)
        resp_idor = self.client.get(url_detalle)
        self.assertEqual(resp_idor.status_code, 404)

    def test_validacion_mime_magic_bytes_tamano_y_atomicidad(self) -> None:
        url = reverse("rondas:movil_sincronizar")

        # 1. Audio con magic bytes falsos (MIME webm pero contenido texto plano) -> RECHAZADO
        payload_audio_falso = {
            "dispositivo_id": "pwa-test-mm",
            "enviado_en_dispositivo": self.ahora.isoformat(),
            "novedades": [
                {
                    "uuid_cliente": str(uuid.uuid4()),
                    "instalacion_id": str(self.inst_a.id),
                    "titulo": "Audio inválido",
                    "descripcion": "Contenido adulterado",
                    "audio_base64": base64.b64encode(b"NO_ES_UN_AUDIO_VALIDO_12345").decode("ascii"),
                    "audio_mime": "audio/webm",
                    "registrado_en_dispositivo": self.ahora.isoformat(),
                }
            ],
        }
        resp_af = self.cliente.post(url, payload_audio_falso, format="json")
        self.assertEqual(resp_af.status_code, status.HTTP_200_OK)
        self.assertEqual(resp_af.data["novedades"][0]["estado"], "RECHAZADO")
        self.assertEqual(NovedadRonda.objects.count(), 0)

        # 2. Formatos OGG, M4A y MP3 válidos son aceptados
        for mime, cabecera, ext in [
            ("audio/ogg;codecs=opus", b"OggS\x00\x02", ".ogg"),
            ("audio/mp4", b"\x00\x00\x00\x18ftypM4A ", ".m4a"),
            ("audio/mpeg", b"ID3\x03\x00\x00\x00", ".mp3"),
        ]:
            nov_uid = str(uuid.uuid4())
            resp_ok = self.cliente.post(
                url,
                {
                    "dispositivo_id": "pwa-test-mm",
                    "enviado_en_dispositivo": self.ahora.isoformat(),
                    "novedades": [
                        {
                            "uuid_cliente": nov_uid,
                            "instalacion_id": str(self.inst_a.id),
                            "titulo": f"Audio {ext}",
                            "descripcion": "Prueba formato válido",
                            "audio_base64": self._audio_b64(cabecera),
                            "audio_mime": mime,
                            "registrado_en_dispositivo": self.ahora.isoformat(),
                        }
                    ],
                },
                format="json",
            )
            self.assertEqual(resp_ok.status_code, status.HTTP_200_OK)
            self.assertEqual(resp_ok.data["novedades"][0]["estado"], "CREADO")
            nov_obj = NovedadRonda.objects.get(empresa=self.empresa_a, uuid_cliente=nov_uid)
            self.assertTrue(nov_obj.audio_novedad.name.endswith(ext))

        # 3. Audio excede tamaño máximo configurado -> RECHAZADO
        with self.settings(CENTRIQ_MAX_BYTES_AUDIO=20):
            resp_grande = self.cliente.post(
                url,
                {
                    "dispositivo_id": "pwa-test-mm",
                    "enviado_en_dispositivo": self.ahora.isoformat(),
                    "novedades": [
                        {
                            "uuid_cliente": str(uuid.uuid4()),
                            "instalacion_id": str(self.inst_a.id),
                            "titulo": "Audio grande",
                            "descripcion": "Supera límite",
                            "audio_base64": self._audio_b64(b"\x1a\x45\xdf\xa3", relleno=40),
                            "audio_mime": "audio/webm",
                            "registrado_en_dispositivo": self.ahora.isoformat(),
                        }
                    ],
                },
                format="json",
            )
            self.assertEqual(resp_grande.status_code, status.HTTP_200_OK)
            self.assertEqual(resp_grande.data["novedades"][0]["estado"], "RECHAZADO")

        # 4. Atomicidad: si la 2da foto de `fotos` es corrupta, no se persiste ni novedad ni 1ra foto
        antes_nov = NovedadRonda.objects.count()
        antes_fotos = FotoNovedad.objects.count()
        resp_corrupta = self.cliente.post(
            url,
            {
                "dispositivo_id": "pwa-test-mm",
                "enviado_en_dispositivo": self.ahora.isoformat(),
                "novedades": [
                    {
                        "uuid_cliente": str(uuid.uuid4()),
                        "instalacion_id": str(self.inst_a.id),
                        "titulo": "Foto corrupta en galería",
                        "descripcion": "Segunda foto malformada",
                        "fotos": [
                            {
                                "uuid_cliente": str(uuid.uuid4()),
                                "orden": 1,
                                "evidencia_base64": _crear_imagen_base64("JPEG"),
                                "evidencia_mime": "image/jpeg",
                            },
                            {
                                "uuid_cliente": str(uuid.uuid4()),
                                "orden": 2,
                                "evidencia_base64": base64.b64encode(b"NO_ES_IMAGEN").decode("ascii"),
                                "evidencia_mime": "image/jpeg",
                            },
                        ],
                        "registrado_en_dispositivo": self.ahora.isoformat(),
                    }
                ],
            },
            format="json",
        )
        self.assertEqual(resp_corrupta.status_code, status.HTTP_200_OK)
        self.assertEqual(resp_corrupta.data["novedades"][0]["estado"], "RECHAZADO")
        self.assertEqual(NovedadRonda.objects.count(), antes_nov)
        self.assertEqual(FotoNovedad.objects.count(), antes_fotos)

        # 5. Más de 5 fotos o uuid_cliente duplicado en fotos -> 400 Bad Request
        seis_fotos = [
            {
                "uuid_cliente": str(uuid.uuid4()),
                "orden": i,
                "evidencia_base64": _crear_imagen_base64("JPEG"),
                "evidencia_mime": "image/jpeg",
            }
            for i in range(1, 7)
        ]
        resp_max = self.cliente.post(
            url,
            {
                "dispositivo_id": "pwa-test-mm",
                "enviado_en_dispositivo": self.ahora.isoformat(),
                "novedades": [
                    {
                        "uuid_cliente": str(uuid.uuid4()),
                        "instalacion_id": str(self.inst_a.id),
                        "titulo": "Exceso fotos",
                        "descripcion": "Más de 5 fotos",
                        "fotos": seis_fotos,
                        "registrado_en_dispositivo": self.ahora.isoformat(),
                    }
                ],
            },
            format="json",
        )
        self.assertEqual(resp_max.status_code, status.HTTP_400_BAD_REQUEST)

        # 6. Aislamiento de modelo FotoNovedad.clean() entre empresas
        nov_a = NovedadRonda.objects.por_empresa(self.empresa_a).first()
        assert nov_a is not None
        from django.core.exceptions import ValidationError as DjangoValidationError

        foto_cross = FotoNovedad(
            empresa=self.empresa_b,
            novedad=nov_a,
            uuid_cliente=uuid.uuid4(),
            orden=1,
        )
        with self.assertRaises(DjangoValidationError):
            foto_cross.clean()
