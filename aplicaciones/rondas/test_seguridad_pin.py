"""Pruebas de auditoría de seguridad para Modo Dispositivo por Instalación y PIN de 4 dígitos."""
from __future__ import annotations

import json
import uuid
from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from aplicaciones.contratos.models import ContratoEmpresa, PlanSuscripcion
from aplicaciones.cuentas.models import Empresa, Usuario
from aplicaciones.cuentas.servicios import calcular_pin_hash
from aplicaciones.operaciones.models import DispositivoInstalacion, Instalacion, PuntoControl
from aplicaciones.operaciones.servicios import (
    calcular_hash_secreto,
    crear_dispositivo_instalacion_empresa,
    generar_token_qr,
    revocar_dispositivo_instalacion_empresa,
    vincular_dispositivo_por_codigo,
)


class AuditoriaSeguridadModoDispositivoPinTests(TestCase):
    """Valida privacidad de PIN/RUT, aislamiento cross-tenant, revocación, contrato y throttling."""

    def setUp(self) -> None:
        cache.clear()
        hoy = timezone.localdate()
        self.plan = PlanSuscripcion.objects.create(
            codigo="AUDIT-PRO",
            nombre="Plan Auditoría",
            max_instalaciones=10,
            max_puntos_control=50,
            max_guardias=50,
            precio_mensual_clp=100000,
        )

        # Empresa A (Activa con contrato vigente)
        self.empresa_a = Empresa.objects.create(
            razon_social="Seguridad Alfa SpA",
            nombre_fantasia="Alfa",
            rut_identificador="76.111.111-1",
            correo_contacto="alfa@example.cl",
            activa=True,
        )
        self.contrato_a = ContratoEmpresa.objects.create(
            empresa=self.empresa_a,
            plan=self.plan,
            estado=ContratoEmpresa.Estado.ACTIVO,
            fecha_inicio=hoy - timedelta(days=5),
            fecha_vencimiento=hoy + timedelta(days=30),
        )
        self.admin_a = Usuario.objects.create_user(
            username="admin_alfa",
            password="PasswordSeguro123!",
            email="admin@alfa.cl",
            empresa=self.empresa_a,
            rol=Usuario.Rol.ADMINISTRADOR_EMPRESA,
        )
        self.supervisor_a = Usuario.objects.create_user(
            username="sup_alfa",
            password="PasswordSeguro123!",
            email="sup@alfa.cl",
            empresa=self.empresa_a,
            rol=Usuario.Rol.SUPERVISOR,
        )
        self.inst_a1 = Instalacion.objects.create(
            empresa=self.empresa_a,
            codigo="ALFA-01",
            nombre="Planta Alfa Norte",
            activa=True,
        )
        self.inst_a2 = Instalacion.objects.create(
            empresa=self.empresa_a,
            codigo="ALFA-02",
            nombre="Bodega Alfa Sur",
            activa=True,
        )
        self.punto_a1 = PuntoControl.objects.create(
            empresa=self.empresa_a,
            instalacion=self.inst_a1,
            codigo_interno="P-A1",
            nombre="Portería Alfa Norte",
            orden_secuencial=1,
            activo=True,
        )
        self.punto_a2 = PuntoControl.objects.create(
            empresa=self.empresa_a,
            instalacion=self.inst_a2,
            codigo_interno="P-A2",
            nombre="Portón Alfa Sur",
            orden_secuencial=1,
            activo=True,
        )
        self.guardia_a1 = Usuario.objects.create_user(
            username="guardia_a1",
            password=None,
            email="g1@alfa.cl",
            first_name="Carlos",
            last_name="Pérez",
            empresa=self.empresa_a,
            rol=Usuario.Rol.GUARDIA,
            rut_documento="18.765.432-1",
            pin_ronda="1876",
        )
        self.guardia_a_solo_inst2 = Usuario.objects.create_user(
            username="guardia_a2",
            password=None,
            email="g2@alfa.cl",
            first_name="Lucía",
            last_name="Rojas",
            empresa=self.empresa_a,
            rol=Usuario.Rol.GUARDIA,
            rut_documento="19.222.333-4",
            pin_ronda="1922",
        )
        self.guardia_a_solo_inst2.instalaciones_asignadas.set([self.inst_a2])

        self.guardia_a_inactivo = Usuario.objects.create_user(
            username="guardia_inactivo",
            password=None,
            email="ginact@alfa.cl",
            empresa=self.empresa_a,
            rol=Usuario.Rol.GUARDIA,
            rut_documento="15.000.111-2",
            pin_ronda="1500",
            is_active=False,
        )

        # Empresa B (otro tenant)
        self.empresa_b = Empresa.objects.create(
            razon_social="Seguridad Beta SpA",
            nombre_fantasia="Beta",
            rut_identificador="76.222.222-2",
            correo_contacto="beta@example.cl",
            activa=True,
        )
        self.contrato_b = ContratoEmpresa.objects.create(
            empresa=self.empresa_b,
            plan=self.plan,
            estado=ContratoEmpresa.Estado.ACTIVO,
            fecha_inicio=hoy - timedelta(days=5),
            fecha_vencimiento=hoy + timedelta(days=30),
        )
        self.admin_b = Usuario.objects.create_user(
            username="admin_beta",
            password="PasswordSeguro123!",
            email="admin@beta.cl",
            empresa=self.empresa_b,
            rol=Usuario.Rol.ADMINISTRADOR_EMPRESA,
        )
        self.inst_b1 = Instalacion.objects.create(
            empresa=self.empresa_b,
            codigo="BETA-01",
            nombre="Planta Beta",
            activa=True,
        )
        self.punto_b1 = PuntoControl.objects.create(
            empresa=self.empresa_b,
            instalacion=self.inst_b1,
            codigo_interno="P-B1",
            nombre="Acceso Beta",
            orden_secuencial=1,
            activo=True,
        )
        self.guardia_b1 = Usuario.objects.create_user(
            username="guardia_b1",
            password=None,
            email="gb1@beta.cl",
            empresa=self.empresa_b,
            rol=Usuario.Rol.GUARDIA,
            rut_documento="17.333.444-5",
            pin_ronda="1733",
        )

        # Dispositivo vinculado a inst_a1
        self.dispositivo_a1, self.codigo_a1 = crear_dispositivo_instalacion_empresa(
            self.empresa_a,
            instalacion_id=self.inst_a1.id,
            nombre_dispositivo="Teléfono Portería A1",
            actor=self.admin_a,
        )
        self.dispositivo_a1, self.token_a1 = vincular_dispositivo_por_codigo(
            codigo_vinculacion=self.codigo_a1,
        )
        self.api = APIClient()

    def _headers_dispositivo(self, token: str | None = None) -> dict[str, str]:
        return {"HTTP_X_DISPOSITIVO_TOKEN": token or self.token_a1}

    def test_token_dispositivo_solo_se_almacena_hasheado_en_bd(self) -> None:
        self.dispositivo_a1.refresh_from_db()
        self.assertEqual(len(self.dispositivo_a1.token_hash or ""), 64)
        self.assertEqual(self.dispositivo_a1.token_hash, calcular_hash_secreto(self.token_a1))
        self.assertNotEqual(self.dispositivo_a1.token_hash, self.token_a1)
        self.assertEqual(self.dispositivo_a1.codigo_vinculacion_hash, "")
        self.assertIsNone(self.dispositivo_a1.codigo_vinculacion_expira_en)

    def test_precarga_dispositivo_nunca_expone_pin_rut_correo_password_ni_token_hash(self) -> None:
        resp = self.api.get("/api/v1/movil/precarga/", **self._headers_dispositivo())
        self.assertEqual(resp.status_code, 200)
        cuerpo = resp.json()
        texto_plano = json.dumps(cuerpo, ensure_ascii=False)

        # Ningún secreto ni PII prohibida en toda la respuesta
        for prohibido in [
            "pin_ronda",
            "rut_documento",
            "password",
            "token_hash",
            "codigo_vinculacion_hash",
            self.guardia_a1.pin_ronda,
            self.guardia_a1.rut_documento,
            self.guardia_a1.email,
            self.token_a1,
            self.dispositivo_a1.token_hash,
        ]:
            self.assertNotIn(str(prohibido), texto_plano)

        # Guardias autorizados: solo guardia_a1 (guardia_a_solo_inst2 e inactivo excluidos)
        guardias = cuerpo["guardias"]
        self.assertEqual(len(guardias), 1)
        self.assertEqual(set(guardias[0].keys()), {"id", "nombre_completo", "pin_hash"})
        self.assertEqual(guardias[0]["id"], str(self.guardia_a1.id))
        self.assertEqual(
            guardias[0]["pin_hash"],
            calcular_pin_hash(self.empresa_a.id, "1876"),
        )

    def test_sincronizar_rechaza_idor_instalacion_guardia_y_qr_ajenos(self) -> None:
        ahora_iso = timezone.now().isoformat()
        qr_a1 = generar_token_qr(self.punto_a1)
        qr_a2 = generar_token_qr(self.punto_a2)
        qr_b1 = generar_token_qr(self.punto_b1)

        payload = {
            "dispositivo_id": str(self.dispositivo_a1.id),
            "enviado_en_dispositivo": ahora_iso,
            "rondas": [
                # 1. Otra instalación misma empresa -> RECHAZADO
                {
                    "uuid_cliente": str(uuid.uuid4()),
                    "instalacion_id": str(self.inst_a2.id),
                    "guardia_id": str(self.guardia_a1.id),
                    "estado": "EN_CURSO",
                    "iniciada_en_dispositivo": ahora_iso,
                },
                # 2. Instalación otra empresa -> RECHAZADO
                {
                    "uuid_cliente": str(uuid.uuid4()),
                    "instalacion_id": str(self.inst_b1.id),
                    "guardia_id": str(self.guardia_a1.id),
                    "estado": "EN_CURSO",
                    "iniciada_en_dispositivo": ahora_iso,
                },
                # 3. Guardia otra empresa -> RECHAZADO
                {
                    "uuid_cliente": str(uuid.uuid4()),
                    "instalacion_id": str(self.inst_a1.id),
                    "guardia_id": str(self.guardia_b1.id),
                    "estado": "EN_CURSO",
                    "iniciada_en_dispositivo": ahora_iso,
                },
                # 4. Guardia inactivo -> RECHAZADO
                {
                    "uuid_cliente": str(uuid.uuid4()),
                    "instalacion_id": str(self.inst_a1.id),
                    "guardia_id": str(self.guardia_a_inactivo.id),
                    "estado": "EN_CURSO",
                    "iniciada_en_dispositivo": ahora_iso,
                },
                # 5. Usuario rol SUPERVISOR (no GUARDIA) -> RECHAZADO
                {
                    "uuid_cliente": str(uuid.uuid4()),
                    "instalacion_id": str(self.inst_a1.id),
                    "guardia_id": str(self.supervisor_a.id),
                    "estado": "EN_CURSO",
                    "iniciada_en_dispositivo": ahora_iso,
                },
                # 6. Guardia restringido a inst_a2 intentando operar en inst_a1 -> RECHAZADO
                {
                    "uuid_cliente": str(uuid.uuid4()),
                    "instalacion_id": str(self.inst_a1.id),
                    "guardia_id": str(self.guardia_a_solo_inst2.id),
                    "estado": "EN_CURSO",
                    "iniciada_en_dispositivo": ahora_iso,
                },
            ],
            "marcajes": [
                # 7. Punto QR de otra instalación (misma empresa) -> RECHAZADO
                {
                    "uuid_cliente": str(uuid.uuid4()),
                    "guardia_id": str(self.guardia_a1.id),
                    "instalacion_id": str(self.inst_a1.id),
                    "punto_control_id": str(self.punto_a2.id),
                    "qr_escaneado": qr_a2,
                    "registrado_en_dispositivo": ahora_iso,
                },
                # 8. Punto QR de otra empresa -> RECHAZADO
                {
                    "uuid_cliente": str(uuid.uuid4()),
                    "guardia_id": str(self.guardia_a1.id),
                    "instalacion_id": str(self.inst_a1.id),
                    "punto_control_id": str(self.punto_b1.id),
                    "qr_escaneado": qr_b1,
                    "registrado_en_dispositivo": ahora_iso,
                },
                # 9. Punto válido con QR adulterado de otra empresa -> QR_INVALIDO
                {
                    "uuid_cliente": str(uuid.uuid4()),
                    "guardia_id": str(self.guardia_a1.id),
                    "instalacion_id": str(self.inst_a1.id),
                    "punto_control_id": str(self.punto_a1.id),
                    "qr_escaneado": qr_b1,
                    "registrado_en_dispositivo": ahora_iso,
                },
                # 10. Marcaje válido del guardia autorizado en inst_a1 -> VALIDO
                {
                    "uuid_cliente": str(uuid.uuid4()),
                    "guardia_id": str(self.guardia_a1.id),
                    "instalacion_id": str(self.inst_a1.id),
                    "punto_control_id": str(self.punto_a1.id),
                    "qr_escaneado": qr_a1,
                    "registrado_en_dispositivo": ahora_iso,
                },
            ],
            "novedades": [],
        }

        resp = self.api.post(
            "/api/v1/movil/sincronizar/",
            data=payload,
            format="json",
            **self._headers_dispositivo(),
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()

        self.assertEqual(data["resumen"]["rondas_creadas"], 0)
        self.assertEqual(data["resumen"]["rondas_rechazadas"], 6)
        self.assertTrue(all(r["estado"] == "RECHAZADO" for r in data["rondas"]))

        self.assertEqual(data["marcajes"][0]["estado"], "RECHAZADO")
        self.assertEqual(data["marcajes"][1]["estado"], "RECHAZADO")
        self.assertEqual(data["marcajes"][2]["estado"], "CREADO")
        self.assertEqual(data["marcajes"][2]["estado_validacion"], "QR_INVALIDO")
        self.assertEqual(data["marcajes"][3]["estado"], "CREADO")
        self.assertEqual(data["marcajes"][3]["estado_validacion"], "VALIDO")

    def test_revocacion_inactivacion_y_contrato_bloqueado_en_precarga_y_sincronizar(self) -> None:
        ahora_iso = timezone.now().isoformat()
        lote_vacio = {
            "dispositivo_id": str(self.dispositivo_a1.id),
            "enviado_en_dispositivo": ahora_iso,
            "rondas": [],
            "marcajes": [],
            "novedades": [],
        }

        # 1. Contrato SUSPENDIDO -> 403
        self.contrato_a.estado = ContratoEmpresa.Estado.SUSPENDIDO
        self.contrato_a.save(update_fields=["estado"])
        self.assertEqual(
            self.api.get("/api/v1/movil/precarga/", **self._headers_dispositivo()).status_code,
            403,
        )
        self.assertEqual(
            self.api.post(
                "/api/v1/movil/sincronizar/",
                data=lote_vacio,
                format="json",
                **self._headers_dispositivo(),
            ).status_code,
            403,
        )

        # 2. Contrato VENCIDO -> 403
        self.contrato_a.estado = ContratoEmpresa.Estado.VENCIDO
        self.contrato_a.save(update_fields=["estado"])
        self.assertEqual(
            self.api.get("/api/v1/movil/precarga/", **self._headers_dispositivo()).status_code,
            403,
        )

        # Restaurar contrato activo
        self.contrato_a.estado = ContratoEmpresa.Estado.ACTIVO
        self.contrato_a.save(update_fields=["estado"])

        # 3. Instalación inactiva -> 401
        self.inst_a1.activa = False
        self.inst_a1.save(update_fields=["activa"])
        self.assertEqual(
            self.api.get("/api/v1/movil/precarga/", **self._headers_dispositivo()).status_code,
            401,
        )
        self.assertEqual(
            self.api.post(
                "/api/v1/movil/sincronizar/",
                data=lote_vacio,
                format="json",
                **self._headers_dispositivo(),
            ).status_code,
            401,
        )
        self.inst_a1.activa = True
        self.inst_a1.save(update_fields=["activa"])

        # 4. Empresa inactiva -> 401
        self.empresa_a.activa = False
        self.empresa_a.save(update_fields=["activa"])
        self.assertEqual(
            self.api.get("/api/v1/movil/precarga/", **self._headers_dispositivo()).status_code,
            401,
        )
        self.empresa_a.activa = True
        self.empresa_a.save(update_fields=["activa"])

        # 5. Dispositivo revocado -> 401
        revocar_dispositivo_instalacion_empresa(
            self.empresa_a,
            dispositivo_id=self.dispositivo_a1.id,
            actor=self.admin_a,
        )
        self.assertEqual(
            self.api.get("/api/v1/movil/precarga/", **self._headers_dispositivo()).status_code,
            401,
        )
        self.assertEqual(
            self.api.post(
                "/api/v1/movil/sincronizar/",
                data=lote_vacio,
                format="json",
                **self._headers_dispositivo(),
            ).status_code,
            401,
        )

    def test_codigo_vinculacion_unico_uso_expiracion_y_throttling(self) -> None:
        # 1. Código ya usado no puede reutilizarse (400)
        resp_reuso = self.api.post(
            "/api/v1/movil/dispositivo/vincular/",
            data={"codigo_vinculacion": self.codigo_a1},
            format="json",
        )
        self.assertEqual(resp_reuso.status_code, 400)

        # 2. Código expirado rechazado (400)
        disp_exp, cod_exp = crear_dispositivo_instalacion_empresa(
            self.empresa_a,
            instalacion_id=self.inst_a1.id,
            nombre_dispositivo="Dispositivo Expirado",
            actor=self.admin_a,
        )
        DispositivoInstalacion.objects.filter(id=disp_exp.id).update(
            codigo_vinculacion_expira_en=timezone.now() - timedelta(minutes=1)
        )
        resp_exp = self.api.post(
            "/api/v1/movil/dispositivo/vincular/",
            data={"codigo_vinculacion": cod_exp},
            format="json",
        )
        self.assertEqual(resp_exp.status_code, 400)

        # 3. Rate limiting (10/minute): intentos repetidos deben recibir 429
        cache.clear()
        codigos_respuesta: list[int] = []
        for idx in range(11):
            r = self.api.post(
                "/api/v1/movil/dispositivo/vincular/",
                data={"codigo_vinculacion": f"XXXX-00{idx:02d}"},
                format="json",
            )
            codigos_respuesta.append(r.status_code)
        self.assertIn(429, codigos_respuesta)
        self.assertEqual(codigos_respuesta[-1], 429)

    def test_panel_dispositivos_aislamiento_cross_tenant_y_rbac(self) -> None:
        # Admin de Empresa B intenta crear dispositivo para instalación de Empresa A -> 403
        self.client.force_login(self.admin_b)
        resp_crear_ajeno = self.client.post(
            "/panel/gestion/dispositivos/crear/",
            data={"instalacion_id": str(self.inst_a1.id), "nombre_dispositivo": "Intruso"},
        )
        self.assertEqual(resp_crear_ajeno.status_code, 403)

        # Admin de Empresa B intenta revocar dispositivo de Empresa A -> 403
        resp_revocar_ajeno = self.client.post(
            f"/panel/gestion/dispositivos/{self.dispositivo_a1.id}/revocar/"
        )
        self.assertEqual(resp_revocar_ajeno.status_code, 403)
        self.dispositivo_a1.refresh_from_db()
        self.assertTrue(self.dispositivo_a1.activo)

        # Guardia intenta listar, crear y revocar dispositivos -> 403
        self.client.force_login(self.guardia_a1)
        self.assertEqual(self.client.get("/panel/gestion/dispositivos/").status_code, 403)
        self.assertEqual(
            self.client.post(
                "/panel/gestion/dispositivos/crear/",
                data={"instalacion_id": str(self.inst_a1.id)},
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                f"/panel/gestion/dispositivos/{self.dispositivo_a1.id}/revocar/"
            ).status_code,
            403,
        )
