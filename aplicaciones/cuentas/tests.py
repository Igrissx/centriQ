"""Pruebas unitarias de inicio/cierre de sesión seguro y auditoría en el módulo de cuentas."""
from __future__ import annotations

from django.test import TestCase
from django.urls import reverse

from aplicaciones.cuentas.models import AuditoriaAccion, Empresa, Usuario


class CierreSesionSeguroTests(TestCase):
    """Valida que /cuentas/salir/ exija POST, cierre sesión y registre auditoría."""

    def setUp(self) -> None:
        self.empresa = Empresa.objects.create(
            razon_social="Seguridad Cuentas SpA",
            rut_identificador="76.555.001-9",
            correo_contacto="contacto@cuentas.cl",
        )
        self.supervisor = Usuario.objects.create_user(
            username="sup_logout",
            password="PasswordSegura123!",
            empresa=self.empresa,
            rol=Usuario.Rol.SUPERVISOR,
        )
        self.url_salir = reverse("cuentas_salir")

    def test_get_cuentas_salir_devuelve_405(self) -> None:
        resp_anon = self.client.get(self.url_salir)
        self.assertEqual(resp_anon.status_code, 405)

        self.client.force_login(self.supervisor)
        resp_auth = self.client.get(self.url_salir)
        self.assertEqual(resp_auth.status_code, 405)
        self.assertEqual(AuditoriaAccion.objects.filter(accion="CIERRE_SESION").count(), 0)

    def test_post_cuentas_salir_cierra_sesion_redirige_y_registra_auditoria(self) -> None:
        self.client.force_login(self.supervisor)
        resp = self.client.post(
            self.url_salir,
            HTTP_USER_AGENT="CentriQ-TestBrowser/1.0",
            HTTP_X_FORWARDED_FOR="203.0.113.42, 10.0.0.1",
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Location"], "/cuentas/ingresar/")
        self.assertNotIn("_auth_user_id", self.client.session)

        registro = AuditoriaAccion.objects.get(
            accion="CIERRE_SESION",
            usuario=self.supervisor,
        )
        self.assertEqual(registro.empresa_id, self.empresa.id)
        self.assertEqual(registro.entidad, "Usuario")
        self.assertEqual(registro.entidad_id, str(self.supervisor.id))
        self.assertEqual(registro.resultado, AuditoriaAccion.Resultado.EXITOSO)
        self.assertEqual(registro.direccion_ip, "203.0.113.42")
        self.assertEqual(registro.agente_usuario, "CentriQ-TestBrowser/1.0")
        self.assertEqual(registro.detalle.get("rol"), Usuario.Rol.SUPERVISOR)

    def test_post_cuentas_salir_con_ip_malformada_no_falla_y_anonimo_no_audita(self) -> None:
        self.client.force_login(self.supervisor)
        resp = self.client.post(
            self.url_salir,
            HTTP_X_FORWARDED_FOR="no-es-una-ip-valida",
            REMOTE_ADDR="127.0.0.1",
        )
        self.assertEqual(resp.status_code, 302)
        registro = AuditoriaAccion.objects.get(accion="CIERRE_SESION", usuario=self.supervisor)
        self.assertEqual(registro.direccion_ip, "127.0.0.1")

        # Usuario anónimo redirige sin crear nuevo registro de auditoría
        resp_anon = self.client.post(self.url_salir)
        self.assertEqual(resp_anon.status_code, 302)
        self.assertEqual(resp_anon["Location"], "/cuentas/ingresar/")
        self.assertEqual(AuditoriaAccion.objects.filter(accion="CIERRE_SESION").count(), 1)


class InicioSesionSeguroTests(TestCase):
    """Valida GET/POST /cuentas/ingresar/, auditoría, empresa inactiva y anti Open Redirect."""

    def setUp(self) -> None:
        self.empresa_activa = Empresa.objects.create(
            razon_social="Seguridad Activa SpA",
            rut_identificador="76.700.001-1",
            correo_contacto="ops@activa.cl",
            activa=True,
        )
        self.empresa_inactiva = Empresa.objects.create(
            razon_social="Seguridad Inactiva SpA",
            rut_identificador="76.700.002-2",
            correo_contacto="ops@inactiva.cl",
            activa=False,
        )
        self.superadmin = Usuario.objects.create_user(
            username="super_login",
            password="PasswordSegura123!",
            rol=Usuario.Rol.SUPER_ADMINISTRADOR,
            is_staff=True,
        )
        self.supervisor = Usuario.objects.create_user(
            username="sup_login",
            password="PasswordSegura123!",
            empresa=self.empresa_activa,
            rol=Usuario.Rol.SUPERVISOR,
        )
        self.guardia = Usuario.objects.create_user(
            username="grd_login",
            password="PasswordSegura123!",
            empresa=self.empresa_activa,
            rol=Usuario.Rol.GUARDIA,
        )
        self.usuario_empresa_inactiva = Usuario.objects.create_user(
            username="sup_inactiva",
            password="PasswordSegura123!",
            empresa=self.empresa_inactiva,
            rol=Usuario.Rol.SUPERVISOR,
        )
        self.url_ingresar = reverse("cuentas_ingresar")

    def test_get_cuentas_ingresar_devuelve_200(self) -> None:
        resp = self.client.get(self.url_ingresar)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'name="username"')
        self.assertContains(resp, 'name="password"')

    def test_login_exitoso_redirige_por_rol_y_registra_auditoria(self) -> None:
        casos = [
            (self.superadmin, "/superadmin/"),
            (self.supervisor, "/panel/"),
            (self.guardia, "/pwa/"),
        ]
        for usuario, destino_esperado in casos:
            self.client.logout()
            resp = self.client.post(
                self.url_ingresar,
                {"username": usuario.username, "password": "PasswordSegura123!"},
                HTTP_USER_AGENT="CentriQ-LoginTest/1.0",
                REMOTE_ADDR="198.51.100.10",
            )
            self.assertEqual(resp.status_code, 302)
            self.assertEqual(resp["Location"], destino_esperado)
            self.assertIn("_auth_user_id", self.client.session)

            auditoria = AuditoriaAccion.objects.get(
                accion="INICIO_SESION",
                usuario=usuario,
                resultado=AuditoriaAccion.Resultado.EXITOSO,
            )
            self.assertEqual(auditoria.direccion_ip, "198.51.100.10")
            self.assertEqual(auditoria.agente_usuario, "CentriQ-LoginTest/1.0")
            self.assertNotIn("PasswordSegura123!", str(auditoria.detalle))

    def test_credenciales_invalidas_registran_auditoria_denegado_sin_clave(self) -> None:
        resp = self.client.post(
            self.url_ingresar,
            {"username": "sup_login", "password": "ClaveIncorrectaSuperSecreta!"},
            REMOTE_ADDR="198.51.100.20",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)

        auditoria = AuditoriaAccion.objects.get(
            accion="INICIO_SESION",
            resultado=AuditoriaAccion.Resultado.DENEGADO,
        )
        self.assertIsNone(auditoria.usuario)
        self.assertEqual(auditoria.direccion_ip, "198.51.100.20")
        self.assertEqual(auditoria.detalle.get("username"), "sup_login")
        self.assertNotIn("ClaveIncorrectaSuperSecreta!", str(auditoria.detalle))

    def test_empresa_inactiva_es_bloqueada_y_auditada(self) -> None:
        resp = self.client.post(
            self.url_ingresar,
            {"username": "sup_inactiva", "password": "PasswordSegura123!"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)

        auditoria = AuditoriaAccion.objects.get(
            accion="INICIO_SESION",
            usuario=self.usuario_empresa_inactiva,
            resultado=AuditoriaAccion.Resultado.DENEGADO,
        )
        self.assertEqual(auditoria.empresa_id, self.empresa_inactiva.id)
        self.assertEqual(auditoria.detalle.get("motivo"), "EMPRESA_INACTIVA_O_SIN_EMPRESA")

    def test_proteccion_anti_open_redirect_en_parametro_next(self) -> None:
        # URL externa maliciosa debe ser ignorada y redirigir por rol
        resp_malicioso = self.client.post(
            f"{self.url_ingresar}?next=https://malicioso.ejemplo/phishing",
            {
                "username": "sup_login",
                "password": "PasswordSegura123!",
                "next": "https://malicioso.ejemplo/phishing",
            },
        )
        self.assertEqual(resp_malicioso.status_code, 302)
        self.assertEqual(resp_malicioso["Location"], "/panel/")

        # URL interna segura sí debe respetarse
        self.client.logout()
        resp_seguro = self.client.post(
            self.url_ingresar,
            {
                "username": "sup_login",
                "password": "PasswordSegura123!",
                "next": "/panel/reporte/",
            },
        )
        self.assertEqual(resp_seguro.status_code, 302)
        self.assertEqual(resp_seguro["Location"], "/panel/reporte/")
