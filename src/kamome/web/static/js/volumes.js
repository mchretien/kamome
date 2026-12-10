// Volume picker on the manga page: one tri-state box selects all / none
// (indeterminate when only some volumes are checked), plus a typed range
// ("1-13, 20"). Without JavaScript the typed range is still sent with the form.
(() => {
  "use strict";
  const boxes = () =>
    [...document.querySelectorAll('input[type="checkbox"][name="volume"][form="prepare-form"]')]
      .filter((box) => !box.disabled);

  const parse = (text) => {
    const ranges = [];
    const re = /(\d+(?:\.\d+)?)(?:\s*(?:-|–|\.\.|~|a|au|to)\s*(\d+(?:\.\d+)?))?/gi;
    for (const m of text.normalize("NFD").replace(/[̀-ͯ]/g, "").matchAll(re)) {
      const a = Number(m[1]);
      const b = m[2] === undefined ? a : Number(m[2]);
      ranges.push([Math.min(a, b), Math.max(a, b)]);
    }
    return ranges;
  };

  const refresh = () => {
    const all = boxes();
    const n = all.filter((box) => box.checked).length;
    const master = document.querySelector("[data-pick-all]");
    if (master) {
      master.closest("[data-pick-all-label]").hidden = all.length === 0;
      master.checked = all.length > 0 && n === all.length;
      master.indeterminate = n > 0 && n < all.length;
    }
    const counter = document.querySelector("[data-pick-count]");
    if (!counter) return;
    counter.textContent = n
      ? counter.dataset.template.replace("{n}", String(n))
      : counter.dataset.empty || "";
  };

  const applyRange = (picker) => {
    const field = picker.querySelector("[data-pick-range]");
    if (!field || !field.value.trim()) return;
    const ranges = parse(field.value);
    for (const box of boxes()) {
      const n = Number(box.value);
      if (ranges.some(([a, b]) => n >= a && n <= b)) box.checked = true;
    }
    field.value = ""; // the boxes now carry the choice
    refresh(picker);
  };

  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-pick]");
    if (!button) return;
    const picker = button.closest("[data-volume-picker]");
    event.preventDefault();
    if (button.dataset.pick === "range") applyRange(picker);
  });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || !event.target.matches("[data-pick-range]")) return;
    event.preventDefault(); // Enter selects, it does not prepare yet
    applyRange(event.target.closest("[data-volume-picker]"));
  });

  document.addEventListener("change", (event) => {
    if (event.target.matches("[data-pick-all]")) {
      // From "some" the browser checks the box: everything gets checked.
      for (const box of boxes()) box.checked = event.target.checked;
    } else if (!event.target.matches('input[name="volume"][form="prepare-form"]')) {
      return;
    }
    refresh();
  });

  document.addEventListener("DOMContentLoaded", refresh);
})();
