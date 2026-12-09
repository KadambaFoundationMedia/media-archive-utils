// Theme switch (remembered per browser).
document.getElementById("theme-toggle")?.addEventListener("click", () => {
  const root = document.documentElement;
  const next = root.getAttribute("data-bs-theme") === "dark" ? "light" : "dark";
  root.setAttribute("data-bs-theme", next);
  try { localStorage.setItem("mam-theme", next); } catch (e) {}
});

// Select all rows on the current page.
document.addEventListener("change", (event) => {
  if (event.target.id === "select-page") {
    document.querySelectorAll(".row-select").forEach((box) => { box.checked = event.target.checked; });
  }
});

// Drag and drop upload.
const zone = document.getElementById("dropzone");
if (zone) {
  const input = document.getElementById("upload-input");
  ["dragenter", "dragover"].forEach((t) => zone.addEventListener(t, (e) => { e.preventDefault(); zone.classList.add("dragover"); }));
  ["dragleave", "drop"].forEach((t) => zone.addEventListener(t, (e) => { e.preventDefault(); zone.classList.remove("dragover"); }));
  zone.addEventListener("drop", (e) => {
    input.files = e.dataTransfer.files;
    if (input.files.length) zone.submit();
  });
}

// Per-filter clear buttons: reset one filter to its default and reload the list.
function syncClearButtons() {
  document.querySelectorAll(".clear-filter").forEach((btn) => {
    const field = document.getElementById(btn.dataset.target);
    if (!field) return;
    let isDefault = field.value === btn.dataset.default;
    if (btn.dataset.target === "sort") {
      isDefault = isDefault && !document.getElementById("desc")?.checked;
    }
    btn.disabled = isDefault;  // always visible; dimmed when there is nothing to clear
  });
}
document.addEventListener("click", (event) => {
  const btn = event.target.closest(".clear-filter");
  if (!btn) return;
  const field = document.getElementById(btn.dataset.target);
  field.value = btn.dataset.default;
  if (btn.dataset.target === "sort") {
    const desc = document.getElementById("desc");
    if (desc) desc.checked = false;
  }
  field.dispatchEvent(new Event("change", { bubbles: true }));
  syncClearButtons();
});
// Resetting the Sort dropdown also returns to ascending.
document.addEventListener("combo-reset", (event) => {
  if (event.target.id === "sort") {
    const desc = document.getElementById("desc");
    if (desc?.checked) { desc.checked = false; desc.dispatchEvent(new Event("change", { bubbles: true })); }
  }
});
document.getElementById("filters")?.addEventListener("input", syncClearButtons);
document.getElementById("filters")?.addEventListener("change", syncClearButtons);

// Edit form (file and review pages): keep the filename and the table fields in step.
// Only values come back from the server and are filled into the existing fields, so the
// form and its buttons are never replaced while you click. Save waits for a running sync.
const editForm = document.getElementById("edit-form");
if (editForm) {
  let pending = null;

  function fill(values) {
    for (const [name, value] of Object.entries(values)) {
      if (name === "languages" || name === "baserow_row_id" || name === "notes") continue;
      const el = editForm.elements.namedItem(name);
      if (!el || el instanceof RadioNodeList) continue;
      if (el.tagName === "SELECT" && value && ![...el.options].some((o) => o.value === value)) {
        el.add(new Option(`${value} (not in Baserow)`, value), 1);
      }
      if (el.value !== (value ?? "")) el.value = value ?? "";
    }
  }

  function show(id, items) {
    const list = document.getElementById(id);
    list.replaceChildren(...items.map((text) => Object.assign(document.createElement("li"), { textContent: text })));
  }

  async function sync(changed) {
    const data = new FormData(editForm);
    data.set("changed", changed);
    const response = await fetch(editForm.dataset.sync, { method: "POST", body: data });
    if (!response.ok) return;
    const out = await response.json();
    fill(out.values);
    show("edit-problems", out.problems);
    show("edit-hints", out.hints);
    const warning = document.getElementById("place-warning");
    if (warning) {
      warning.textContent = out.place_warning || "";
      warning.hidden = !out.place_warning;
      document.getElementById("place")?.classList.toggle("is-invalid", Boolean(out.place_warning));
    }
    const countryWarning = document.getElementById("country-warning");
    if (countryWarning) {
      countryWarning.textContent = out.country_warning || "";
      countryWarning.hidden = !out.country_warning;
    }
    editForm.querySelectorAll(".edit-save").forEach((b) => { b.disabled = out.problems.length > 0; });
  }

  // Picking an existing Baserow row fills every field the row has; the filename follows.
  function useRow(radio) {
    let row;
    try { row = JSON.parse(radio.dataset.row); } catch { return; }
    const set = (name, value) => {
      const el = editForm.elements.namedItem(name);
      if (!el || !value) return;
      if (el.tagName === "SELECT" && ![...el.options].some((o) => o.value === value)) {
        el.add(new Option(`${value} (not in Baserow)`, value), 1);
      }
      el.value = value;
    };
    set("title", row.title);
    set("tag", row.tag);
    set("category", row.category);
    set("when", row.date);
    set("place", row.place);
    set("cc", row.cc);
    if (row.languages && row.languages.length) {
      editForm.querySelectorAll('input[name="languages"]').forEach((box) => {
        box.checked = row.languages.includes(box.value);
      });
    }
    pending = sync("place").finally(() => { pending = null; });
  }

  editForm.addEventListener("change", (event) => {
    const name = event.target.name;
    if (name === "baserow_row_id" && event.target.dataset.row && event.target.checked) {
      useRow(event.target);
      return;
    }
    if (!["filename", "when", "place", "cc", "title", "category", "tag"].includes(name)) return;
    pending = sync(name).finally(() => { pending = null; });
  });

  editForm.addEventListener("submit", (event) => {
    if (!pending) return; // nothing to wait for: submit right away
    // A field change fired as you clicked Save: wait for its sync, then submit with the
    // updated filename. (Re-submitting must happen after this event, or browsers ignore it.)
    event.preventDefault();
    const submitter = event.submitter;
    pending.then(() => {
      if (submitter && submitter.disabled) return; // the sync found a problem
      editForm.requestSubmit(submitter);
    });
  });
}

// A message about queued work ("Scanning …", "Renamer: 10 file(s) queued") shows a spinner while
// jobs run; when the navbar poll reports no jobs left, it turns into a "Finished" message.
function finishLiveFlash() {
  const flash = document.getElementById("flash-live");
  const poll = document.getElementById("nav-poll");
  if (!flash || !poll || poll.dataset.active !== "0") return;
  flash.classList.replace("alert-info", "alert-success");
  flash.querySelector(".flash-spinner")?.setAttribute("hidden", "");
  // the icon goes away under the pointer: take its tooltip with it
  flash.querySelectorAll('.flash-stop [data-bs-toggle="tooltip"]').forEach((el) => {
    window.bootstrap?.Tooltip.getInstance(el)?.dispose();
  });
  flash.querySelector(".flash-stop")?.setAttribute("hidden", "");
  flash.querySelector("#flash-activity")?.setAttribute("hidden", "");
  flash.querySelector(".flash-text")?.classList.remove("small", "text-body-secondary");
  flash.querySelectorAll(".flash-done, .flash-hint").forEach((el) => el.removeAttribute("hidden"));
}
document.body.addEventListener("htmx:oobAfterSwap", (event) => {
  if (event.detail.target?.id === "nav-poll") finishLiveFlash();
});

// The message is shown once: a reload or a bookmark does not bring it back.
(() => {
  const url = new URL(window.location.href);
  if (!url.searchParams.has("msg") && !url.searchParams.has("live")) return;
  url.searchParams.delete("msg");
  url.searchParams.delete("live");
  history.replaceState(history.state, "", url.pathname + url.search + url.hash);
})();

// Keep the sticky table header just below the (sticky) navbar, whatever its height.
(function () {
  const nav = document.querySelector("nav.sticky-top");
  if (!nav) return;
  const set = () => document.documentElement.style.setProperty("--nav-h", nav.offsetHeight + "px");
  set();
  window.addEventListener("resize", set);
  if (window.ResizeObserver) new ResizeObserver(set).observe(nav);
})();

// Rows added by Load more follow the "select all shown" checkbox.
document.body.addEventListener("htmx:oobAfterSwap", (event) => {
  if (event.detail.target?.id === "file-body" && document.getElementById("select-page")?.checked) {
    document.querySelectorAll(".row-select").forEach((box) => { box.checked = true; });
  }
});

// Tooltips (help texts are tooltips, not text on the page). Bootstrap's bundle loads deferred.
function initTooltips(root) {
  if (!window.bootstrap) return;
  (root || document).querySelectorAll('[data-bs-toggle="tooltip"]').forEach((el) => {
    bootstrap.Tooltip.getOrCreateInstance(el, { container: "body", trigger: "hover focus" });
  });
}
window.addEventListener("load", () => initTooltips());
// A swap removes the elements a tooltip belongs to while it may be showing (the file list
// refreshes every 3 s). The tooltip lives in <body>, so dispose it first or it stays behind.
document.body.addEventListener("htmx:beforeSwap", (event) => {
  if (!window.bootstrap) return;
  const target = event.detail.target;
  (target || document).querySelectorAll('[data-bs-toggle="tooltip"]').forEach((el) => {
    bootstrap.Tooltip.getInstance(el)?.dispose();
  });
});
document.body.addEventListener("htmx:afterSwap", (event) => initTooltips(event.target));
// Elements that appear later (Alpine templates) get their tooltip on first hover or focus.
function lazyTooltip(event) {
  const el = event.target.closest?.('[data-bs-toggle="tooltip"]');
  if (!el || !window.bootstrap || bootstrap.Tooltip.getInstance(el)) return;
  bootstrap.Tooltip.getOrCreateInstance(el, { container: "body", trigger: "hover focus" }).show();
}
document.addEventListener("mouseover", lazyTooltip);
document.addEventListener("focusin", lazyTooltip);
// A clicked button hides its tooltip, so it never stays over the page after an action.
document.addEventListener("click", (event) => {
  const el = event.target.closest?.('[data-bs-toggle="tooltip"]');
  if (el && window.bootstrap) bootstrap.Tooltip.getInstance(el)?.hide();
});

// A review decision is made once (decided 2026-11-29): a second click on Approve, Reject or
// Exclude, before the page has moved on or from a page left open, asks the server to decide a
// review that is already decided, which is an error. After a decision its buttons stay disabled
// until the form is changed again. The buttons are disabled after the submit has read them, or
// the clicked one would not be sent.
document.addEventListener("submit", (event) => {
  const form = event.target;
  if (!(form instanceof HTMLFormElement) || !(form.getAttribute("action") || "").endsWith("/decide")) return;
  setTimeout(() => {
    if (event.defaultPrevented) return; // a script waits for something and submits again
    const buttons = [...form.querySelectorAll('button[name="action"]')];
    buttons.forEach((b) => { b.disabled = true; });
    const reopen = () => {
      buttons.forEach((b) => { b.disabled = false; });
      form.removeEventListener("input", reopen);
      form.removeEventListener("change", reopen);
    };
    form.addEventListener("input", reopen);
    form.addEventListener("change", reopen);
  }, 0);
});

// Play button in the file list: one shared player, so only one file plays at a time.
(() => {
  let audio = null;
  let current = null;
  const mark = () => {
    document.querySelectorAll(".btn-play").forEach((btn) => {
      const on = current !== null && btn.dataset.play === current;
      btn.classList.toggle("playing", on);
      const icon = btn.querySelector("i");
      if (icon) icon.className = on ? "fa-solid fa-circle-pause" : "fa-solid fa-circle-play";
      const tip = on ? "Pause" : "Play";
      btn.setAttribute("aria-label", tip);
      btn.setAttribute("data-bs-title", tip);
      btn.removeAttribute("title");
      window.bootstrap?.Tooltip.getInstance(btn)?.setContent({ ".tooltip-inner": tip });
    });
  };
  const failed = () => {
    const btn = document.querySelector(`.btn-play[data-play="${current}"]`);
    current = null;
    mark();
    if (btn) { btn.classList.add("play-failed"); btn.setAttribute("data-bs-title", "Cannot be played"); }
  };
  document.addEventListener("click", (event) => {
    const btn = event.target.closest(".btn-play");
    if (!btn) return;
    event.preventDefault();
    const id = btn.dataset.play;
    if (!audio) {
      audio = new Audio();
      audio.preload = "none";
      audio.addEventListener("ended", () => { current = null; mark(); });
      audio.addEventListener("error", failed);
    }
    if (current === id) {
      if (audio.paused) audio.play().catch(failed); else audio.pause();
      current = audio.paused ? null : id;
      mark();
      return;
    }
    btn.classList.remove("play-failed");
    audio.src = `/files/${id}/waveform/audio`;
    current = id;
    mark();
    audio.play().catch(failed);
  });
  // The list refreshes itself while jobs run: show the playing row again afterwards.
  document.body.addEventListener("htmx:afterSettle", mark);
})();
