// Business Suite: the few behaviours the layout needs. Pages work without it.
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
  // Close the user menu and other dropdowns when clicking elsewhere.
  document.addEventListener("click", (event) => {
    document.querySelectorAll("details.user-menu[open], details.dropdown[open]").forEach((menu) => {
      if (!menu.contains(event.target)) menu.removeAttribute("open");
    });
  });
})();
