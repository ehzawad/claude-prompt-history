// Evaluated in a page or an SVG: the lines of text that are drawn over each other, and how far the page scrolls sideways.
() => {
  const svg = document.documentElement.localName === "svg", lines = [], clips = new Map();
  const add = (l, t, r, b, text, more) => { if (r - l > 1 && b - t > 1) lines.push({l, t, r, b, text: text.trim().slice(0, 50), ...more}); };
  // What the boxes around an element leave visible of it, and the bar that floats over the page with it.
  const clip = el => {
    if (!el || el === document.documentElement) return {l: -1e9, t: -1e9, r: 1e9, b: 1e9, bar: null};
    if (!clips.has(el)) {
      const style = getComputedStyle(el), box = el.getBoundingClientRect(), left = {...clip(el.parentElement)};
      if (style.position === "sticky" || style.position === "fixed") left.bar = el;
      if (style.overflowX !== "visible") Object.assign(left, {l: Math.max(left.l, box.left), r: Math.min(left.r, box.right)});
      if (style.overflowY !== "visible") Object.assign(left, {t: Math.max(left.t, box.top), b: Math.min(left.b, box.bottom)});
      clips.set(el, left);
    }
    return clips.get(el);
  };
  if (svg) {
    for (const el of document.querySelectorAll("text")) { const r = el.getBoundingClientRect(); add(r.left, r.top, r.right, r.bottom, el.textContent); }
  } else {
    const texts = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT), range = document.createRange();
    for (let node; (node = texts.nextNode());) {
      if (!node.data.trim() || !node.parentElement.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})) continue;
      const c = clip(node.parentElement);
      range.selectNodeContents(node);
      for (const r of range.getClientRects())
        add(Math.max(r.left, c.l), Math.max(r.top, c.t), Math.min(r.right, c.r), Math.min(r.bottom, c.b), node.data, {bar: c.bar, node});
    }
  }
  lines.sort((a, b) => a.t - b.t);
  const found = [];
  let above = [];
  for (const b of lines) {
    above = above.filter(a => a.b > b.t);
    for (const a of above) {
      const across = Math.min(a.r, b.r) - Math.max(a.l, b.l), down = Math.min(a.b, b.b) - b.t;
      // Neighbouring lines share some of the height that a font reserves; letters meet from about 40% on.
      const meet = across > 2 && down > .4 * Math.min(a.b - a.t, b.b - b.t) && a.bar === b.bar;
      // Chrome reports a line that ends in an ellipsis twice.
      if (meet && !(a.node && a.node === b.node && b.t - a.t < 1)) found.push([a.text, b.text, Math.round(b.l), Math.round(b.t)]);
    }
    above.push(b);
  }
  return {lines: lines.length, found, sideways: svg ? 0 : document.documentElement.scrollWidth - document.documentElement.clientWidth};
}
