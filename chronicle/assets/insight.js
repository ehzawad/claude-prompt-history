"use strict";
// Says what a mark stands for: under the pointer, at a touch, or with the arrow keys in a chart that has the focus.
const tip = document.createElement("div");
tip.className = "tip";
tip.hidden = true;
tip.setAttribute("role", "status");
document.body.append(tip);
let here = null;

function show(mark) {
  here?.classList.remove("here");
  here = mark;
  tip.hidden = !mark;
  if (!mark) return;
  mark.classList.add("here");
  tip.textContent = [mark.dataset.tip, mark.dataset.more].filter(Boolean).join("\n");
  const at = mark.getBoundingClientRect(), width = tip.offsetWidth, height = tip.offsetHeight;
  tip.style.left = `${Math.max(8, Math.min(innerWidth - width - 8, at.x + at.width / 2 - width / 2))}px`;
  tip.style.top = `${at.y > height + 16 ? at.y - height - 8 : at.bottom + 8}px`;
}

document.addEventListener("pointerover", event => show(event.target.closest("[data-tip]")));
document.addEventListener("pointerleave", () => show(null));
document.addEventListener("focusout", () => show(null));
document.addEventListener("scroll", () => show(here), {passive: true});  // it goes along: the focus alone can scroll
document.addEventListener("keydown", event => {
  if (event.key === "Escape") show(null);
  const step = {ArrowRight: 1, ArrowLeft: -1}[event.key], chart = event.target.closest(".chart svg");
  if (!step || !chart) return;
  event.preventDefault();
  const marks = [...chart.querySelectorAll("[data-tip]")], place = marks.indexOf(here);
  show(marks[place < 0 ? (step > 0 ? 0 : marks.length - 1) : Math.max(0, Math.min(marks.length - 1, place + step))]);
});
