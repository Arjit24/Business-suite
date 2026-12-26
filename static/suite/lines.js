// The line editor on quotes, orders, invoices, credit notes and bills: finding
// products and adding lines. Without it the page still works: type a SKU or a
// name, press Add line for more rows, and Recalculate for the totals.
(() => {
  const form = document.querySelector("[data-lines]");
  if (!form) return;
  const body = form.querySelector("[data-lines-body]");
  const blank = form.querySelector("[data-line-template]");
  const count = form.querySelector("[name=lines-TOTAL_FORMS]");
  const changed = () => form.dispatchEvent(new CustomEvent("lines-changed"));

  // --- adding lines ---
  const addLine = () => {
    const row = document.createElement("tbody");
    row.innerHTML = blank.innerHTML.replaceAll("__prefix__", count.value);
    count.value = Number(count.value) + 1;
    const line = row.firstElementChild;
    body.append(line);
    const first = line.querySelector("input:not([type=hidden])");
    if (first) first.focus();
  };
  const addButton = form.querySelector("[data-add-line]");
  if (addButton) {
    addButton.type = "button";
    addButton.addEventListener("click", addLine);
  }

  // --- finding products ---
  const list = document.createElement("ul");
  list.className = "combo-list";
  list.id = "product-options";
  list.setAttribute("role", "listbox");
  list.hidden = true;
  form.append(list);
  let field = null; // the search box the list belongs to
  let shown = [];
  let active = -1;
  let asked = 0; // only the newest search may fill the list
  let timer = null;

  const close = () => {
    clearTimeout(timer);
    asked += 1;
    list.hidden = true;
    if (field) {
      field.setAttribute("aria-expanded", "false");
      field.removeAttribute("aria-activedescendant");
    }
  };
  const place = () => {
    const box = field.getBoundingClientRect();
    list.style.minWidth = `${Math.max(box.width, 280)}px`;
    list.style.left = `${Math.max(8, Math.min(box.left, window.innerWidth - list.offsetWidth - 8))}px`;
    const below = window.innerHeight - box.bottom;
    list.style.top = below < list.offsetHeight + 12 && box.top > below
      ? `${box.top - list.offsetHeight - 4}px`
      : `${box.bottom + 4}px`;
  };
  const mark = (index) => {
    active = index;
    [...list.children].forEach((item, i) => item.setAttribute("aria-selected", i === active ? "true" : "false"));
    const item = list.children[active];
    if (item && item.id) {
      field.setAttribute("aria-activedescendant", item.id);
      item.scrollIntoView({ block: "nearest" });
    }
  };
  const show = () => {
    list.replaceChildren(...shown.map((product, i) => {
      const item = document.createElement("li");
      item.id = `product-option-${i}`;
      item.setAttribute("role", "option");
      const name = document.createElement("span");
      name.textContent = product.label;
      const facts = document.createElement("small");
      facts.textContent = [product.price, product.on_hand && `${product.on_hand} in stock`].filter(Boolean).join(" · ");
      item.append(name, facts);
      return item;
    }));
    if (!shown.length) {
      const none = document.createElement("li");
      none.className = "muted";
      none.textContent = "No product matches";
      list.append(none);
    }
    list.hidden = false;
    field.setAttribute("aria-expanded", "true");
    place();
    mark(shown.length && field.value.trim() ? 0 : -1);
  };
  const search = async () => {
    clearTimeout(timer);
    const mine = ++asked;
    const url = `${form.dataset.productsUrl}&q=${encodeURIComponent(field.value.trim())}`;
    try {
      const answer = await fetch(url, { headers: { Accept: "application/json" } });
      if (!answer.ok || mine !== asked) return false;
      shown = (await answer.json()).products;
    } catch (e) { return false; } // offline from the server: what's typed still counts
    if (mine !== asked) return false;
    show();
    return true;
  };
  // Fill a box, unless the person typed something of their own in it.
  const fill = (input, value) => {
    if (!input || (input.value && input.value !== input.dataset.filled)) return;
    input.value = value;
    input.dataset.filled = value;
  };
  const choose = (product) => {
    const row = field.closest("tr");
    field.value = product.label;
    row.querySelector("[data-product-id]").value = product.id;
    fill(row.querySelector("[name$=-description]"), product.name);
    fill(row.querySelector("[name$=-unit_price]"), product.price);
    fill(row.querySelector("[name$=-quantity]"), "1");
    close();
    changed();
    const quantity = row.querySelector("[name$=-quantity]");
    if (quantity) { quantity.focus(); quantity.select(); }
  };

  const isSearch = (el) => el instanceof HTMLElement && el.matches("[data-product-search]");
  const take = (input) => {
    field = input;
    field.setAttribute("role", "combobox");
    field.setAttribute("aria-autocomplete", "list");
    field.setAttribute("aria-controls", list.id);
  };
  form.addEventListener("focusin", (event) => {
    if (isSearch(event.target)) take(event.target);
    else if (!list.contains(event.target)) close();
  });
  form.addEventListener("input", (event) => {
    if (!isSearch(event.target)) return;
    take(event.target);
    field.closest("tr").querySelector("[data-product-id]").value = "";
    clearTimeout(timer);
    if (!field.value.trim()) { close(); return; }
    timer = setTimeout(search, 180);
  });
  form.addEventListener("click", (event) => {
    if (isSearch(event.target) && !event.target.value && list.hidden) { take(event.target); search(); }
  });
  form.addEventListener("keydown", async (event) => {
    if (isSearch(event.target)) {
      if (event.key === "Escape") { close(); return; }
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        if (list.hidden) { await search(); return; }
        const step = event.key === "ArrowDown" ? 1 : -1;
        if (shown.length) mark((active + step + shown.length) % shown.length);
        return;
      }
      if (event.key === "Enter") {
        event.preventDefault();
        if (!field.value.trim()) return;
        // A scanner types faster than the list opens: look it up first.
        const waiting = !field.closest("tr").querySelector("[data-product-id]").value;
        if (waiting && (await search()) && shown.length) choose(shown[Math.max(active, 0)]);
        return;
      }
    } else if (event.key === "Enter" && event.target.closest("[data-lines-body]") && event.target.matches("input")) {
      // Enter in a line goes to the next one instead of saving the document.
      event.preventDefault();
      const next = event.target.closest("tr").nextElementSibling;
      if (next) { const first = next.querySelector("input:not([type=hidden])"); if (first) first.focus(); }
      else addLine();
    }
  });
  // mousedown, not click: the search box would lose focus first and close the list.
  list.addEventListener("mousedown", (event) => {
    event.preventDefault();
    const index = [...list.children].indexOf(event.target.closest("li"));
    if (shown[index]) choose(shown[index]);
  });
  document.addEventListener("pointerdown", (event) => {
    if (!list.hidden && !list.contains(event.target) && event.target !== field) close();
  });
  // The list floats over the page: keep it by its box, or close it once that's gone.
  const follow = () => {
    if (list.hidden) return;
    const box = field.getBoundingClientRect();
    if (box.bottom < 0 || box.top > window.innerHeight) close();
    else place();
  };
  window.addEventListener("resize", follow);
  window.addEventListener("scroll", (event) => { if (event.target !== list) follow(); }, true);
})();
