/**
 * CentriQ — Lógica interactiva del Panel de Gestión de Empresa
 * Gestiona pestañas, modales nativos (<dialog>), alta en lote de puntos QR,
 * prellenado automático de PIN de 4 dígitos desde el RUT para Guardias,
 * y vinculación/gestión de Dispositivos por Instalación (HTMX + SweetAlert2).
 */
(function () {
  "use strict";

  const COLOR_PRIMARIO = "#0D9488";

  function escaparHtml(valor) {
    return String(valor == null ? "" : valor)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function extraerCuatroDigitosRut(rutTexto) {
    return String(rutTexto || "").replace(/\D/g, "").slice(0, 4);
  }

  function sanitizarPinCuatroDigitos(valor) {
    return String(valor || "").replace(/\D/g, "").slice(0, 4);
  }

  function copiarAlPortapapeles(texto) {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      return navigator.clipboard.writeText(texto).catch(function () {
        return copiarConTextarea(texto);
      });
    }
    return copiarConTextarea(texto);
  }

  function copiarConTextarea(texto) {
    return new Promise(function (resolve, reject) {
      try {
        const area = document.createElement("textarea");
        area.value = texto;
        area.setAttribute("readonly", "");
        area.style.position = "fixed";
        area.style.opacity = "0";
        document.body.appendChild(area);
        area.select();
        const ok = document.execCommand("copy");
        document.body.removeChild(area);
        if (ok) resolve();
        else reject(new Error("No se pudo copiar al portapapeles."));
      } catch (err) {
        reject(err);
      }
    });
  }

  function formatearFechaHora(isoTexto) {
    if (!isoTexto) return "";
    const fecha = new Date(isoTexto);
    if (Number.isNaN(fecha.getTime())) return String(isoTexto);
    try {
      return new Intl.DateTimeFormat("es-CL", {
        day: "2-digit",
        month: "2-digit",
        year: "numeric",
        hour: "2-digit",
        minute: "2-digit",
      }).format(fecha);
    } catch (_err) {
      return fecha.toLocaleString();
    }
  }

  function construirEnlaceAbsoluto(enlace) {
    const limpio = String(enlace || "").trim();
    if (!limpio) return "";
    if (/^https?:\/\//i.test(limpio)) return limpio;
    try {
      return new URL(limpio, window.location.origin).href;
    } catch (_err) {
      return window.location.origin + (limpio.startsWith("/") ? limpio : "/" + limpio);
    }
  }

  // -------------------------------------------------------------------------
  // Pestañas y Modales
  // -------------------------------------------------------------------------
  function activarTab(panelId) {
    const botones = document.querySelectorAll("[data-tab-target]");
    botones.forEach(function (btn) {
      const objetivo = btn.getAttribute("data-tab-target");
      const activo = objetivo === panelId;
      btn.classList.toggle("activo", activo);
      btn.setAttribute("aria-selected", activo ? "true" : "false");
      const panel = document.getElementById(objetivo);
      if (panel) {
        panel.hidden = !activo;
      }
    });
  }

  function abrirModalEdicion(modalId, formId, urlPost) {
    const modal = document.getElementById(modalId);
    const form = document.getElementById(formId);
    if (!modal || !form) return;
    form.setAttribute("hx-post", urlPost);
    if (window.htmx) {
      window.htmx.process(form);
    }
    if (typeof modal.showModal === "function") {
      modal.showModal();
    }
  }

  // -------------------------------------------------------------------------
  // Lógica de Personal: Rol GUARDIA/SUPERVISOR, Contraseña Opcional y PIN RUT
  // -------------------------------------------------------------------------
  const crearRolSelect = document.getElementById("personal-rol");
  const crearRutInput = document.getElementById("personal-rut");
  const crearPinInput = document.getElementById("personal-pin-ronda");
  const crearPinGrupo = document.getElementById("grupo-crear-pin-ronda");
  const crearNotaGuardia = document.getElementById("nota-crear-guardia");
  const crearPasswordInput = document.getElementById("personal-password");
  const crearPasswordLabel = document.getElementById("label-personal-password");

  const editarRolSelect = document.getElementById("editar-personal-rol");
  const editarRutInput = document.getElementById("editar-personal-rut");
  const editarPinInput = document.getElementById("editar-personal-pin-ronda");
  const editarPinGrupo = document.getElementById("grupo-editar-pin-ronda");
  const editarNotaGuardia = document.getElementById("nota-editar-guardia");
  const editarPasswordLabel = document.getElementById("label-editar-personal-password");

  function sincronizarCamposCrearPersonal() {
    if (!crearRolSelect) return;
    const esGuardia = crearRolSelect.value === "GUARDIA";

    if (crearPinGrupo) {
      crearPinGrupo.hidden = !esGuardia;
    }
    if (crearNotaGuardia) {
      crearNotaGuardia.hidden = !esGuardia;
    }
    if (crearPinInput) {
      crearPinInput.disabled = !esGuardia;
      crearPinInput.required = esGuardia;
      if (esGuardia && crearPinInput.dataset.editadoManual !== "true" && crearRutInput) {
        const sugerido = extraerCuatroDigitosRut(crearRutInput.value);
        if (sugerido) {
          crearPinInput.value = sugerido;
        }
      }
    }
    if (crearPasswordInput) {
      crearPasswordInput.required = !esGuardia;
      crearPasswordInput.placeholder = esGuardia
        ? "Opcional (accede con PIN en terreno)"
        : "••••••••••";
    }
    if (crearPasswordLabel) {
      crearPasswordLabel.textContent = esGuardia
        ? "Contraseña web (opcional para Guardias)"
        : "Contraseña (mín. 10 caracteres) *";
    }
  }

  function sincronizarCamposEditarPersonal() {
    if (!editarRolSelect) return;
    const esGuardia = editarRolSelect.value === "GUARDIA";

    if (editarPinGrupo) {
      editarPinGrupo.hidden = !esGuardia;
    }
    if (editarNotaGuardia) {
      editarNotaGuardia.hidden = !esGuardia;
    }
    if (editarPinInput) {
      editarPinInput.disabled = !esGuardia;
      editarPinInput.required = esGuardia;
      if (
        esGuardia &&
        !editarPinInput.value.trim() &&
        editarPinInput.dataset.editadoManual !== "true" &&
        editarRutInput
      ) {
        const sugerido = extraerCuatroDigitosRut(editarRutInput.value);
        if (sugerido) {
          editarPinInput.value = sugerido;
        }
      }
    }
    if (editarPasswordLabel) {
      editarPasswordLabel.textContent = esGuardia
        ? "Nueva contraseña web (opcional para Guardias)"
        : "Nueva contraseña (opcional, mín. 10)";
    }
  }

  if (crearRolSelect) {
    crearRolSelect.addEventListener("change", sincronizarCamposCrearPersonal);
    sincronizarCamposCrearPersonal();
  }

  if (crearRutInput && crearPinInput) {
    crearRutInput.addEventListener("input", function () {
      if (!crearRolSelect || crearRolSelect.value !== "GUARDIA") return;
      if (crearPinInput.dataset.editadoManual === "true") return;
      crearPinInput.value = extraerCuatroDigitosRut(crearRutInput.value);
    });

    crearPinInput.addEventListener("input", function () {
      const limpio = sanitizarPinCuatroDigitos(crearPinInput.value);
      if (crearPinInput.value !== limpio) {
        crearPinInput.value = limpio;
      }
      crearPinInput.dataset.editadoManual = limpio.length > 0 ? "true" : "false";
    });
  }

  if (editarRolSelect) {
    editarRolSelect.addEventListener("change", sincronizarCamposEditarPersonal);
  }

  if (editarPinInput) {
    editarPinInput.addEventListener("input", function () {
      const limpio = sanitizarPinCuatroDigitos(editarPinInput.value);
      if (editarPinInput.value !== limpio) {
        editarPinInput.value = limpio;
      }
      editarPinInput.dataset.editadoManual = limpio.length > 0 ? "true" : "false";
    });
  }

  if (editarRutInput && editarPinInput) {
    editarRutInput.addEventListener("input", function () {
      if (!editarRolSelect || editarRolSelect.value !== "GUARDIA") return;
      if (editarPinInput.dataset.editadoManual === "true") return;
      if (editarPinInput.value.trim().length > 0) return;
      editarPinInput.value = extraerCuatroDigitosRut(editarRutInput.value);
    });
  }

  // -------------------------------------------------------------------------
  // Alta múltiple de Puntos de Control QR en #modal-crear-punto
  // -------------------------------------------------------------------------
  const listaPuntosLote = document.getElementById("lista-puntos-lote");
  const btnAgregarFilaPunto = document.getElementById("btn-agregar-fila-punto");
  const btnGuardarPuntosLote = document.getElementById("btn-guardar-puntos-lote");
  const formCrearPuntosLote = document.getElementById("form-crear-puntos-lote");
  const inputPuntosLoteJson = document.getElementById("input-puntos-lote-json");

  function reenumerarFilasPuntos() {
    if (!listaPuntosLote) return;
    const filas = listaPuntosLote.querySelectorAll("[data-fila-punto]");
    filas.forEach(function (fila, idx) {
      const num = fila.querySelector("[data-numero-fila]");
      if (num) num.textContent = String(idx + 1);
      const btnQuitar = fila.querySelector("[data-quitar-fila-punto]");
      if (btnQuitar) btnQuitar.hidden = filas.length <= 1;
    });
    if (btnGuardarPuntosLote) {
      btnGuardarPuntosLote.textContent =
        filas.length > 1 ? "Crear " + filas.length + " puntos QR" : "Crear 1 punto QR";
    }
  }

  function reiniciarFilasPuntos() {
    if (!listaPuntosLote) return;
    const filas = listaPuntosLote.querySelectorAll("[data-fila-punto]");
    for (let i = filas.length - 1; i >= 1; i--) {
      filas[i].remove();
    }
    const primera = listaPuntosLote.querySelector("[data-fila-punto]");
    if (primera) {
      const ordenInput = primera.querySelector('[data-campo="orden_secuencial"]');
      if (ordenInput) ordenInput.value = "1";
    }
    reenumerarFilasPuntos();
  }

  if (btnAgregarFilaPunto && listaPuntosLote) {
    btnAgregarFilaPunto.addEventListener("click", function () {
      const filas = listaPuntosLote.querySelectorAll("[data-fila-punto]");
      const plantillaFila = filas[0];
      if (!plantillaFila) return;
      const siguienteNumero = filas.length + 1;
      const nuevaFila = plantillaFila.cloneNode(true);
      nuevaFila.querySelectorAll("input").forEach(function (inp) {
        if (inp.type === "checkbox") {
          inp.checked = false;
        } else if (inp.getAttribute("data-campo") === "orden_secuencial") {
          inp.value = String(siguienteNumero);
        } else {
          inp.value = "";
          if (inp.getAttribute("data-campo") === "codigo_interno") {
            inp.placeholder = "Ej. QR-" + String(siguienteNumero).padStart(2, "0");
          }
        }
      });
      listaPuntosLote.appendChild(nuevaFila);
      reenumerarFilasPuntos();
      const primerCampo = nuevaFila.querySelector('[data-campo="codigo_interno"]');
      if (primerCampo) primerCampo.focus();
    });
  }

  if (formCrearPuntosLote && listaPuntosLote && inputPuntosLoteJson) {
    formCrearPuntosLote.addEventListener("htmx:configRequest", function (evento) {
      const filas = listaPuntosLote.querySelectorAll("[data-fila-punto]");
      const lote = [];
      filas.forEach(function (fila, idx) {
        const leer = function (campo) {
          const el = fila.querySelector('[data-campo="' + campo + '"]');
          if (!el) return "";
          return el.type === "checkbox" ? el.checked : el.value.trim();
        };
        lote.push({
          codigo_interno: leer("codigo_interno"),
          nombre: leer("nombre"),
          orden_secuencial: leer("orden_secuencial") || String(idx + 1),
          ubicacion_detalle: leer("ubicacion_detalle"),
          latitud: leer("latitud"),
          longitud: leer("longitud"),
          requiere_foto: Boolean(leer("requiere_foto")),
        });
      });
      const serializado = JSON.stringify(lote);
      inputPuntosLoteJson.value = serializado;
      if (evento.detail && evento.detail.parameters) {
        evento.detail.parameters.puntos_lote_json = serializado;
      }
    });
  }

  // -------------------------------------------------------------------------
  // Modal SweetAlert2 de Vinculación de Dispositivo (HX-Trigger)
  // -------------------------------------------------------------------------
  function mostrarModalVinculacionDispositivo(datos) {
    const codigo = String(datos.codigo_vinculacion || "").trim();
    const enlaceRelativo = String(datos.enlace_vinculacion || "").trim();
    const enlaceCompleto = construirEnlaceAbsoluto(enlaceRelativo);
    const instalacionNombre = String(datos.instalacion_nombre || "").trim();
    const nombreDispositivo = String(datos.nombre_dispositivo || "").trim();
    const expiraTexto = formatearFechaHora(datos.expira_en);

    if (typeof window.Swal === "undefined") {
      window.alert(
        "Código de vinculación: " +
          codigo +
          "\nEnlace: " +
          enlaceCompleto +
          "\nVigencia: 24 horas (uso único)."
      );
      return;
    }

    const detalleMeta = [
      instalacionNombre ? "Instalación: <strong>" + escaparHtml(instalacionNombre) + "</strong>" : "",
      nombreDispositivo ? "Dispositivo: <strong>" + escaparHtml(nombreDispositivo) + "</strong>" : "",
    ]
      .filter(Boolean)
      .join(" · ");

    const vigenciaDetalle = expiraTexto
      ? "Vigencia: 24 horas (uso único) · Expira el " + escaparHtml(expiraTexto)
      : "Vigencia: 24 horas · Uso único";

    const htmlModal =
      '<div class="modal-vinculacion">' +
      (detalleMeta ? '<p class="modal-vinculacion__meta">' + detalleMeta + "</p>" : "") +
      '<div class="modal-vinculacion__caja-codigo">' +
      '<span class="modal-vinculacion__etiqueta">Código de vinculación</span>' +
      '<div class="modal-vinculacion__codigo" id="swal-codigo-vinculacion">' +
      escaparHtml(codigo) +
      "</div>" +
      "</div>" +
      '<div class="modal-vinculacion__enlace-wrap">' +
      '<span class="modal-vinculacion__etiqueta">Enlace directo para abrir en el teléfono</span>' +
      '<div class="modal-vinculacion__enlace" id="swal-enlace-vinculacion">' +
      escaparHtml(enlaceCompleto) +
      "</div>" +
      "</div>" +
      '<div class="modal-vinculacion__acciones">' +
      '<button type="button" id="btn-copiar-codigo-vinc" class="btn btn-primario">Copiar código</button>' +
      '<button type="button" id="btn-copiar-enlace-vinc" class="btn btn-secundario">Copiar enlace</button>' +
      "</div>" +
      '<div class="modal-vinculacion__vigencia">' +
      "<span>&#9200;</span><span>" +
      vigenciaDetalle +
      "</span>" +
      "</div>" +
      "</div>";

    window.Swal.fire({
      icon: "success",
      title: "Código de vinculación generado",
      html: htmlModal,
      confirmButtonText: "Listo",
      confirmButtonColor: COLOR_PRIMARIO,
      width: "min(94vw, 540px)",
      didOpen: function (popup) {
        const btnCopiarCodigo = popup.querySelector("#btn-copiar-codigo-vinc");
        const btnCopiarEnlace = popup.querySelector("#btn-copiar-enlace-vinc");

        if (btnCopiarCodigo) {
          btnCopiarCodigo.addEventListener("click", function () {
            copiarAlPortapapeles(codigo).then(function () {
              const textoOriginal = btnCopiarCodigo.textContent;
              btnCopiarCodigo.textContent = "✓ Código copiado";
              window.setTimeout(function () {
                btnCopiarCodigo.textContent = textoOriginal;
              }, 2000);
            });
          });
        }

        if (btnCopiarEnlace) {
          btnCopiarEnlace.addEventListener("click", function () {
            copiarAlPortapapeles(enlaceCompleto).then(function () {
              const textoOriginal = btnCopiarEnlace.textContent;
              btnCopiarEnlace.textContent = "✓ Enlace copiado";
              window.setTimeout(function () {
                btnCopiarEnlace.textContent = textoOriginal;
              }, 2000);
            });
          });
        }
      },
    });
  }

  document.addEventListener("centriq:dispositivo_vinculacion", function (evento) {
    mostrarModalVinculacionDispositivo((evento && evento.detail) || {});
  });

  // -------------------------------------------------------------------------
  // Delegación global de clics del panel de gestión
  // -------------------------------------------------------------------------
  document.addEventListener("click", function (evento) {
    const copiarBtn = evento.target.closest("[data-copiar-texto]");
    if (copiarBtn) {
      const texto = copiarBtn.getAttribute("data-copiar-texto") || "";
      const feedback = copiarBtn.getAttribute("data-copiar-feedback") || "✓ Copiado";
      if (texto) {
        copiarAlPortapapeles(texto).then(function () {
          const textoOriginal = copiarBtn.textContent;
          copiarBtn.textContent = feedback;
          window.setTimeout(function () {
            copiarBtn.textContent = textoOriginal;
          }, 2000);
        });
      }
      return;
    }

    const quitarFilaBtn = evento.target.closest("[data-quitar-fila-punto]");
    if (quitarFilaBtn && listaPuntosLote) {
      const filaQuitar = quitarFilaBtn.closest("[data-fila-punto]");
      if (filaQuitar && listaPuntosLote.querySelectorAll("[data-fila-punto]").length > 1) {
        filaQuitar.remove();
        reenumerarFilasPuntos();
      }
      return;
    }

    const tabBtn = evento.target.closest("[data-tab-target]");
    if (tabBtn) {
      activarTab(tabBtn.getAttribute("data-tab-target"));
      return;
    }

    const gestionarDispBtn = evento.target.closest("[data-gestionar-dispositivos]");
    if (gestionarDispBtn) {
      const instId = gestionarDispBtn.getAttribute("data-instalacion-id") || "";
      activarTab("panel-tab-dispositivos");

      const selectCrearDisp = document.getElementById("dispositivo-instalacion");
      if (selectCrearDisp && instId) {
        selectCrearDisp.value = instId;
      }

      const selectFiltroDisp = document.getElementById("filtro-dispositivo-instalacion");
      if (selectFiltroDisp && instId) {
        selectFiltroDisp.value = instId;
        if (window.htmx) {
          window.htmx.trigger(selectFiltroDisp, "change");
        }
      }

      const inputNombreDisp = document.getElementById("dispositivo-nombre");
      if (inputNombreDisp) {
        inputNombreDisp.focus();
      }
      return;
    }

    const abrirModalBtn = evento.target.closest("[data-abrir-modal]");
    if (abrirModalBtn) {
      const modalId = abrirModalBtn.getAttribute("data-abrir-modal");
      const modalAbrir = document.getElementById(modalId);
      if (modalId === "modal-crear-personal" && crearPinInput) {
        crearPinInput.dataset.editadoManual = "false";
        sincronizarCamposCrearPersonal();
      }
      if (modalAbrir && typeof modalAbrir.showModal === "function") {
        modalAbrir.showModal();
      }
      return;
    }

    const editarInstBtn = evento.target.closest("[data-editar-instalacion]");
    if (editarInstBtn) {
      const instId = editarInstBtn.getAttribute("data-id") || "";
      document.getElementById("editar-inst-codigo").value = editarInstBtn.getAttribute("data-codigo") || "";
      document.getElementById("editar-inst-nombre").value = editarInstBtn.getAttribute("data-nombre") || "";
      document.getElementById("editar-inst-direccion").value = editarInstBtn.getAttribute("data-direccion") || "";
      document.getElementById("editar-inst-lat").value = editarInstBtn.getAttribute("data-latitud") || "";
      document.getElementById("editar-inst-lng").value = editarInstBtn.getAttribute("data-longitud") || "";
      document.getElementById("editar-inst-radio").value = editarInstBtn.getAttribute("data-radio") || "150";
      document.getElementById("editar-inst-tolerancia").value = editarInstBtn.getAttribute("data-tolerancia") || "15";
      document.getElementById("editar-inst-frecuencia").value = editarInstBtn.getAttribute("data-frecuencia") || "60";
      document.getElementById("editar-inst-sin-desde").value = editarInstBtn.getAttribute("data-sin-rondas-desde") || "";
      document.getElementById("editar-inst-sin-hasta").value = editarInstBtn.getAttribute("data-sin-rondas-hasta") || "";
      document.getElementById("editar-inst-activa").checked = editarInstBtn.getAttribute("data-activa") === "true";
      abrirModalEdicion(
        "modal-editar-instalacion",
        "form-editar-instalacion",
        "/panel/gestion/instalaciones/" + instId + "/editar/"
      );
      return;
    }

    const editarPuntoBtn = evento.target.closest("[data-editar-punto]");
    if (editarPuntoBtn) {
      const ptoId = editarPuntoBtn.getAttribute("data-id") || "";
      document.getElementById("editar-punto-instalacion").value = editarPuntoBtn.getAttribute("data-instalacion-id") || "";
      document.getElementById("editar-punto-codigo").value = editarPuntoBtn.getAttribute("data-codigo") || "";
      document.getElementById("editar-punto-nombre").value = editarPuntoBtn.getAttribute("data-nombre") || "";
      document.getElementById("editar-punto-ubicacion").value = editarPuntoBtn.getAttribute("data-ubicacion") || "";
      document.getElementById("editar-punto-orden").value = editarPuntoBtn.getAttribute("data-orden") || "1";
      document.getElementById("editar-punto-lat").value = editarPuntoBtn.getAttribute("data-latitud") || "";
      document.getElementById("editar-punto-lng").value = editarPuntoBtn.getAttribute("data-longitud") || "";
      document.getElementById("editar-punto-foto").checked = editarPuntoBtn.getAttribute("data-requiere-foto") === "true";
      document.getElementById("editar-punto-activo").checked = editarPuntoBtn.getAttribute("data-activo") === "true";
      abrirModalEdicion(
        "modal-editar-punto",
        "form-editar-punto",
        "/panel/gestion/puntos/" + ptoId + "/editar/"
      );
      return;
    }

    const editarPersBtn = evento.target.closest("[data-editar-personal]");
    if (editarPersBtn) {
      const usrId = editarPersBtn.getAttribute("data-id") || "";
      document.getElementById("editar-personal-username").value = editarPersBtn.getAttribute("data-username") || "";
      document.getElementById("editar-personal-first-name").value = editarPersBtn.getAttribute("data-first-name") || "";
      document.getElementById("editar-personal-last-name").value = editarPersBtn.getAttribute("data-last-name") || "";
      document.getElementById("editar-personal-rol").value = editarPersBtn.getAttribute("data-rol") || "GUARDIA";
      document.getElementById("editar-personal-rut").value = editarPersBtn.getAttribute("data-rut") || "";
      document.getElementById("editar-personal-telefono").value = editarPersBtn.getAttribute("data-telefono") || "";
      document.getElementById("editar-personal-email").value = editarPersBtn.getAttribute("data-email") || "";
      document.getElementById("editar-personal-password").value = "";
      document.getElementById("editar-personal-activo").checked = editarPersBtn.getAttribute("data-activo") === "true";

      if (editarPinInput) {
        const pinActual = sanitizarPinCuatroDigitos(editarPersBtn.getAttribute("data-pin-ronda") || "");
        editarPinInput.value = pinActual;
        editarPinInput.dataset.editadoManual = pinActual.length > 0 ? "true" : "false";
      }
      sincronizarCamposEditarPersonal();

      const rawIds = (editarPersBtn.getAttribute("data-instalaciones-ids") || "").split(",").filter(Boolean);
      const idsSet = new Set(rawIds);
      document
        .querySelectorAll("#contenedor-check-instalaciones-editar input[name='instalaciones_ids']")
        .forEach(function (cb) {
          cb.checked = idsSet.has(cb.value);
        });
      abrirModalEdicion(
        "modal-editar-personal",
        "form-editar-personal",
        "/panel/gestion/personal/" + usrId + "/editar/"
      );
      return;
    }

    const editarTurnoBtn = evento.target.closest("[data-editar-turno]");
    if (editarTurnoBtn) {
      const turId = editarTurnoBtn.getAttribute("data-id") || "";
      document.getElementById("editar-turno-instalacion").value = editarTurnoBtn.getAttribute("data-instalacion-id") || "";
      document.getElementById("editar-turno-guardia").value = editarTurnoBtn.getAttribute("data-guardia-id") || "";
      document.getElementById("editar-turno-inicio").value = editarTurnoBtn.getAttribute("data-inicio") || "";
      document.getElementById("editar-turno-fin").value = editarTurnoBtn.getAttribute("data-fin") || "";
      document.getElementById("editar-turno-intervalo").value = editarTurnoBtn.getAttribute("data-intervalo") || "60";
      document.getElementById("editar-turno-tolerancia").value = editarTurnoBtn.getAttribute("data-tolerancia") || "15";
      document.getElementById("editar-turno-estado").value = editarTurnoBtn.getAttribute("data-estado") || "PROGRAMADO";
      abrirModalEdicion(
        "modal-editar-turno",
        "form-editar-turno",
        "/panel/gestion/turnos/" + turId + "/editar/"
      );
      return;
    }

    const cerrarModalBtn = evento.target.closest("[data-cerrar-modal]");
    if (cerrarModalBtn) {
      const modalCerrar = document.getElementById(cerrarModalBtn.getAttribute("data-cerrar-modal"));
      if (modalCerrar && typeof modalCerrar.close === "function") {
        modalCerrar.close();
      }
      return;
    }

    if (evento.target.matches("dialog.modal-centriq")) {
      evento.target.close();
    }
  });

  // -------------------------------------------------------------------------
  // Cierre y reseteo de formularios solo cuando la respuesta HTMX es exitosa
  // -------------------------------------------------------------------------
  document.addEventListener("htmx:afterRequest", function (evento) {
    if (!evento.detail || !evento.detail.successful) return;
    const elemento = evento.detail.elt || evento.target;
    if (!elemento || elemento.tagName !== "FORM") return;

    if (elemento.id === "form-crear-dispositivo") {
      const nombreInput = document.getElementById("dispositivo-nombre");
      if (nombreInput) nombreInput.value = "";
      return;
    }

    const modal = elemento.closest("dialog.modal-centriq");
    if (modal && typeof modal.close === "function") {
      elemento.reset();
      if (elemento.id === "form-crear-puntos-lote") {
        reiniciarFilasPuntos();
      }
      if (elemento.id === "form-crear-personal" && crearPinInput) {
        crearPinInput.dataset.editadoManual = "false";
        sincronizarCamposCrearPersonal();
      }
      modal.close();
    }
  });
})();
