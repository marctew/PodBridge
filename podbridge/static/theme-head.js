// PodBridge's CSP-safe twin of Design Uniformity's partials/theme_head.html and theme_switch.html. The CSP's
// script-src 'self' forbids their inline <script> and onclick, so the same code runs from this file instead.
// Load it in <head> without defer or async, so data-theme is set before the first paint and nothing flashes.
(function () {
  var pref = "system", root = document.documentElement;
  try { pref = localStorage.getItem("theme") || pref; } catch (e) {}
  root.dataset.themePref = pref;
  try { if (localStorage.getItem("sidebar") === "collapsed") root.dataset.sidebar = "collapsed"; } catch (e) {}   /* spec 6.1 */
  var mq = window.matchMedia("(prefers-color-scheme: light)");
  root.dataset.theme = pref === "system" ? (mq.matches ? "light" : "dark") : pref;
  if (pref === "system") mq.addEventListener("change", function () {
    /* Chrome previews prints in the light scheme, so the flip comes while printing; a reload then shuts the print
       dialog. Only reload for a real flip away from the scheme this page was drawn in. */
    if (window.matchMedia("print").matches || (mq.matches ? "light" : "dark") === root.dataset.theme) return;
    location.reload();
  });
  var meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.content = root.dataset.theme === "light" ? "#f5f6fa" : "#090b11";

  function wire() {      // the theme switch (shell/theme_switch.html)
    document.querySelectorAll("[data-theme-set]").forEach(function (b) {
      b.setAttribute("aria-checked", String(b.dataset.themeSet === root.dataset.themePref));
      b.addEventListener("click", function () {
        try { localStorage.setItem("theme", b.dataset.themeSet); } catch (e) {}
        location.reload();
      });
    });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", wire); else wire();

  // Artwork that won't load: try the show's (data-fallback), then leave the coloured initial underneath. It's here,
  // not in podbridge.js, because an image can fail before that has run. Error events don't bubble, so capture them.
  document.addEventListener("error", function (e) {
    var img = e.target;
    if (!img || img.tagName !== "IMG" || !img.hasAttribute("data-art")) return;
    var next = img.dataset.fallback;
    if (next) { delete img.dataset.fallback; img.classList.add("fallback"); img.src = next; } else img.remove();
  }, true);
})();
