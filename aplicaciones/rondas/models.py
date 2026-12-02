"""Modelos de alto tráfico para ejecuciones de rondas, marcajes QR y novedades en terreno."""
from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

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


def ruta_audio_novedad_empresa(instancia: ModeloBaseEmpresa, nombre_archivo: str) -> str:
    """Genera una ruta segura y aislada por empresa para notas de audio de novedades."""
    extension = Path(nombre_archivo).suffix.lower()
    if extension not in {".webm", ".ogg", ".m4a", ".mp3"}:
        extension = ".webm"
    ahora = timezone.now()
    return (
        f"evidencias/{instancia.empresa_id}/audios/"
        f"{ahora:%Y/%m}/{uuid.uuid4().hex}{extension}"
    )


class EjecucionRonda(ModeloBaseEmpresa):
    """Recorrido completo iniciado y finalizado por un guardia que agrupa sus marcajes QR."""

    class Estado(models.TextChoices):
        EN_CURSO = "EN_CURSO", "En curso"
        FINALIZADA = "FINALIZADA", "Completada"
        INCOMPLETA = "INCOMPLETA", "Incompleta"

    uuid_cliente = models.UUIDField(
        verbose_name="UUID de ronda generado en dispositivo",
        help_text="Identificador UUIDv4 generado por la PWA al presionar Iniciar ronda.",
    )
    instalacion = models.ForeignKey(
        "operaciones.Instalacion",
        on_delete=models.PROTECT,
        related_name="ejecuciones_ronda",
        verbose_name="Instalación",
    )
    turno = models.ForeignKey(
        "operaciones.Turno",
        on_delete=models.PROTECT,
        related_name="ejecuciones_ronda",
        null=True,
        blank=True,
        verbose_name="Turno",
    )
    guardia = models.ForeignKey(
        "cuentas.Usuario",
        on_delete=models.PROTECT,
        related_name="ejecuciones_ronda",
        verbose_name="Guardia",
    )
    dispositivo = models.ForeignKey(
        "operaciones.DispositivoInstalacion",
        on_delete=models.SET_NULL,
        related_name="ejecuciones_ronda",
        null=True,
        blank=True,
        verbose_name="Dispositivo de instalación",
    )
    estado = models.CharField(
        max_length=16,
        choices=Estado.choices,
        default=Estado.EN_CURSO,
        db_index=True,
        verbose_name="Estado de la ronda",
    )
    iniciada_en_dispositivo = models.DateTimeField(
        verbose_name="Iniciada en dispositivo",
    )
    finalizada_en_dispositivo = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Finalizada en dispositivo",
    )
    duracion_segundos = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name="Duración total (segundos)",
    )
    puntos_esperados = models.PositiveSmallIntegerField(
        default=0,
        verbose_name="Puntos esperados en instalación",
    )
    puntos_marcados = models.PositiveSmallIntegerField(
        default=0,
        verbose_name="Puntos marcados en esta ronda",
    )
    tiene_novedad = models.BooleanField(
        default=False,
        db_index=True,
        verbose_name="Tiene novedad",
    )
    observacion_cierre = models.CharField(
        max_length=300,
        blank=True,
        default="",
        verbose_name="Observación al finalizar",
    )
    sincronizado_en_servidor = models.DateTimeField(
        default=timezone.now,
        verbose_name="Sincronizado en servidor",
    )

    class Meta:
        db_table = "rondas_ejecucion_ronda"
        verbose_name = "Ejecución de Ronda"
        verbose_name_plural = "Ejecuciones de Rondas"
        ordering = ["-iniciada_en_dispositivo"]
        constraints = [
            models.UniqueConstraint(
                fields=["empresa", "uuid_cliente"],
                name="uq_ejec_ronda_emp_uuid_cliente",
            ),
        ]
        indexes = [
            models.Index(
                fields=["empresa", "-iniciada_en_dispositivo"],
                name="idx_ejr_emp_ini_disp",
            ),
            models.Index(
                fields=["empresa", "instalacion", "estado"],
                name="idx_ejr_emp_inst_est",
            ),
            models.Index(
                fields=["empresa", "tiene_novedad", "-iniciada_en_dispositivo"],
                name="idx_ejr_emp_nov_ini",
            ),
            models.Index(
                fields=["empresa", "guardia", "-iniciada_en_dispositivo"],
                name="idx_ejr_emp_grd_ini",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        for campo, obj in {
            "instalacion": self.instalacion,
            "turno": self.turno,
            "guardia": self.guardia,
            "dispositivo": self.dispositivo,
        }.items():
            if obj is not None and self.empresa_id and obj.empresa_id != self.empresa_id:
                raise ValidationError(
                    {campo: f"El campo '{campo}' debe pertenecer a la misma empresa de la ronda."}
                )
        if self.instalacion_id and self.turno_id and self.turno.instalacion_id != self.instalacion_id:
            raise ValidationError(
                {"turno": "El turno debe corresponder a la misma instalación de la ronda."}
            )
        if (
            self.instalacion_id
            and self.dispositivo_id
            and self.dispositivo.instalacion_id != self.instalacion_id
        ):
            raise ValidationError(
                {"dispositivo": "El dispositivo debe corresponder a la misma instalación de la ronda."}
            )

    @property
    def fecha_hora_inicio(self):
        """Alias de dominio para ``iniciada_en_dispositivo``."""
        return self.iniciada_en_dispositivo

    @property
    def fecha_hora_termino(self):
        """Alias de dominio para ``finalizada_en_dispositivo``."""
        return self.finalizada_en_dispositivo

    @property
    def cantidad_puntos_escaneados(self) -> int:
        """Alias de dominio para ``puntos_marcados``."""
        return self.puntos_marcados

    @property
    def cantidad_puntos_objetivo(self) -> int:
        """Alias de dominio para ``puntos_esperados``."""
        return self.puntos_esperados

    @property
    def duracion_legible(self) -> str:
        """Formatea ``duracion_segundos`` en formato legible ``HH:MM:SS`` o ``MMm SSs``."""
        if self.duracion_segundos is None:
            return "En curso"
        total = int(self.duracion_segundos)
        horas, resto = divmod(total, 3600)
        minutos, segundos = divmod(resto, 60)
        if horas > 0:
            return f"{horas}h {minutos:02d}m {segundos:02d}s"
        return f"{minutos}m {segundos:02d}s"

    def __str__(self) -> str:
        return f"Ronda {self.instalacion.codigo} — {self.guardia.username} ({self.get_estado_display()})"


class RegistroRonda(ModeloBaseEmpresa):
    """Marcaje individual de un punto de control QR perteneciente a una ronda."""

    class EstadoValidacion(models.TextChoices):
        VALIDO = "VALIDO", "Válido"
        ATRASADO = "ATRASADO", "Atrasado"
        FUERA_GEOCERCA = "FUERA_GEOCERCA", "Fuera de geocerca"
        QR_INVALIDO = "QR_INVALIDO", "QR inválido"

    uuid_cliente = models.UUIDField(
        verbose_name="UUID generado en dispositivo",
        help_text="Identificador UUIDv4 generado por la PWA para garantizar idempotencia.",
    )
    ejecucion_ronda = models.ForeignKey(
        EjecucionRonda,
        on_delete=models.PROTECT,
        related_name="marcajes",
        null=True,
        blank=True,
        verbose_name="Ronda",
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
    segundos_desde_anterior = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name="Tiempo desde punto anterior (segundos)",
        help_text="Segundos transcurridos desde el inicio de ronda o desde el punto anterior.",
    )
    capturado_sin_conexion = models.BooleanField(
        default=False,
        verbose_name="Capturado sin conexión",
    )
    sin_novedad = models.BooleanField(
        default=False,
        db_index=True,
        verbose_name="Sin novedad (S/N)",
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
                fields=["empresa", "ejecucion_ronda", "registrado_en_dispositivo"],
                name="idx_ron_emp_ejr_reg",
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

    @property
    def tiempo_tramo_legible(self) -> str:
        """Formatea ``segundos_desde_anterior`` como ``+2m 15s``."""
        if self.segundos_desde_anterior is None:
            return "—"
        total = int(self.segundos_desde_anterior)
        horas, resto = divmod(total, 3600)
        minutos, segundos = divmod(resto, 60)
        if horas > 0:
            return f"+{horas}h {minutos:02d}m {segundos:02d}s"
        return f"+{minutos}m {segundos:02d}s"

    def clean(self) -> None:
        super().clean()
        relaciones = {
            "ejecucion_ronda": self.ejecucion_ronda,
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
        if (
            self.instalacion_id
            and self.ejecucion_ronda_id
            and self.ejecucion_ronda.instalacion_id != self.instalacion_id
        ):
            raise ValidationError(
                {"ejecucion_ronda": "La ronda debe corresponder a la misma instalación del marcaje."}
            )

    def __str__(self) -> str:
        return f"Ronda {self.punto_control.codigo_interno} — {self.registrado_en_dispositivo:%Y-%m-%d %H:%M}"


class NovedadRonda(ModeloBaseEmpresa):
    """Incidente o novedad operativa reportada por un guardia durante su ronda o turno."""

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
    ejecucion_ronda = models.ForeignKey(
        EjecucionRonda,
        on_delete=models.SET_NULL,
        related_name="novedades",
        null=True,
        blank=True,
        verbose_name="Ronda",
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
    audio_novedad = models.FileField(
        upload_to=ruta_audio_novedad_empresa,
        null=True,
        blank=True,
        verbose_name="Nota de audio",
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
            models.Index(
                fields=["empresa", "ejecucion_ronda"],
                name="idx_nov_emp_ejr",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        relaciones = {
            "ejecucion_ronda": self.ejecucion_ronda,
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
            if self.turno_id is not None and self.registro_ronda.turno_id != self.turno_id:
                raise ValidationError(
                    {"registro_ronda": "El registro de ronda asociado debe pertenecer al mismo turno."}
                )
            if self.instalacion_id and self.registro_ronda.instalacion_id != self.instalacion_id:
                raise ValidationError(
                    {"registro_ronda": "El registro de ronda asociado debe pertenecer a la misma instalación."}
                )

    @property
    def galeria_fotos(self) -> list[dict[str, Any]]:
        """Devuelve la galería ordenada de fotos de la novedad (incluyendo foto legacy si existe)."""
        items: list[dict[str, Any]] = []
        urls_vistas: set[str] = set()
        for foto in self.fotos.all():
            if foto.archivo:
                url = foto.archivo.url
                urls_vistas.add(url)
                items.append(
                    {
                        "url": url,
                        "orden": foto.orden,
                        "es_legacy": False,
                    }
                )
        if self.evidencia_fotografica:
            url_legacy = self.evidencia_fotografica.url
            if url_legacy not in urls_vistas:
                items.insert(
                    0,
                    {
                        "url": url_legacy,
                        "orden": 0,
                        "es_legacy": True,
                    },
                )
        return items

    def __str__(self) -> str:
        return f"[{self.get_severidad_display()}] {self.titulo}"


class FotoNovedad(ModeloBaseEmpresa):
    """Fotografía individual de evidencia asociada a una novedad de ronda."""

    novedad = models.ForeignKey(
        NovedadRonda,
        on_delete=models.CASCADE,
        related_name="fotos",
        verbose_name="Novedad",
    )
    uuid_cliente = models.UUIDField(
        verbose_name="UUID de foto generado en dispositivo",
        help_text="Identificador UUIDv4 generado por la PWA para garantizar idempotencia.",
    )
    archivo = models.ImageField(
        upload_to=ruta_evidencia_empresa,
        verbose_name="Fotografía de evidencia",
    )
    orden = models.PositiveSmallIntegerField(
        default=1,
        verbose_name="Orden de captura",
    )

    class Meta:
        db_table = "rondas_foto_novedad"
        verbose_name = "Foto de Novedad"
        verbose_name_plural = "Fotos de Novedades"
        ordering = ["orden", "creado_en", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["empresa", "novedad", "uuid_cliente"],
                name="uq_foto_nov_emp_nov_uuid",
            ),
        ]
        indexes = [
            models.Index(
                fields=["empresa", "novedad", "orden"],
                name="idx_fnov_emp_nov_ord",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        if self.novedad_id and self.empresa_id and self.novedad.empresa_id != self.empresa_id:
            raise ValidationError(
                {"novedad": "La novedad debe pertenecer a la misma empresa de la fotografía."}
            )

    def __str__(self) -> str:
        return f"Foto #{self.orden} — {self.novedad_id}"


# Alias de dominio (compatibilidad con contrato de arquitectura sin duplicar tablas)
RondaEjecutada = EjecucionRonda
MarcajeRonda = RegistroRonda
