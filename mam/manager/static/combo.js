// Searchable, resettable dropdowns. Every <select> (single choice) on every page becomes one,
// also when HTMX or a script adds it later. The native <select> stays in the page (hidden), so
// form posts, HTMX triggers, Alpine x-model and scripts that read or set `.value` keep working.
// Opt out with data-no-combo. Reset goes to data-default, else to the empty option, else to the
// option that was selected when the page was drawn.
(function () {
  const fold = (s) => (s || "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();
  let openCombo = null;

  function enhance(select) {
    if (select.multiple || select.dataset.noCombo !== undefined || select._combo) return;
    const initial = select.value;
    const emptyOpt = Array.from(select.options).find((o) => o.value === "");
    const defaultValue = () =>
      select.dataset.default !== undefined ? select.dataset.default : emptyOpt ? "" : initial;

    const wrap = document.createElement("div");
    wrap.className = "mam-combo" + (/\bw-auto\b/.test(select.className) ? " w-auto" : "");
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = select.className.replace(/\bw-auto\b/, "") + " mam-combo-btn";
    btn.setAttribute("role", "combobox");
    btn.setAttribute("aria-haspopup", "listbox");
    btn.setAttribute("aria-expanded", "false");
    btn.setAttribute("aria-label", select.getAttribute("aria-label") || (select.labels?.[0]?.textContent || "").trim() || "Choose");
    const text = document.createElement("span");
    text.className = "mam-combo-text";
    btn.appendChild(text);
    const reset = document.createElement("button");
    reset.type = "button";
    reset.className = "mam-combo-reset";
    reset.setAttribute("aria-label", "Reset");
    reset.title = "Reset";
    reset.innerHTML = '<i class="fa-solid fa-xmark"></i>';
    wrap.append(btn, reset);
    select.classList.add("mam-combo-native");
    select.tabIndex = -1;
    select.parentNode.insertBefore(wrap, select);
    wrap.appendChild(select);

    function label() {
      const o = select.options[select.selectedIndex];
      text.textContent = o ? o.textContent.trim() : "";
      text.classList.toggle("is-placeholder", !!o && o.disabled);
      reset.hidden = select.disabled || select.value === defaultValue();
      btn.disabled = select.disabled;
      btn.classList.toggle("is-invalid", select.classList.contains("is-invalid"));
    }

    function commit(value) {
      if (select.value === value) return;
      select.value = value;
      label();
      select.dispatchEvent(new Event("input", { bubbles: true }));
      select.dispatchEvent(new Event("change", { bubbles: true }));
    }

    // Scripts and Alpine set select.value directly: keep the visible text in step.
    const proto = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value");
    Object.defineProperty(select, "value", {
      configurable: true,
      get() { return proto.get.call(select); },
      set(v) { proto.set.call(select, v); label(); },
    });
    new MutationObserver(label).observe(select, { childList: true, subtree: true, attributes: true, characterData: true });
    select.addEventListener("change", label);
    select.addEventListener("focus", () => btn.focus());
    select.form?.addEventListener("reset", () => setTimeout(label));

    // ---- the open list
    let panel = null, items = [], active = -1;
    function close(focus) {
      if (!panel) return;
      panel.remove();
      panel = null;
      btn.setAttribute("aria-expanded", "false");
      openCombo = null;
      if (focus) btn.focus();
    }
    function place() {
      const r = btn.getBoundingClientRect();
      const below = window.innerHeight - r.bottom;
      panel.style.minWidth = r.width + "px";
      panel.style.left = Math.max(4, Math.min(r.left, window.innerWidth - panel.offsetWidth - 4)) + "px";
      const h = Math.min(panel.offsetHeight, 360);
      if (below < h + 8 && r.top > below) { panel.style.top = ""; panel.style.bottom = window.innerHeight - r.top + 2 + "px"; }
      else { panel.style.bottom = ""; panel.style.top = r.bottom + 2 + "px"; }
    }
    function setActive(i, scroll) {
      items.forEach((it, n) => it.el.classList.toggle("active", n === i));
      active = i;
      if (scroll && items[i]) items[i].el.scrollIntoView({ block: "nearest" });
    }
    function open() {
      if (panel || select.disabled) return;
      openCombo?.close();
      panel = document.createElement("div");
      panel.className = "mam-combo-panel";
      const search = document.createElement("input");
      search.type = "search";
      search.className = "form-control form-control-sm mam-combo-search";
      search.placeholder = "Search…";
      search.setAttribute("aria-label", "Search");
      search.autocomplete = "off";
      const list = document.createElement("div");
      list.className = "mam-combo-list";
      list.setAttribute("role", "listbox");
      panel.append(search, list);
      document.body.appendChild(panel);
      btn.setAttribute("aria-expanded", "true");
      openCombo = { close, el: wrap };
      // Build the entries once; filtering only hides them.
      items = [];
      const add = (parent, o) => {
        const el = document.createElement("div");
        el.className = "mam-combo-item" + (o.value === select.value ? " selected" : "");
        el.setAttribute("role", "option");
        el.textContent = o.textContent.trim();
        if (o.title) el.title = o.title;
        el.addEventListener("mousedown", (e) => e.preventDefault());
        el.addEventListener("click", () => { close(true); commit(o.value); });
        parent.appendChild(el);
        items.push({ el, o, key: fold(o.textContent), group: parent.dataset.group || "" });
      };
      Array.from(select.children).forEach((c) => {
        if (c.tagName === "OPTGROUP") {
          const head = document.createElement("div");
          head.className = "mam-combo-group";
          head.textContent = c.label;
          list.appendChild(head);
          const box = document.createElement("div");
          box.dataset.group = c.label;
          list.appendChild(box);
          Array.from(c.children).forEach((o) => !o.disabled && add(box, o));
        } else if (c.tagName === "OPTION" && !c.disabled) add(list, c);
      });
      const none = document.createElement("div");
      none.className = "mam-combo-none";
      none.textContent = "No match";
      none.hidden = true;
      list.appendChild(none);
      const filter = () => {
        const q = fold(search.value.trim());
        let shown = 0;
        items.forEach((it) => { const ok = !q || it.key.includes(q); it.el.hidden = !ok; if (ok) shown++; });
        list.querySelectorAll(".mam-combo-group").forEach((h) => {
          const box = h.nextElementSibling;
          h.hidden = box.querySelectorAll(".mam-combo-item:not([hidden])").length === 0;
        });
        none.hidden = shown > 0;
        const vis = items.filter((it) => !it.el.hidden);
        setActive(vis.length ? items.indexOf(vis[0]) : -1, true);
      };
      search.addEventListener("input", filter);
      search.addEventListener("keydown", (e) => {
        const vis = items.filter((it) => !it.el.hidden);
        const pos = vis.indexOf(items[active]);
        if (e.key === "ArrowDown") { e.preventDefault(); if (vis.length) setActive(items.indexOf(vis[Math.min(pos + 1, vis.length - 1)]), true); }
        else if (e.key === "ArrowUp") { e.preventDefault(); if (vis.length) setActive(items.indexOf(vis[Math.max(pos - 1, 0)]), true); }
        else if (e.key === "Enter") { e.preventDefault(); const it = items[active]; if (it) { close(true); commit(it.o.value); } }
        else if (e.key === "Escape" || e.key === "Tab") { e.preventDefault(); close(true); }
      });
      place();
      const cur = items.findIndex((it) => it.o.value === select.value);
      setActive(cur >= 0 ? cur : items.length ? 0 : -1, true);
      place();
      search.focus();
    }
    btn.addEventListener("click", () => (panel ? close(true) : open()));
    btn.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown" || e.key === "ArrowUp" || e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); }
    });
    reset.addEventListener("click", () => {
      const d = defaultValue();
      commit(d);
      select.dispatchEvent(new CustomEvent("combo-reset", { bubbles: true }));
      btn.focus();
    });
    select._combo = { close, label };
    label();
  }

  function scan(root) {
    if (root.nodeType !== 1) return;
    if (root.tagName === "SELECT") enhance(root);
    root.querySelectorAll?.("select").forEach(enhance);
  }
  document.addEventListener("mousedown", (e) => {
    if (openCombo && !openCombo.el.contains(e.target) && !e.target.closest(".mam-combo-panel")) openCombo.close();
  });
  window.addEventListener("resize", () => openCombo?.close());
  window.addEventListener("scroll", (e) => { if (openCombo && !e.target.closest?.(".mam-combo-list")) openCombo.close(); }, true);
  new MutationObserver((muts) => muts.forEach((m) => m.addedNodes.forEach(scan))).observe(document.documentElement, { childList: true, subtree: true });
  scan(document.documentElement);
})();
