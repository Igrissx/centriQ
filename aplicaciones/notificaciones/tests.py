"""Pruebas automatizadas de alertas, Celery, resiliencia offline y aislamiento multi-empresa."""
from __future__ import annotations

import base64
import io
import tempfile
import uuid
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone
from PIL import Image
from rest_framework.test import APIClient

from aplicaciones.contratos.models import ContratoEmpresa, PlanSuscripcion
from aplicaciones.cuentas.models import Empresa, Usuario
from aplicaciones.notificaciones.models import AvisoSistema
from aplicaciones.notificaciones.servicios import (
    detectar_rondas_atrasadas,
    notificar_novedad_inmediata,
    procesar_vencimiento_contratos,
)
from aplicaciones.notificaciones.tareas import (
    despachar_alerta_novedad_inmediata,
    verificar_rondas_atrasadas,
    verificar_vencimiento_contratos,
)
from aplicaciones.operaciones.models import Instalacion, PuntoControl, Turno
from aplicaciones.rondas.models import NovedadRonda, RegistroRonda
from aplicaciones.rondas.servicios import sincronizar_lote_movil


def _generar_imagen_jpeg_bytes() -> bytes:
    """Genera una imagen JPEG mínima válida en memoria para pruebas de evidencia."""
    buffer = io.BytesIO()
    img = Image.new("RGB", (32, 32), color=(13, 148, 136))
    img.save(buffer, format="JPEG")
    return buffer.getvalue()


class BasePruebasAlertasCentriQ(TestCase):
    """Base con datos multi-empresa aislados (Empresa Alfa y Empresa Beta)."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls._dir_media = tempfile.TemporaryDirectory()
        cls._override_media = override_settings(
            MEDIA_ROOT=cls._dir_media.name,
            EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
            CENTRIQ_URL_BASE="https://app.centriq.cl",
        )
        cls._override_media.enable()

    @classmethod
    def tearDownClass(cls) -> None:
        cls._override_media.disable()
        cls._dir_media.cleanup()
        super().tearDownClass()

    def setUp(self) -> None:
        mail.outbox.clear()
        self.hoy = timezone.localdate()
        self.ahora = timezone.now()

        self.plan = PlanSuscripcion.objects.create(
            codigo="PRO-TEST",
            nombre="Plan Profesional",
            max_instalaciones=10,
            max_puntos_control=100,
            max_guardias=30,
        )

        # SuperAdministrador transversal
        self.superadmin = Usuario.objects.create_superuser(
            username="superadmin_centriq",
            email="superadmin@centriq.cl",
            password="ClaveSeguraSuper2026!",
            rol=Usuario.Rol.SUPER_ADMINISTRADOR,
        )

        # Empresa Alfa
        self.empresa_alfa = Empresa.objects.create(
            razon_social="Seguridad Alfa SpA",
            nombre_fantasia="Alfa Seguridad",
            rut_identificador="76.111.111-1",
            correo_contacto="contacto@alfa.cl",
            activa=True,
        )
        self.contrato_alfa = ContratoEmpresa.objects.create(
            empresa=self.empresa_alfa,
            plan=self.plan,
            estado=ContratoEmpresa.Estado.ACTIVO,
            fecha_inicio=self.hoy - timedelta(days=30),
            fecha_vencimiento=self.hoy + timedelta(days=60),
            dias_aviso_previo=15,
            bloqueo_automatico=True,
        )
        self.admin_alfa = Usuario.objects.create_user(
            username="admin_alfa",
            email="admin@alfa.cl",
            password="ClaveSeguraAdmin2026!",
            empresa=self.empresa_alfa,
            rol=Usuario.Rol.ADMINISTRADOR_EMPRESA,
        )
        self.supervisor_alfa = Usuario.objects.create_user(
            username="supervisor_alfa",
            email="supervisor@alfa.cl",
            password="ClaveSeguraSuperv2026!",
            empresa=self.empresa_alfa,
            rol=Usuario.Rol.SUPERVISOR,
            first_name="Camila",
            last_name="Rojas",
        )
        self.guardia_alfa = Usuario.objects.create_user(
            username="guardia_alfa",
            email="guardia@alfa.cl",
            password="ClaveSeguraGuardia2026!",
            empresa=self.empresa_alfa,
            rol=Usuario.Rol.GUARDIA,
            first_name="Pedro",
            last_name="Soto",
        )
        self.instalacion_alfa = Instalacion.objects.create(
            empresa=self.empresa_alfa,
            codigo="ALFA-01",
            nombre="Planta Norte Alfa",
            latitud_referencia=Decimal("-33.448890"),
            longitud_referencia=Decimal("-70.669265"),
            radio_geocerca_metros=200,
            tolerancia_atraso_minutos=15,
            activa=True,
        )
        self.punto_alfa = PuntoControl.objects.create(
            empresa=self.empresa_alfa,
            instalacion=self.instalacion_alfa,
            codigo_interno="PTO-01",
            nombre="Acceso Principal",
            orden_secuencial=1,
            latitud=Decimal("-33.448900"),
            longitud=Decimal("-70.669250"),
            activo=True,
        )
        self.turno_alfa = Turno.objects.create(
            empresa=self.empresa_alfa,
            instalacion=self.instalacion_alfa,
            guardia=self.guardia_alfa,
            inicio_programado=self.ahora - timedelta(hours=2),
            fin_programado=self.ahora + timedelta(hours=6),
            intervalo_ronda_minutos=60,
            tolerancia_atraso_minutos=15,
            estado=Turno.Estado.EN_CURSO,
        )

        # Empresa Beta (para pruebas de aislamiento estricto)
        self.empresa_beta = Empresa.objects.create(
            razon_social="Vigilancia Beta Ltda",
            nombre_fantasia="Beta Vigilancia",
            rut_identificador="76.222.222-2",
            correo_contacto="contacto@beta.cl",
            activa=True,
        )
        self.contrato_beta = ContratoEmpresa.objects.create(
            empresa=self.empresa_beta,
            plan=self.plan,
            estado=ContratoEmpresa.Estado.ACTIVO,
            fecha_inicio=self.hoy - timedelta(days=30),
            fecha_vencimiento=self.hoy + timedelta(days=60),
            dias_aviso_previo=15,
            bloqueo_automatico=True,
        )
        self.supervisor_beta = Usuario.objects.create_user(
            username="supervisor_beta",
            email="supervisor@beta.cl",
            password="ClaveSeguraBeta2026!",
            empresa=self.empresa_beta,
            rol=Usuario.Rol.SUPERVISOR,
        )
        self.guardia_beta = Usuario.objects.create_user(
            username="guardia_beta",
            email="guardia@beta.cl",
            password="ClaveSeguraBeta2026!",
            empresa=self.empresa_beta,
            rol=Usuario.Rol.GUARDIA,
        )
        self.instalacion_beta = Instalacion.objects.create(
            empresa=self.empresa_beta,
            codigo="BETA-01",
            nombre="Bodega Sur Beta",
            activa=True,
        )
        self.punto_beta = PuntoControl.objects.create(
            empresa=self.empresa_beta,
            instalacion=self.instalacion_beta,
            codigo_interno="B-01",
            nombre="Portón Carga Beta",
            activo=True,
        )
        self.turno_beta = Turno.objects.create(
            empresa=self.empresa_beta,
            instalacion=self.instalacion_beta,
            guardia=self.guardia_beta,
            inicio_programado=self.ahora - timedelta(minutes=20),
            fin_programado=self.ahora + timedelta(hours=6),
            intervalo_ronda_minutos=60,
            tolerancia_atraso_minutos=15,
            estado=Turno.Estado.EN_CURSO,
        )


class PruebasConfiguracionCeleryBeat(TestCase):
    """Verifica la programación de tareas periódicas en Celery Beat."""

    def test_celery_beat_schedule_contiene_tareas_obligatorias(self) -> None:
        schedule = settings.CELERY_BEAT_SCHEDULE
        self.assertIn("verificar-rondas-atrasadas-cada-5-min", schedule)
        self.assertEqual(
            schedule["verificar-rondas-atrasadas-cada-5-min"]["task"],
            "notificaciones.verificar_rondas_atrasadas",
        )
        self.assertIn("verificar-vencimiento-contratos-diario", schedule)
        self.assertEqual(
            schedule["verificar-vencimiento-contratos-diario"]["task"],
            "notificaciones.verificar_vencimiento_contratos",
        )


class PruebasDeteccionRondasAtrasadas(BasePruebasAlertasCentriQ):
    """Pruebas del monitor de rondas atrasadas, deduplicación y correo al supervisor."""

    def test_detecta_atraso_crea_aviso_critico_envia_correo_y_deduplica(self) -> None:
        # Turno Alfa comenzó hace 120 min (límite 60 + 15 = 75 min) sin marcajes
        # Turno Beta comenzó hace 20 min (dentro de ventana) -> no debe generar alerta
        resultado_1 = detectar_rondas_atrasadas(ahora=self.ahora)

        self.assertEqual(resultado_1["avisos_creados"], 1)
        self.assertEqual(resultado_1["correos_enviados"], 1)

        aviso = AvisoSistema.objects.por_empresa(self.empresa_alfa).get()
        self.assertEqual(aviso.tipo, AvisoSistema.Tipo.ATRASO_RONDA)
        self.assertEqual(aviso.nivel, AvisoSistema.Nivel.CRITICO)
        self.assertTrue(aviso.enviado_correo)
        self.assertNotEqual(aviso.huella_deduplicacion, "")

        # Verifica aislamiento de avisos y correos: solo supervisor de Alfa
        self.assertEqual(AvisoSistema.objects.por_empresa(self.empresa_beta).count(), 0)
        self.assertEqual(len(mail.outbox), 1)
        correo = mail.outbox[0]
        self.assertEqual(correo.to, ["supervisor@alfa.cl"])
        self.assertNotIn("supervisor@beta.cl", correo.to)
        self.assertIn("Planta Norte Alfa", correo.body)
        self.assertTrue(any(tipo == "text/html" for _, tipo in correo.alternatives))

        # Re-ejecutar 5 minutos después no debe crear duplicados (sin tormenta de alertas)
        resultado_2 = detectar_rondas_atrasadas(ahora=self.ahora + timedelta(minutes=5))
        self.assertEqual(resultado_2["avisos_creados"], 0)
        self.assertEqual(resultado_2["correos_enviados"], 0)
        self.assertEqual(AvisoSistema.objects.por_empresa(self.empresa_alfa).count(), 1)
        self.assertEqual(len(mail.outbox), 1)

    def test_tarea_celery_verificar_rondas_atrasadas_ejecuta_servicio(self) -> None:
        resultado = verificar_rondas_atrasadas.run()
        self.assertGreaterEqual(resultado["avisos_creados"], 1)

    def test_ignora_empresa_con_contrato_vencido_o_suspendido(self) -> None:
        self.contrato_alfa.estado = ContratoEmpresa.Estado.SUSPENDIDO
        self.contrato_alfa.save(update_fields=["estado"])

        resultado = detectar_rondas_atrasadas(ahora=self.ahora)
        self.assertEqual(resultado["avisos_creados"], 0)
        self.assertEqual(AvisoSistema.objects.por_empresa(self.empresa_alfa).count(), 0)

    def test_no_alerta_si_instalacion_tiene_frecuencia_libre_cero(self) -> None:
        self.instalacion_alfa.frecuencia_ronda_minutos = 0
        self.instalacion_alfa.save(update_fields=["frecuencia_ronda_minutos"])

        resultado = detectar_rondas_atrasadas(ahora=self.ahora)
        self.assertEqual(resultado["avisos_creados"], 0)
        self.assertEqual(AvisoSistema.objects.por_empresa(self.empresa_alfa).count(), 0)
        self.assertEqual(len(mail.outbox), 0)

    def test_respeta_frecuencia_ronda_minutos_de_instalacion(self) -> None:
        # Frecuencia de 180 min + tolerancia 15 min = 195 min
        self.instalacion_alfa.frecuencia_ronda_minutos = 180
        self.instalacion_alfa.save(update_fields=["frecuencia_ronda_minutos"])
        self.turno_beta.estado = Turno.Estado.FINALIZADO
        self.turno_beta.save(update_fields=["estado"])

        # A los 120 min sin marcaje NO debe alertar todavía
        res_en_plazo = detectar_rondas_atrasadas(ahora=self.ahora)
        self.assertEqual(res_en_plazo["avisos_creados"], 0)

        # A los 200 min sin marcaje SÍ debe alertar usando la frecuencia de la instalación (180)
        res_atraso = detectar_rondas_atrasadas(ahora=self.ahora + timedelta(minutes=80))
        self.assertEqual(res_atraso["avisos_creados"], 1)
        aviso = AvisoSistema.objects.por_empresa(self.empresa_alfa).get()
        self.assertEqual(aviso.metadatos["intervalo_ronda_minutos"], 180)

    def test_no_alerta_en_horario_sin_rondas_diurno_y_cruce_medianoche(self) -> None:
        tz_cl = ZoneInfo("America/Santiago")
        # Franja diurna sin rondas: 08:00 a 20:00
        self.instalacion_alfa.sin_rondas_desde = time(8, 0)
        self.instalacion_alfa.sin_rondas_hasta = time(20, 0)
        self.instalacion_alfa.save(update_fields=["sin_rondas_desde", "sin_rondas_hasta"])

        # Ajustar inicio del turno para que ya lleve 3 horas sin marcaje en ambos instantes
        instante_en_pausa = datetime(2026, 6, 15, 14, 0, tzinfo=tz_cl)
        self.turno_alfa.inicio_programado = instante_en_pausa - timedelta(hours=3)
        self.turno_alfa.fin_programado = instante_en_pausa + timedelta(hours=12)
        self.turno_alfa.save(update_fields=["inicio_programado", "fin_programado"])

        # También evitar que turno_beta interfiera en fechas futuras
        self.turno_beta.estado = Turno.Estado.FINALIZADO
        self.turno_beta.save(update_fields=["estado"])

        res_pausa_diurna = detectar_rondas_atrasadas(ahora=instante_en_pausa)
        self.assertEqual(res_pausa_diurna["avisos_creados"], 0)

        # Fuera de la franja diurna (21:30) SÍ alerta
        instante_fuera_pausa = datetime(2026, 6, 15, 21, 30, tzinfo=tz_cl)
        res_fuera_diurna = detectar_rondas_atrasadas(ahora=instante_fuera_pausa)
        self.assertEqual(res_fuera_diurna["avisos_creados"], 1)

        # Ahora probamos franja nocturna con cruce de medianoche: 22:00 a 06:00
        AvisoSistema.objects.por_empresa(self.empresa_alfa).delete()
        self.instalacion_alfa.sin_rondas_desde = time(22, 0)
        self.instalacion_alfa.sin_rondas_hasta = time(6, 0)
        self.instalacion_alfa.save(update_fields=["sin_rondas_desde", "sin_rondas_hasta"])

        instante_madrugada = datetime(2026, 6, 16, 2, 0, tzinfo=tz_cl)
        res_pausa_nocturna = detectar_rondas_atrasadas(ahora=instante_madrugada)
        self.assertEqual(res_pausa_nocturna["avisos_creados"], 0)

        instante_manana = datetime(2026, 6, 16, 10, 0, tzinfo=tz_cl)
        res_fuera_nocturna = detectar_rondas_atrasadas(ahora=instante_manana)
        self.assertEqual(res_fuera_nocturna["avisos_creados"], 1)


class PruebasAlertaInmediataNovedad(BasePruebasAlertasCentriQ):
    """Pruebas de alertas inmediatas para novedades críticas con foto y GPS."""

    def test_novedad_critica_crea_aviso_y_envia_correo_con_foto_absoluta_y_gps(self) -> None:
        archivo = SimpleUploadedFile(
            "evidencia.jpg",
            _generar_imagen_jpeg_bytes(),
            content_type="image/jpeg",
        )
        novedad = NovedadRonda.objects.create(
            empresa=self.empresa_alfa,
            uuid_cliente=uuid.uuid4(),
            turno=self.turno_alfa,
            instalacion=self.instalacion_alfa,
            guardia=self.guardia_alfa,
            categoria="SEGURIDAD_PERIMETRAL",
            severidad=NovedadRonda.Severidad.CRITICA,
            titulo="Cerco perimetral cortado",
            descripcion="Se detecta corte en malla sector norte.",
            latitud=Decimal("-33.448912"),
            longitud=Decimal("-70.669240"),
            evidencia_fotografica=archivo,
            registrado_en_dispositivo=self.ahora - timedelta(minutes=2),
            sincronizado_en_servidor=self.ahora,
        )

        resultado = notificar_novedad_inmediata(novedad.id, self.empresa_alfa.id)
        self.assertTrue(resultado["encontrada"])
        self.assertTrue(resultado["aviso_creado"])
        self.assertTrue(resultado["correo_enviado"])

        aviso = AvisoSistema.objects.por_empresa(self.empresa_alfa).get(
            tipo=AvisoSistema.Tipo.NOVEDAD_GRAVE
        )
        self.assertEqual(aviso.nivel, AvisoSistema.Nivel.CRITICO)
        self.assertTrue(aviso.enviado_correo)

        self.assertEqual(len(mail.outbox), 1)
        correo = mail.outbox[0]
        self.assertCountEqual(correo.to, ["supervisor@alfa.cl", "admin@alfa.cl"])
        html_cuerpo = correo.alternatives[0][0]
        self.assertIn("Cerco perimetral cortado", html_cuerpo)
        self.assertIn("https://app.centriq.cl/media/", html_cuerpo)
        self.assertIn("-33.448912", html_cuerpo)
        self.assertIn("-70.669240", html_cuerpo)
        self.assertIn("openstreetmap.org", html_cuerpo)

        # Deduplicación al re-invocar la tarea
        resultado_repetido = despachar_alerta_novedad_inmediata.run(
            str(novedad.id), str(self.empresa_alfa.id)
        )
        self.assertFalse(resultado_repetido["aviso_creado"])
        self.assertEqual(len(mail.outbox), 1)

    def test_aislamiento_multiempresa_en_notificar_novedad_inmediata(self) -> None:
        novedad_alfa = NovedadRonda.objects.create(
            empresa=self.empresa_alfa,
            uuid_cliente=uuid.uuid4(),
            turno=self.turno_alfa,
            instalacion=self.instalacion_alfa,
            guardia=self.guardia_alfa,
            severidad=NovedadRonda.Severidad.ALTA,
            titulo="Puerta abierta sin sello",
            descripcion="Puerta de bodega abierta.",
            registrado_en_dispositivo=self.ahora,
            sincronizado_en_servidor=self.ahora,
        )

        # Intentar despachar con empresa_beta no debe encontrar ni filtrar datos de Alfa
        resultado = notificar_novedad_inmediata(novedad_alfa.id, self.empresa_beta.id)
        self.assertFalse(resultado["encontrada"])
        self.assertFalse(resultado["aviso_creado"])
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(AvisoSistema.objects.count(), 0)


class PruebasVencimientoContratos(BasePruebasAlertasCentriQ):
    """Pruebas de alertas diarias de vencimiento a los 30, 15, 5 días y transición a VENCIDO."""

    def test_alertas_30_15_5_dias_deduplicacion_y_transicion_a_vencido(self) -> None:
        fecha_venc = date(2026, 6, 30)
        self.contrato_alfa.fecha_inicio = date(2026, 1, 1)
        self.contrato_alfa.fecha_vencimiento = fecha_venc
        self.contrato_alfa.dias_aviso_previo = 15
        self.contrato_alfa.estado = ContratoEmpresa.Estado.ACTIVO
        self.contrato_alfa.save()

        # Día intermedio no configurado (ej. 20 días antes): no genera alerta
        res_20 = procesar_vencimiento_contratos(hoy=fecha_venc - timedelta(days=20))
        self.assertEqual(res_20["avisos_creados"], 0)

        # 30 días antes -> crea aviso y envía correo a SuperAdmin + Admin Empresa + contacto
        res_30 = procesar_vencimiento_contratos(hoy=fecha_venc - timedelta(days=30))
        self.assertEqual(res_30["avisos_creados"], 1)
        self.assertEqual(res_30["correos_enviados"], 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertCountEqual(
            mail.outbox[-1].to,
            ["superadmin@centriq.cl", "admin@alfa.cl", "contacto@alfa.cl"],
        )

        # Repetir el mismo día (30 días) no duplica
        res_30_dup = procesar_vencimiento_contratos(hoy=fecha_venc - timedelta(days=30))
        self.assertEqual(res_30_dup["avisos_creados"], 0)
        self.assertEqual(len(mail.outbox), 1)

        # 15 días antes -> marca POR_VENCER y crea aviso
        res_15 = procesar_vencimiento_contratos(hoy=fecha_venc - timedelta(days=15))
        self.assertEqual(res_15["avisos_creados"], 1)
        self.contrato_alfa.refresh_from_db()
        self.assertEqual(self.contrato_alfa.estado, ContratoEmpresa.Estado.POR_VENCER)

        # 5 días antes -> aviso CRITICO por vencer
        res_5 = procesar_vencimiento_contratos(hoy=fecha_venc - timedelta(days=5))
        self.assertEqual(res_5["avisos_creados"], 1)
        aviso_5 = AvisoSistema.objects.por_empresa(self.empresa_alfa).get(
            huella_deduplicacion=f"contrato-por-vencer:{self.contrato_alfa.id}:5"
        )
        self.assertEqual(aviso_5.nivel, AvisoSistema.Nivel.CRITICO)

        # Día posterior al vencimiento -> marca VENCIDO y crea CONTRATO_VENCIDO
        res_vencido = procesar_vencimiento_contratos(hoy=fecha_venc + timedelta(days=1))
        self.assertEqual(res_vencido["contratos_vencidos"], 1)
        self.assertEqual(res_vencido["avisos_creados"], 1)
        self.contrato_alfa.refresh_from_db()
        self.assertEqual(self.contrato_alfa.estado, ContratoEmpresa.Estado.VENCIDO)
        self.assertFalse(self.contrato_alfa.permite_operacion)
        self.assertTrue(
            AvisoSistema.objects.por_empresa(self.empresa_alfa)
            .filter(
                tipo=AvisoSistema.Tipo.CONTRATO_VENCIDO,
                nivel=AvisoSistema.Nivel.CRITICO,
            )
            .exists()
        )

        # Tarea Celery funciona sin errores
        res_tarea = verificar_vencimiento_contratos.run()
        self.assertIn("contratos_evaluados", res_tarea)


class PruebasResilienciaOfflineIdempotenciaYSeguridad(BasePruebasAlertasCentriQ):
    """Pruebas de sincronización offline en lote, idempotencia, bloqueo contractual y aislamiento."""

    def _construir_payload_lote(
        self,
        *,
        uuid_marcaje: uuid.UUID,
        uuid_novedad: uuid.UUID,
        incluir_foto: bool = True,
    ) -> dict[str, object]:
        foto_b64 = base64.b64encode(_generar_imagen_jpeg_bytes()).decode("ascii")
        item_marcaje: dict[str, object] = {
            "uuid_cliente": uuid_marcaje,
            "turno_id": self.turno_alfa.id,
            "instalacion_id": self.instalacion_alfa.id,
            "punto_control_id": self.punto_alfa.id,
            "qr_escaneado": self.punto_alfa.codigo_qr_firmado,
            "latitud": Decimal("-33.448900"),
            "longitud": Decimal("-70.669250"),
            "precision_gps_metros": 8.5,
            "capturado_sin_conexion": True,
            "observacion": "Ronda capturada en modo avión",
            "registrado_en_dispositivo": self.ahora - timedelta(minutes=25),
        }
        item_novedad: dict[str, object] = {
            "uuid_cliente": uuid_novedad,
            "turno_id": self.turno_alfa.id,
            "instalacion_id": self.instalacion_alfa.id,
            "registro_ronda_uuid_cliente": uuid_marcaje,
            "categoria": "INFRAESTRUCTURA",
            "severidad": NovedadRonda.Severidad.CRITICA,
            "titulo": "Luminaria apagada en acceso",
            "descripcion": "Foco principal sin energía eléctrica.",
            "latitud": Decimal("-33.448905"),
            "longitud": Decimal("-70.669255"),
            "registrado_en_dispositivo": self.ahora - timedelta(minutes=24),
        }
        if incluir_foto:
            item_novedad["evidencia_base64"] = foto_b64
            item_novedad["evidencia_mime"] = "image/jpeg"

        return {
            "dispositivo_id": "pwa-android-001",
            "marcajes": [item_marcaje],
            "novedades": [item_novedad],
        }

    def test_sincronizacion_offline_en_lote_encola_alerta_con_fallback_y_es_idempotente(self) -> None:
        uuid_marcaje = uuid.uuid4()
        uuid_novedad = uuid.uuid4()
        payload = self._construir_payload_lote(
            uuid_marcaje=uuid_marcaje,
            uuid_novedad=uuid_novedad,
        )

        # Simula broker Redis caído: la sincronización NO debe abortar
        with patch(
            "aplicaciones.notificaciones.tareas.despachar_alerta_novedad_inmediata.delay",
            side_effect=ConnectionError("Redis no disponible"),
        ) as mock_delay:
            with self.captureOnCommitCallbacks(execute=True):
                res_1 = sincronizar_lote_movil(
                    usuario=self.guardia_alfa,
                    datos_validados=payload,
                )

        self.assertEqual(res_1["resumen"]["marcajes_creados"], 1)
        self.assertEqual(res_1["resumen"]["novedades_creadas"], 1)
        self.assertEqual(res_1["marcajes"][0]["estado"], "CREADO")
        self.assertEqual(res_1["marcajes"][0]["estado_validacion"], "VALIDO")
        self.assertEqual(res_1["novedades"][0]["estado"], "CREADO")
        mock_delay.assert_called_once()
        args_llamada = mock_delay.call_args.args
        self.assertEqual(args_llamada[1], str(self.empresa_alfa.id))

        # Reenvío duplicado del mismo lote JSON (idempotencia por uuid_cliente)
        with patch(
            "aplicaciones.notificaciones.tareas.despachar_alerta_novedad_inmediata.delay"
        ) as mock_delay_dup:
            with self.captureOnCommitCallbacks(execute=True):
                res_2 = sincronizar_lote_movil(
                    usuario=self.guardia_alfa,
                    datos_validados=payload,
                )

        self.assertEqual(res_2["resumen"]["marcajes_duplicados"], 1)
        self.assertEqual(res_2["resumen"]["novedades_duplicadas"], 1)
        self.assertEqual(res_2["marcajes"][0]["estado"], "DUPLICADO_IDEMPOTENTE")
        self.assertEqual(res_2["novedades"][0]["estado"], "DUPLICADO_IDEMPOTENTE")
        mock_delay_dup.assert_not_called()
        self.assertEqual(RegistroRonda.objects.por_empresa(self.empresa_alfa).count(), 1)
        self.assertEqual(NovedadRonda.objects.por_empresa(self.empresa_alfa).count(), 1)

    def test_bloqueo_sincronizacion_cuando_contrato_esta_vencido_o_suspendido(self) -> None:
        payload = self._construir_payload_lote(
            uuid_marcaje=uuid.uuid4(),
            uuid_novedad=uuid.uuid4(),
            incluir_foto=False,
        )

        # Contrato VENCIDO
        self.contrato_alfa.estado = ContratoEmpresa.Estado.VENCIDO
        self.contrato_alfa.save(update_fields=["estado"])
        with self.assertRaises(PermissionDenied):
            sincronizar_lote_movil(usuario=self.guardia_alfa, datos_validados=payload)

        # Contrato SUSPENDIDO vía API REST
        self.contrato_alfa.estado = ContratoEmpresa.Estado.SUSPENDIDO
        self.contrato_alfa.save(update_fields=["estado"])
        cliente = APIClient()
        cliente.force_authenticate(user=self.guardia_alfa)
        respuesta = cliente.get("/api/v1/movil/precarga/")
        self.assertEqual(respuesta.status_code, 403)

    def test_aislamiento_multiempresa_rechaza_cruce_de_ids_en_sincronizacion(self) -> None:
        # Guardia de Empresa Beta intenta enviar un marcaje usando turno/punto/QR de Empresa Alfa
        payload_cruzado = self._construir_payload_lote(
            uuid_marcaje=uuid.uuid4(),
            uuid_novedad=uuid.uuid4(),
            incluir_foto=False,
        )
        res = sincronizar_lote_movil(
            usuario=self.guardia_beta,
            datos_validados=payload_cruzado,
        )
        self.assertEqual(res["resumen"]["marcajes_creados"], 0)
        self.assertEqual(res["resumen"]["marcajes_rechazados"], 1)
        self.assertEqual(res["resumen"]["novedades_creadas"], 0)
        self.assertEqual(res["resumen"]["novedades_rechazadas"], 1)
        self.assertEqual(RegistroRonda.objects.count(), 0)
        self.assertEqual(NovedadRonda.objects.count(), 0)
