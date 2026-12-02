/**
 * CentriQ — Utilidades de Alertas, Confirmaciones HTMX y Visor de Evidencias
 * Integra SweetAlert2 con eventos HTMX sin usar alertas nativas del navegador.
 */
(function () {
  "use strict";

  const COLORES_CENTRIQ = {
    primario: "#0D9488",
    ok: "#10B981",
    alerta: "#F59E0B",
    critico: "#EF4444",
    cancelar: "#64748B",
  };

  function tieneSwal() {
    return typeof window.Swal !== "undefined";
  }

  /**
   * Muestra una notificación tipo Toast en la esquina superior derecha.
   */
  function mostrarToast(opciones) {
    const config =
      typeof opciones === "string"
        ? { titulo: opciones, icono: "success" }
        : opciones || {};

    const icono = config.icono || config.icon || "success";
    const titulo = config.titulo || config.title || "Operación completada";
    const texto = config.texto || config.text || "";

    if (!tieneSwal()) {
      console.info("[CentriQ]", titulo, texto);
      return;
    }

    const Toast = window.Swal.mixin({
      toast: true,
      position: "top-end",
      showConfirmButton: false,
      timer: config.duracion || 3500,
      timerProgressBar: true,
      didOpen: (toast) => {
        toast.addEventListener("mouseenter", window.Swal.stopTimer);
        toast.addEventListener("mouseleave", window.Swal.resumeTimer);
      },
    });

    Toast.fire({
      icon: icono,
      title: titulo,
      text: texto || undefined,
    });
  }

  /**
   * Abre un diálogo de confirmación SweetAlert2 para acciones críticas
   * (ej. suspender o reactivar un contrato SaaS).
   */
  async function confirmarAccionCritica(opciones) {
    const config = opciones || {};
    const titulo = config.titulo || "¿Confirmar acción crítica?";
    const texto = config.texto || "Esta acción tendrá efecto inmediato en el sistema.";
    const icono = config.icono || "warning";
    const textoConfirmar = config.textoConfirmar || "Confirmar";
    const textoCancelar = config.textoCancelar || "Cancelar";
    const esPeligro = config.tipo === "peligro" || config.esPeligro === true;

    if (!tieneSwal()) {
      return window.confirm(`${titulo}\n\n${texto}`);
    }

    const resultado = await window.Swal.fire({
      title: titulo,
      text: texto,
      icon: icono,
      showCancelButton: true,
      confirmButtonText: textoConfirmar,
      cancelButtonText: textoCancelar,
      confirmButtonColor: esPeligro ? COLORES_CENTRIQ.critico : COLORES_CENTRIQ.primario,
      cancelButtonColor: COLORES_CENTRIQ.cancelar,
      reverseButtons: true,
      focusCancel: esPeligro,
    });

    return Boolean(resultado.isConfirmed);
  }

  /**
   * Visor modal de evidencia fotográfica (rondas o novedades) con SweetAlert2.
   */
  function mostrarEvidenciaFotografica(urlImagen, titulo, detalle) {
    if (!urlImagen) return;

    if (!tieneSwal()) {
      window.open(urlImagen, "_blank", "noopener,noreferrer");
      return;
    }

    window.Swal.fire({
      title: titulo || "Evidencia fotográfica",
      text: detalle || "",
      imageUrl: urlImagen,
      imageAlt: titulo || "Fotografía de evidencia operativa",
      confirmButtonText: "Cerrar",
      confirmButtonColor: COLORES_CENTRIQ.primario,
      width: "min(92vw, 680px)",
    });
  }

  /**
   * Intercepta el evento `htmx:confirm` para reemplazar el confirm nativo
   * por un diálogo estilizado de SweetAlert2.
   */
  document.addEventListener("htmx:confirm", function (evento) {
    const elemento = evento.target;
    if (!elemento) return;

    const tieneConfirmacionPersonalizada =
      elemento.hasAttribute("data-confirmar-titulo") ||
      elemento.hasAttribute("hx-confirm");

    if (!tieneConfirmacionPersonalizada) {
      return;
    }

    evento.preventDefault();

    const titulo =
      elemento.getAttribute("data-confirmar-titulo") || "Confirmar operación";
    const texto =
      elemento.getAttribute("data-confirmar-texto") ||
      (evento.detail && evento.detail.question) ||
      "¿Deseas continuar con esta acción?";
    const textoConfirmar =
      elemento.getAttribute("data-confirmar-boton") || "Sí, confirmar";
    const tipo = elemento.getAttribute("data-confirmar-tipo") || "primario";
    const icono =
      elemento.getAttribute("data-confirmar-icono") ||
      (tipo === "peligro" ? "warning" : "question");

    confirmarAccionCritica({
      titulo: titulo,
      texto: texto,
      textoConfirmar: textoConfirmar,
      tipo: tipo,
      icono: icono,
    }).then(function (confirmado) {
      if (confirmado && evento.detail && typeof evento.detail.issueRequest === "function") {
        evento.detail.issueRequest(true);
      }
    });
  });

  /**
   * Escucha eventos personalizados disparados desde el backend vía header `HX-Trigger`:
   *   HX-Trigger: {"centriq:toast": {"icono": "success", "titulo": "Contrato actualizado"}}
   */
  document.addEventListener("centriq:toast", function (evento) {
    mostrarToast(evento.detail || {});
  });

  /**
   * Notifica automáticamente si una solicitud HTMX de escritura finalizó bien
   * (si el elemento define `data-toast-exito`) o si ocurrió un error HTTP.
   */
  document.addEventListener("htmx:afterRequest", function (evento) {
    const detalle = evento.detail || {};
    const elemento = detalle.elt;
    if (!elemento) return;

    if (detalle.successful) {
      const mensajeExito = elemento.getAttribute("data-toast-exito");
      if (mensajeExito) {
        mostrarToast({ icono: "success", titulo: mensajeExito });
      }
    }
  });

  document.addEventListener("htmx:responseError", function (evento) {
    const detalle = evento.detail || {};
    const xhr = detalle.xhr;
    let mensaje = "No se pudo completar la solicitud. Intenta nuevamente.";

    if (xhr) {
      if (xhr.status === 403) {
        mensaje = "No tienes permisos o el contrato de la empresa está bloqueado.";
      } else if (xhr.status === 404) {
        mensaje = "El recurso solicitado no existe o no pertenece a tu empresa.";
      } else if (xhr.status >= 500) {
        mensaje = "Ocurrió un error interno en el servidor de CentriQ.";
      }
    }

    mostrarToast({
      icono: "error",
      titulo: "Error en la operación",
      texto: mensaje,
      duracion: 5000,
    });
  });

  /**
   * Delegación de clics para botones/miniaturas de evidencia fotográfica y menú móvil.
   */
  document.addEventListener("click", function (evento) {
    const disparadorFoto = evento.target.closest("[data-evidencia-url]");
    if (disparadorFoto) {
      evento.preventDefault();
      mostrarEvidenciaFotografica(
        disparadorFoto.getAttribute("data-evidencia-url"),
        disparadorFoto.getAttribute("data-evidencia-titulo"),
        disparadorFoto.getAttribute("data-evidencia-detalle")
      );
      return;
    }

    const botonMenu = evento.target.closest("[data-toggle-sidebar]");
    if (botonMenu) {
      document.body.classList.toggle("sidebar-abierto");
      return;
    }

    if (evento.target.closest("[data-cerrar-sidebar]")) {
      document.body.classList.remove("sidebar-abierto");
    }
  });

  /**
   * Confirmación elegante con SweetAlert2 al cerrar sesión desde los paneles web
   * (con degradación segura a window.confirm si SweetAlert2 no está disponible).
   */
  document.addEventListener("submit", function (evento) {
    const formulario = evento.target;
    if (!formulario || !formulario.classList || !formulario.classList.contains("form-cerrar-sesion")) {
      return;
    }

    if (formulario.dataset.confirmado === "true") {
      return;
    }

    evento.preventDefault();

    confirmarAccionCritica({
      titulo: "¿Cerrar sesión?",
      texto: "Tu sesión en CentriQ se cerrará de forma segura.",
      textoConfirmar: "Sí, cerrar sesión",
      textoCancelar: "Cancelar",
      tipo: "peligro",
      icono: "question",
    }).then(function (confirmado) {
      if (confirmado) {
        formulario.dataset.confirmado = "true";
        formulario.submit();
      }
    });
  });

  /**
   * Procesa mensajes Django precargados en `data-mensajes-django` al iniciar.
   */
  document.addEventListener("DOMContentLoaded", function () {
    const contenedorMensajes = document.getElementById("centriq-mensajes-iniciales");
    if (!contenedorMensajes) return;

    const nodos = contenedorMensajes.querySelectorAll("[data-mensaje-texto]");
    nodos.forEach(function (nodo) {
      const nivel = (nodo.getAttribute("data-mensaje-nivel") || "info").toLowerCase();
      let icono = "info";
      if (nivel.includes("success")) icono = "success";
      else if (nivel.includes("error")) icono = "error";
      else if (nivel.includes("warning")) icono = "warning";

      mostrarToast({
        icono: icono,
        titulo: nodo.getAttribute("data-mensaje-texto"),
      });
    });
  });

  window.CentriQAlertas = {
    mostrarToast: mostrarToast,
    confirmarAccionCritica: confirmarAccionCritica,
    mostrarEvidenciaFotografica: mostrarEvidenciaFotografica,
  };
})();
