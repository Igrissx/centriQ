"""Pruebas unitarias de generación/validación HMAC de QR, etiquetas QR y gestión operativa."""
from __future__ import annotations

from datetime import time, timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from aplicaciones.contratos.models import ContratoEmpresa, PlanSuscripcion
from aplicaciones.cuentas.models import AuditoriaAccion, Empresa, Usuario
from aplicaciones.operaciones.models import Instalacion, PuntoControl, Turno
from aplicaciones.operaciones.servicios import generar_token_qr, validar_token_qr


class OperacionesServiciosQRTests(TestCase):
    """Valida firma HMAC-SHA256, aislamiento multi-empresa y vista de etiquetas QR."""

    def setUp(self) -> None:
        self.empresa_a = Empresa.objects.create(
            razon_social="Seguridad Alfa SpA",
            rut_identificador="76.400.001-1",
            correo_contacto="ops@alfa.cl",
        )
        self.empresa_b = Empresa.objects.create(
            razon_social="Seguridad Beta SpA",
            rut_identificador="76.400.002-2",
            correo_contacto="ops@beta.cl",
        )
        self.inst_a = Instalacion.objects.create(
            empresa=self.empresa_a, codigo="INST-A", nombre="Planta Alfa"
        )
        self.inst_b = Instalacion.objects.create(
            empresa=self.empresa_b, codigo="INST-B", nombre="Planta Beta"
        )
        self.punto_a = PuntoControl.objects.create(
            empresa=self.empresa_a,
            instalacion=self.inst_a,
            codigo_interno="P-01",
            nombre="Portería Alfa",
        )
        self.punto_b = PuntoControl.objects.create(
            empresa=self.empresa_b,
            instalacion=self.inst_b,
            codigo_interno="P-01",
            nombre="Portería Beta",
        )
        self.supervisor_a = Usuario.objects.create_user(
            username="supervisor_qr_a",
            password="PasswordSegura123!",
            empresa=self.empresa_a,
            rol=Usuario.Rol.SUPERVISOR,
        )
        self.guardia_a = Usuario.objects.create_user(
            username="guardia_qr_a",
            password="PasswordSegura123!",
            empresa=self.empresa_a,
            rol=Usuario.Rol.GUARDIA,
        )

    def test_generar_y_validar_token_qr_hmac_valido(self) -> None:
        token = generar_token_qr(self.punto_a)
        partes = token.split("|")
        self.assertEqual(len(partes), 4)
        self.assertEqual(partes[0], str(self.empresa_a.id))
        self.assertEqual(partes[1], str(self.inst_a.id))
        self.assertEqual(partes[2], str(self.punto_a.id))
        self.assertEqual(token, self.punto_a.codigo_qr_firmado)

        punto_validado = validar_token_qr(token, self.empresa_a)
        self.assertEqual(punto_validado.id, self.punto_a.id)

    def test_validar_token_qr_bloquea_otra_empresa_y_firmas_adulteradas(self) -> None:
        token_b = generar_token_qr(self.punto_b)
        with self.assertRaises(PermissionDenied):
            validar_token_qr(token_b, self.empresa_a)

        token_adulterado = f"{self.empresa_a.id}|{self.inst_a.id}|{self.punto_a.id}|{'f' * 32}"
        with self.assertRaises(ValidationError):
            validar_token_qr(token_adulterado, self.empresa_a)

        with self.assertRaises(ValidationError):
            validar_token_qr("punto_1", self.empresa_a)

        self.punto_a.activo = False
        self.punto_a.save(update_fields=["activo"])
        with self.assertRaises(ValidationError):
            validar_token_qr(self.punto_a.codigo_qr_firmado, self.empresa_a)

    def test_vista_impresion_etiquetas_qr_aislada_por_empresa_y_rol(self) -> None:
        self.client.force_login(self.guardia_a)
        resp_guardia = self.client.get(reverse("operaciones:impresion_etiquetas_qr"))
        self.assertEqual(resp_guardia.status_code, 403)

        self.client.force_login(self.supervisor_a)
        resp_sup = self.client.get(reverse("operaciones:impresion_etiquetas_qr"))
        self.assertEqual(resp_sup.status_code, 200)
        self.assertContains(resp_sup, "Portería Alfa")
        self.assertNotContains(resp_sup, "Portería Beta")


class GestionEmpresaOperativaTests(TestCase):
    """Valida CRUD operativo, límites del plan, contrato suspendido y aislamiento cross-tenant."""

    def setUp(self) -> None:
        hoy = timezone.localdate()
        self.plan_acotado = PlanSuscripcion.objects.create(
            codigo="ACOTADO",
            nombre="Plan Acotado",
            max_instalaciones=1,
            max_puntos_control=1,
            max_guardias=1,
        )
        self.empresa_a = Empresa.objects.create(
            razon_social="Operaciones Alfa SpA",
            rut_identificador="76.910.001-1",
            correo_contacto="ops@alfa.cl",
        )
        self.empresa_b = Empresa.objects.create(
            razon_social="Operaciones Beta SpA",
            rut_identificador="76.910.002-2",
            correo_contacto="ops@beta.cl",
        )
        self.contrato_a = ContratoEmpresa.objects.create(
            empresa=self.empresa_a,
            plan=self.plan_acotado,
            estado=ContratoEmpresa.Estado.ACTIVO,
            fecha_inicio=hoy - timedelta(days=5),
            fecha_vencimiento=hoy + timedelta(days=60),
        )
        self.contrato_b = ContratoEmpresa.objects.create(
            empresa=self.empresa_b,
            plan=self.plan_acotado,
            estado=ContratoEmpresa.Estado.ACTIVO,
            fecha_inicio=hoy - timedelta(days=5),
            fecha_vencimiento=hoy + timedelta(days=60),
        )
        self.admin_a = Usuario.objects.create_user(
            username="admin_ops_a",
            password="PasswordSegura123!",
            empresa=self.empresa_a,
            rol=Usuario.Rol.ADMINISTRADOR_EMPRESA,
        )
        self.admin_b = Usuario.objects.create_user(
            username="admin_ops_b",
            password="PasswordSegura123!",
            empresa=self.empresa_b,
            rol=Usuario.Rol.ADMINISTRADOR_EMPRESA,
        )

    def test_crud_completo_limites_plan_contrato_suspendido_y_aislamiento_cross_tenant(self) -> None:
        self.client.force_login(self.admin_a)

        # GET /panel/gestion/
        resp_panel = self.client.get(reverse("operaciones:gestion_empresa"))
        self.assertEqual(resp_panel.status_code, 200)

        # 1. Crear instalación (1/1 OK) y exceder límite (2/1 -> 403)
        resp_inst = self.client.post(
            reverse("operaciones:crear_instalacion"),
            {
                "codigo": "BOD-01",
                "nombre": "Bodega Central Alfa",
                "direccion": "Av. Industrial 100",
                "radio_geocerca_metros": "180",
                "tolerancia_atraso_minutos": "10",
            },
        )
        self.assertEqual(resp_inst.status_code, 200)
        self.assertIn("HX-Trigger", resp_inst)
        inst_a = Instalacion.objects.por_empresa(self.empresa_a).get(codigo="BOD-01")
        self.assertTrue(
            AuditoriaAccion.objects.filter(
                empresa=self.empresa_a, accion="INSTALACION_CREADA", entidad_id=str(inst_a.id)
            ).exists()
        )

        resp_inst_lim = self.client.post(
            reverse("operaciones:crear_instalacion"),
            {"codigo": "BOD-02", "nombre": "Bodega Extra"},
        )
        self.assertEqual(resp_inst_lim.status_code, 403)

        # Editar instalación
        resp_inst_ed = self.client.post(
            reverse("operaciones:editar_instalacion", args=[inst_a.id]),
            {
                "codigo": "BOD-01",
                "nombre": "Bodega Central Alfa Renovada",
                "direccion": "Av. Industrial 200",
                "radio_geocerca_metros": "200",
                "tolerancia_atraso_minutos": "15",
                "activa": "on",
            },
        )
        self.assertEqual(resp_inst_ed.status_code, 200)
        inst_a.refresh_from_db()
        self.assertEqual(inst_a.nombre, "Bodega Central Alfa Renovada")

        # 2. Crear punto QR (1/1 OK con firma HMAC) y exceder límite (2/1 -> 403)
        resp_pto = self.client.post(
            reverse("operaciones:crear_punto_control"),
            {
                "instalacion_id": str(inst_a.id),
                "codigo_interno": "QR-01",
                "nombre": "Acceso Norte",
                "orden_secuencial": "1",
                "requiere_foto": "on",
            },
        )
        self.assertEqual(resp_pto.status_code, 200)
        pto_a = PuntoControl.objects.por_empresa(self.empresa_a).get(codigo_interno="QR-01")
        self.assertEqual(validar_token_qr(pto_a.codigo_qr_firmado, self.empresa_a).id, pto_a.id)

        resp_pto_lim = self.client.post(
            reverse("operaciones:crear_punto_control"),
            {
                "instalacion_id": str(inst_a.id),
                "codigo_interno": "QR-02",
                "nombre": "Acceso Sur",
            },
        )
        self.assertEqual(resp_pto_lim.status_code, 403)

        # Editar punto QR
        resp_pto_ed = self.client.post(
            reverse("operaciones:editar_punto_control", args=[pto_a.id]),
            {
                "instalacion_id": str(inst_a.id),
                "codigo_interno": "QR-01",
                "nombre": "Acceso Norte Principal",
                "orden_secuencial": "2",
                "requiere_foto": "on",
                "activo": "on",
            },
        )
        self.assertEqual(resp_pto_ed.status_code, 200)
        pto_a.refresh_from_db()
        self.assertEqual(pto_a.nombre, "Acceso Norte Principal")

        # 3. Crear guardia (1/1 OK), supervisor (no consume cuota guardias) y exceder cuota guardias (2/1 -> 403)
        resp_grd = self.client.post(
            reverse("operaciones:crear_personal"),
            {
                "username": "guardia_ops_a1",
                "password": "ClaveGuardia2026!",
                "rol": Usuario.Rol.GUARDIA,
                "first_name": "Luis",
                "last_name": "Mora",
                "email": "luis@alfa.cl",
            },
        )
        self.assertEqual(resp_grd.status_code, 200)
        grd_a = Usuario.objects.por_empresa(self.empresa_a).get(username="guardia_ops_a1")

        resp_grd_lim = self.client.post(
            reverse("operaciones:crear_personal"),
            {
                "username": "guardia_ops_a2",
                "password": "ClaveGuardia2026!",
                "rol": Usuario.Rol.GUARDIA,
            },
        )
        self.assertEqual(resp_grd_lim.status_code, 403)

        resp_sup = self.client.post(
            reverse("operaciones:crear_personal"),
            {
                "username": "sup_ops_a2",
                "password": "ClaveSupervisor2026!",
                "rol": Usuario.Rol.SUPERVISOR,
                "first_name": "Elena",
                "last_name": "Díaz",
            },
        )
        self.assertEqual(resp_sup.status_code, 200)

        # Editar personal
        resp_grd_ed = self.client.post(
            reverse("operaciones:editar_personal", args=[grd_a.id]),
            {
                "first_name": "Luis Alberto",
                "last_name": "Mora",
                "rol": Usuario.Rol.GUARDIA,
                "rut_documento": "12.345.678-9",
                "telefono": "+56911112222",
                "email": "luis@alfa.cl",
                "is_active": "on",
            },
        )
        self.assertEqual(resp_grd_ed.status_code, 200)
        grd_a.refresh_from_db()
        self.assertEqual(grd_a.first_name, "Luis Alberto")

        # 4. Crear y editar turno
        inicio = (timezone.localtime() + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
        fin = (timezone.localtime() + timedelta(hours=9)).strftime("%Y-%m-%dT%H:%M")
        resp_tur = self.client.post(
            reverse("operaciones:crear_turno"),
            {
                "instalacion_id": str(inst_a.id),
                "guardia_id": str(grd_a.id),
                "inicio_programado": inicio,
                "fin_programado": fin,
                "intervalo_ronda_minutos": "60",
                "tolerancia_atraso_minutos": "15",
                "estado": Turno.Estado.PROGRAMADO,
            },
        )
        self.assertEqual(resp_tur.status_code, 200)
        turno_a = Turno.objects.por_empresa(self.empresa_a).get(guardia=grd_a)

        resp_tur_ed = self.client.post(
            reverse("operaciones:editar_turno", args=[turno_a.id]),
            {
                "instalacion_id": str(inst_a.id),
                "guardia_id": str(grd_a.id),
                "inicio_programado": inicio,
                "fin_programado": fin,
                "intervalo_ronda_minutos": "45",
                "tolerancia_atraso_minutos": "10",
                "estado": Turno.Estado.EN_CURSO,
            },
        )
        self.assertEqual(resp_tur_ed.status_code, 200)
        turno_a.refresh_from_db()
        self.assertEqual(turno_a.estado, Turno.Estado.EN_CURSO)

        # 5. Aislamiento cross-tenant: Admin B NO puede editar recursos de A ni asignar recursos de A
        self.client.force_login(self.admin_b)
        self.assertEqual(
            self.client.post(
                reverse("operaciones:editar_instalacion", args=[inst_a.id]),
                {"codigo": "HACK", "nombre": "Hackeada", "activa": "on"},
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                reverse("operaciones:editar_punto_control", args=[pto_a.id]),
                {
                    "instalacion_id": str(inst_a.id),
                    "codigo_interno": "HACK",
                    "nombre": "Hack",
                    "activo": "on",
                },
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                reverse("operaciones:editar_personal", args=[grd_a.id]),
                {
                    "first_name": "Hack",
                    "last_name": "Hack",
                    "rol": Usuario.Rol.GUARDIA,
                    "is_active": "on",
                },
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                reverse("operaciones:crear_turno"),
                {
                    "instalacion_id": str(inst_a.id),
                    "guardia_id": str(grd_a.id),
                    "inicio_programado": inicio,
                    "fin_programado": fin,
                },
            ).status_code,
            403,
        )

        # 6. Bloqueo con contrato suspendido
        self.client.force_login(self.admin_a)
        self.contrato_a.estado = ContratoEmpresa.Estado.SUSPENDIDO
        self.contrato_a.save(update_fields=["estado"])
        self.assertEqual(
            self.client.post(
                reverse("operaciones:editar_instalacion", args=[inst_a.id]),
                {"codigo": "BOD-01", "nombre": "Bloqueada", "activa": "on"},
            ).status_code,
            403,
        )

        # 7. Guardia recibe 403 en /panel/gestion/
        self.client.force_login(grd_a)
        self.assertEqual(self.client.get(reverse("operaciones:gestion_empresa")).status_code, 403)

    def test_qr_masivo_inicial_horario_sin_rondas_y_asignacion_instalaciones(self) -> None:
        from aplicaciones.rondas.servicios import construir_precarga_movil

        # Ampliar plan de empresa_a para probar creación con cantidad_qr_inicial=10 y 2 instalaciones
        self.plan_acotado.max_instalaciones = 3
        self.plan_acotado.max_puntos_control = 12
        self.plan_acotado.max_guardias = 5
        self.plan_acotado.save()

        self.client.force_login(self.admin_a)

        # 1. Crear instalación con 10 puntos QR automáticos + horario sin rondas cruzando medianoche
        resp_10 = self.client.post(
            reverse("operaciones:crear_instalacion"),
            {
                "codigo": "PLANTA-10",
                "nombre": "Planta Industrial 10",
                "frecuencia_ronda_minutos": "120",
                "sin_rondas_desde": "22:00",
                "sin_rondas_hasta": "06:00",
                "cantidad_qr_inicial": "10",
            },
        )
        self.assertEqual(resp_10.status_code, 200)
        inst_10 = Instalacion.objects.por_empresa(self.empresa_a).get(codigo="PLANTA-10")
        puntos_creados = list(
            PuntoControl.objects.por_empresa(self.empresa_a)
            .filter(instalacion=inst_10)
            .order_by("orden_secuencial")
        )
        self.assertEqual(len(puntos_creados), 10)
        self.assertEqual(puntos_creados[0].codigo_interno, "QR-01")
        self.assertEqual(puntos_creados[-1].codigo_interno, "QR-10")
        self.assertEqual(validar_token_qr(puntos_creados[0].codigo_qr_firmado, self.empresa_a).id, puntos_creados[0].id)

        # Verificar esta_en_horario_sin_rondas con cruce de medianoche (22:00 - 06:00)
        self.assertTrue(inst_10.esta_en_horario_sin_rondas(time(23, 30)))
        self.assertTrue(inst_10.esta_en_horario_sin_rondas(time(3, 0)))
        self.assertFalse(inst_10.esta_en_horario_sin_rondas(time(14, 0)))

        # 2. Intentar crear otra instalación con 5 QR (10 + 5 = 15 > max_puntos_control=12) -> 403 y rollback
        resp_exceso = self.client.post(
            reverse("operaciones:crear_instalacion"),
            {
                "codigo": "PLANTA-EXCESO",
                "nombre": "Planta Exceso",
                "cantidad_qr_inicial": "5",
            },
        )
        self.assertEqual(resp_exceso.status_code, 403)
        self.assertFalse(Instalacion.objects.por_empresa(self.empresa_a).filter(codigo="PLANTA-EXCESO").exists())

        # 3. Segunda instalación válida en Empresa A y una en Empresa B
        inst_a2 = Instalacion.objects.create(empresa=self.empresa_a, codigo="SUC-02", nombre="Sucursal 2")
        inst_b = Instalacion.objects.create(empresa=self.empresa_b, codigo="BETA-01", nombre="Planta Beta")

        # 4. Asignar solo inst_10 a un guardia y verificar precarga filtrada
        resp_grd = self.client.post(
            reverse("operaciones:crear_personal"),
            {
                "username": "guardia_asignado",
                "password": "ClaveGuardia2026!",
                "rol": Usuario.Rol.GUARDIA,
                "instalaciones_ids": [str(inst_10.id)],
            },
        )
        self.assertEqual(resp_grd.status_code, 200)
        grd = Usuario.objects.por_empresa(self.empresa_a).get(username="guardia_asignado")
        self.assertEqual(list(grd.instalaciones_asignadas.values_list("id", flat=True)), [inst_10.id])

        precarga = construir_precarga_movil(grd)
        ids_precarga = [i["id"] for i in precarga["instalaciones"]]
        self.assertEqual(ids_precarga, [str(inst_10.id)])
        self.assertNotIn(str(inst_a2.id), ids_precarga)
        self.assertEqual(precarga["instalaciones"][0]["frecuencia_ronda_minutos"], 120)
        self.assertEqual(precarga["instalaciones"][0]["sin_rondas_desde"], "22:00:00")
        self.assertEqual(precarga["instalaciones"][0]["sin_rondas_hasta"], "06:00:00")

        # 5. Bloqueo cross-tenant al intentar asignar instalación de Empresa B a guardia de Empresa A
        resp_cross = self.client.post(
            reverse("operaciones:editar_personal", args=[grd.id]),
            {
                "first_name": "Intento",
                "last_name": "Cross",
                "rol": Usuario.Rol.GUARDIA,
                "is_active": "on",
                "instalaciones_ids": [str(inst_b.id)],
            },
        )
        self.assertEqual(resp_cross.status_code, 403)
