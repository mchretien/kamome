// Small progressive enhancements, no inline JS (strict CSP).
// <button type="button" data-fill='{"field_name": "value"}'> fills form fields.
// [data-theme-toggle] links switch to the opposite of the theme on screen: the
// server cannot know it when the theme follows the system setting.
(() => {
  "use strict";
  document.addEventListener("click", (event) => {
    const btn = event.target.closest("[data-fill]");
    if (!btn) return;
    event.preventDefault();
    const form = btn.closest("form") || document;
    const values = JSON.parse(btn.dataset.fill);
    for (const [name, value] of Object.entries(values)) {
      const input = form.querySelector(`[name="${CSS.escape(name)}"]`);
      if (input && !input.disabled) {
        input.value = value;
        input.dispatchEvent(new Event("change", { bubbles: true }));
      }
    }
  });

  const fixThemeToggles = () => {
    if (document.documentElement.dataset.theme !== "system") return;
    const target = matchMedia("(prefers-color-scheme: dark)").matches ? "light" : "dark";
    for (const link of document.querySelectorAll("[data-theme-toggle]")) {
      const url = new URL(link.href, location.href);
      url.pathname = `/theme/${target}`;
      link.href = url.pathname + url.search;
      const label = target === "light" ? link.dataset.labelLight : link.dataset.labelDark;
      link.setAttribute("aria-label", label);
      link.title = label;
    }
  };
  document.addEventListener("DOMContentLoaded", fixThemeToggles);
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", fixThemeToggles);
})();
