import { h } from "./dom.js";

/**
 * Short status messages in a polite live region; errors stay longer and can be dismissed.
 * `action` ({ label, onClick }) adds a button such as "Undo"; such toasts stay 8 seconds.
 */
export function toast(message, { tone = "info", timeout, action } = {}) {
  const region = document.getElementById("toasts");
  if (!region) return;
  const item = h(
    "div",
    { class: `toast toast-${tone}` },
    h("span", {}, message),
    action
      ? h(
          "button",
          {
            type: "button",
            class: "toast-action",
            onClick: () => {
              item.remove();
              action.onClick();
            },
          },
          action.label,
        )
      : null,
    h("button", { type: "button", class: "toast-close", "aria-label": "Dismiss", onClick: () => item.remove() }, "×"),
  );
  region.append(item);
  // Keep few messages on screen (two on phones, where they cover content); oldest go first.
  const limit = matchMedia("(max-width: 760px)").matches ? 2 : 3;
  while (region.children.length > limit) region.firstElementChild.remove();
  setTimeout(() => item.remove(), timeout ?? (tone === "error" ? 10000 : action ? 8000 : 5000));
}
