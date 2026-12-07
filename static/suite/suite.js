// Orvel: the few behaviours the layout needs. Pages work without it.
(() => {
  const shell = document.querySelector("[data-shell]");
  const toggle = document.querySelector("[data-menu-toggle]");
  if (shell && toggle) {
    const setOpen = (open) => {
      shell.classList.toggle("nav-open", open);
      toggle.setAttribute("aria-expanded", open ? "true" : "false");
    };
    toggle.addEventListener("click", () => setOpen(!shell.classList.contains("nav-open")));
    shell.addEventListener("click", (event) => {
      // A click on the dimmed page (outside the sidebar) closes the menu.
      if (shell.classList.contains("nav-open") && !event.target.closest(".sidebar, [data-menu-toggle]")) setOpen(false);
    });
    document.addEventListener("keydown", (event) => { if (event.key === "Escape") setOpen(false); });
  }
  // Theme: Auto (the computer's setting), Light or Dark, kept in this browser.
  // The <head> of base.html applies it before the page draws.
  const themeChoice = document.querySelector("[data-theme-choice]");
  const themeKey = "orvel-theme";
  const applyTheme = (value) => {
    if (value === "light" || value === "dark") document.documentElement.dataset.theme = value;
    else delete document.documentElement.dataset.theme;
    if (themeChoice) themeChoice.querySelectorAll("[data-theme-value]").forEach((button) => {
      button.setAttribute("aria-pressed", button.dataset.themeValue === (value || "system") ? "true" : "false");
    });
  };
  let savedTheme = null;
  try { savedTheme = localStorage.getItem(themeKey); } catch (e) { /* storage blocked: Auto */ }
  if (themeChoice) {
    themeChoice.hidden = false;
    applyTheme(savedTheme);
    themeChoice.addEventListener("click", (event) => {
      const button = event.target.closest("[data-theme-value]");
      if (!button) return;
      const value = button.dataset.themeValue;
      try {
        if (value === "system") localStorage.removeItem(themeKey);
        else localStorage.setItem(themeKey, value);
      } catch (e) { /* not kept, still applied */ }
      applyTheme(value);
    });
  }
  // Print on paper colours whatever the theme.
  let themeBeforePrint;
  window.addEventListener("beforeprint", () => {
    themeBeforePrint = document.documentElement.dataset.theme;
    document.documentElement.dataset.theme = "light";
  });
  window.addEventListener("afterprint", () => {
    if (themeBeforePrint) document.documentElement.dataset.theme = themeBeforePrint;
    else delete document.documentElement.dataset.theme;
  });
  // Running timers: show how long they have been going.
  const since = document.querySelectorAll("[data-since]");
  const tick = () => since.forEach((el) => {
    const minutes = Math.max(0, Math.floor((Date.now() - Date.parse(el.dataset.since)) / 60000));
    el.textContent = minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} h ${String(minutes % 60).padStart(2, "0")} min`;
  });
  if (since.length) { tick(); setInterval(tick, 30000); }
  // Cloud backup form: show the fields for the kind of storage chosen.
  document.querySelectorAll("[data-cloud-form]").forEach((form) => {
    const show = () => {
      const kind = (form.querySelector("input[name=kind]:checked") || {}).value;
      form.querySelectorAll("[data-for]").forEach((part) => { part.hidden = part.dataset.for !== kind; });
    };
    form.addEventListener("change", show);
    show();
  });
  // Close the user menu and other dropdowns when clicking elsewhere.
  document.addEventListener("click", (event) => {
    document.querySelectorAll("details.user-menu[open], details.dropdown[open]").forEach((menu) => {
      if (!menu.contains(event.target)) menu.removeAttribute("open");
    });
  });
  // Copy a number shown once (data-copy: the id of what to copy), and print the page.
  document.querySelectorAll("[data-copy]").forEach((button) => {
    button.addEventListener("click", () => {
      const source = document.getElementById(button.dataset.copy);
      if (!source || !navigator.clipboard) return;
      navigator.clipboard.writeText(source.textContent.trim()).then(() => {
        const label = button.textContent;
        button.textContent = button.dataset.copied || "Copied";
        setTimeout(() => { button.textContent = label; }, 2000);
      });
    });
  });
  document.querySelectorAll("[data-print]").forEach((button) => {
    button.addEventListener("click", () => window.print());
  });
  // Read-only (Orvel account not checked for 14 days): an HTMX save is refused
  // without touching the page, so say why instead of doing nothing.
  document.addEventListener("htmx:responseError", (event) => {
    const xhr = event.detail.xhr;
    if (xhr && xhr.status === 409 && xhr.getResponseHeader("HX-Trigger") === "orvel-read-only") {
      window.alert(xhr.responseText.trim());
    }
  });
})();
