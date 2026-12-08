import { api } from "../api.js";
import { h, replace } from "../dom.js";
import { icon } from "../icons.js";
import { documentTitle, formatDate, mediaLabel, plural } from "../format.js";
import { toast } from "../toast.js";

const DAY = 24 * 60 * 60 * 1000;

function remaining(restoreUntil) {
  const left = new Date(restoreUntil).getTime() - Date.now();
  if (left <= 0) return { text: "Deleting soon", urgent: true };
  const days = Math.ceil(left / DAY);
  if (days > 1) return { text: `${days} days`, urgent: days <= 3 };
  const hours = Math.max(1, Math.ceil(left / (60 * 60 * 1000)));
  return { text: plural(hours, "hour"), urgent: true };
}

export function renderTrash({ main, signal }) {
  const state = { items: [], total: 0 };
  const body = h("div", { class: "queue-rows", role: "rowgroup", "aria-live": "polite" });
  const emptyButton = h("button", { type: "button", class: "btn btn-soft", hidden: true }, "Empty trash now");
  const confirmBox = h("div", { class: "confirm-box", hidden: true, role: "alertdialog", "aria-labelledby": "empty-confirm-text" });

  async function load() {
    try {
      const page = await api("/documents", { signal, query: { in_trash: true, limit: 100, sort_by: "created_at", sort_order: "desc" } });
      state.items = page.items;
      state.total = page.total;
      draw();
    } catch (error) {
      if (error.name !== "AbortError") replace(body, h("p", { class: "empty" }, error.friendly || "Couldn't load the trash."));
    }
  }

  async function restore(doc) {
    try {
      await api(`/documents/${doc.id}/restore`, { method: "POST" });
      toast(`Restored “${documentTitle(doc)}”.`);
    } catch (error) {
      toast(error.code === "restore_window_expired" ? "The restore window has ended for this document." : error.friendly, { tone: "error" });
    }
    load();
  }

  function deleteForever(doc, actions) {
    const yes = h(
      "button",
      {
        type: "button",
        class: "btn btn-danger btn-sm",
        onClick: async () => {
          try {
            await api(`/trash/${doc.id}`, { method: "DELETE" });
            toast(`Deleted “${documentTitle(doc)}” forever.`);
          } catch (error) {
            toast(error.friendly, { tone: "error" });
          }
          load();
        },
      },
      "Delete forever",
    );
    replace(actions, h("span", { class: "manage-warning" }, "This can't be undone."), yes, h("button", { type: "button", class: "btn btn-outline btn-sm", onClick: () => draw() }, "Cancel"));
    yes.focus();
  }

  function row(doc) {
    const left = remaining(doc.restore_until);
    const actions = h(
      "div",
      { class: "queue-status trash-actions", role: "cell" },
      h("button", { type: "button", class: "btn btn-primary btn-sm", onClick: () => restore(doc) }, "Restore"),
    );
    actions.append(h(
        "button",
        {
          type: "button",
          class: "icon-button danger",
          title: "Delete forever",
          "aria-label": `Delete “${documentTitle(doc)}” forever`,
          onClick: () => deleteForever(doc, actions),
        },
        icon("trash", 20),
      ),);
    return h(
      "div",
      { class: "queue-row trash-row", role: "row" },
      h(
        "div",
        { class: "queue-file", role: "cell" },
        h("span", { class: "queue-name", title: documentTitle(doc) }, documentTitle(doc)),
        h("span", { class: "queue-meta" }, [mediaLabel(doc.media_type), doc.page_count ? plural(doc.page_count, "page") : null].filter(Boolean).join(" · ")),
      ),
      h("span", { role: "cell", class: "muted" }, formatDate(doc.deleted_at)),
      h(
        "span",
        { role: "cell", class: left.urgent ? "mark-warn" : "", title: `Restorable until ${new Date(doc.restore_until).toLocaleString()}` },
        `${left.urgent ? "× " : "• "}${left.text}`,
      ),
      actions,
    );
  }

  function draw() {
    emptyButton.hidden = !state.items.length;
    replace(
      body,
      state.items.length
        ? state.items.map(row)
        : h("p", { class: "empty muted" }, "Trash is empty. Documents you delete stay here for 30 days."),
    );
  }

  emptyButton.addEventListener("click", () => {
    replace(
      confirmBox,
      h("p", { id: "empty-confirm-text" }, `Delete all ${plural(state.total, "document")} in trash forever? This can't be undone.`),
      h(
        "div",
        { class: "button-row" },
        h(
          "button",
          {
            type: "button",
            class: "btn btn-danger",
            onClick: async () => {
              confirmBox.hidden = true;
              try {
                const result = await api("/trash", { method: "DELETE" });
                toast(`Deleted ${plural(result.deleted, "document")} forever.`);
              } catch (error) {
                toast(error.friendly, { tone: "error" });
              }
              load();
            },
          },
          "Delete everything",
        ),
        h("button", { type: "button", class: "btn btn-outline", onClick: () => (confirmBox.hidden = true) }, "Cancel"),
      ),
    );
    confirmBox.hidden = false;
    confirmBox.querySelector("button")?.focus();
  });

  main.append(
    h(
      "div",
      { class: "processing" },
      h(
        "div",
        { class: "page-intro trash-intro" },
        h("h1", { class: "display display-md" }, "Changed your mind?"),
        emptyButton,
        confirmBox,
      ),
      h(
        "div",
        { class: "queue-table trash-table", role: "table", "aria-label": "Documents in trash" },
        h(
          "div",
          { class: "queue-row queue-header trash-row", role: "row" },
          ["Document", "Trashed", "Deleted in", ""].map((label) => h("span", { role: "columnheader" }, label)),
        ),
        body,
      ),
    ),
  );
  load();
  return { title: "Trash" };
}
