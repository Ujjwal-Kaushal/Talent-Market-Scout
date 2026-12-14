const $ = (id) => document.getElementById(id),
  out = $("output");
function add(parent, tag, text, cls = "") {
  const el = document.createElement(tag);
  el.textContent = text;
  el.className = cls;
  parent.append(el);
  return el;
}

export { $, out, add };
