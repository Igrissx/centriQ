"""Modelos de alto tráfico para marcajes de rondas QR y novedades en terreno."""
from __future__ import annotations

import uuid
from pathlib import Path

from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from aplicaciones.comun.modelos_base import ModeloBaseEmpresa


def ruta_evidencia_empresa(instancia: ModeloBaseEmpresa, nombre_archivo: str) -> str:
    """Genera una ruta segura y aislada por empresa para fotografías de evidencia."""
    extension = Path(nombre_archivo).suffix.lower()
    if extension not in {".jpg", ".jpeg", ".png", ".webp"}:
        extension = ".jpg"
    ahora = timezone.now()
    return (
        f"evidencias/{instancia.empresa_id}/"
        f"{ahora:%Y/%m}/{uuid.uuid4().hex}{extension}"
    )


class RegistroRonda(ModeloBaseEmpresa):
    """Marcaje individual de un punto de control QR con soporte Offline-First idempotente."""

    class EstadoValidacion(models.TextChoices):
        VALIDO = "VALIDO", "Válido"
        ATRASADO = "ATRASADO", "Atrasado"
        FUERA_GEOCERCA = "FUERA_GEOCERCA", "Fuera de geocerca"
        QR_INVALIDO = "QR_INVALIDO", "QR inválido"

    uuid_cliente = models.UUIDField(
        verbose_name="UUID generado en dispositivo",
        help_text="Identificador UUIDv4 generado por la PWA para garantizar idempotencia.",
    )
    turno = models.ForeignKey(
        "operaciones.Turno",
        on_delete=models.PROTECT,
        related_name="registros_ronda",
        null=True,
        blank=True,
        verbose_name="Turno",
    )
    instalacion = models.ForeignKey(
        "operaciones.Instalacion",
        on_delete=models.PROTECT,
        related_name="registros_ronda",
        verbose_name="Instalación",
    )
    punto_control = models.ForeignKey(
        "operaciones.PuntoControl",
        on_delete=models.PROTECT,
        related_name="registros_ronda",
        verbose_name="Punto de control",
    )
    guardia = models.ForeignKey(
        "cuentas.Usuario",
        on_delete=models.PROTECT,
        related_name="registros_ronda",
        verbose_name="Guardia",
    )
    qr_escaneado = models.CharField(
        max_length=255,
        verbose_name="Código QR escaneado",
    )
    latitud = models.DecimalField(
        max_digits=9,
        decimal_places=6,
        null=True,
        blank=True,
        verbose_name="Latitud GPS",
    )
    longitud = models.DecimalField(
        max_digits=9,
        decimal_places=6,
        null=True,
        blank=True,
        verbose_name="Longitud GPS",
    )
    precision_gps_metros = models.FloatField(
        null=True,
        blank=True,
        verbose_name="Precisión GPS (metros)",
    )
    capturado_sin_conexion = models.BooleanField(
        default=False,
        verbose_name="Capturado sin conexión",
    )
    estado_validacion = models.CharField(
        max_length=20,
        choices=EstadoValidacion.choices,
        default=EstadoValidacion.VALIDO,
        db_index=True,
        verbose_name="Estado de validación",
    )
    observacion = models.CharField(
        max_length=300,
        blank=True,
        default="",
        verbose_name="Observación breve",
    )
    evidencia_fotografica = models.ImageField(
        upload_to=ruta_evidencia_empresa,
        null=True,
        blank=True,
        verbose_name="Evidencia fotográfica",
    )
    registrado_en_dispositivo = models.DateTimeField(
        verbose_name="Registrado en dispositivo",
        help_text="Marca de tiempo capturada localmente por la PWA.",
    )
    sincronizado_en_servidor = models.DateTimeField(
        default=timezone.now,
        verbose_name="Sincronizado en servidor",
        help_text="Marca de tiempo en que el backend procesó y persistió el marcaje.",
    )

    class Meta:
        db_table = "rondas_registro_ronda"
        verbose_name = "Registro de Ronda"
        verbose_name_plural = "Registros de Rondas"
        ordering = ["-registrado_en_dispositivo"]
        constraints = [
            models.UniqueConstraint(
                fields=["empresa", "uuid_cliente"],
                name="uq_ronda_emp_uuid_cliente",
            ),
        ]
        indexes = [
            models.Index(
                fields=["empresa", "-registrado_en_dispositivo"],
                name="idx_ron_emp_reg_disp",
            ),
            models.Index(
                fields=["empresa", "turno", "punto_control"],
                name="idx_ron_emp_tur_pto",
            ),
            models.Index(
                fields=["empresa", "instalacion", "-registrado_en_dispositivo"],
                name="idx_ron_emp_inst_reg",
            ),
            models.Index(
                fields=["empresa", "estado_validacion", "-sincronizado_en_servidor"],
                name="idx_ron_emp_est_sinc",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        relaciones = {
            "turno": self.turno,
            "instalacion": self.instalacion,
            "punto_control": self.punto_control,
            "guardia": self.guardia,
        }
        for campo, obj in relaciones.items():
            if obj is not None and self.empresa_id and obj.empresa_id != self.empresa_id:
                raise ValidationError(
                    {campo: f"El campo '{campo}' debe pertenecer a la misma empresa del registro."}
                )
        if self.instalacion_id and self.punto_control_id and self.punto_control.instalacion_id != self.instalacion_id:
            raise ValidationError(
                {"punto_control": "El punto de control debe pertenecer a la instalación indicada."}
            )
        if self.instalacion_id and self.turno_id and self.turno.instalacion_id != self.instalacion_id:
            raise ValidationError(
                {"turno": "El turno debe corresponder a la misma instalación del marcaje."}
            )

    def __str__(self) -> str:
        return f"Ronda {self.punto_control.codigo_interno} — {self.registrado_en_dispositivo:%Y-%m-%d %H:%M}"


class NovedadRonda(ModeloBaseEmpresa):
    """Incidente o novedad operativa reportada por un guardia durante su turno."""

    class Severidad(models.TextChoices):
        BAJA = "BAJA", "Baja"
        MEDIA = "MEDIA", "Media"
        ALTA = "ALTA", "Alta"
        CRITICA = "CRITICA", "Crítica"

    class Estado(models.TextChoices):
        ABIERTA = "ABIERTA", "Abierta"
        EN_REVISION = "EN_REVISION", "En revisión"
        RESUELTA = "RESUELTA", "Resuelta"

    uuid_cliente = models.UUIDField(
        verbose_name="UUID generado en dispositivo",
    )
    turno = models.ForeignKey(
        "operaciones.Turno",
        on_delete=models.PROTECT,
        related_name="novedades",
        null=True,
        blank=True,
        verbose_name="Turno",
    )
    instalacion = models.ForeignKey(
        "operaciones.Instalacion",
        on_delete=models.PROTECT,
        related_name="novedades",
        verbose_name="Instalación",
    )
    registro_ronda = models.ForeignKey(
        RegistroRonda,
        on_delete=models.SET_NULL,
        related_name="novedades",
        null=True,
        blank=True,
        verbose_name="Registro de ronda asociado",
    )
    guardia = models.ForeignKey(
        "cuentas.Usuario",
        on_delete=models.PROTECT,
        related_name="novedades_reportadas",
        verbose_name="Guardia",
    )
    categoria = models.CharField(
        max_length=60,
        default="GENERAL",
        verbose_name="Categoría",
    )
    severidad = models.CharField(
        max_length=16,
        choices=Severidad.choices,
        default=Severidad.MEDIA,
        db_index=True,
        verbose_name="Severidad",
    )
    estado = models.CharField(
        max_length=16,
        choices=Estado.choices,
        default=Estado.ABIERTA,
        db_index=True,
        verbose_name="Estado",
    )
    titulo = models.CharField(
        max_length=160,
        verbose_name="Título de la novedad",
    )
    descripcion = models.TextField(
        verbose_name="Descripción detallada",
    )
    latitud = models.DecimalField(
        max_digits=9,
        decimal_places=6,
        null=True,
        blank=True,
        verbose_name="Latitud GPS",
    )
    longitud = models.DecimalField(
        max_digits=9,
        decimal_places=6,
        null=True,
        blank=True,
        verbose_name="Longitud GPS",
    )
    evidencia_fotografica = models.ImageField(
        upload_to=ruta_evidencia_empresa,
        null=True,
        blank=True,
        verbose_name="Evidencia fotográfica",
    )
    registrado_en_dispositivo = models.DateTimeField(
        verbose_name="Registrado en dispositivo",
    )
    sincronizado_en_servidor = models.DateTimeField(
        default=timezone.now,
        verbose_name="Sincronizado en servidor",
    )

    class Meta:
        db_table = "rondas_novedad_ronda"
        verbose_name = "Novedad de Ronda"
        verbose_name_plural = "Novedades de Rondas"
        ordering = ["-registrado_en_dispositivo"]
        constraints = [
            models.UniqueConstraint(
                fields=["empresa", "uuid_cliente"],
                name="uq_novedad_emp_uuid_cliente",
            ),
        ]
        indexes = [
            models.Index(
                fields=["empresa", "severidad", "estado"],
                name="idx_nov_emp_sev_est",
            ),
            models.Index(
                fields=["empresa", "instalacion", "-registrado_en_dispositivo"],
                name="idx_nov_emp_inst_reg",
            ),
            models.Index(
                fields=["empresa", "-sincronizado_en_servidor"],
                name="idx_nov_emp_sinc",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        relaciones = {
            "turno": self.turno,
            "instalacion": self.instalacion,
            "guardia": self.guardia,
            "registro_ronda": self.registro_ronda,
        }
        for campo, obj in relaciones.items():
            if obj is not None and self.empresa_id and obj.empresa_id != self.empresa_id:
                raise ValidationError(
                    {campo: f"El campo '{campo}' debe pertenecer a la misma empresa de la novedad."}
                )
        if self.instalacion_id and self.turno_id and self.turno.instalacion_id != self.instalacion_id:
            raise ValidationError(
                {"turno": "El turno debe corresponder a la misma instalación de la novedad."}
            )
        if self.registro_ronda_id:
            if self.instalacion_id and self.registro_ronda.instalacion_id != self.instalacion_id:
                raise ValidationError(
                    {"registro_ronda": "El registro de ronda asociado debe pertenecer a la misma instalación."}
                )
            if self.turno_id is not None and self.registro_ronda.turno_id != self.turno_id:
                raise ValidationError(
                    {"registro_ronda": "El registro de ronda asociado debe pertenecer al mismo turno."}
                )
            if self.turno_id is None and self.registro_ronda.turno_id is not None:
                raise ValidationError(
                    {"registro_ronda": "Una novedad sin turno no puede asociarse a un marcaje de turno."}
                )

    def __str__(self) -> str:
        return f"[{self.get_severidad_display()}] {self.titulo}"
