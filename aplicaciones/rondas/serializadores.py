"""Serializadores DRF que validan los contratos JSON de la API móvil."""
from __future__ import annotations

from decimal import Decimal
from typing import Any

from django.conf import settings
from rest_framework import serializers

from aplicaciones.rondas.models import EjecucionRonda, NovedadRonda

# Base64 expande ~4/3 el tamaño binario + margen mínimo para prefijo data URI
MAX_LARGO_BASE64: int = int(settings.CENTRIQ_MAX_BYTES_EVIDENCIA * 4 / 3) + 128

TIPOS_MIME_EVIDENCIA = [
    ("image/jpeg", "JPEG"),
    ("image/png", "PNG"),
    ("image/webp", "WebP"),
]


class _MezclaEvidenciaValidacion:
    """Valida consistencia cruzada entre evidencia_base64 y evidencia_mime."""

    def _validar_evidencia(self, attrs: dict[str, Any]) -> dict[str, Any]:
        b64 = attrs.get("evidencia_base64")
        mime = attrs.get("evidencia_mime")
        if b64 and not mime:
            raise serializers.ValidationError(
                {"evidencia_mime": "Debe indicar evidencia_mime cuando se adjunta evidencia_base64."}
            )
        return attrs


class CampoEstadoRonda(serializers.ChoiceField):
    """Normaliza el alias ``COMPLETADA`` al valor canónico ``FINALIZADA``."""

    def to_internal_value(self, data: Any) -> Any:
        if isinstance(data, str) and data.strip().upper() == "COMPLETADA":
            data = EjecucionRonda.Estado.FINALIZADA
        return super().to_internal_value(data)


class PeticionVincularDispositivoSerializador(serializers.Serializer):
    """Valida vinculación de dispositivo por código de un solo uso o directa por supervisor."""

    codigo_vinculacion = serializers.CharField(
        max_length=32, required=False, allow_blank=True, default=""
    )
    instalacion_id = serializers.UUIDField(required=False, allow_null=True)
    nombre_dispositivo = serializers.CharField(
        max_length=120, required=False, allow_blank=True, default=""
    )

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        codigo = (attrs.get("codigo_vinculacion") or "").strip()
        instalacion_id = attrs.get("instalacion_id")
        if not codigo and instalacion_id is None:
            raise serializers.ValidationError(
                "Debes indicar un codigo_vinculacion o una instalacion_id (modo supervisor autenticado)."
            )
        attrs["codigo_vinculacion"] = codigo
        return attrs


class EntradaEjecucionRondaSerializador(serializers.Serializer):
    """Valida una ejecución de ronda (inicio, duración, estado y cierre) desde la PWA."""

    uuid_cliente = serializers.UUIDField()
    instalacion_id = serializers.UUIDField()
    guardia_id = serializers.UUIDField(required=False, allow_null=True)
    turno_id = serializers.UUIDField(required=False, allow_null=True)
    estado = CampoEstadoRonda(
        choices=EjecucionRonda.Estado.choices,
        default=EjecucionRonda.Estado.EN_CURSO,
    )
    iniciada_en_dispositivo = serializers.DateTimeField()
    finalizada_en_dispositivo = serializers.DateTimeField(required=False, allow_null=True)
    duracion_segundos = serializers.IntegerField(required=False, allow_null=True, min_value=0)
    puntos_esperados = serializers.IntegerField(required=False, default=0, min_value=0)
    puntos_marcados = serializers.IntegerField(required=False, default=0, min_value=0)
    observacion_cierre = serializers.CharField(
        max_length=300, required=False, allow_blank=True, default=""
    )


class EntradaMarcajeRondaSerializador(_MezclaEvidenciaValidacion, serializers.Serializer):
    """Valida un marcaje de ronda QR enviado en lote desde la PWA."""

    uuid_cliente = serializers.UUIDField()
    ejecucion_ronda_uuid_cliente = serializers.UUIDField(required=False, allow_null=True)
    guardia_id = serializers.UUIDField(required=False, allow_null=True)
    turno_id = serializers.UUIDField(required=False, allow_null=True)
    instalacion_id = serializers.UUIDField()
    punto_control_id = serializers.UUIDField()
    qr_escaneado = serializers.CharField(max_length=255)
    latitud = serializers.DecimalField(
        max_digits=9,
        decimal_places=6,
        min_value=Decimal("-90.000000"),
        max_value=Decimal("90.000000"),
        required=False,
        allow_null=True,
    )
    longitud = serializers.DecimalField(
        max_digits=9,
        decimal_places=6,
        min_value=Decimal("-180.000000"),
        max_value=Decimal("180.000000"),
        required=False,
        allow_null=True,
    )
    precision_gps_metros = serializers.FloatField(required=False, allow_null=True, min_value=0.0)
    segundos_desde_anterior = serializers.IntegerField(required=False, allow_null=True, min_value=0)
    capturado_sin_conexion = serializers.BooleanField(default=True)
    observacion = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")
    evidencia_base64 = serializers.CharField(
        max_length=MAX_LARGO_BASE64, required=False, allow_null=True, allow_blank=True
    )
    evidencia_mime = serializers.ChoiceField(
        choices=TIPOS_MIME_EVIDENCIA, required=False, allow_null=True
    )
    registrado_en_dispositivo = serializers.DateTimeField()

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        return self._validar_evidencia(attrs)


class EntradaNovedadRondaSerializador(_MezclaEvidenciaValidacion, serializers.Serializer):
    """Valida una novedad operativa reportada en terreno desde la PWA."""

    uuid_cliente = serializers.UUIDField()
    ejecucion_ronda_uuid_cliente = serializers.UUIDField(required=False, allow_null=True)
    guardia_id = serializers.UUIDField(required=False, allow_null=True)
    turno_id = serializers.UUIDField(required=False, allow_null=True)
    instalacion_id = serializers.UUIDField()
    registro_ronda_uuid_cliente = serializers.UUIDField(required=False, allow_null=True)
    categoria = serializers.CharField(max_length=60, default="GENERAL")
    severidad = serializers.ChoiceField(
        choices=NovedadRonda.Severidad.choices, default=NovedadRonda.Severidad.MEDIA
    )
    titulo = serializers.CharField(max_length=160)
    descripcion = serializers.CharField(max_length=4000)
    latitud = serializers.DecimalField(
        max_digits=9,
        decimal_places=6,
        min_value=Decimal("-90.000000"),
        max_value=Decimal("90.000000"),
        required=False,
        allow_null=True,
    )
    longitud = serializers.DecimalField(
        max_digits=9,
        decimal_places=6,
        min_value=Decimal("-180.000000"),
        max_value=Decimal("180.000000"),
        required=False,
        allow_null=True,
    )
    evidencia_base64 = serializers.CharField(
        max_length=MAX_LARGO_BASE64, required=False, allow_null=True, allow_blank=True
    )
    evidencia_mime = serializers.ChoiceField(
        choices=TIPOS_MIME_EVIDENCIA, required=False, allow_null=True
    )
    registrado_en_dispositivo = serializers.DateTimeField()

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        return self._validar_evidencia(attrs)


class PeticionSincronizarMovilSerializador(serializers.Serializer):
    """Valida el lote completo enviado a ``POST /api/v1/movil/sincronizar/`` con tope de ítems."""

    dispositivo_id = serializers.CharField(max_length=120)
    enviado_en_dispositivo = serializers.DateTimeField()
    guardia_id = serializers.UUIDField(required=False, allow_null=True)
    rondas = EntradaEjecucionRondaSerializador(many=True, default=list)
    marcajes = EntradaMarcajeRondaSerializador(many=True, default=list)
    novedades = EntradaNovedadRondaSerializador(many=True, default=list)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        max_items = settings.CENTRIQ_MAX_ITEMS_LOTE_SINCRONIZACION
        total = (
            len(attrs.get("rondas", []))
            + len(attrs.get("marcajes", []))
            + len(attrs.get("novedades", []))
        )
        if total > max_items:
            raise serializers.ValidationError(
                f"El lote excede el máximo permitido de {max_items} elementos por sincronización."
            )
        return attrs
