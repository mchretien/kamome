// Search page: as each source answers, move it up so the sources with the
// most results come first, and fold the sources without results into one
// collapsed line at the bottom. Without JavaScript the order is unchanged.
(() => {
  "use strict";

  const countOf = (section) =>
    section.dataset.count === undefined ? null : Number(section.dataset.count);

  const sortList = (list) => {
    const group = document.querySelector(list.dataset.sourceList);
    const sections = [...list.querySelectorAll(":scope > [data-source]")];
    const found = sections.filter((s) => countOf(s) > 0);
    const pending = sections.filter((s) => countOf(s) === null);
    const empty = sections.filter((s) => countOf(s) === 0);
    found.sort((a, b) => countOf(b) - countOf(a) || a.dataset.order - b.dataset.order);
    for (const section of [...found, ...pending]) list.append(section);
    if (!group) return;
    const target = group.querySelector("[data-empty-list]");
    for (const section of empty) target.append(section);
    const total = target.querySelectorAll(":scope > [data-source]").length;
    const label = group.querySelector("[data-empty-count]");
    label.textContent = label.dataset.template.replace("{n}", String(total));
    group.hidden = total === 0;
  };

  document.addEventListener("htmx:afterSettle", (event) => {
    const results = event.target.querySelector?.(":scope > [data-results]");
    const section = event.target.closest?.("[data-source]");
    const list = section?.closest("[data-source-list]");
    if (!results || !section || !list) return;
    const count = Number(results.dataset.results) || 0;
    section.dataset.count = String(count);
    const label = section.querySelector("[data-count-label]");
    if (label && count > 0) {
      const template = count === 1 ? label.dataset.templateOne : label.dataset.template;
      label.textContent = template.replace("{n}", String(count));
      label.hidden = false;
    }
    sortList(list);
  });
})();
