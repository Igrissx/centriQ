"""Pruebas unitarias de servicios contractuales, límites de plan, decorador/mixin y SuperAdmin."""
from __future__ import annotations

from datetime import timedelta

from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone
from django.views import View

from aplicaciones.contratos.models import ContratoEmpresa, PlanSuscripcion
from aplicaciones.contratos.servicios import (
    RequiereContratoActivoMixin,
    requiere_contrato_activo,
    validar_vigencia_contrato,
    verificar_limites_plan,
)
from aplicaciones.cuentas.models import AuditoriaAccion, Empresa, Usuario
from aplicaciones.operaciones.models import Instalacion, PuntoControl


@requiere_contrato_activo
def _vista_prueba_contrato_basico(request: HttpRequest) -> HttpResponse:
    return HttpResponse("ok")


@requiere_contrato_activo(recurso="max_puntos_qr")
def _vista_prueba_limite_qr(request: HttpRequest) -> HttpResponse:
    return HttpResponse("ok-qr")


class _VistaClasePruebaContrato(RequiereContratoActivoMixin, View):
    recurso_limite = "instalaciones"

    def get(self, request: HttpRequest) -> HttpResponse:
        return HttpResponse("ok-mixin")


class ContratosServiciosYLimitesTests(TestCase):
    """Verifica vigencia contractual, límites del plan, decorador, mixin y panel SuperAdmin."""

    def setUp(self) -> None:
        self.factory = RequestFactory()
        hoy = timezone.localdate()

        self.plan_basico = PlanSuscripcion.objects.create(
            codigo="BASICO",
            nombre="Plan Básico",
            max_instalaciones=1,
            max_puntos_control=2,
            max_guardias=1,
        )
        self.empresa_a = Empresa.objects.create(
            razon_social="Empresa Alfa SpA",
            rut_identificador="76.300.001-1",
            correo_contacto="contacto@alfa.cl",
        )
        self.empresa_b = Empresa.objects.create(
            razon_social="Empresa Beta SpA",
            rut_identificador="76.300.002-2",
            correo_contacto="contacto@beta.cl",
        )
        self.contrato_a = ContratoEmpresa.objects.create(
            empresa=self.empresa_a,
            plan=self.plan_basico,
            estado=ContratoEmpresa.Estado.ACTIVO,
            fecha_inicio=hoy - timedelta(days=5),
            fecha_vencimiento=hoy + timedelta(days=30),
        )
        self.contrato_b = ContratoEmpresa.objects.create(
            empresa=self.empresa_b,
            plan=self.plan_basico,
            estado=ContratoEmpresa.Estado.ACTIVO,
            fecha_inicio=hoy - timedelta(days=5),
            fecha_vencimiento=hoy + timedelta(days=30),
        )
        self.supervisor_a = Usuario.objects.create_user(
            username="sup_alfa",
            password="PasswordSegura123!",
            empresa=self.empresa_a,
            rol=Usuario.Rol.SUPERVISOR,
        )
        self.superadmin = Usuario.objects.create_user(
            username="super_centriq",
            password="PasswordSegura123!",
            rol=Usuario.Rol.SUPER_ADMINISTRADOR,
            is_staff=True,
        )

    def test_validar_vigencia_contrato_activo_suspendido_y_vencido(self) -> None:
        contrato = validar_vigencia_contrato(self.empresa_a)
        self.assertEqual(contrato.id, self.contrato_a.id)

        self.contrato_a.estado = ContratoEmpresa.Estado.SUSPENDIDO
        self.contrato_a.save(update_fields=["estado"])
        with self.assertRaises(PermissionDenied):
            validar_vigencia_contrato(self.empresa_a)

        self.contrato_a.estado = ContratoEmpresa.Estado.VENCIDO
        self.contrato_a.save(update_fields=["estado"])
        with self.assertRaises(PermissionDenied):
            validar_vigencia_contrato(self.empresa_a)

    def test_verificar_limites_plan_instalaciones_puntos_qr_y_guardias_aislado(self) -> None:
        # Crear recursos en empresa_b no debe afectar el cupo de empresa_a
        inst_b = Instalacion.objects.create(
            empresa=self.empresa_b, codigo="B-1", nombre="Bodega B"
        )
        PuntoControl.objects.create(
            empresa=self.empresa_b,
            instalacion=inst_b,
            codigo_interno="PB-1",
            nombre="Punto B1",
        )
        Usuario.objects.create_user(
            username="grd_beta",
            password="PasswordSegura123!",
            empresa=self.empresa_b,
            rol=Usuario.Rol.GUARDIA,
        )

        # Instalaciones (máximo 1)
        res_inst = verificar_limites_plan(self.empresa_a, "max_instalaciones")
        self.assertEqual(res_inst["uso_actual"], 0)
        self.assertEqual(res_inst["limite_plan"], 1)

        inst_a = Instalacion.objects.create(
            empresa=self.empresa_a, codigo="A-1", nombre="Bodega A"
        )
        with self.assertRaises(PermissionDenied):
            verificar_limites_plan(self.empresa_a, "instalaciones")

        # Puntos de control / alias max_puntos_qr (máximo 2)
        res_qr = verificar_limites_plan(self.empresa_a, "max_puntos_qr")
        self.assertEqual(res_qr["limite_plan"], 2)
        PuntoControl.objects.create(
            empresa=self.empresa_a,
            instalacion=inst_a,
            codigo_interno="PA-1",
            nombre="Acceso 1",
        )
        PuntoControl.objects.create(
            empresa=self.empresa_a,
            instalacion=inst_a,
            codigo_interno="PA-2",
            nombre="Acceso 2",
        )
        with self.assertRaises(PermissionDenied):
            verificar_limites_plan(self.empresa_a, "max_puntos_control")
        with self.assertRaises(PermissionDenied):
            verificar_limites_plan(self.empresa_a, "max_puntos_qr")

        # Guardias (máximo 1)
        res_grd = verificar_limites_plan(self.empresa_a, "max_guardias")
        self.assertEqual(res_grd["uso_actual"], 0)
        Usuario.objects.create_user(
            username="grd_alfa",
            password="PasswordSegura123!",
            empresa=self.empresa_a,
            rol=Usuario.Rol.GUARDIA,
        )
        with self.assertRaises(PermissionDenied):
            verificar_limites_plan(self.empresa_a, "guardias")

        with self.assertRaises(ValueError):
            verificar_limites_plan(self.empresa_a, "recurso_inexistente")

    def test_decorador_y_mixin_requiere_contrato_activo(self) -> None:
        req = self.factory.get("/prueba/")
        req.user = self.supervisor_a

        resp = _vista_prueba_contrato_basico(req)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(getattr(req, "contrato_activo").id, self.contrato_a.id)

        resp_mixin = _VistaClasePruebaContrato.as_view()(req)
        self.assertEqual(resp_mixin.status_code, 200)

        # Al alcanzar límite de instalaciones, el mixin con recurso_limite="instalaciones" bloquea
        inst_a = Instalacion.objects.create(
            empresa=self.empresa_a, codigo="A-1", nombre="Bodega A"
        )
        with self.assertRaises(PermissionDenied):
            _VistaClasePruebaContrato.as_view()(req)

        # Al alcanzar límite de puntos QR, el decorador con recurso="max_puntos_qr" bloquea
        PuntoControl.objects.create(
            empresa=self.empresa_a, instalacion=inst_a, codigo_interno="P1", nombre="P1"
        )
        PuntoControl.objects.create(
            empresa=self.empresa_a, instalacion=inst_a, codigo_interno="P2", nombre="P2"
        )
        with self.assertRaises(PermissionDenied):
            _vista_prueba_limite_qr(req)

        # Al suspender el contrato, incluso la vista básica sin recurso se bloquea
        self.contrato_a.estado = ContratoEmpresa.Estado.SUSPENDIDO
        self.contrato_a.save(update_fields=["estado"])
        with self.assertRaises(PermissionDenied):
            _vista_prueba_contrato_basico(req)

    def test_panel_superadmin_y_cambio_estado_con_auditoria(self) -> None:
        # Un supervisor normal no puede entrar al panel SuperAdmin
        self.client.force_login(self.supervisor_a)
        resp_denegado = self.client.get(reverse("contratos:panel_superadmin"))
        self.assertEqual(resp_denegado.status_code, 403)

        # SuperAdmin accede al panel y suspende contrato con auditoría
        self.client.force_login(self.superadmin)
        resp_panel = self.client.get(reverse("contratos:panel_superadmin"))
        self.assertEqual(resp_panel.status_code, 200)

        resp_tabla = self.client.get(reverse("contratos:tabla_contratos"))
        self.assertEqual(resp_tabla.status_code, 200)

        resp_post = self.client.post(
            reverse("contratos:cambiar_estado_contrato", args=[self.contrato_a.id]),
            {"estado": ContratoEmpresa.Estado.SUSPENDIDO},
        )
        self.assertEqual(resp_post.status_code, 200)
        self.contrato_a.refresh_from_db()
        self.assertEqual(self.contrato_a.estado, ContratoEmpresa.Estado.SUSPENDIDO)
        self.assertTrue(
            AuditoriaAccion.objects.filter(
                empresa=self.empresa_a,
                accion="CONTRATO_ESTADO_ACTUALIZADO",
                entidad_id=str(self.contrato_a.id),
                usuario=self.superadmin,
            ).exists()
        )

    def test_superadmin_crea_empresa_admin_plan_contrato_y_bloquea_no_superadmin(self) -> None:
        hoy = timezone.localdate()

        # Usuario no SuperAdmin recibe 403 en todas las rutas de gestión SuperAdmin
        self.client.force_login(self.supervisor_a)
        for url in (
            reverse("contratos:crear_empresa"),
            reverse("contratos:cambiar_estado_empresa", args=[self.empresa_a.id]),
            reverse("contratos:crear_plan"),
            reverse("contratos:crear_contrato"),
        ):
            self.assertEqual(self.client.post(url, {}).status_code, 403)

        self.client.force_login(self.superadmin)

        # 1. Crear empresa + usuario administrador inicial
        resp_emp = self.client.post(
            reverse("contratos:crear_empresa"),
            {
                "razon_social": "Seguridad Gamma SpA",
                "nombre_fantasia": "Gamma Seguridad",
                "rut_identificador": "76.888.999-0",
                "correo_contacto": "contacto@gamma.cl",
                "telefono_contacto": "+56912345678",
                "admin_username": "admin_gamma",
                "admin_password": "PasswordGamma2026!",
                "admin_nombre": "Carlos Vera",
            },
        )
        self.assertEqual(resp_emp.status_code, 200)
        self.assertIn("HX-Trigger", resp_emp)
        empresa_gamma = Empresa.objects.get(rut_identificador="76.888.999-0")
        admin_gamma = Usuario.objects.get(username="admin_gamma", empresa=empresa_gamma)
        self.assertEqual(admin_gamma.rol, Usuario.Rol.ADMINISTRADOR_EMPRESA)
        self.assertTrue(
            AuditoriaAccion.objects.filter(
                empresa=empresa_gamma,
                accion="EMPRESA_CREADA",
                entidad_id=str(empresa_gamma.id),
                usuario=self.superadmin,
            ).exists()
        )

        # Contraseña corta (< 10) debe devolver 400 con toast de error
        resp_emp_err = self.client.post(
            reverse("contratos:crear_empresa"),
            {
                "razon_social": "Otra Empresa SpA",
                "rut_identificador": "76.888.998-K",
                "correo_contacto": "otra@empresa.cl",
                "admin_username": "admin_otra",
                "admin_password": "corta",
            },
        )
        self.assertEqual(resp_emp_err.status_code, 400)
        self.assertIn("HX-Trigger", resp_emp_err)

        # 2. Cambiar estado de empresa (desactivar) con auditoría
        resp_estado_emp = self.client.post(
            reverse("contratos:cambiar_estado_empresa", args=[empresa_gamma.id]),
            {"activa": "false"},
        )
        self.assertEqual(resp_estado_emp.status_code, 200)
        empresa_gamma.refresh_from_db()
        self.assertFalse(empresa_gamma.activa)
        self.assertTrue(
            AuditoriaAccion.objects.filter(
                empresa=empresa_gamma,
                accion="EMPRESA_ESTADO_ACTUALIZADO",
                entidad_id=str(empresa_gamma.id),
                usuario=self.superadmin,
            ).exists()
        )

        # 3. Crear plan SaaS con auditoría
        resp_plan = self.client.post(
            reverse("contratos:crear_plan"),
            {
                "codigo": "ENTERPRISE",
                "nombre": "Plan Enterprise",
                "max_instalaciones": "25",
                "max_puntos_control": "500",
                "max_guardias": "120",
                "precio_mensual_clp": "299990",
                "descripcion": "Plan corporativo multi-sitio",
            },
        )
        self.assertEqual(resp_plan.status_code, 200)
        plan_ent = PlanSuscripcion.objects.get(codigo="ENTERPRISE")
        self.assertEqual(plan_ent.max_guardias, 120)
        self.assertTrue(
            AuditoriaAccion.objects.filter(
                accion="PLAN_CREADO",
                entidad_id=str(plan_ent.id),
                usuario=self.superadmin,
            ).exists()
        )

        # 4. Crear contrato SaaS con auditoría
        resp_ctr = self.client.post(
            reverse("contratos:crear_contrato"),
            {
                "empresa_id": str(empresa_gamma.id),
                "plan_id": str(plan_ent.id),
                "fecha_inicio": hoy.isoformat(),
                "fecha_vencimiento": (hoy + timedelta(days=365)).isoformat(),
                "estado": ContratoEmpresa.Estado.ACTIVO,
                "dias_aviso_previo": "15",
                "bloqueo_automatico": "on",
                "observaciones": "Contrato anual Enterprise",
            },
        )
        self.assertEqual(resp_ctr.status_code, 200)
        contrato_gamma = ContratoEmpresa.objects.get(empresa=empresa_gamma, plan=plan_ent)
        self.assertTrue(
            AuditoriaAccion.objects.filter(
                empresa=empresa_gamma,
                accion="CONTRATO_CREADO",
                entidad_id=str(contrato_gamma.id),
                usuario=self.superadmin,
            ).exists()
        )

    def test_superadmin_edita_empresa_plan_contrato_con_validaciones_auditoria_y_403(self) -> None:
        hoy = timezone.localdate()

        # Bloqueo 403 para usuario no SuperAdmin en las 3 rutas de edición
        self.client.force_login(self.supervisor_a)
        for url in (
            reverse("contratos:editar_empresa", args=[self.empresa_a.id]),
            reverse("contratos:editar_plan", args=[self.plan_basico.id]),
            reverse("contratos:editar_contrato", args=[self.contrato_a.id]),
        ):
            self.assertEqual(self.client.post(url, {}).status_code, 403)

        self.client.force_login(self.superadmin)

        # 1. Editar empresa (éxito + error 400 por RUT duplicado)
        resp_emp = self.client.post(
            reverse("contratos:editar_empresa", args=[self.empresa_a.id]),
            {
                "razon_social": "Empresa Alfa Renovada SpA",
                "nombre_fantasia": "Alfa Plus",
                "rut_identificador": "76.300.001-1",
                "correo_contacto": "nuevo@alfa.cl",
                "telefono_contacto": "+56999998888",
            },
        )
        self.assertEqual(resp_emp.status_code, 200)
        self.assertIn("HX-Trigger", resp_emp)
        self.empresa_a.refresh_from_db()
        self.assertEqual(self.empresa_a.razon_social, "Empresa Alfa Renovada SpA")
        self.assertTrue(
            AuditoriaAccion.objects.filter(
                empresa=self.empresa_a,
                accion="EMPRESA_EDITADA",
                entidad_id=str(self.empresa_a.id),
                usuario=self.superadmin,
            ).exists()
        )

        resp_emp_dup = self.client.post(
            reverse("contratos:editar_empresa", args=[self.empresa_a.id]),
            {
                "razon_social": "Empresa Alfa Renovada SpA",
                "rut_identificador": self.empresa_b.rut_identificador,
                "correo_contacto": "nuevo@alfa.cl",
            },
        )
        self.assertEqual(resp_emp_dup.status_code, 400)
        self.assertIn("HX-Trigger", resp_emp_dup)

        # 2. Editar plan (éxito + error 400 por límite <= 0)
        resp_plan = self.client.post(
            reverse("contratos:editar_plan", args=[self.plan_basico.id]),
            {
                "codigo": "BASICO",
                "nombre": "Plan Básico 2026",
                "max_instalaciones": "3",
                "max_puntos_control": "50",
                "max_guardias": "10",
                "precio_mensual_clp": "79990",
                "descripcion": "Actualizado",
                "activo": "on",
            },
        )
        self.assertEqual(resp_plan.status_code, 200)
        self.plan_basico.refresh_from_db()
        self.assertEqual(self.plan_basico.nombre, "Plan Básico 2026")
        self.assertEqual(self.plan_basico.max_instalaciones, 3)
        self.assertTrue(
            AuditoriaAccion.objects.filter(
                accion="PLAN_EDITADO",
                entidad_id=str(self.plan_basico.id),
                usuario=self.superadmin,
            ).exists()
        )

        resp_plan_err = self.client.post(
            reverse("contratos:editar_plan", args=[self.plan_basico.id]),
            {
                "codigo": "BASICO",
                "nombre": "Plan Inválido",
                "max_instalaciones": "0",
                "max_puntos_control": "50",
                "max_guardias": "10",
                "precio_mensual_clp": "79990",
            },
        )
        self.assertEqual(resp_plan_err.status_code, 400)

        # 3. Editar contrato (éxito + error 400 por fecha vencimiento < inicio)
        resp_ctr = self.client.post(
            reverse("contratos:editar_contrato", args=[self.contrato_a.id]),
            {
                "plan_id": str(self.plan_basico.id),
                "fecha_inicio": hoy.isoformat(),
                "fecha_vencimiento": (hoy + timedelta(days=90)).isoformat(),
                "estado": ContratoEmpresa.Estado.POR_VENCER,
                "dias_aviso_previo": "20",
                "bloqueo_automatico": "on",
                "observaciones": "Extendido 90 días",
            },
        )
        self.assertEqual(resp_ctr.status_code, 200)
        self.contrato_a.refresh_from_db()
        self.assertEqual(self.contrato_a.estado, ContratoEmpresa.Estado.POR_VENCER)
        self.assertEqual(self.contrato_a.dias_aviso_previo, 20)
        self.assertTrue(
            AuditoriaAccion.objects.filter(
                empresa=self.empresa_a,
                accion="CONTRATO_EDITADO",
                entidad_id=str(self.contrato_a.id),
                usuario=self.superadmin,
            ).exists()
        )

        resp_ctr_err = self.client.post(
            reverse("contratos:editar_contrato", args=[self.contrato_a.id]),
            {
                "plan_id": str(self.plan_basico.id),
                "fecha_inicio": (hoy + timedelta(days=10)).isoformat(),
                "fecha_vencimiento": hoy.isoformat(),
                "estado": ContratoEmpresa.Estado.ACTIVO,
                "dias_aviso_previo": "15",
            },
        )
        self.assertEqual(resp_ctr_err.status_code, 400)
