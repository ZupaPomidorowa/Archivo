import { ApiError, api } from "../api.js";
import * as catalog from "../catalog.js";
import { h, replace } from "../dom.js";
import { toast } from "../toast.js";

const KINDS = {
  folders: {
    title: "Folders",
    singular: "folder",
    placeholder: "New folder, e.g. Car",
    deleteNote: "Its subfolders are removed; all documents stay in your archive, without a folder.",
  },
  tags: {
    title: "Tags",
    singular: "tag",
    placeholder: "New tag, e.g. insurance",
    deleteNote: "It is removed from every document; the documents stay.",
  },
};

function conflictMessage(error, singular) {
  return error instanceof ApiError && error.status === 409
    ? `A ${singular} with this name already exists.`
    : error.friendly || `Couldn't save the ${singular}.`;
}

function manager(kind, signal) {
  const config = KINDS[kind];
  const list = h("ul", { class: "manage-list", "aria-label": config.title });
  const input = h("input", { type: "text", maxlength: 100, placeholder: config.placeholder, "aria-label": `New ${config.singular} name`, required: true });
  const error = h("p", { class: "field-error", role: "alert", hidden: true });
  let currentList = [];

  async function reload() {
    try {
      const items = kind === "folders" ? await catalog.folders({ signal, fresh: true }) : await catalog.tags({ signal, fresh: true });
      currentList = items;
      const ordered = kind === "folders" ? [...items].sort((a, b) => (catalog.folderPath(items, a.id) || "").localeCompare(catalog.folderPath(items, b.id) || "")) : items;
      replace(list, ordered.length ? ordered.map(row) : h("li", { class: "muted manage-empty" }, `No ${kind} yet.`));
    } catch (failure) {
      if (failure.name !== "AbortError") replace(list, h("li", { class: "manage-empty" }, failure.friendly || "Couldn't load."));
    }
  }

  function row(item) {
    const label = kind === "tags" ? `#${item.name}` : catalog.folderPath(currentList, item.id) || item.name;
    const name = h("span", { class: "manage-name" }, label);
    const actions = h("div", { class: "manage-actions" });
    const element = h("li", { class: "manage-row" }, name, actions);

    function showDefault() {
      replace(
        actions,
        h("button", { type: "button", class: "btn btn-outline btn-sm", onClick: rename }, "Rename"),
        h("button", { type: "button", class: "btn btn-outline btn-sm", onClick: confirmDelete }, "Delete"),
      );
    }

    function rename() {
      const field = h("input", { type: "text", value: item.name, maxlength: 100, "aria-label": `New name for ${item.name}` });
      const save = async (event) => {
        event.preventDefault();
        try {
          await api(`/${kind}/${item.id}`, { method: "PATCH", body: { name: field.value } });
          toast(`Renamed to “${field.value.trim()}”.`);
          reload();
        } catch (failure) {
          toast(conflictMessage(failure, config.singular), { tone: "error" });
        }
      };
      replace(
        element,
        h(
          "form",
          { class: "manage-edit", onSubmit: save },
          field,
          h("button", { type: "submit", class: "btn btn-primary btn-sm" }, "Save"),
          h("button", { type: "button", class: "btn btn-outline btn-sm", onClick: () => reload() }, "Cancel"),
        ),
      );
      field.focus();
      field.select();
    }

    function confirmDelete() {
      const yes = h(
        "button",
        {
          type: "button",
          class: "btn btn-danger btn-sm",
          onClick: async () => {
            try {
              await api(`/${kind}/${item.id}`, { method: "DELETE" });
              toast(`Deleted ${config.singular} “${item.name}”.`);
              reload();
            } catch (failure) {
              toast(failure.friendly || "Couldn't delete.", { tone: "error" });
            }
          },
        },
        "Delete",
      );
      replace(
        actions,
        h("span", { class: "manage-warning" }, config.deleteNote),
        yes,
        h("button", { type: "button", class: "btn btn-outline btn-sm", onClick: showDefault }, "Cancel"),
      );
      yes.focus();
    }

    showDefault();
    return element;
  }

  const form = h(
    "form",
    {
      class: "manage-create",
      onSubmit: async (event) => {
        event.preventDefault();
        error.hidden = true;
        if (!input.value.trim()) return;
        try {
          await api(`/${kind}`, { method: "POST", body: { name: input.value } });
          input.value = "";
          reload();
        } catch (failure) {
          error.textContent = conflictMessage(failure, config.singular);
          error.hidden = false;
        }
      },
    },
    input,
    h("button", { type: "submit", class: "btn btn-primary" }, `Add ${config.singular}`),
  );

  reload();
  return h(
    "section",
    { class: "manage-card", "aria-labelledby": `${kind}-heading` },
    h("h2", { class: "section-title", id: `${kind}-heading` }, config.title),
    form,
    error,
    list,
  );
}

export function renderOrganize({ main, signal }) {
  main.append(
    h(
      "div",
      { class: "organize" },
      h(
        "div",
        { class: "page-intro" },
        h("a", { href: "#/library", class: "crumb" }, "← Search"),
        h("h1", { class: "display display-md" }, "Keep it tidy."),
        h("p", { class: "muted" }, "Folders hold documents; tags describe them. Assign both from a document's Details tab."),
      ),
      h("div", { class: "manage-grid" }, manager("folders", signal), manager("tags", signal)),
    ),
  );
  return { title: "Folders & tags" };
}
