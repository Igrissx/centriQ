"""Modelo de avisos y alertas operativas/contractuales multi-empresa."""
from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import models

from aplicaciones.comun.modelos_base import ModeloBaseEmpresa


class AvisoSistema(ModeloBaseEmpresa):
    """Aviso persistido en panel y/o despachado por correo electrónico."""

    class Tipo(models.TextChoices):
        ATRASO_RONDA = "ATRASO_RONDA", "Atraso en ronda"
        NOVEDAD_GRAVE = "NOVEDAD_GRAVE", "Novedad grave"
        CONTRATO_POR_VENCER = "CONTRATO_POR_VENCER", "Contrato por vencer"
        CONTRATO_VENCIDO = "CONTRATO_VENCIDO", "Contrato vencido"
        SISTEMA = "SISTEMA", "Aviso de sistema"

    class Nivel(models.TextChoices):
        INFORMATIVO = "INFORMATIVO", "Informativo"
        ADVERTENCIA = "ADVERTENCIA", "Advertencia"
        CRITICO = "CRITICO", "Crítico"

    destinatario = models.ForeignKey(
        "cuentas.Usuario",
        on_delete=models.CASCADE,
        related_name="avisos_recibidos",
        null=True,
        blank=True,
        verbose_name="Destinatario específico",
        help_text="Si es nulo, el aviso aplica a supervisores/administradores de la empresa.",
    )
    tipo = models.CharField(
        max_length=24,
        choices=Tipo.choices,
        db_index=True,
        verbose_name="Tipo de aviso",
    )
    nivel = models.CharField(
        max_length=16,
        choices=Nivel.choices,
        default=Nivel.ADVERTENCIA,
        db_index=True,
        verbose_name="Nivel de severidad",
    )
    titulo = models.CharField(
        max_length=160,
        verbose_name="Título",
    )
    mensaje = models.TextField(
        verbose_name="Mensaje",
    )
    huella_deduplicacion = models.CharField(
        max_length=128,
        blank=True,
        default="",
        verbose_name="Huella de deduplicación",
        help_text="Evita tormentas de alertas repetidas en ejecuciones periódicas de Celery.",
    )
    leido = models.BooleanField(
        default=False,
        db_index=True,
        verbose_name="Leído",
    )
    leido_en = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Leído en",
    )
    enviado_correo = models.BooleanField(
        default=False,
        verbose_name="Correo enviado",
    )
    enviado_correo_en = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Correo enviado en",
    )
    metadatos = models.JSONField(
        default=dict,
        blank=True,
        verbose_name="Metadatos de contexto",
    )

    class Meta:
        db_table = "notificaciones_aviso_sistema"
        verbose_name = "Aviso del Sistema"
        verbose_name_plural = "Avisos del Sistema"
        ordering = ["-creado_en"]
        constraints = [
            models.UniqueConstraint(
                fields=["empresa", "huella_deduplicacion"],
                condition=~models.Q(huella_deduplicacion=""),
                name="uq_aviso_emp_huella_no_vacia",
            ),
        ]
        indexes = [
            models.Index(fields=["empresa", "leido", "-creado_en"], name="idx_avi_emp_leido_cre"),
            models.Index(fields=["empresa", "tipo", "nivel"], name="idx_avi_emp_tipo_niv"),
        ]

    def clean(self) -> None:
        super().clean()
        if self.destinatario_id and self.empresa_id and self.destinatario.empresa_id != self.empresa_id:
            raise ValidationError(
                {"destinatario": "El destinatario del aviso debe pertenecer a la misma empresa."}
            )

    def __str__(self) -> str:
        return f"[{self.get_nivel_display()}] {self.titulo}"
