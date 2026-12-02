"""Modelos operativos multi-empresa: Instalacion, PuntoControl y Turno."""
from __future__ import annotations

from datetime import time

from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from aplicaciones.comun.modelos_base import ModeloBaseEmpresa
from aplicaciones.comun.seguridad_qr import (
    calcular_hash_qr_esperado,
    generar_codigo_qr_firmado,
    validar_codigo_qr_firmado,
)


class Instalacion(ModeloBaseEmpresa):
    """Sitio físico o recinto custodiado perteneciente a una empresa."""

    codigo = models.CharField(
        max_length=40,
        verbose_name="Código interno",
    )
    nombre = models.CharField(
        max_length=150,
        verbose_name="Nombre de la instalación",
    )
    direccion = models.CharField(
        max_length=255,
        blank=True,
        default="",
        verbose_name="Dirección",
    )
    latitud_referencia = models.DecimalField(
        max_digits=9,
        decimal_places=6,
        null=True,
        blank=True,
        verbose_name="Latitud de referencia",
    )
    longitud_referencia = models.DecimalField(
        max_digits=9,
        decimal_places=6,
        null=True,
        blank=True,
        verbose_name="Longitud de referencia",
    )
    radio_geocerca_metros = models.PositiveIntegerField(
        default=150,
        verbose_name="Radio de geocerca (metros)",
    )
    tolerancia_atraso_minutos = models.PositiveSmallIntegerField(
        default=15,
        verbose_name="Tolerancia de atraso (minutos)",
    )
    frecuencia_ronda_minutos = models.PositiveSmallIntegerField(
        default=60,
        verbose_name="Frecuencia de ronda (minutos)",
    )
    sin_rondas_desde = models.TimeField(
        null=True,
        blank=True,
        verbose_name="Sin rondas desde",
    )
    sin_rondas_hasta = models.TimeField(
        null=True,
        blank=True,
        verbose_name="Sin rondas hasta",
    )
    activa = models.BooleanField(
        default=True,
        db_index=True,
        verbose_name="Instalación activa",
    )

    class Meta:
        db_table = "operaciones_instalacion"
        verbose_name = "Instalación"
        verbose_name_plural = "Instalaciones"
        ordering = ["nombre"]
        constraints = [
            models.UniqueConstraint(
                fields=["empresa", "codigo"],
                name="uq_instalacion_empresa_codigo",
            ),
        ]
        indexes = [
            models.Index(fields=["empresa", "activa"], name="idx_inst_emp_activa"),
            models.Index(fields=["empresa", "nombre"], name="idx_inst_emp_nombre"),
        ]

    def esta_en_horario_sin_rondas(self, hora_local: time) -> bool:
        """Indica si ``hora_local`` cae dentro de la franja configurada sin rondas."""
        if self.sin_rondas_desde is None or self.sin_rondas_hasta is None:
            return False
        if self.sin_rondas_desde <= self.sin_rondas_hasta:
            return self.sin_rondas_desde <= hora_local <= self.sin_rondas_hasta
        return hora_local >= self.sin_rondas_desde or hora_local <= self.sin_rondas_hasta

    def __str__(self) -> str:
        return f"{self.nombre} ({self.codigo})"


class PuntoControl(ModeloBaseEmpresa):
    """Punto físico con código QR firmado HMAC-SHA256 dentro de una instalación."""

    instalacion = models.ForeignKey(
        Instalacion,
        on_delete=models.PROTECT,
        related_name="puntos_control",
        verbose_name="Instalación",
    )
    codigo_interno = models.CharField(
        max_length=40,
        verbose_name="Código del punto",
    )
    nombre = models.CharField(
        max_length=150,
        verbose_name="Nombre del punto de control",
    )
    ubicacion_detalle = models.CharField(
        max_length=200,
        blank=True,
        default="",
        verbose_name="Detalle de ubicación",
    )
    orden_secuencial = models.PositiveSmallIntegerField(
        default=1,
        verbose_name="Orden sugerido en ronda",
    )
    latitud = models.DecimalField(
        max_digits=9,
        decimal_places=6,
        null=True,
        blank=True,
        verbose_name="Latitud",
    )
    longitud = models.DecimalField(
        max_digits=9,
        decimal_places=6,
        null=True,
        blank=True,
        verbose_name="Longitud",
    )
    requiere_foto = models.BooleanField(
        default=False,
        verbose_name="Requiere evidencia fotográfica",
    )
    codigo_qr_firmado = models.CharField(
        max_length=255,
        unique=True,
        editable=False,
        verbose_name="Código QR firmado (HMAC-SHA256)",
    )
    activo = models.BooleanField(
        default=True,
        db_index=True,
        verbose_name="Punto activo",
    )

    class Meta:
        db_table = "operaciones_punto_control"
        verbose_name = "Punto de Control"
        verbose_name_plural = "Puntos de Control"
        ordering = ["instalacion", "orden_secuencial", "nombre"]
        constraints = [
            models.UniqueConstraint(
                fields=["empresa", "instalacion", "codigo_interno"],
                name="uq_punto_emp_inst_cod",
            ),
        ]
        indexes = [
            models.Index(fields=["empresa", "instalacion", "activo"], name="idx_pto_emp_inst_act"),
            models.Index(fields=["empresa", "orden_secuencial"], name="idx_pto_emp_orden"),
        ]

    @property
    def hash_qr_esperado(self) -> str:
        """Huella SHA-256 unidireccional segura para precarga offline en la PWA."""
        return calcular_hash_qr_esperado(self.codigo_qr_firmado)

    def clean(self) -> None:
        super().clean()
        if self.instalacion_id and self.empresa_id and self.instalacion.empresa_id != self.empresa_id:
            raise ValidationError(
                {"instalacion": "La instalación debe pertenecer a la misma empresa que el punto de control."}
            )

    def regenerar_codigo_qr(self) -> str:
        """Genera el código QR firmado HMAC-SHA256: empresa_id|instalacion_id|punto_id|firma."""
        self.codigo_qr_firmado = generar_codigo_qr_firmado(
            empresa_id=self.empresa_id,
            instalacion_id=self.instalacion_id,
            punto_id=self.id,
        )
        return self.codigo_qr_firmado

    def save(self, *args: object, **kwargs: object) -> None:
        es_valido, datos, _ = validar_codigo_qr_firmado(
            self.codigo_qr_firmado, empresa_esperada_id=self.empresa_id
        )
        desincronizado = (
            not es_valido
            or datos is None
            or datos["instalacion_id"] != str(self.instalacion_id)
            or datos["punto_id"] != str(self.id)
        )
        if not self.codigo_qr_firmado or desincronizado:
            self.regenerar_codigo_qr()
        super().save(*args, **kwargs)  # type: ignore[arg-type]

    def __str__(self) -> str:
        return f"{self.instalacion.codigo} — {self.nombre}"


class Turno(ModeloBaseEmpresa):
    """Turno operativo asignado a un guardia en una instalación específica."""

    class Estado(models.TextChoices):
        PROGRAMADO = "PROGRAMADO", "Programado"
        EN_CURSO = "EN_CURSO", "En curso"
        FINALIZADO = "FINALIZADO", "Finalizado"
        CANCELADO = "CANCELADO", "Cancelado"

    instalacion = models.ForeignKey(
        Instalacion,
        on_delete=models.PROTECT,
        related_name="turnos",
        verbose_name="Instalación",
    )
    guardia = models.ForeignKey(
        "cuentas.Usuario",
        on_delete=models.PROTECT,
        related_name="turnos_asignados",
        verbose_name="Guardia asignado",
    )
    inicio_programado = models.DateTimeField(
        verbose_name="Inicio programado",
    )
    fin_programado = models.DateTimeField(
        verbose_name="Fin programado",
    )
    intervalo_ronda_minutos = models.PositiveSmallIntegerField(
        default=60,
        verbose_name="Intervalo esperado entre rondas (minutos)",
    )
    tolerancia_atraso_minutos = models.PositiveSmallIntegerField(
        default=15,
        verbose_name="Tolerancia de atraso (minutos)",
    )
    estado = models.CharField(
        max_length=16,
        choices=Estado.choices,
        default=Estado.PROGRAMADO,
        db_index=True,
        verbose_name="Estado del turno",
    )

    class Meta:
        db_table = "operaciones_turno"
        verbose_name = "Turno"
        verbose_name_plural = "Turnos"
        ordering = ["-inicio_programado"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(fin_programado__gt=models.F("inicio_programado")),
                name="chk_turno_rango_horario_valido",
            ),
        ]
        indexes = [
            models.Index(fields=["empresa", "guardia", "estado"], name="idx_tur_emp_grd_est"),
            models.Index(fields=["empresa", "instalacion", "inicio_programado"], name="idx_tur_emp_inst_ini"),
            models.Index(fields=["empresa", "estado", "fin_programado"], name="idx_tur_emp_est_fin"),
        ]

    def clean(self) -> None:
        super().clean()
        if self.instalacion_id and self.empresa_id and self.instalacion.empresa_id != self.empresa_id:
            raise ValidationError(
                {"instalacion": "La instalación debe pertenecer a la misma empresa del turno."}
            )
        if self.guardia_id and self.empresa_id and self.guardia.empresa_id != self.empresa_id:
            raise ValidationError(
                {"guardia": "El guardia asignado debe pertenecer a la misma empresa del turno."}
            )
        if self.fin_programado and self.inicio_programado and self.fin_programado <= self.inicio_programado:
            raise ValidationError(
                {"fin_programado": "La hora de término debe ser posterior a la hora de inicio."}
            )

    def __str__(self) -> str:
        return f"Turno {self.instalacion.nombre} — {self.guardia.username} ({self.get_estado_display()})"


class DispositivoInstalacion(ModeloBaseEmpresa):
    """Dispositivo móvil vinculado a una instalación específica para operación Offline-First con PIN."""

    instalacion = models.ForeignKey(
        Instalacion,
        on_delete=models.PROTECT,
        related_name="dispositivos",
        verbose_name="Instalación",
    )
    nombre_dispositivo = models.CharField(
        max_length=120,
        blank=True,
        default="",
        verbose_name="Nombre del dispositivo",
    )
    token_hash = models.CharField(
        max_length=64,
        unique=True,
        null=True,
        blank=True,
        db_index=True,
        verbose_name="Hash SHA-256 del token de dispositivo",
    )
    token_prefijo = models.CharField(
        max_length=12,
        blank=True,
        default="",
        verbose_name="Prefijo visible del token",
    )
    codigo_vinculacion_hash = models.CharField(
        max_length=64,
        blank=True,
        default="",
        db_index=True,
        verbose_name="Hash SHA-256 del código de vinculación",
    )
    codigo_vinculacion_expira_en = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Expiración del código de vinculación",
    )
    vinculado_en = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Vinculado en",
    )
    activo = models.BooleanField(
        default=True,
        db_index=True,
        verbose_name="Dispositivo activo",
    )
    revocado_en = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Revocado en",
    )
    ultimo_uso_en = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Último uso",
    )
    creado_por = models.ForeignKey(
        "cuentas.Usuario",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="dispositivos_creados",
        verbose_name="Creado por",
    )
    revocado_por = models.ForeignKey(
        "cuentas.Usuario",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="dispositivos_revocados",
        verbose_name="Revocado por",
    )

    class Meta:
        db_table = "operaciones_dispositivo_instalacion"
        verbose_name = "Dispositivo de Instalación"
        verbose_name_plural = "Dispositivos de Instalación"
        ordering = ["-creado_en"]
        indexes = [
            models.Index(
                fields=["empresa", "instalacion", "activo"],
                name="idx_disp_emp_inst_act",
            ),
            models.Index(
                fields=["empresa", "-creado_en"],
                name="idx_disp_emp_creado",
            ),
        ]

    @property
    def estado_operativo(self) -> str:
        """Devuelve el estado legible del ciclo de vida del dispositivo."""
        if not self.activo or self.revocado_en is not None:
            return "REVOCADO"
        if self.vinculado_en is not None and self.token_hash:
            return "ACTIVO"
        if (
            self.codigo_vinculacion_expira_en is not None
            and timezone.now() > self.codigo_vinculacion_expira_en
        ):
            return "EXPIRADO"
        return "PENDIENTE"

    @property
    def esta_vinculado(self) -> bool:
        """Indica si el dispositivo ya completó la vinculación y posee token activo."""
        return bool(self.activo and self.revocado_en is None and self.vinculado_en and self.token_hash)

    def clean(self) -> None:
        super().clean()
        if (
            self.instalacion_id
            and self.empresa_id
            and self.instalacion.empresa_id != self.empresa_id
        ):
            raise ValidationError(
                {
                    "instalacion": (
                        "La instalación debe pertenecer a la misma empresa del dispositivo."
                    )
                }
            )

    def __str__(self) -> str:
        etiqueta = self.nombre_dispositivo or f"Dispositivo {str(self.id)[:8]}"
        return f"{etiqueta} — {self.instalacion.nombre} ({self.estado_operativo})"
