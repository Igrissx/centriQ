"""Modelos de suscripción y control contractual SaaS de CentriQ."""
from __future__ import annotations

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from aplicaciones.comun.modelos_base import ModeloBaseEmpresa, ModeloBaseTemporal


class PlanSuscripcion(ModeloBaseTemporal):
    """Catálogo global de planes SaaS administrado por SuperAdministrador."""

    codigo = models.CharField(
        max_length=40,
        unique=True,
        verbose_name="Código de plan",
    )
    nombre = models.CharField(
        max_length=100,
        verbose_name="Nombre del plan",
    )
    descripcion = models.TextField(
        blank=True,
        default="",
        verbose_name="Descripción",
    )
    max_instalaciones = models.PositiveIntegerField(
        default=5,
        verbose_name="Máximo de instalaciones",
    )
    max_puntos_control = models.PositiveIntegerField(
        default=100,
        verbose_name="Máximo de puntos de control QR",
    )
    max_guardias = models.PositiveIntegerField(
        default=25,
        verbose_name="Máximo de guardias activos",
    )
    precio_mensual_clp = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        verbose_name="Precio mensual (CLP)",
    )
    activo = models.BooleanField(
        default=True,
        db_index=True,
        verbose_name="Plan activo",
    )

    class Meta:
        db_table = "contratos_plan_suscripcion"
        verbose_name = "Plan de Suscripción"
        verbose_name_plural = "Planes de Suscripción"
        ordering = ["precio_mensual_clp", "nombre"]
        indexes = [
            models.Index(fields=["activo", "codigo"], name="idx_plan_activo_cod"),
        ]

    def __str__(self) -> str:
        return f"{self.nombre} ({self.codigo})"


class ContratoEmpresa(ModeloBaseEmpresa):
    """Contrato SaaS vigente o histórico de una empresa en CentriQ."""

    class Estado(models.TextChoices):
        ACTIVO = "ACTIVO", "Activo"
        POR_VENCER = "POR_VENCER", "Por vencer"
        SUSPENDIDO = "SUSPENDIDO", "Suspendido"
        VENCIDO = "VENCIDO", "Vencido"

    plan = models.ForeignKey(
        PlanSuscripcion,
        on_delete=models.PROTECT,
        related_name="contratos",
        verbose_name="Plan de suscripción",
    )
    estado = models.CharField(
        max_length=20,
        choices=Estado.choices,
        default=Estado.ACTIVO,
        db_index=True,
        verbose_name="Estado del contrato",
    )
    fecha_inicio = models.DateField(
        verbose_name="Fecha de inicio",
    )
    fecha_vencimiento = models.DateField(
        verbose_name="Fecha de vencimiento",
    )
    dias_aviso_previo = models.PositiveSmallIntegerField(
        default=15,
        verbose_name="Días de aviso previo antes del vencimiento",
    )
    bloqueo_automatico = models.BooleanField(
        default=True,
        verbose_name="Bloquear operación al vencer",
    )
    observaciones = models.TextField(
        blank=True,
        default="",
        verbose_name="Observaciones contractuales",
    )

    class Meta:
        db_table = "contratos_contrato_empresa"
        verbose_name = "Contrato de Empresa"
        verbose_name_plural = "Contratos de Empresas"
        ordering = ["-fecha_vencimiento"]
        indexes = [
            models.Index(fields=["empresa", "estado"], name="idx_ctr_emp_estado"),
            models.Index(fields=["estado", "fecha_vencimiento"], name="idx_ctr_est_venc"),
            models.Index(fields=["empresa", "-fecha_vencimiento"], name="idx_ctr_emp_venc"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(fecha_vencimiento__gte=models.F("fecha_inicio")),
                name="chk_contrato_fechas_validas",
            ),
        ]

    @property
    def esta_vigente_por_fecha(self) -> bool:
        """Indica si la fecha actual se encuentra dentro de la vigencia del contrato."""
        hoy = timezone.localdate()
        return self.fecha_inicio <= hoy <= self.fecha_vencimiento

    @property
    def permite_operacion(self) -> bool:
        """Cumple la regla estricta: bloquea si está Suspendido o Vencido."""
        if self.estado in {self.Estado.SUSPENDIDO, self.Estado.VENCIDO}:
            return False
        if self.bloqueo_automatico and not self.esta_vigente_por_fecha:
            return False
        return True

    def clean(self) -> None:
        super().clean()
        if self.fecha_vencimiento and self.fecha_inicio and self.fecha_vencimiento < self.fecha_inicio:
            raise ValidationError(
                {"fecha_vencimiento": "La fecha de vencimiento no puede ser anterior a la fecha de inicio."}
            )

    def __str__(self) -> str:
        return f"{self.empresa} — {self.plan.nombre} [{self.get_estado_display()}]"
