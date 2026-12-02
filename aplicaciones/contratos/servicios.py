"""Servicios de validación contractual SaaS, límites de plan y gestión SuperAdmin."""
from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import date
from decimal import Decimal, InvalidOperation
from functools import wraps
from typing import Any, Literal, ParamSpec, TypedDict, TypeVar, overload

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, Q, QuerySet
from django.http import HttpRequest, HttpResponseBase

from aplicaciones.contratos.models import ContratoEmpresa, PlanSuscripcion
from aplicaciones.cuentas.models import AuditoriaAccion, Empresa, Usuario
from aplicaciones.cuentas.servicios import registrar_auditoria
from aplicaciones.operaciones.models import Instalacion, PuntoControl

P = ParamSpec("P")
R = TypeVar("R", bound=HttpResponseBase)

RecursoPlan = Literal[
    "instalaciones",
    "max_instalaciones",
    "puntos_control",
    "max_puntos_control",
    "puntos_qr",
    "max_puntos_qr",
    "guardias",
    "max_guardias",
]

_ALIAS_RECURSO: dict[str, Literal["instalaciones", "puntos_control", "guardias"]] = {
    "instalaciones": "instalaciones",
    "max_instalaciones": "instalaciones",
    "puntos_control": "puntos_control",
    "max_puntos_control": "puntos_control",
    "puntos_qr": "puntos_control",
    "max_puntos_qr": "puntos_control",
    "guardias": "guardias",
    "max_guardias": "guardias",
}

_ETIQUETA_RECURSO: dict[str, str] = {
    "instalaciones": "instalaciones activas",
    "puntos_control": "puntos de control QR activos",
    "guardias": "guardias activos",
}


class ResumenLimitePlan(TypedDict):
    """Resultado tipado de verificación de cuota para un recurso del plan SaaS."""

    recurso: Literal["instalaciones", "puntos_control", "guardias"]
    uso_actual: int
    limite_plan: int
    disponible: int


def obtener_contrato_vigente(empresa: Empresa) -> ContratoEmpresa | None:
    """Obtiene el contrato más reciente de la empresa con orden determinista."""
    return (
        ContratoEmpresa.objects.por_empresa(empresa)
        .select_related("plan")
        .order_by("-fecha_vencimiento", "-creado_en")
        .first()
    )


def validar_vigencia_contrato(empresa: Empresa) -> ContratoEmpresa:
    """Valida que la empresa esté activa y posea un contrato vigente que permita operar.

    Lanza ``PermissionDenied`` si la empresa está desactivada o si el contrato no existe,
    está ``Suspendido``, ``Vencido`` o fuera de fechas de vigencia.
    """
    if not empresa.activa:
        raise PermissionDenied("Operación bloqueada: la empresa se encuentra desactivada.")

    contrato = obtener_contrato_vigente(empresa)
    if contrato is None or not contrato.permite_operacion:
        raise PermissionDenied(
            "Operación bloqueada: el contrato de la empresa se encuentra suspendido, "
            "vencido o inexistente."
        )
    return contrato


def validar_contrato_operativo(empresa: Empresa) -> ContratoEmpresa:
    """Alias retrocompatible de ``validar_vigencia_contrato``."""
    return validar_vigencia_contrato(empresa)


def _contar_uso_recurso(
    empresa: Empresa,
    recurso_canonico: Literal["instalaciones", "puntos_control", "guardias"],
) -> int:
    """Cuenta el uso actual aislado estrictamente por ``empresa``."""
    if recurso_canonico == "instalaciones":
        return Instalacion.objects.por_empresa(empresa).filter(activa=True).count()
    if recurso_canonico == "puntos_control":
        return PuntoControl.objects.por_empresa(empresa).filter(activo=True).count()
    return (
        Usuario.objects.por_empresa(empresa)
        .filter(rol=Usuario.Rol.GUARDIA, is_active=True)
        .count()
    )


def _obtener_limite_recurso(
    contrato: ContratoEmpresa,
    recurso_canonico: Literal["instalaciones", "puntos_control", "guardias"],
) -> int:
    """Obtiene el tope del plan asociado al recurso solicitado."""
    if recurso_canonico == "instalaciones":
        return int(contrato.plan.max_instalaciones)
    if recurso_canonico == "puntos_control":
        return int(contrato.plan.max_puntos_control)
    return int(contrato.plan.max_guardias)


def verificar_limites_plan(
    empresa: Empresa,
    recurso: str,
    cantidad_adicional: int = 1,
) -> ResumenLimitePlan:
    """Valida vigencia contractual y límites del plan para instalaciones, puntos QR o guardias.

    Acepta los nombres canónicos y sus alias (`max_instalaciones`, `max_puntos_control`,
    `max_puntos_qr`, `max_guardias`). Lanza ``PermissionDenied`` si el contrato no permite
    operar o si ``uso_actual + cantidad_adicional`` excede el máximo contratado.
    """
    if cantidad_adicional < 0:
        raise ValueError("cantidad_adicional no puede ser negativa.")

    clave_normalizada = recurso.strip().lower()
    recurso_canonico = _ALIAS_RECURSO.get(clave_normalizada)
    if recurso_canonico is None:
        raise ValueError(
            f"Recurso de plan no reconocido: '{recurso}'. "
            "Use instalaciones, puntos_control (o max_puntos_qr) o guardias."
        )

    contrato = validar_vigencia_contrato(empresa)
    uso_actual = _contar_uso_recurso(empresa, recurso_canonico)
    limite_plan = _obtener_limite_recurso(contrato, recurso_canonico)

    if uso_actual + cantidad_adicional > limite_plan:
        etiqueta = _ETIQUETA_RECURSO[recurso_canonico]
        raise PermissionDenied(
            f"Operación bloqueada: el plan '{contrato.plan.nombre}' permite máximo "
            f"{limite_plan} {etiqueta} (uso actual: {uso_actual})."
        )

    return ResumenLimitePlan(
        recurso=recurso_canonico,
        uso_actual=uso_actual,
        limite_plan=limite_plan,
        disponible=max(limite_plan - uso_actual, 0),
    )


def verificar_exceso_limites_plan(empresa: Empresa) -> ContratoEmpresa:
    """Valida vigencia contractual y comprueba que el uso actual no exceda ningún límite."""
    contrato = validar_vigencia_contrato(empresa)
    for recurso_canonico in ("instalaciones", "puntos_control", "guardias"):
        verificar_limites_plan(empresa, recurso_canonico, cantidad_adicional=0)
    return contrato


def _validar_peticion_contrato(
    request: HttpRequest,
    recurso: str | None = None,
    cantidad_adicional: int = 1,
) -> ContratoEmpresa:
    """Aplica verificación de autenticación, empresa, vigencia contractual y límites."""
    usuario = getattr(request, "user", None)
    if usuario is None or not usuario.is_authenticated or not usuario.is_active:
        raise PermissionDenied("Se requiere un usuario autenticado y activo.")

    empresa = getattr(usuario, "empresa", None)
    if empresa is None:
        raise PermissionDenied("El usuario autenticado no tiene una empresa asociada.")

    if recurso is not None:
        verificar_limites_plan(empresa, recurso, cantidad_adicional=cantidad_adicional)
        contrato = validar_vigencia_contrato(empresa)
    else:
        contrato = verificar_exceso_limites_plan(empresa)

    setattr(request, "contrato_activo", contrato)
    return contrato


@overload
def requiere_contrato_activo(
    vista: Callable[P, R],
    *,
    recurso: str | None = None,
    cantidad_adicional: int = 1,
) -> Callable[P, R]: ...


@overload
def requiere_contrato_activo(
    vista: None = None,
    *,
    recurso: str | None = None,
    cantidad_adicional: int = 1,
) -> Callable[[Callable[P, R]], Callable[P, R]]: ...


def requiere_contrato_activo(
    vista: Callable[P, R] | None = None,
    *,
    recurso: str | None = None,
    cantidad_adicional: int = 1,
) -> Callable[P, R] | Callable[[Callable[P, R]], Callable[P, R]]:
    """Decorador que bloquea la vista si el contrato está Suspendido/Vencido o excede límites.

    Puede usarse sin paréntesis (``@requiere_contrato_activo``) o especificando un recurso
    del plan (``@requiere_contrato_activo(recurso="max_puntos_qr")``).
    """

    def decorador(fn: Callable[P, R]) -> Callable[P, R]:
        @wraps(fn)
        def envoltorio(*args: P.args, **kwargs: P.kwargs) -> R:
            if not args:
                raise PermissionDenied("No se recibió la petición HTTP para validar contrato.")
            peticion = args[0]
            if not isinstance(peticion, HttpRequest) and len(args) > 1:
                peticion = args[1]
            _validar_peticion_contrato(
                peticion,  # type: ignore[arg-type]
                recurso=recurso,
                cantidad_adicional=cantidad_adicional,
            )
            return fn(*args, **kwargs)

        return envoltorio

    if vista is not None:
        return decorador(vista)
    return decorador


class RequiereContratoActivoMixin:
    """Mixin para CBVs de Django y vistas DRF que exige contrato activo dentro de límites."""

    recurso_limite: str | None = None
    cantidad_recurso_limite: int = 1

    def _validar_contrato_mixin(self, request: HttpRequest) -> ContratoEmpresa:
        return _validar_peticion_contrato(
            request,
            recurso=self.recurso_limite,
            cantidad_adicional=self.cantidad_recurso_limite,
        )

    def initial(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """Hook para vistas DRF (``APIView``): corre después de autenticar JWT/sesión."""
        resultado = super().initial(request, *args, **kwargs)  # type: ignore[misc]
        self._validar_contrato_mixin(request)
        return resultado

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        """Hook para vistas basadas en clases de Django."""
        if not hasattr(self, "initialize_request"):
            self._validar_contrato_mixin(request)
        return super().dispatch(request, *args, **kwargs)  # type: ignore[misc]


def listar_contratos_superadmin(
    *,
    estado: str = "",
    busqueda: str = "",
) -> QuerySet[ContratoEmpresa]:
    """Lista contratos de todas las empresas para el panel exclusivo de SuperAdministrador."""
    consulta = (
        ContratoEmpresa.objects.select_related("empresa", "plan")
        .annotate(
            instalaciones_activas=Count(
                "empresa__operaciones_instalacion_registros",
                filter=Q(empresa__operaciones_instalacion_registros__activa=True),
                distinct=True,
            ),
            puntos_activos=Count(
                "empresa__operaciones_puntocontrol_registros",
                filter=Q(empresa__operaciones_puntocontrol_registros__activo=True),
                distinct=True,
            ),
            guardias_activos=Count(
                "empresa__usuarios",
                filter=Q(
                    empresa__usuarios__rol=Usuario.Rol.GUARDIA,
                    empresa__usuarios__is_active=True,
                ),
                distinct=True,
            ),
        )
        .order_by("-fecha_vencimiento", "empresa__razon_social")
    )
    if estado and estado in ContratoEmpresa.Estado.values:
        consulta = consulta.filter(estado=estado)
    if busqueda:
        termino = busqueda.strip()
        consulta = consulta.filter(
            Q(empresa__razon_social__icontains=termino)
            | Q(empresa__nombre_fantasia__icontains=termino)
            | Q(empresa__rut_identificador__icontains=termino)
            | Q(plan__nombre__icontains=termino)
        )
    return consulta


def obtener_resumen_superadmin() -> dict[str, int]:
    """Calcula KPIs globales de empresas y contratos para el tablero SuperAdmin."""
    return {
        "empresas_activas": Empresa.objects.filter(activa=True).count(),
        "empresas_totales": Empresa.objects.count(),
        "contratos_activos": ContratoEmpresa.objects.filter(
            estado=ContratoEmpresa.Estado.ACTIVO
        ).count(),
        "contratos_por_vencer": ContratoEmpresa.objects.filter(
            estado=ContratoEmpresa.Estado.POR_VENCER
        ).count(),
        "contratos_suspendidos": ContratoEmpresa.objects.filter(
            estado=ContratoEmpresa.Estado.SUSPENDIDO
        ).count(),
        "contratos_vencidos": ContratoEmpresa.objects.filter(
            estado=ContratoEmpresa.Estado.VENCIDO
        ).count(),
    }


def cambiar_estado_contrato(
    *,
    contrato_id: uuid.UUID,
    nuevo_estado: str,
    actor: Usuario,
    direccion_ip: str | None = None,
    agente_usuario: str = "",
) -> ContratoEmpresa:
    """Actualiza el estado de un contrato SaaS y deja trazabilidad en ``AuditoriaAccion``."""
    if not actor.is_authenticated or not actor.es_super_administrador:
        raise PermissionDenied("Solo un SuperAdministrador puede modificar estados de contrato.")

    if nuevo_estado not in ContratoEmpresa.Estado.values:
        raise ValidationError(f"Estado de contrato no válido: '{nuevo_estado}'.")

    with transaction.atomic():
        contrato = (
            ContratoEmpresa.objects.select_for_update()
            .select_related("empresa", "plan")
            .get(id=contrato_id)
        )
        estado_anterior = contrato.estado
        contrato.estado = nuevo_estado
        contrato.save(update_fields=["estado", "actualizado_en"])

        registrar_auditoria(
            accion="CONTRATO_ESTADO_ACTUALIZADO",
            entidad="ContratoEmpresa",
            entidad_id=str(contrato.id),
            empresa=contrato.empresa,
            usuario=actor,
            resultado=AuditoriaAccion.Resultado.EXITOSO,
            direccion_ip=direccion_ip,
            agente_usuario=agente_usuario,
            detalle={
                "estado_anterior": estado_anterior,
                "estado_nuevo": nuevo_estado,
                "plan": contrato.plan.codigo,
            },
        )
    return contrato


def _exigir_superadmin_actor(actor: Usuario, mensaje: str) -> None:
    if not actor.is_authenticated or not actor.is_active or not actor.es_super_administrador:
        raise PermissionDenied(mensaje)


def listar_empresas_superadmin() -> QuerySet[Empresa]:
    """Lista todas las empresas registradas para el panel exclusivo de SuperAdministrador."""
    return Empresa.objects.all().order_by("razon_social")


def listar_planes_superadmin() -> QuerySet[PlanSuscripcion]:
    """Lista todos los planes de suscripción para el panel exclusivo de SuperAdministrador."""
    return PlanSuscripcion.objects.all().order_by("precio_mensual_clp", "nombre")


def crear_empresa_superadmin(
    *,
    razon_social: str,
    rut_identificador: str,
    correo_contacto: str,
    nombre_fantasia: str = "",
    telefono_contacto: str = "",
    admin_username: str = "",
    admin_password: str = "",
    admin_nombre: str = "",
    actor: Usuario,
    direccion_ip: str | None = None,
    agente_usuario: str = "",
) -> Empresa:
    """Crea una empresa SaaS (y opcionalmente su usuario Administrador) con auditoría."""
    _exigir_superadmin_actor(actor, "Solo un SuperAdministrador puede crear empresas.")

    razon = razon_social.strip()
    rut = rut_identificador.strip()
    correo = correo_contacto.strip()
    fantasia = nombre_fantasia.strip()
    telefono = telefono_contacto.strip()
    username_admin = admin_username.strip()
    nombre_admin = admin_nombre.strip()

    if not razon or not rut or not correo:
        raise ValidationError(
            "Razón social, RUT/identificador y correo de contacto son obligatorios."
        )
    if Empresa.objects.filter(rut_identificador__iexact=rut).exists():
        raise ValidationError(f"Ya existe una empresa registrada con el RUT '{rut}'.")

    crear_admin = bool(username_admin or admin_password)
    if crear_admin:
        if not username_admin or not admin_password:
            raise ValidationError(
                "Para crear el usuario administrador inicial debes indicar usuario y contraseña."
            )
        if len(admin_password) < 10:
            raise ValidationError(
                "La contraseña del administrador inicial debe tener al menos 10 caracteres."
            )
        if Usuario.objects.filter(username__iexact=username_admin).exists():
            raise ValidationError(
                f"El nombre de usuario '{username_admin}' ya se encuentra en uso."
            )

    with transaction.atomic():
        empresa = Empresa.objects.create(
            razon_social=razon,
            nombre_fantasia=fantasia,
            rut_identificador=rut,
            correo_contacto=correo,
            telefono_contacto=telefono,
            activa=True,
        )
        if crear_admin:
            partes_nombre = nombre_admin.split(" ", 1) if nombre_admin else ["", ""]
            primer_nombre = partes_nombre[0]
            apellido = partes_nombre[1] if len(partes_nombre) > 1 else ""
            Usuario.objects.create_user(
                username=username_admin,
                password=admin_password,
                email=correo,
                first_name=primer_nombre[:150],
                last_name=apellido[:150],
                empresa=empresa,
                rol=Usuario.Rol.ADMINISTRADOR_EMPRESA,
            )

        registrar_auditoria(
            accion="EMPRESA_CREADA",
            entidad="Empresa",
            entidad_id=str(empresa.id),
            empresa=empresa,
            usuario=actor,
            resultado=AuditoriaAccion.Resultado.EXITOSO,
            direccion_ip=direccion_ip,
            agente_usuario=agente_usuario,
            detalle={
                "razon_social": empresa.razon_social,
                "rut_identificador": empresa.rut_identificador,
                "admin_creado": username_admin or None,
            },
        )
    return empresa


def cambiar_estado_empresa_superadmin(
    *,
    empresa_id: uuid.UUID,
    activa: bool,
    actor: Usuario,
    direccion_ip: str | None = None,
    agente_usuario: str = "",
) -> Empresa:
    """Activa o desactiva una empresa SaaS dejando registro en ``AuditoriaAccion``."""
    _exigir_superadmin_actor(actor, "Solo un SuperAdministrador puede modificar empresas.")

    with transaction.atomic():
        empresa = Empresa.objects.select_for_update().get(id=empresa_id)
        estado_anterior = empresa.activa
        empresa.activa = bool(activa)
        empresa.save(update_fields=["activa", "actualizado_en"])

        registrar_auditoria(
            accion="EMPRESA_ESTADO_ACTUALIZADO",
            entidad="Empresa",
            entidad_id=str(empresa.id),
            empresa=empresa,
            usuario=actor,
            resultado=AuditoriaAccion.Resultado.EXITOSO,
            direccion_ip=direccion_ip,
            agente_usuario=agente_usuario,
            detalle={
                "activa_anterior": estado_anterior,
                "activa_nueva": empresa.activa,
            },
        )
    return empresa


def crear_plan_superadmin(
    *,
    codigo: str,
    nombre: str,
    max_instalaciones: int,
    max_puntos_control: int,
    max_guardias: int,
    precio_mensual_clp: Decimal | int | float | str,
    descripcion: str = "",
    actor: Usuario,
    direccion_ip: str | None = None,
    agente_usuario: str = "",
) -> PlanSuscripcion:
    """Crea un plan de suscripción SaaS validando código único, límites > 0 y auditoría."""
    _exigir_superadmin_actor(actor, "Solo un SuperAdministrador puede crear planes.")

    cod = codigo.strip().upper()
    nom = nombre.strip()
    if not cod or not nom:
        raise ValidationError("El código y el nombre del plan son obligatorios.")
    if PlanSuscripcion.objects.filter(codigo__iexact=cod).exists():
        raise ValidationError(f"Ya existe un plan con el código '{cod}'.")
    if max_instalaciones <= 0 or max_puntos_control <= 0 or max_guardias <= 0:
        raise ValidationError(
            "Los límites de instalaciones, puntos de control y guardias deben ser mayores a cero."
        )

    try:
        precio = Decimal(str(precio_mensual_clp))
    except (InvalidOperation, ValueError) as exc:
        raise ValidationError("El precio mensual CLP debe ser un valor numérico válido.") from exc
    if precio < Decimal("0"):
        raise ValidationError("El precio mensual CLP no puede ser negativo.")

    with transaction.atomic():
        plan = PlanSuscripcion.objects.create(
            codigo=cod,
            nombre=nom,
            descripcion=descripcion.strip(),
            max_instalaciones=max_instalaciones,
            max_puntos_control=max_puntos_control,
            max_guardias=max_guardias,
            precio_mensual_clp=precio,
            activo=True,
        )
        registrar_auditoria(
            accion="PLAN_CREADO",
            entidad="PlanSuscripcion",
            entidad_id=str(plan.id),
            empresa=None,
            usuario=actor,
            resultado=AuditoriaAccion.Resultado.EXITOSO,
            direccion_ip=direccion_ip,
            agente_usuario=agente_usuario,
            detalle={
                "codigo": plan.codigo,
                "nombre": plan.nombre,
                "max_instalaciones": plan.max_instalaciones,
                "max_puntos_control": plan.max_puntos_control,
                "max_guardias": plan.max_guardias,
                "precio_mensual_clp": str(plan.precio_mensual_clp),
            },
        )
    return plan


def crear_contrato_superadmin(
    *,
    empresa_id: uuid.UUID,
    plan_id: uuid.UUID,
    fecha_inicio: date,
    fecha_vencimiento: date,
    estado: str = ContratoEmpresa.Estado.ACTIVO,
    dias_aviso_previo: int = 15,
    bloqueo_automatico: bool = True,
    observaciones: str = "",
    actor: Usuario,
    direccion_ip: str | None = None,
    agente_usuario: str = "",
) -> ContratoEmpresa:
    """Crea un contrato SaaS para una empresa validando fechas, estado y registrando auditoría."""
    _exigir_superadmin_actor(actor, "Solo un SuperAdministrador puede crear contratos.")

    if estado not in ContratoEmpresa.Estado.values:
        raise ValidationError(f"Estado de contrato no válido: '{estado}'.")
    if fecha_vencimiento < fecha_inicio:
        raise ValidationError("La fecha de vencimiento no puede ser anterior a la fecha de inicio.")
    if dias_aviso_previo < 0:
        raise ValidationError("Los días de aviso previo no pueden ser negativos.")

    empresa = Empresa.objects.filter(id=empresa_id).first()
    if empresa is None:
        raise ValidationError("La empresa seleccionada no existe.")
    plan = PlanSuscripcion.objects.filter(id=plan_id).first()
    if plan is None:
        raise ValidationError("El plan de suscripción seleccionado no existe.")

    with transaction.atomic():
        contrato = ContratoEmpresa.objects.create(
            empresa=empresa,
            plan=plan,
            estado=estado,
            fecha_inicio=fecha_inicio,
            fecha_vencimiento=fecha_vencimiento,
            dias_aviso_previo=dias_aviso_previo,
            bloqueo_automatico=bloqueo_automatico,
            observaciones=observaciones.strip(),
        )
        registrar_auditoria(
            accion="CONTRATO_CREADO",
            entidad="ContratoEmpresa",
            entidad_id=str(contrato.id),
            empresa=empresa,
            usuario=actor,
            resultado=AuditoriaAccion.Resultado.EXITOSO,
            direccion_ip=direccion_ip,
            agente_usuario=agente_usuario,
            detalle={
                "plan": plan.codigo,
                "estado": contrato.estado,
                "fecha_inicio": fecha_inicio.isoformat(),
                "fecha_vencimiento": fecha_vencimiento.isoformat(),
            },
        )
    return contrato


def editar_empresa_superadmin(
    *,
    empresa_id: uuid.UUID,
    razon_social: str,
    rut_identificador: str,
    correo_contacto: str,
    nombre_fantasia: str = "",
    telefono_contacto: str = "",
    actor: Usuario,
    direccion_ip: str | None = None,
    agente_usuario: str = "",
) -> Empresa:
    """Edita los datos de una empresa SaaS validando RUT único y registrando auditoría."""
    _exigir_superadmin_actor(actor, "Solo un SuperAdministrador puede editar empresas.")

    razon = razon_social.strip()
    rut = rut_identificador.strip()
    correo = correo_contacto.strip()
    fantasia = nombre_fantasia.strip()
    telefono = telefono_contacto.strip()

    if not razon or not rut or not correo:
        raise ValidationError(
            "Razón social, RUT/identificador y correo de contacto son obligatorios."
        )
    if Empresa.objects.filter(rut_identificador__iexact=rut).exclude(id=empresa_id).exists():
        raise ValidationError(f"Ya existe otra empresa registrada con el RUT '{rut}'.")

    with transaction.atomic():
        empresa = Empresa.objects.select_for_update().get(id=empresa_id)
        empresa.razon_social = razon
        empresa.nombre_fantasia = fantasia
        empresa.rut_identificador = rut
        empresa.correo_contacto = correo
        empresa.telefono_contacto = telefono
        empresa.save(
            update_fields=[
                "razon_social",
                "nombre_fantasia",
                "rut_identificador",
                "correo_contacto",
                "telefono_contacto",
                "actualizado_en",
            ]
        )
        registrar_auditoria(
            accion="EMPRESA_EDITADA",
            entidad="Empresa",
            entidad_id=str(empresa.id),
            empresa=empresa,
            usuario=actor,
            resultado=AuditoriaAccion.Resultado.EXITOSO,
            direccion_ip=direccion_ip,
            agente_usuario=agente_usuario,
            detalle={
                "razon_social": empresa.razon_social,
                "rut_identificador": empresa.rut_identificador,
                "correo_contacto": empresa.correo_contacto,
            },
        )
    return empresa


def editar_plan_superadmin(
    *,
    plan_id: uuid.UUID,
    codigo: str,
    nombre: str,
    max_instalaciones: int,
    max_puntos_control: int,
    max_guardias: int,
    precio_mensual_clp: Decimal | int | float | str,
    descripcion: str = "",
    activo: bool = True,
    actor: Usuario,
    direccion_ip: str | None = None,
    agente_usuario: str = "",
) -> PlanSuscripcion:
    """Edita un plan SaaS validando código único, límites > 0 y registrando auditoría."""
    _exigir_superadmin_actor(actor, "Solo un SuperAdministrador puede editar planes.")

    cod = codigo.strip().upper()
    nom = nombre.strip()
    if not cod or not nom:
        raise ValidationError("El código y el nombre del plan son obligatorios.")
    if PlanSuscripcion.objects.filter(codigo__iexact=cod).exclude(id=plan_id).exists():
        raise ValidationError(f"Ya existe otro plan con el código '{cod}'.")
    if max_instalaciones <= 0 or max_puntos_control <= 0 or max_guardias <= 0:
        raise ValidationError(
            "Los límites de instalaciones, puntos de control y guardias deben ser mayores a cero."
        )

    try:
        precio = Decimal(str(precio_mensual_clp))
    except (InvalidOperation, ValueError) as exc:
        raise ValidationError("El precio mensual CLP debe ser un valor numérico válido.") from exc
    if precio < Decimal("0"):
        raise ValidationError("El precio mensual CLP no puede ser negativo.")

    with transaction.atomic():
        plan = PlanSuscripcion.objects.select_for_update().get(id=plan_id)
        plan.codigo = cod
        plan.nombre = nom
        plan.descripcion = descripcion.strip()
        plan.max_instalaciones = max_instalaciones
        plan.max_puntos_control = max_puntos_control
        plan.max_guardias = max_guardias
        plan.precio_mensual_clp = precio
        plan.activo = bool(activo)
        plan.save(
            update_fields=[
                "codigo",
                "nombre",
                "descripcion",
                "max_instalaciones",
                "max_puntos_control",
                "max_guardias",
                "precio_mensual_clp",
                "activo",
                "actualizado_en",
            ]
        )
        registrar_auditoria(
            accion="PLAN_EDITADO",
            entidad="PlanSuscripcion",
            entidad_id=str(plan.id),
            empresa=None,
            usuario=actor,
            resultado=AuditoriaAccion.Resultado.EXITOSO,
            direccion_ip=direccion_ip,
            agente_usuario=agente_usuario,
            detalle={
                "codigo": plan.codigo,
                "nombre": plan.nombre,
                "max_instalaciones": plan.max_instalaciones,
                "max_puntos_control": plan.max_puntos_control,
                "max_guardias": plan.max_guardias,
                "precio_mensual_clp": str(plan.precio_mensual_clp),
                "activo": plan.activo,
            },
        )
    return plan


def editar_contrato_superadmin(
    *,
    contrato_id: uuid.UUID,
    plan_id: uuid.UUID,
    fecha_inicio: date,
    fecha_vencimiento: date,
    estado: str,
    dias_aviso_previo: int,
    bloqueo_automatico: bool,
    observaciones: str = "",
    actor: Usuario,
    direccion_ip: str | None = None,
    agente_usuario: str = "",
) -> ContratoEmpresa:
    """Edita un contrato SaaS validando fechas, estado y registrando auditoría."""
    _exigir_superadmin_actor(actor, "Solo un SuperAdministrador puede editar contratos.")

    if estado not in ContratoEmpresa.Estado.values:
        raise ValidationError(f"Estado de contrato no válido: '{estado}'.")
    if fecha_vencimiento < fecha_inicio:
        raise ValidationError("La fecha de vencimiento no puede ser anterior a la fecha de inicio.")
    if dias_aviso_previo < 0:
        raise ValidationError("Los días de aviso previo no pueden ser negativos.")

    plan = PlanSuscripcion.objects.filter(id=plan_id).first()
    if plan is None:
        raise ValidationError("El plan de suscripción seleccionado no existe.")

    with transaction.atomic():
        contrato = (
            ContratoEmpresa.objects.select_for_update()
            .select_related("empresa", "plan")
            .get(id=contrato_id)
        )
        contrato.plan = plan
        contrato.fecha_inicio = fecha_inicio
        contrato.fecha_vencimiento = fecha_vencimiento
        contrato.estado = estado
        contrato.dias_aviso_previo = dias_aviso_previo
        contrato.bloqueo_automatico = bool(bloqueo_automatico)
        contrato.observaciones = observaciones.strip()
        contrato.save(
            update_fields=[
                "plan",
                "fecha_inicio",
                "fecha_vencimiento",
                "estado",
                "dias_aviso_previo",
                "bloqueo_automatico",
                "observaciones",
                "actualizado_en",
            ]
        )
        registrar_auditoria(
            accion="CONTRATO_EDITADO",
            entidad="ContratoEmpresa",
            entidad_id=str(contrato.id),
            empresa=contrato.empresa,
            usuario=actor,
            resultado=AuditoriaAccion.Resultado.EXITOSO,
            direccion_ip=direccion_ip,
            agente_usuario=agente_usuario,
            detalle={
                "plan": plan.codigo,
                "estado": contrato.estado,
                "fecha_inicio": fecha_inicio.isoformat(),
                "fecha_vencimiento": fecha_vencimiento.isoformat(),
                "dias_aviso_previo": contrato.dias_aviso_previo,
                "bloqueo_automatico": contrato.bloqueo_automatico,
            },
        )
    return contrato
