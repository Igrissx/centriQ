"""Modelos de identidad multi-empresa y trazabilidad de auditoría."""
from __future__ import annotations

import uuid
from typing import Any, Self

from django.contrib.auth.models import AbstractUser, UserManager
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import RegexValidator
from django.db import models

from aplicaciones.comun.modelos_base import GestorEmpresa, ModeloBaseTemporal


class ConsultaUsuario(models.QuerySet):
    """QuerySet de usuarios con aislamiento explícito por empresa."""

    def por_empresa(self, empresa: Empresa | uuid.UUID) -> Self:
        empresa_id = empresa.pk if hasattr(empresa, "pk") else empresa
        return self.filter(empresa_id=empresa_id)

    def de_usuario(self, usuario: Usuario) -> Self:
        if not usuario or not usuario.is_authenticated:
            raise PermissionDenied("Se requiere un usuario autenticado.")
        if usuario.es_super_administrador:
            return self
        if not usuario.empresa_id:
            raise PermissionDenied("El usuario no tiene una empresa asignada.")
        return self.filter(empresa_id=usuario.empresa_id)


class GestorUsuario(UserManager.from_queryset(ConsultaUsuario)):  # type: ignore[misc]
    """Gestor de usuarios que conserva UserManager y añade filtros multi-empresa."""


class Empresa(ModeloBaseTemporal):
    """Cliente SaaS (tenant) aislado lógicamente dentro de CentriQ."""

    razon_social = models.CharField(
        max_length=180,
        verbose_name="Razón social",
    )
    nombre_fantasia = models.CharField(
        max_length=150,
        blank=True,
        default="",
        verbose_name="Nombre de fantasía",
    )
    rut_identificador = models.CharField(
        max_length=32,
        unique=True,
        verbose_name="RUT / Identificador tributario",
    )
    correo_contacto = models.EmailField(
        verbose_name="Correo de contacto",
    )
    telefono_contacto = models.CharField(
        max_length=30,
        blank=True,
        default="",
        verbose_name="Teléfono de contacto",
    )
    zona_horaria = models.CharField(
        max_length=64,
        default="America/Santiago",
        verbose_name="Zona horaria",
    )
    activa = models.BooleanField(
        default=True,
        db_index=True,
        verbose_name="Empresa activa",
    )

    class Meta:
        db_table = "cuentas_empresa"
        verbose_name = "Empresa"
        verbose_name_plural = "Empresas"
        ordering = ["razon_social"]
        indexes = [
            models.Index(fields=["activa", "razon_social"], name="idx_emp_activa_razon"),
        ]

    def __str__(self) -> str:
        return self.nombre_fantasia or self.razon_social


class Usuario(AbstractUser):
    """Usuario de CentriQ con rol operativo y vínculo obligatorio a empresa (salvo SuperAdmin)."""

    class Rol(models.TextChoices):
        SUPER_ADMINISTRADOR = "SUPER_ADMIN", "SuperAdministrador"
        ADMINISTRADOR_EMPRESA = "ADMIN_EMPRESA", "Administrador de Empresa"
        SUPERVISOR = "SUPERVISOR", "Supervisor"
        GUARDIA = "GUARDIA", "Guardia"

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
        verbose_name="Identificador",
    )
    empresa = models.ForeignKey(
        Empresa,
        on_delete=models.PROTECT,
        related_name="usuarios",
        null=True,
        blank=True,
        verbose_name="Empresa",
        db_index=True,
    )
    rol = models.CharField(
        max_length=20,
        choices=Rol.choices,
        default=Rol.GUARDIA,
        db_index=True,
        verbose_name="Rol",
    )
    rut_documento = models.CharField(
        max_length=32,
        blank=True,
        default="",
        verbose_name="RUT / Documento",
    )
    pin_ronda = models.CharField(
        max_length=4,
        blank=True,
        default="",
        validators=[
            RegexValidator(
                regex=r"^\d{4}$",
                message="El PIN de ronda debe tener exactamente 4 dígitos numéricos.",
            )
        ],
        verbose_name="PIN de ronda (4 dígitos)",
    )
    telefono = models.CharField(
        max_length=30,
        blank=True,
        default="",
        verbose_name="Teléfono",
    )
    instalaciones_asignadas = models.ManyToManyField(
        "operaciones.Instalacion",
        blank=True,
        related_name="usuarios_asignados",
        verbose_name="Instalaciones asignadas",
    )

    objects: Any = GestorUsuario()

    class Meta:
        db_table = "cuentas_usuario"
        verbose_name = "Usuario"
        verbose_name_plural = "Usuarios"
        ordering = ["username"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(rol="SUPER_ADMIN")
                    | models.Q(is_superuser=True)
                    | models.Q(empresa__isnull=False)
                ),
                name="chk_usuario_empresa_obligatoria_si_no_superadmin",
            ),
            models.UniqueConstraint(
                fields=["empresa", "pin_ronda"],
                condition=models.Q(rol="GUARDIA", is_active=True) & ~models.Q(pin_ronda=""),
                name="uq_usuario_emp_pin_guardia_activo",
            ),
        ]
        indexes = [
            models.Index(fields=["empresa", "rol", "is_active"], name="idx_usr_emp_rol_act"),
            models.Index(fields=["empresa", "username"], name="idx_usr_emp_username"),
        ]

    @property
    def es_super_administrador(self) -> bool:
        """Indica si el usuario posee rol transversal SuperAdministrador."""
        return self.rol == self.Rol.SUPER_ADMINISTRADOR or self.is_superuser

    def clean(self) -> None:
        super().clean()
        if not self.es_super_administrador and self.empresa_id is None:
            raise ValidationError(
                {"empresa": "Todo usuario que no sea SuperAdministrador debe pertenecer a una empresa."}
            )

    def __str__(self) -> str:
        nombre = self.get_full_name().strip() or self.username
        return f"{nombre} ({self.get_rol_display()})"


class AuditoriaAccion(ModeloBaseTemporal):
    """Bitácora inmutable de acciones críticas y trazabilidad de seguridad."""

    class Resultado(models.TextChoices):
        EXITOSO = "EXITOSO", "Exitoso"
        DENEGADO = "DENEGADO", "Denegado"
        ERROR = "ERROR", "Error"

    empresa = models.ForeignKey(
        Empresa,
        on_delete=models.PROTECT,
        related_name="auditorias",
        null=True,
        blank=True,
        verbose_name="Empresa",
        db_index=True,
    )
    usuario = models.ForeignKey(
        Usuario,
        on_delete=models.SET_NULL,
        related_name="auditorias_realizadas",
        null=True,
        blank=True,
        verbose_name="Usuario actor",
    )
    accion = models.CharField(
        max_length=120,
        verbose_name="Acción ejecutada",
    )
    entidad = models.CharField(
        max_length=80,
        verbose_name="Entidad afectada",
    )
    entidad_id = models.CharField(
        max_length=64,
        blank=True,
        default="",
        verbose_name="ID de entidad",
    )
    resultado = models.CharField(
        max_length=16,
        choices=Resultado.choices,
        default=Resultado.EXITOSO,
        verbose_name="Resultado",
    )
    direccion_ip = models.GenericIPAddressField(
        null=True,
        blank=True,
        verbose_name="Dirección IP",
    )
    agente_usuario = models.CharField(
        max_length=255,
        blank=True,
        default="",
        verbose_name="Agente de usuario",
    )
    detalle = models.JSONField(
        default=dict,
        blank=True,
        verbose_name="Detalle estructurado",
    )

    objects: Any = GestorEmpresa()

    class Meta:
        db_table = "cuentas_auditoria_accion"
        verbose_name = "Auditoría de Acción"
        verbose_name_plural = "Auditorías de Acciones"
        ordering = ["-creado_en"]
        indexes = [
            models.Index(fields=["empresa", "-creado_en"], name="idx_aud_emp_creado"),
            models.Index(fields=["empresa", "accion", "resultado"], name="idx_aud_emp_acc_res"),
            models.Index(fields=["empresa", "entidad", "entidad_id"], name="idx_aud_emp_entidad"),
        ]

    def __str__(self) -> str:
        return f"[{self.resultado}] {self.accion} en {self.entidad}"
