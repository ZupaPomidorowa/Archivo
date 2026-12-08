import { h } from "./dom.js";

/**
 * Modal dialog built on the native <dialog> element (focus trapping and Escape for free).
 * `onConfirm` may throw; its message is shown and the dialog stays open. Resolves true when
 * confirmed, false when cancelled.
 */
export function openDialog({ title, body = [], confirmLabel = "Save", danger = false, onConfirm }) {
  return new Promise((resolve) => {
    const error = h("p", { class: "form-error", role: "alert", hidden: true });
    const confirm = h("button", { type: "submit", class: `btn btn-sm ${danger ? "btn-danger" : "btn-primary"}` }, confirmLabel);
    const cancel = h("button", { type: "button", class: "btn btn-outline btn-sm", onClick: () => dialog.close("cancel") }, "Cancel");
    const form = h(
      "form",
      {
        class: "dialog-form",
        novalidate: true,
        onSubmit: async (event) => {
          event.preventDefault();
          error.hidden = true;
          confirm.disabled = true;
          try {
            await onConfirm?.();
            dialog.close("confirm");
          } catch (failure) {
            error.textContent = failure.friendly || failure.message || "Something went wrong.";
            error.hidden = false;
            confirm.disabled = false;
          }
        },
      },
      h("h2", { class: "dialog-title" }, title),
      body,
      error,
      h("div", { class: "button-row button-row-end" }, cancel, confirm),
    );
    const dialog = h("dialog", { class: "dialog", "aria-label": title }, form);
    dialog.addEventListener("close", () => {
      resolve(dialog.returnValue === "confirm");
      dialog.remove();
    });
    document.body.append(dialog);
    dialog.showModal();
    (form.querySelector("input, select") || confirm).focus();
  });
}
