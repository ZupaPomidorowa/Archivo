// Element builder. Children are always inserted as text nodes or existing elements,
// so API data (filenames, OCR text, error messages) can never be interpreted as HTML.

export function h(tag, props, ...children) {
  const element = document.createElement(tag);
  // Disable saved-value suggestions for forms and standalone fields throughout the app.
  if (["form", "input", "textarea", "select"].includes(tag)) {
    element.setAttribute("autocomplete", "off");
  }
  for (const [key, value] of Object.entries(props || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") element.className = value;
    else if (key === "dataset") Object.assign(element.dataset, value);
    else if (key === "style" && typeof value === "object") Object.assign(element.style, value);
    else if (key.startsWith("on") && typeof value === "function") {
      element.addEventListener(key.slice(2).toLowerCase(), value);
    } else if (key === "value") element.value = value;
    else if (key === "checked" || key === "selected") element[key] = Boolean(value);
    else if (value === true) element.setAttribute(key, "");
    else element.setAttribute(key, String(value));
  }
  append(element, children);
  return element;
}

export function append(element, children) {
  for (const child of [children].flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    element.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return element;
}

export function replace(element, ...children) {
  element.replaceChildren();
  return append(element, children);
}

/** A labelled field with an error slot wired up through aria-describedby. */
export function field({ id, label, input, hint, aside, after }) {
  const errorId = `${id}-error`;
  const hintId = hint ? `${id}-hint` : null;
  input.id = id;
  input.setAttribute("aria-describedby", [hintId, errorId].filter(Boolean).join(" "));
  const error = h("p", { class: "field-error", id: errorId, hidden: true });
  const wrapper = h(
    "div",
    { class: "field" },
    h("div", { class: "field-label-row" }, h("label", { for: id, class: "field-label" }, label), aside),
    input,
    hint ? h("p", { class: "field-hint", id: hintId }, hint) : null,
    error,
    after,
  );
  return {
    element: wrapper,
    input,
    setError(message) {
      error.textContent = message || "";
      error.hidden = !message;
      if (message) input.setAttribute("aria-invalid", "true");
      else input.removeAttribute("aria-invalid");
    },
  };
}
