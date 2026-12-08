/**
 * Replaces the browser's own drop-down list of every <select> with one that matches the app.
 *
 * A native <select> stays in the page as the source of truth (views keep reading `.value` and
 * listening for `change`), but is hidden. A button that looks like the select is placed after
 * it, and clicking the button opens a styled list. Selects that views create later, or move,
 * are picked up by a MutationObserver. Nothing here inserts HTML: labels are set as text.
 */

const FLIP_SPACE = 260;
let openList = null; // { list, trigger, close }

function labelOf(option) {
  return option.textContent.trim();
}

function closeOpenList(refocus = false) {
  if (!openList) return;
  const { list, trigger, cleanup } = openList;
  openList = null;
  cleanup();
  list.remove();
  trigger.setAttribute("aria-expanded", "false");
  if (refocus) trigger.focus();
}

function openFor(select, trigger) {
  closeOpenList();
  const options = [...select.options];
  const list = document.createElement("div");
  list.className = "dropdown-list";
  list.setAttribute("role", "listbox");
  if (select.getAttribute("aria-label")) list.setAttribute("aria-label", select.getAttribute("aria-label"));
  let active = Math.max(select.selectedIndex, 0);
  const items = options.map((option, index) => {
    const item = document.createElement("div");
    item.className = "dropdown-option";
    item.setAttribute("role", "option");
    item.setAttribute("aria-selected", String(index === select.selectedIndex));
    if (option.disabled) item.setAttribute("aria-disabled", "true");
    const text = document.createElement("span");
    text.textContent = labelOf(option);
    item.append(text);
    item.addEventListener("mousemove", () => setActive(index));
    item.addEventListener("click", () => choose(index));
    list.append(item);
    return item;
  });

  function setActive(index) {
    active = index;
    items.forEach((item, position) => item.classList.toggle("is-active", position === index));
    items[index]?.scrollIntoView({ block: "nearest" });
  }
  function choose(index) {
    const option = options[index];
    if (!option || option.disabled) return;
    const changed = select.selectedIndex !== index;
    select.selectedIndex = index;
    closeOpenList(true);
    if (changed) select.dispatchEvent(new Event("change", { bubbles: true }));
  }
  function move(step) {
    let next = active;
    do {
      next += step;
    } while (options[next]?.disabled);
    if (next >= 0 && next < options.length) setActive(next);
  }
  function onKey(event) {
    if (event.key === "Escape") {
      event.preventDefault();
      closeOpenList(true);
    } else if (event.key === "ArrowDown") {
      event.preventDefault();
      move(1);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      move(-1);
    } else if (event.key === "Home") {
      event.preventDefault();
      setActive(0);
    } else if (event.key === "End") {
      event.preventDefault();
      setActive(options.length - 1);
    } else if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      choose(active);
    } else if (event.key === "Tab") {
      closeOpenList();
    } else if (event.key.length === 1) {
      const found = options.findIndex((option, index) => index > active && labelOf(option).toLowerCase().startsWith(event.key.toLowerCase()));
      if (found >= 0) setActive(found);
    }
  }
  const onOutside = (event) => {
    if (!list.contains(event.target) && !trigger.contains(event.target)) closeOpenList();
  };
  const onViewport = (event) => {
    if (!list.contains(event.target)) closeOpenList();
  };

  (trigger.closest("dialog") || document.body).append(list); // A modal dialog hides what is behind it.
  const box = trigger.getBoundingClientRect();
  list.style.minWidth = `${box.width}px`;
  list.style.left = `${Math.max(8, Math.min(box.left, innerWidth - list.offsetWidth - 8))}px`;
  const below = innerHeight - box.bottom;
  if (below < Math.min(list.offsetHeight, FLIP_SPACE) + 12 && box.top > below) {
    list.style.bottom = `${innerHeight - box.top + 6}px`;
    list.style.maxHeight = `${Math.min(FLIP_SPACE, box.top - 16)}px`;
  } else {
    list.style.top = `${box.bottom + 6}px`;
    list.style.maxHeight = `${Math.min(FLIP_SPACE, below - 16)}px`;
  }
  trigger.setAttribute("aria-expanded", "true");
  setActive(active);

  document.addEventListener("mousedown", onOutside, true);
  trigger.addEventListener("keydown", onKey);
  addEventListener("resize", onViewport);
  addEventListener("scroll", onViewport, true);
  openList = {
    list,
    trigger,
    cleanup() {
      document.removeEventListener("mousedown", onOutside, true);
      trigger.removeEventListener("keydown", onKey);
      removeEventListener("resize", onViewport);
      removeEventListener("scroll", onViewport, true);
    },
  };
}

function enhance(select) {
  const trigger = document.createElement("button");
  trigger.type = "button";
  trigger.className = `${select.className} select-trigger`.trim();
  trigger.setAttribute("aria-haspopup", "listbox");
  trigger.setAttribute("aria-expanded", "false");
  const value = document.createElement("span");
  value.className = "select-value";
  trigger.append(value);
  select._trigger = trigger;

  function refresh() {
    trigger.disabled = select.disabled;
    const name = select.getAttribute("aria-label");
    if (name) trigger.setAttribute("aria-label", `${name}: ${select.selectedOptions[0] ? labelOf(select.selectedOptions[0]) : ""}`);
    // Every option's text is stacked in one grid cell, so the button is as wide as the widest
    // option (like a native select) and shows only the chosen one.
    const stacked = [...select.options].map((option) => {
      const text = document.createElement("span");
      text.textContent = labelOf(option);
      if (!option.selected) text.className = "select-sizer";
      return text;
    });
    value.replaceChildren(...stacked);
  }

  // Views set `select.value = ...` and `select.selectedIndex = ...` directly: no event fires, so
  // refresh after those assignments too.
  for (const property of ["value", "selectedIndex"]) {
    const original = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, property);
    Object.defineProperty(select, property, {
      configurable: true,
      get() {
        return original.get.call(this);
      },
      set(next) {
        original.set.call(this, next);
        refresh();
      },
    });
  }
  new MutationObserver(refresh).observe(select, { childList: true, subtree: true, attributes: true, attributeFilter: ["disabled", "selected", "label"] });
  select.addEventListener("change", refresh);
  select.addEventListener("focus", () => trigger.focus());
  trigger.addEventListener("click", () => (openList?.trigger === trigger ? closeOpenList() : openFor(select, trigger)));
  trigger.addEventListener("keydown", (event) => {
    if (!openList && ["ArrowDown", "ArrowUp"].includes(event.key)) {
      event.preventDefault();
      openFor(select, trigger);
    }
  });

  select.classList.add("select-native");
  select.tabIndex = -1;
  select.setAttribute("aria-hidden", "true");
  refresh();
}

/** Make sure each connected select has its button right after it (selects can be moved). */
function sync(root) {
  for (const select of root.querySelectorAll?.("select:not(.select-native)") ?? []) enhance(select);
  if (root.matches?.("select:not(.select-native)")) enhance(root);
  for (const select of document.querySelectorAll("select.select-native")) {
    if (select.nextElementSibling !== select._trigger) select.after(select._trigger);
  }
}

export function installSelects() {
  sync(document.body);
  new MutationObserver((records) => {
    for (const record of records) {
      for (const node of record.addedNodes) {
        if (node.nodeType === 1) sync(node);
      }
    }
  }).observe(document.body, { childList: true, subtree: true });
}
