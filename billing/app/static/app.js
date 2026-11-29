(function () {
  "use strict";

  // Copiar al portapapeles.
  document.addEventListener("click", async function (event) {
    const button = event.target.closest("[data-copy]");
    if (!button) return;
    event.preventDefault();
    const selector = button.getAttribute("data-copy");
    let value = button.getAttribute("data-copy-value") || "";
    if (!value && selector) {
      const target = document.querySelector(selector);
      if (target) value = target.value || target.textContent || "";
    }
    if (!value) return;
    try {
      await navigator.clipboard.writeText(value.trim());
    } catch (_error) {
      const input = document.querySelector(selector);
      if (input && input.select) {
        input.select();
        document.execCommand("copy");
      }
    }
    const original = button.textContent;
    button.textContent = "Copiado";
    button.classList.add("copied");
    window.setTimeout(function () {
      button.textContent = original;
      button.classList.remove("copied");
    }, 1800);
  });

  // Editor de líneas de factura.
  const addItem = document.getElementById("add-item");
  const itemsBody = document.getElementById("items-body");
  const itemTemplate = document.getElementById("item-template");
  const invoiceCalc = document.querySelector("[data-invoice-calc]");
  const taxInput = document.getElementById("tax_rate");

  function parseCalcNumber(value) {
    let raw = String(value || "").trim().replace(/USD/gi, "").replace(/\$/g, "").replace(/\s/g, "");
    if (raw.includes(",") && raw.includes(".")) {
      raw = raw.replace(/\./g, "").replace(",", ".");
    } else if (raw.includes(",")) {
      raw = raw.replace(",", ".");
    }
    const number = Number(raw);
    return Number.isFinite(number) && number > 0 ? number : 0;
  }

  function formatUsd(cents) {
    return "USD " + (cents / 100).toLocaleString("en-US", {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    });
  }

  function updateInvoiceTotals() {
    if (!invoiceCalc || !itemsBody) return;
    let subtotalCents = 0;
    itemsBody.querySelectorAll("tr").forEach(function (row) {
      const priceInput = row.querySelector('input[name^="item_price_"]');
      const quantityInput = row.querySelector('input[name^="item_quantity_"]');
      const unitCents = Math.round(parseCalcNumber(priceInput && priceInput.value) * 100);
      const quantity = parseCalcNumber(quantityInput && quantityInput.value) || 1;
      subtotalCents += Math.round(unitCents * quantity);
    });
    const taxRate = Math.min(100, Math.max(0, parseCalcNumber(taxInput && taxInput.value)));
    const taxCents = Math.round(subtotalCents * taxRate / 100);
    const totalCents = subtotalCents + taxCents;
    const subtotalEl = document.getElementById("calc-subtotal");
    const taxEl = document.getElementById("calc-tax");
    const rateEl = document.getElementById("calc-tax-rate");
    const totalEl = document.getElementById("calc-total");
    if (subtotalEl) subtotalEl.textContent = formatUsd(subtotalCents);
    if (taxEl) taxEl.textContent = formatUsd(taxCents);
    if (rateEl) rateEl.textContent = taxRate.toFixed(2);
    if (totalEl) totalEl.textContent = formatUsd(totalCents);
  }

  function refreshRemoveButtons() {
    if (!itemsBody) return;
    const rows = itemsBody.querySelectorAll("tr");
    rows.forEach(function (row) {
      const button = row.querySelector(".item-remove");
      if (button) button.disabled = rows.length <= 1;
    });
  }

  if (addItem && itemsBody && itemTemplate) {
    addItem.addEventListener("click", function () {
      const index = Number(itemsBody.getAttribute("data-next-index") || itemsBody.children.length);
      if (itemsBody.children.length >= 50) return;
      const html = itemTemplate.innerHTML.replace(/__INDEX__/g, String(index));
      const wrapper = document.createElement("tbody");
      wrapper.innerHTML = html.trim();
      const row = wrapper.firstElementChild;
      if (row) {
        itemsBody.appendChild(row);
        itemsBody.setAttribute("data-next-index", String(index + 1));
        const firstInput = row.querySelector("input");
        if (firstInput) firstInput.focus();
      }
      refreshRemoveButtons();
      updateInvoiceTotals();
    });

    itemsBody.addEventListener("click", function (event) {
      const button = event.target.closest(".item-remove");
      if (!button) return;
      event.preventDefault();
      if (itemsBody.children.length <= 1) return;
      button.closest("tr").remove();
      refreshRemoveButtons();
      updateInvoiceTotals();
    });

    itemsBody.addEventListener("input", updateInvoiceTotals);
    itemsBody.addEventListener("change", updateInvoiceTotals);
    if (taxInput) taxInput.addEventListener("input", updateInvoiceTotals);
    refreshRemoveButtons();
    updateInvoiceTotals();
  }

  // Confirmación para acciones destructivas.
  document.querySelectorAll("form[data-confirm]").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      if (!window.confirm(form.getAttribute("data-confirm"))) {
        event.preventDefault();
      }
    });
  });

  // Polling del estado de la factura pública.
  const statusRoot = document.querySelector("[data-status-url]");
  if (statusRoot) {
    const statusUrl = statusRoot.getAttribute("data-status-url");
    let attempts = 0;
    const timer = window.setInterval(async function () {
      attempts += 1;
      if (attempts > 80) {
        window.clearInterval(timer);
        return;
      }
      try {
        const response = await fetch(statusUrl, {
          headers: { Accept: "application/json" },
          cache: "no-store",
        });
        if (!response.ok) return;
        const data = await response.json();
        const badge = document.querySelector("[data-status-badge]");
        if (badge && data.status !== badge.getAttribute("data-status")) {
          window.location.reload();
          return;
        }
        const remaining = document.querySelector("[data-remaining]");
        if (remaining && typeof data.remaining_cents === "number") {
          remaining.textContent = (data.remaining_cents / 100).toLocaleString("en-US", {
            style: "currency",
            currency: "USD",
          });
        }
      } catch (_error) {
        // Silencioso: el polling es una mejora, no debe romper la página.
      }
    }, 15000);
  }

  // Selector de tema: marca la tarjeta activa y aplica el cambio al elegir.
  const themeForm = document.querySelector("[data-theme-form]");
  if (themeForm) {
    const options = Array.from(themeForm.querySelectorAll(".theme-option"));
    function syncThemeSelection() {
      options.forEach(function (option) {
        const input = option.querySelector('input[name="theme"]');
        option.classList.toggle("is-selected", Boolean(input && input.checked));
      });
    }
    options.forEach(function (option) {
      const input = option.querySelector('input[name="theme"]');
      if (!input) return;
      input.addEventListener("change", function () {
        syncThemeSelection();
        if (typeof themeForm.requestSubmit === "function") {
          themeForm.requestSubmit();
        } else {
          themeForm.submit();
        }
      });
    });
    syncThemeSelection();
  }

  // Menú lateral móvil.
  const sidebar = document.getElementById("mobile-sidebar");
  const sidebarOverlay = document.querySelector("[data-sidebar-overlay]");
  const sidebarToggle = document.querySelector("[data-sidebar-toggle]");
  const sidebarClose = document.querySelector("[data-sidebar-close]");

  function setSidebar(open) {
    if (!sidebar || !sidebarToggle) return;
    sidebar.classList.toggle("is-open", open);
    if (sidebarOverlay) sidebarOverlay.classList.toggle("is-open", open);
    sidebar.setAttribute("aria-hidden", String(!open));
    sidebarToggle.setAttribute("aria-expanded", String(open));
    document.body.classList.toggle("sidebar-open", open);
    if (open && sidebarClose) {
      sidebarClose.focus();
    } else {
      sidebarToggle.focus();
    }
  }

  if (sidebar && sidebarToggle) {
    sidebarToggle.addEventListener("click", function () {
      setSidebar(!sidebar.classList.contains("is-open"));
    });
    if (sidebarClose) {
      sidebarClose.addEventListener("click", function () {
        setSidebar(false);
      });
    }
    if (sidebarOverlay) {
      sidebarOverlay.addEventListener("click", function () {
        setSidebar(false);
      });
    }
    sidebar.querySelectorAll("a").forEach(function (link) {
      link.addEventListener("click", function () {
        setSidebar(false);
      });
    });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && sidebar.classList.contains("is-open")) {
        setSidebar(false);
      }
    });
    window.addEventListener("resize", function () {
      if (window.innerWidth > 820 && sidebar.classList.contains("is-open")) {
        setSidebar(false);
      }
    });
  }
})();
