// Toasts for apps without htmx/Alpine. toast("Saved") or toast("Can't reach the Pi", "error").
// Needs <div id="toasts" class="toasts"></div> at the end of <body>.
//
// With something to press (DESIGN-SPEC 7.10), only where the server can really put it back:
//   toast("Moved to Trash", "ok", { action: "Undo", onAction: () => post("/restore/12") });
// It stays 10 seconds instead of 4.5, and as long as the pointer or the keyboard is on it. onAction runs once. If it
// throws or its promise is rejected, the toast says so. duration: milliseconds, to change either.
const box = () => {
  const b = document.getElementById("toasts");
  if (b && !b.hasAttribute("aria-live")) b.setAttribute("aria-live", "polite");      // screen readers say each one
  return b;
};
if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", box); else box();

export function toast(message, kind = "ok", { action, onAction, duration = action ? 10000 : 4500 } = {}) {
  const b = box();
  if (!b) return;
  const el = document.createElement("div");
  el.className = "toast" + (kind === "error" ? " error" : "");
  let timer, held = 0;
  const close = () => { clearTimeout(timer); el.style.opacity = "0"; setTimeout(() => el.remove(), 300); };
  const start = () => { clearTimeout(timer); if (!held) timer = setTimeout(close, duration); };
  if (action) {
    el.classList.add("du-toast");
    const text = document.createElement("span"), button = document.createElement("button");
    text.textContent = message;
    button.type = "button";
    button.className = "du-toast-action";
    button.textContent = action;
    button.addEventListener("click", async () => {
      button.disabled = true;
      close();
      try { await onAction?.(); } catch (e) { toast(`${action} didn't work. ${e?.message || ""}`.trim(), "error"); }
    }, { once: true });
    el.append(text, button);
    for (const [on, off] of [["pointerenter", "pointerleave"], ["focusin", "focusout"]]) {
      el.addEventListener(on, () => { held++; clearTimeout(timer); });
      el.addEventListener(off, () => { held = Math.max(0, held - 1); start(); });
    }
  } else {
    el.textContent = message;
  }
  b.appendChild(el);
  start();
}
