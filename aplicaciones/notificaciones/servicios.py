"""Servicios de detección de atrasos, alertas de novedades y vencimiento de contratos."""
from __future__ import annotations

import logging
import uuid
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.html import strip_tags

from aplicaciones.contratos.models import ContratoEmpresa
from aplicaciones.contratos.servicios import obtener_contrato_vigente
from aplicaciones.cuentas.models import AuditoriaAccion, Empresa, Usuario
from aplicaciones.cuentas.servicios import registrar_auditoria
from aplicaciones.notificaciones.models import AvisoSistema
from aplicaciones.operaciones.models import PuntoControl, Turno
from aplicaciones.rondas.models import NovedadRonda, RegistroRonda

logger = logging.getLogger(__name__)

DIAS_ALERTA_VENCIMIENTO: tuple[int, ...] = (30, 15, 5)


def _construir_url_absoluta(ruta_relativa: str) -> str:
    """Construye una URL absoluta a partir de ``CENTRIQ_URL_BASE``."""
    base = settings.CENTRIQ_URL_BASE.rstrip("/")
    if not ruta_relativa:
        return base
    if ruta_relativa.startswith(("http://", "https://")):
        return ruta_relativa
    ruta_limpia = ruta_relativa if ruta_relativa.startswith("/") else f"/{ruta_relativa}"
    return f"{base}{ruta_limpia}"


def _formatear_fecha_hora_local(valor: datetime) -> str:
    """Formatea una marca de tiempo en la zona horaria local configurada."""
    local = timezone.localtime(valor)
    return local.strftime("%d/%m/%Y %H:%M:%S")


def _hora_local_empresa(instante: datetime, empresa: Empresa) -> time:
    """Obtiene la hora local naive correspondiente a la zona horaria de ``empresa``."""
    try:
        tz = (
            ZoneInfo(empresa.zona_horaria)
            if empresa.zona_horaria
            else timezone.get_current_timezone()
        )
    except ZoneInfoNotFoundError:
        tz = timezone.get_current_timezone()
    return instante.astimezone(tz).time().replace(tzinfo=None)


def _normalizar_correos(correos: list[str]) -> list[str]:
    """Limpia y deduplica direcciones de correo preservando el orden."""
    vistos: set[str] = set()
    resultado: list[str] = []
    for correo in correos:
        limpio = (correo or "").strip()
        if not limpio:
            continue
        clave = limpio.lower()
        if clave not in vistos:
            vistos.add(clave)
            resultado.append(limpio)
    return resultado


def _enviar_correo_html(
    *,
    asunto: str,
    plantilla_html: str,
    contexto: dict[str, Any],
    destinatarios: list[str],
) -> bool:
    """Renderiza y envía un correo HTML multipart con alternativa en texto plano."""
    lista_destinatarios = _normalizar_correos(destinatarios)
    if not lista_destinatarios:
        return False

    asunto_seguro = " ".join(asunto.replace("\r", " ").replace("\n", " ").split())
    cuerpo_html = render_to_string(plantilla_html, contexto)
    cuerpo_texto = strip_tags(cuerpo_html)
    mensaje = EmailMultiAlternatives(
        subject=asunto_seguro,
        body=cuerpo_texto,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=lista_destinatarios,
    )
    mensaje.attach_alternative(cuerpo_html, "text/html")
    enviados = mensaje.send(fail_silently=False)
    return enviados > 0


def _crear_aviso_deduplicado(
    *,
    empresa: Empresa,
    tipo: str,
    nivel: str,
    titulo: str,
    mensaje: str,
    huella_deduplicacion: str,
    metadatos: dict[str, Any] | None = None,
    destinatario: Usuario | None = None,
) -> tuple[AvisoSistema, bool]:
    """Crea un ``AvisoSistema`` evitando duplicados por ``(empresa, huella_deduplicacion)``."""
    existente = (
        AvisoSistema.objects.por_empresa(empresa)
        .filter(huella_deduplicacion=huella_deduplicacion)
        .first()
    )
    if existente is not None:
        return existente, False

    try:
        with transaction.atomic():
            aviso = AvisoSistema.objects.create(
                empresa=empresa,
                destinatario=destinatario,
                tipo=tipo,
                nivel=nivel,
                titulo=titulo[:160],
                mensaje=mensaje,
                huella_deduplicacion=huella_deduplicacion[:128],
                metadatos=metadatos or {},
            )
            return aviso, True
    except IntegrityError:
        existente = (
            AvisoSistema.objects.por_empresa(empresa)
            .get(huella_deduplicacion=huella_deduplicacion)
        )
        return existente, False


def _marcar_correo_enviado(aviso: AvisoSistema, instante: datetime) -> None:
    """Registra en base de datos que el correo del aviso fue despachado."""
    aviso.enviado_correo = True
    aviso.enviado_correo_en = instante
    aviso.save(update_fields=["enviado_correo", "enviado_correo_en", "actualizado_en"])


def _obtener_correos_supervisores(empresa: Empresa) -> list[str]:
    """Obtiene los correos de supervisores activos aislados por ``empresa``."""
    return list(
        Usuario.objects.por_empresa(empresa)
        .filter(rol=Usuario.Rol.SUPERVISOR, is_active=True)
        .exclude(email="")
        .values_list("email", flat=True)
    )


def _obtener_correos_supervision_y_admins(empresa: Empresa) -> list[str]:
    """Obtiene los correos de supervisores y administradores activos de la ``empresa``."""
    return list(
        Usuario.objects.por_empresa(empresa)
        .filter(
            rol__in=[Usuario.Rol.SUPERVISOR, Usuario.Rol.ADMINISTRADOR_EMPRESA],
            is_active=True,
        )
        .exclude(email="")
        .values_list("email", flat=True)
    )


def _obtener_correos_admins_empresa(empresa: Empresa) -> list[str]:
    """Obtiene los correos de ``ADMIN_EMPRESA`` activos y el correo de contacto de la empresa."""
    correos = list(
        Usuario.objects.por_empresa(empresa)
        .filter(rol=Usuario.Rol.ADMINISTRADOR_EMPRESA, is_active=True)
        .exclude(email="")
        .values_list("email", flat=True)
    )
    if empresa.correo_contacto:
        correos.append(empresa.correo_contacto)
    return _normalizar_correos(correos)


def _obtener_correos_superadministradores() -> list[str]:
    """Obtiene los correos de los usuarios con rol ``SuperAdministrador`` activos."""
    return list(
        Usuario.objects.filter(
            Q(rol=Usuario.Rol.SUPER_ADMINISTRADOR) | Q(is_superuser=True),
            is_active=True,
        )
        .exclude(email="")
        .values_list("email", flat=True)
    )


def detectar_rondas_atrasadas(ahora: datetime | None = None) -> dict[str, int]:
    """Detecta puntos de control sin marcaje fuera de ventana en turnos ``EN_CURSO``.

    Evalúa solo empresas activas con contrato operativo y aisla cada consulta por ``empresa``.
    Deduplica avisos por ``(turno, punto_control, referencia)`` para evitar tormentas de alertas.
    """
    instante = ahora or timezone.now()
    turnos = list(
        Turno.objects.select_related("empresa", "instalacion", "guardia")
        .filter(
            estado=Turno.Estado.EN_CURSO,
            empresa__activa=True,
            instalacion__activa=True,
        )
        .order_by("empresa_id", "inicio_programado")
    )

    cache_contrato_operativo: dict[uuid.UUID, bool] = {}
    cache_correos_supervisores: dict[uuid.UUID, list[str]] = {}

    turnos_evaluados = 0
    avisos_creados = 0
    correos_enviados = 0

    for turno in turnos:
        empresa = turno.empresa
        if empresa.id not in cache_contrato_operativo:
            contrato = obtener_contrato_vigente(empresa)
            cache_contrato_operativo[empresa.id] = bool(
                contrato is not None and contrato.permite_operacion
            )
        if not cache_contrato_operativo[empresa.id]:
            continue

        instalacion = turno.instalacion
        frecuencia_minutos = int(instalacion.frecuencia_ronda_minutos)
        if frecuencia_minutos <= 0:
            # Instalación en modo libre (sin frecuencia fija): no genera alertas de atraso.
            continue

        hora_local = _hora_local_empresa(instante, empresa)
        if instalacion.esta_en_horario_sin_rondas(hora_local):
            # Dentro de la franja horaria de pausa sin rondas configurada en la instalación.
            continue

        turnos_evaluados += 1
        tolerancia_minutos = int(turno.tolerancia_atraso_minutos)
        ventana_minutos = frecuencia_minutos + tolerancia_minutos
        ventana_delta = timedelta(minutes=ventana_minutos)

        puntos_activos = list(
            PuntoControl.objects.por_empresa(empresa)
            .filter(instalacion=instalacion, activo=True)
            .order_by("orden_secuencial", "nombre")
        )
        if not puntos_activos:
            continue

        for punto in puntos_activos:
            ultimo_registro = (
                RegistroRonda.objects.por_empresa(empresa)
                .filter(turno=turno, punto_control=punto)
                .order_by("-registrado_en_dispositivo")
                .first()
            )
            referencia = (
                ultimo_registro.registrado_en_dispositivo
                if ultimo_registro is not None
                else turno.inicio_programado
            )

            if instante <= referencia + ventana_delta:
                continue

            minutos_transcurridos = max(int((instante - referencia).total_seconds() // 60), 0)
            huella = f"atraso:{turno.id}:{punto.id}:{int(referencia.timestamp())}"
            guardia_nombre = turno.guardia.get_full_name().strip() or turno.guardia.username
            titulo = f"Atraso crítico: {punto.nombre} ({instalacion.nombre})"
            mensaje = (
                f"El punto de control '{punto.nombre}' en '{instalacion.nombre}' "
                f"lleva {minutos_transcurridos} minutos sin marcaje "
                f"(límite: {frecuencia_minutos} + {tolerancia_minutos} min). "
                f"Guardia asignado: {guardia_nombre}."
            )

            aviso, creado = _crear_aviso_deduplicado(
                empresa=empresa,
                tipo=AvisoSistema.Tipo.ATRASO_RONDA,
                nivel=AvisoSistema.Nivel.CRITICO,
                titulo=titulo,
                mensaje=mensaje,
                huella_deduplicacion=huella,
                metadatos={
                    "turno_id": str(turno.id),
                    "instalacion_id": str(turno.instalacion_id),
                    "punto_control_id": str(punto.id),
                    "guardia_id": str(turno.guardia_id),
                    "minutos_transcurridos": minutos_transcurridos,
                    "intervalo_ronda_minutos": frecuencia_minutos,
                    "tolerancia_atraso_minutos": tolerancia_minutos,
                    "referencia": referencia.isoformat(),
                },
            )
            if not creado:
                continue

            avisos_creados += 1
            if empresa.id not in cache_correos_supervisores:
                cache_correos_supervisores[empresa.id] = _obtener_correos_supervisores(empresa)

            destinatarios = cache_correos_supervisores[empresa.id]
            if destinatarios:
                enviado = _enviar_correo_html(
                    asunto=f"[CentriQ] Alerta crítica de atraso — {instalacion.nombre}",
                    plantilla_html="correos/alerta_atraso_ronda.html",
                    contexto={
                        "empresa_nombre": str(empresa),
                        "instalacion_nombre": instalacion.nombre,
                        "instalacion_codigo": instalacion.codigo,
                        "punto_nombre": punto.nombre,
                        "punto_codigo": punto.codigo_interno,
                        "guardia_nombre": guardia_nombre,
                        "intervalo_minutos": frecuencia_minutos,
                        "tolerancia_minutos": tolerancia_minutos,
                        "minutos_transcurridos": minutos_transcurridos,
                        "referencia_fecha_hora": _formatear_fecha_hora_local(referencia),
                        "detectado_en": _formatear_fecha_hora_local(instante),
                        "url_panel": _construir_url_absoluta("/panel/"),
                    },
                    destinatarios=destinatarios,
                )
                if enviado:
                    _marcar_correo_enviado(aviso, instante)
                    correos_enviados += 1

    return {
        "turnos_evaluados": turnos_evaluados,
        "avisos_creados": avisos_creados,
        "correos_enviados": correos_enviados,
    }


def notificar_novedad_inmediata(
    novedad_id: str | uuid.UUID,
    empresa_id: str | uuid.UUID,
) -> dict[str, Any]:
    """Crea ``AvisoSistema`` deduplicado y envía correo HTML inmediato para una novedad."""
    try:
        novedad_uuid = uuid.UUID(str(novedad_id))
        empresa_uuid = uuid.UUID(str(empresa_id))
    except ValueError:
        return {
            "encontrada": False,
            "aviso_creado": False,
            "correo_enviado": False,
        }

    novedad = (
        NovedadRonda.objects.por_empresa(empresa_uuid)
        .select_related("empresa", "instalacion", "guardia", "turno")
        .filter(id=novedad_uuid)
        .first()
    )
    if novedad is None:
        return {
            "encontrada": False,
            "aviso_creado": False,
            "correo_enviado": False,
        }

    empresa = novedad.empresa
    es_critica = novedad.severidad in {
        NovedadRonda.Severidad.ALTA,
        NovedadRonda.Severidad.CRITICA,
    }
    nivel = (
        AvisoSistema.Nivel.CRITICO if es_critica else AvisoSistema.Nivel.ADVERTENCIA
    )
    guardia_nombre = novedad.guardia.get_full_name().strip() or novedad.guardia.username
    url_evidencia = (
        _construir_url_absoluta(novedad.evidencia_fotografica.url)
        if novedad.evidencia_fotografica
        else ""
    )
    tiene_gps = novedad.latitud is not None and novedad.longitud is not None
    url_mapa = (
        f"https://www.openstreetmap.org/?mlat={novedad.latitud}&mlon={novedad.longitud}"
        f"#map=17/{novedad.latitud}/{novedad.longitud}"
        if tiene_gps
        else ""
    )

    huella = f"novedad:{novedad.id}"
    titulo = f"Novedad {novedad.get_severidad_display()}: {novedad.titulo}"
    mensaje = (
        f"[{novedad.categoria}] {novedad.descripcion} — "
        f"Instalación: {novedad.instalacion.nombre}. Guardia: {guardia_nombre}."
    )

    aviso, creado = _crear_aviso_deduplicado(
        empresa=empresa,
        tipo=AvisoSistema.Tipo.NOVEDAD_GRAVE,
        nivel=nivel,
        titulo=titulo,
        mensaje=mensaje,
        huella_deduplicacion=huella,
        metadatos={
            "novedad_id": str(novedad.id),
            "instalacion_id": str(novedad.instalacion_id),
            "turno_id": str(novedad.turno_id),
            "guardia_id": str(novedad.guardia_id),
            "severidad": novedad.severidad,
            "categoria": novedad.categoria,
            "url_evidencia": url_evidencia,
            "latitud": str(novedad.latitud) if novedad.latitud is not None else None,
            "longitud": str(novedad.longitud) if novedad.longitud is not None else None,
            "url_mapa": url_mapa,
        },
    )

    correo_enviado = False
    if creado or not aviso.enviado_correo:
        destinatarios = _obtener_correos_supervision_y_admins(empresa)
        if destinatarios:
            etiqueta_sev = novedad.get_severidad_display()
            correo_enviado = _enviar_correo_html(
                asunto=(
                    f"[CentriQ] Novedad {etiqueta_sev}: {novedad.titulo} "
                    f"({novedad.instalacion.nombre})"
                ),
                plantilla_html="correos/alerta_novedad.html",
                contexto={
                    "empresa_nombre": str(empresa),
                    "instalacion_nombre": novedad.instalacion.nombre,
                    "instalacion_codigo": novedad.instalacion.codigo,
                    "titulo_novedad": novedad.titulo,
                    "descripcion_novedad": novedad.descripcion,
                    "categoria": novedad.categoria,
                    "severidad_etiqueta": etiqueta_sev,
                    "es_critica": es_critica,
                    "guardia_nombre": guardia_nombre,
                    "registrado_en_dispositivo": _formatear_fecha_hora_local(
                        novedad.registrado_en_dispositivo
                    ),
                    "sincronizado_en_servidor": _formatear_fecha_hora_local(
                        novedad.sincronizado_en_servidor
                    ),
                    "tiene_gps": tiene_gps,
                    "latitud": str(novedad.latitud) if novedad.latitud is not None else "",
                    "longitud": str(novedad.longitud) if novedad.longitud is not None else "",
                    "url_mapa": url_mapa,
                    "url_evidencia": url_evidencia,
                    "url_panel": _construir_url_absoluta("/panel/"),
                },
                destinatarios=destinatarios,
            )
            if correo_enviado:
                _marcar_correo_enviado(aviso, timezone.now())

    return {
        "encontrada": True,
        "aviso_creado": creado,
        "correo_enviado": correo_enviado,
        "aviso_id": str(aviso.id),
    }


def procesar_vencimiento_contratos(hoy: date | None = None) -> dict[str, int]:
    """Evalúa contratos SaaS activos/por vencer, notifica a los 30/15/5 días y marca vencidos."""
    fecha_actual = hoy or timezone.localdate()
    ahora = timezone.now()

    contratos = list(
        ContratoEmpresa.objects.select_related("empresa", "plan")
        .filter(
            empresa__activa=True,
            estado__in=[
                ContratoEmpresa.Estado.ACTIVO,
                ContratoEmpresa.Estado.POR_VENCER,
            ],
        )
        .order_by("fecha_vencimiento")
    )

    correos_superadmins = _obtener_correos_superadministradores()

    contratos_evaluados = len(contratos)
    contratos_marcados_por_vencer = 0
    contratos_marcados_vencidos = 0
    avisos_creados = 0
    correos_enviados = 0

    for contrato in contratos:
        empresa = contrato.empresa
        dias_restantes = (contrato.fecha_vencimiento - fecha_actual).days

        if fecha_actual > contrato.fecha_vencimiento:
            if contrato.bloqueo_automatico and contrato.estado != ContratoEmpresa.Estado.VENCIDO:
                estado_anterior = contrato.estado
                contrato.estado = ContratoEmpresa.Estado.VENCIDO
                contrato.save(update_fields=["estado", "actualizado_en"])
                contratos_marcados_vencidos += 1
                registrar_auditoria(
                    accion="CONTRATO_VENCIDO_AUTOMATICO",
                    entidad="ContratoEmpresa",
                    entidad_id=str(contrato.id),
                    empresa=empresa,
                    usuario=None,
                    resultado=AuditoriaAccion.Resultado.EXITOSO,
                    detalle={
                        "estado_anterior": estado_anterior,
                        "estado_nuevo": ContratoEmpresa.Estado.VENCIDO,
                        "fecha_vencimiento": contrato.fecha_vencimiento.isoformat(),
                    },
                )

            huella = f"contrato-vencido:{contrato.id}:{contrato.fecha_vencimiento.isoformat()}"
            titulo = f"Contrato vencido: {empresa} ({contrato.plan.nombre})"
            mensaje = (
                f"El contrato del plan '{contrato.plan.nombre}' de la empresa '{empresa}' "
                f"venció el {contrato.fecha_vencimiento:%d/%m/%Y}. "
                "La operación ha sido bloqueada hasta regularizar la suscripción."
            )
            aviso, creado = _crear_aviso_deduplicado(
                empresa=empresa,
                tipo=AvisoSistema.Tipo.CONTRATO_VENCIDO,
                nivel=AvisoSistema.Nivel.CRITICO,
                titulo=titulo,
                mensaje=mensaje,
                huella_deduplicacion=huella,
                metadatos={
                    "contrato_id": str(contrato.id),
                    "plan_codigo": contrato.plan.codigo,
                    "fecha_vencimiento": contrato.fecha_vencimiento.isoformat(),
                    "dias_restantes": dias_restantes,
                },
            )
            if not creado:
                continue

            avisos_creados += 1
            destinatarios = _normalizar_correos(
                correos_superadmins + _obtener_correos_admins_empresa(empresa)
            )
            if destinatarios:
                enviado = _enviar_correo_html(
                    asunto=f"[CentriQ] Contrato vencido — {empresa}",
                    plantilla_html="correos/alerta_vencimiento_contrato.html",
                    contexto={
                        "empresa_nombre": str(empresa),
                        "empresa_rut": empresa.rut_identificador,
                        "plan_nombre": contrato.plan.nombre,
                        "plan_codigo": contrato.plan.codigo,
                        "fecha_inicio": contrato.fecha_inicio.strftime("%d/%m/%Y"),
                        "fecha_vencimiento": contrato.fecha_vencimiento.strftime("%d/%m/%Y"),
                        "estado_contrato": contrato.get_estado_display(),
                        "dias_restantes": 0,
                        "contrato_vencido": True,
                        "url_panel": _construir_url_absoluta("/superadmin/"),
                    },
                    destinatarios=destinatarios,
                )
                if enviado:
                    _marcar_correo_enviado(aviso, ahora)
                    correos_enviados += 1
            continue

        if dias_restantes not in DIAS_ALERTA_VENCIMIENTO:
            continue

        if (
            contrato.estado == ContratoEmpresa.Estado.ACTIVO
            and dias_restantes <= contrato.dias_aviso_previo
        ):
            contrato.estado = ContratoEmpresa.Estado.POR_VENCER
            contrato.save(update_fields=["estado", "actualizado_en"])
            contratos_marcados_por_vencer += 1

        nivel = (
            AvisoSistema.Nivel.CRITICO
            if dias_restantes <= 5
            else AvisoSistema.Nivel.ADVERTENCIA
        )
        huella = f"contrato-por-vencer:{contrato.id}:{dias_restantes}"
        titulo = f"Contrato por vencer en {dias_restantes} días: {empresa}"
        mensaje = (
            f"El contrato del plan '{contrato.plan.nombre}' de la empresa '{empresa}' "
            f"vence en {dias_restantes} días ({contrato.fecha_vencimiento:%d/%m/%Y})."
        )
        aviso, creado = _crear_aviso_deduplicado(
            empresa=empresa,
            tipo=AvisoSistema.Tipo.CONTRATO_POR_VENCER,
            nivel=nivel,
            titulo=titulo,
            mensaje=mensaje,
            huella_deduplicacion=huella,
            metadatos={
                "contrato_id": str(contrato.id),
                "plan_codigo": contrato.plan.codigo,
                "fecha_vencimiento": contrato.fecha_vencimiento.isoformat(),
                "dias_restantes": dias_restantes,
            },
        )
        if not creado:
            continue

        avisos_creados += 1
        destinatarios = _normalizar_correos(
            correos_superadmins + _obtener_correos_admins_empresa(empresa)
        )
        if destinatarios:
            enviado = _enviar_correo_html(
                asunto=f"[CentriQ] Contrato vence en {dias_restantes} días — {empresa}",
                plantilla_html="correos/alerta_vencimiento_contrato.html",
                contexto={
                    "empresa_nombre": str(empresa),
                    "empresa_rut": empresa.rut_identificador,
                    "plan_nombre": contrato.plan.nombre,
                    "plan_codigo": contrato.plan.codigo,
                    "fecha_inicio": contrato.fecha_inicio.strftime("%d/%m/%Y"),
                    "fecha_vencimiento": contrato.fecha_vencimiento.strftime("%d/%m/%Y"),
                    "estado_contrato": contrato.get_estado_display(),
                    "dias_restantes": dias_restantes,
                    "contrato_vencido": False,
                    "url_panel": _construir_url_absoluta("/superadmin/"),
                },
                destinatarios=destinatarios,
            )
            if enviado:
                _marcar_correo_enviado(aviso, ahora)
                correos_enviados += 1

    return {
        "contratos_evaluados": contratos_evaluados,
        "contratos_actualizados": contratos_marcados_por_vencer + contratos_marcados_vencidos,
        "contratos_por_vencer": contratos_marcados_por_vencer,
        "contratos_vencidos": contratos_marcados_vencidos,
        "avisos_creados": avisos_creados,
        "correos_enviados": correos_enviados,
    }
