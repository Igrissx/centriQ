"""Generación, huella SHA-256 y verificación criptográfica HMAC-SHA256 de códigos QR.

Formato oficial del código QR físico (regla de seguridad-centriq.md):
    ``empresa_id|instalacion_id|punto_id|firma``
"""
from __future__ import annotations

import hashlib
import hmac
import uuid
from typing import Literal, TypedDict

from django.conf import settings

MotivoFalloQR = Literal[
    "FORMATO_INVALIDO",
    "UUID_INVALIDO",
    "EMPRESA_NO_COINCIDE",
    "FIRMA_INVALIDA",
]


class DatosCodigoQR(TypedDict):
    """Estructura decodificada de un código QR válido."""

    empresa_id: str
    instalacion_id: str
    punto_id: str
    firma: str


def _calcular_firma_hmac(
    empresa_id: str,
    instalacion_id: str,
    punto_id: str,
    clave: str | None = None,
) -> str:
    """Calcula la firma HMAC-SHA256 truncada a 32 caracteres hexadecimales (128 bits)."""
    llave_secreta = (clave or settings.CENTRIQ_HMAC_QR_CLAVE).encode("utf-8")
    mensaje = f"{empresa_id}|{instalacion_id}|{punto_id}".encode("utf-8")
    return hmac.new(llave_secreta, mensaje, hashlib.sha256).hexdigest()[:32]


def generar_codigo_qr_firmado(
    empresa_id: uuid.UUID | str,
    instalacion_id: uuid.UUID | str,
    punto_id: uuid.UUID | str,
    clave: str | None = None,
) -> str:
    """Genera un código QR firmado con HMAC-SHA256 en formato canónico."""
    emp = str(uuid.UUID(str(empresa_id)))
    inst = str(uuid.UUID(str(instalacion_id)))
    pto = str(uuid.UUID(str(punto_id)))
    firma = _calcular_firma_hmac(emp, inst, pto, clave=clave)
    return f"{emp}|{inst}|{pto}|{firma}"


def calcular_hash_qr_esperado(codigo_qr_firmado: str) -> str:
    """Calcula huella SHA-256 unidireccional para precarga offline sin exponer la firma HMAC."""
    return hashlib.sha256(codigo_qr_firmado.strip().encode("utf-8")).hexdigest()


def validar_codigo_qr_firmado(
    codigo_qr: str,
    empresa_esperada_id: uuid.UUID | str | None = None,
    clave: str | None = None,
) -> tuple[bool, DatosCodigoQR | None, MotivoFalloQR | None]:
    """Valida formato, UUIDs canónicos, empresa esperada y firma HMAC-SHA256 en tiempo constante."""
    if not codigo_qr or not isinstance(codigo_qr, str):
        return False, None, "FORMATO_INVALIDO"

    partes = codigo_qr.strip().split("|")
    if len(partes) != 4:
        return False, None, "FORMATO_INVALIDO"

    empresa_id_crudo, instalacion_id_crudo, punto_id_crudo, firma_recibida = partes

    try:
        empresa_id = str(uuid.UUID(empresa_id_crudo))
        instalacion_id = str(uuid.UUID(instalacion_id_crudo))
        punto_id = str(uuid.UUID(punto_id_crudo))
    except ValueError:
        return False, None, "UUID_INVALIDO"

    if (
        empresa_id != empresa_id_crudo.lower()
        or instalacion_id != instalacion_id_crudo.lower()
        or punto_id != punto_id_crudo.lower()
    ):
        return False, None, "UUID_INVALIDO"

    if empresa_esperada_id is not None and str(uuid.UUID(str(empresa_esperada_id))) != empresa_id:
        return False, None, "EMPRESA_NO_COINCIDE"

    firma_esperada = _calcular_firma_hmac(
        empresa_id, instalacion_id, punto_id, clave=clave
    )
    if not hmac.compare_digest(firma_recibida, firma_esperada):
        return False, None, "FIRMA_INVALIDA"

    return (
        True,
        DatosCodigoQR(
            empresa_id=empresa_id,
            instalacion_id=instalacion_id,
            punto_id=punto_id,
            firma=firma_recibida,
        ),
        None,
    )
