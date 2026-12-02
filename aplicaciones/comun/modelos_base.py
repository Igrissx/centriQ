"""Modelos base y gestores ORM con aislamiento estricto por empresa (Zero-Trust Tenant)."""
from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any, Self

from django.core.exceptions import PermissionDenied
from django.db import models

if TYPE_CHECKING:
    from aplicaciones.cuentas.models import Empresa, Usuario


class ConsultaEmpresa(models.QuerySet):
    """QuerySet tipado que fuerza el filtrado explícito por empresa."""

    def por_empresa(self, empresa: Empresa | uuid.UUID) -> Self:
        """Filtra los registros pertenecientes exclusivamente a la empresa indicada."""
        empresa_id = empresa.pk if hasattr(empresa, "pk") else empresa
        return self.filter(empresa_id=empresa_id)

    def de_usuario(self, usuario: Usuario) -> Self:
        """Aplica aislamiento automático según el rol y empresa del usuario autenticado.

        - SuperAdministrador: acceso transversal solo en vistas expresamente autorizadas.
        - Cualquier otro rol: filtrado obligatorio por ``usuario.empresa_id``.
        """
        if not usuario or not usuario.is_authenticated:
            raise PermissionDenied("Se requiere un usuario autenticado para consultar datos.")
        if getattr(usuario, "es_super_administrador", False):
            return self
        if not getattr(usuario, "empresa_id", None):
            raise PermissionDenied("El usuario no tiene una empresa asignada.")
        return self.filter(empresa_id=usuario.empresa_id)


class GestorEmpresa(models.Manager.from_queryset(ConsultaEmpresa)):  # type: ignore[misc]
    """Gestor por defecto para entidades multi-empresa de CentriQ."""


class ModeloBaseTemporal(models.Model):
    """Modelo base abstracto con llave primaria UUID y marcas de tiempo."""

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
        verbose_name="Identificador",
    )
    creado_en = models.DateTimeField(
        auto_now_add=True,
        verbose_name="Creado en",
    )
    actualizado_en = models.DateTimeField(
        auto_now=True,
        verbose_name="Actualizado en",
    )

    class Meta:
        abstract = True


class ModeloBaseEmpresa(ModeloBaseTemporal):
    """Modelo base abstracto con aislamiento lógico obligatorio por ``empresa``."""

    empresa = models.ForeignKey(
        "cuentas.Empresa",
        on_delete=models.PROTECT,
        related_name="%(app_label)s_%(class)s_registros",
        verbose_name="Empresa",
        db_index=True,
    )

    objects: Any = GestorEmpresa()

    class Meta:
        abstract = True
