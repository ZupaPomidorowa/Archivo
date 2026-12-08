import { ApiError, api } from "../api.js";
import * as catalog from "../catalog.js";
import { openDialog } from "../dialog.js";
import { field, h, replace } from "../dom.js";
import { documentTitle, formatBytes, formatDate, initials, plural } from "../format.js";
import { FOLDER_COLORS, documentTile, fileSmall, folderSmall, folderTile, kebab } from "../icons.js";
import { session } from "../session.js";
import { toast } from "../toast.js";

const PAGE_SIZE = 100;
const VIEW_KEY = "archivo.documentsView";
const SORTS = {
  newest: ["created_at", "desc", "Newest first"],
  oldest: ["created_at", "asc", "Oldest first"],
  name: ["name", "asc", "Name A–Z"],
  nameDesc: ["name", "desc", "Name Z–A"],
  pages: ["page_count", "desc", "Most pages"],
};

function storedView() {
  try {
    return localStorage.getItem(VIEW_KEY) === "list" ? "list" : "icons";
  } catch {
    return "icons";
  }
}

/** Upload-date ranges for the date filter, as API query parameters. */
function dateRange(choice) {
  const now = new Date();
  const year = now.getFullYear();
  const start = (y) => new Date(y, 0, 1).toISOString();
  const end = (y) => new Date(y, 11, 31, 23, 59, 59, 999).toISOString();
  switch (choice) {
    case "30d":
      return { uploaded_from: new Date(now.getTime() - 30 * 86400000).toISOString() };
    case "thisYear":
      return { uploaded_from: start(year) };
    case "lastYear":
      return { uploaded_from: start(year - 1), uploaded_to: end(year - 1) };
    case "older":
      return { uploaded_to: end(year - 2) };
    default:
      return {};
  }
}

function pillSelect(id, label, options, value, onChange) {
  const select = h(
    "select",
    { id, class: "outline-select", "aria-label": label, onChange: (event) => onChange(event.target.value) },
    options.map(([optionValue, text]) => h("option", { value: optionValue, selected: optionValue === value }, text)),
  );
  return select;
}

export function renderDocuments({ main, signal, query }) {
  const year = new Date().getFullYear();
  const state = {
    folderId: query.get("folder") || "",
    view: storedView(),
    type: "",
    date: "",
    tag: "",
    sort: "newest",
    folders: [],
    tags: [],
    types: [],
    items: [],
    total: 0,
    loading: true,
    error: null,
  };
  const filtering = () => Boolean(state.type || state.date || state.tag);
  const currentFolder = () => state.folders.find((folder) => folder.id === state.folderId) || null;
  // Without filters: this level's subfolders plus its documents. With filters at the top level:
  // matches from every folder, so nothing filed away is hidden.
  const showFolders = () => !filtering();

  const toolbar = h("div", { class: "documents-filters" });
  const viewToggle = h("div", { class: "segmented", role: "group", "aria-label": "View" });
  const crumbs = h("nav", { class: "breadcrumbs", "aria-label": "Breadcrumb", hidden: true });
  const note = h("p", { class: "documents-note", hidden: true });
  const content = h("div", { class: "documents-content", "aria-live": "polite" });
  const more = h("button", { type: "button", class: "btn btn-outline", hidden: true, onClick: () => load({ append: true }) }, "Show more");
  const uploadLink = h("a", { href: "#/processing", class: "btn btn-primary" }, "Upload ", h("span", { class: "arrow", "aria-hidden": "true" }, "↗"));

  function syncUrl() {
    history.replaceState(null, "", state.folderId ? `#/documents?folder=${state.folderId}` : "#/documents");
    uploadLink.href = state.folderId ? `#/processing?folder=${state.folderId}` : "#/processing";
  }

  function openFolder(id) {
    state.folderId = id;
    syncUrl();
    drawChrome();
    load();
  }

  // Toolbar -----------------------------------------------------------------------------------
  function drawChrome() {
    replace(
      toolbar,
      pillSelect("documents-type", "Type", [["", "All types"], ...state.types.map((type) => [type, type])], state.type, (value) => {
        state.type = value;
        drawChrome();
        load();
      }),
      pillSelect(
        "documents-date",
        "Date added",
        [["", "Any date"], ["30d", "Last 30 days"], ["thisYear", String(year)], ["lastYear", String(year - 1)], ["older", "Older"]],
        state.date,
        (value) => {
          state.date = value;
          drawChrome();
          load();
        },
      ),
      pillSelect("documents-tag", "Tag", [["", "All tags"], ...state.tags.map((tag) => [tag.id, tag.name])], state.tag, (value) => {
        state.tag = value;
        drawChrome();
        load();
      }),
      pillSelect("documents-sort", "Sort", Object.entries(SORTS).map(([key, [, , label]]) => [key, label]), state.sort, (value) => {
        state.sort = value;
        load();
      }),
    );
    replace(
      viewToggle,
      ["icons", "list"].map((view) =>
        h(
          "button",
          {
            type: "button",
            class: "segment",
            "aria-pressed": String(state.view === view),
            onClick: () => {
              state.view = view;
              try {
                localStorage.setItem(VIEW_KEY, view);
              } catch {
                // Remembering the view is only a convenience.
              }
              drawChrome();
              draw();
            },
          },
          view === "icons" ? "Icons" : "List",
        ),
      ),
    );
    // Breadcrumbs: Documents › Car › Insurance (each ancestor is a link).
    const chain = [];
    for (let folder = currentFolder(); folder && chain.length < 50; folder = state.folders.find((item) => item.id === folder.parent_id)) {
      chain.unshift(folder);
    }
    crumbs.hidden = !state.folderId;
    replace(
      crumbs,
      h("button", { type: "button", class: "crumb-pill", onClick: () => openFolder("") }, "Documents"),
      chain.map((folder, index) => [
        h("span", { class: "crumb-sep", "aria-hidden": "true" }, "›"),
        index === chain.length - 1
          ? h("span", { class: "crumb-pill crumb-current", "aria-current": "page" }, folder.name)
          : h("button", { type: "button", class: "crumb-pill", onClick: () => openFolder(folder.id) }, folder.name),
      ]),
    );
    note.hidden = !(filtering() && !state.folderId);
    note.textContent = "Showing matches from all folders.";
  }

  // Row actions -----------------------------------------------------------------------------
  // Row menus float above the page (position: fixed), so the table's scroll box cannot clip them.
  let openMenu = null;
  let menuButton = null;
  function closeMenu() {
    openMenu?.remove();
    openMenu = null;
    menuButton?.setAttribute("aria-expanded", "false");
    menuButton = null;
  }
  const outside = (event) => {
    if (openMenu && !openMenu.contains(event.target) && !event.target.closest(".row-more")) closeMenu();
  };
  const onEscape = (event) => {
    if (event.key === "Escape" && openMenu) {
      const button = menuButton;
      closeMenu();
      button?.focus();
    }
  };
  const onMove = (event) => {
    // A short viewport can make the menu itself scrollable; keep it open while scrolling it.
    if (event.target instanceof Element && openMenu?.contains(event.target)) return;
    closeMenu();
  };
  document.addEventListener("click", outside);
  document.addEventListener("keydown", onEscape);
  addEventListener("resize", onMove);
  addEventListener("scroll", onMove, true);

  function moreButton(label, items, variant = "") {
    const button = h(
      "button",
      { type: "button", class: `row-more ${variant}`.trim(), "aria-label": label, "aria-haspopup": "menu", "aria-expanded": "false" },
      kebab(),
    );
    const holder = h("div", { class: "row-more-holder" }, button);
    button.addEventListener("click", () => {
      const wasOpen = menuButton === button;
      closeMenu();
      if (wasOpen) return;
      openMenu = h(
        "div",
        { class: "row-menu", role: "menu" },
        items.map(([text, action, danger]) =>
          h(
            "button",
            {
              type: "button",
              role: "menuitem",
              class: `menu-item${danger ? " menu-item-danger" : ""}`,
              onClick: () => {
                closeMenu();
                action();
              },
            },
            text,
          ),
        ),
      );
      document.body.append(openMenu);
      const anchor = button.getBoundingClientRect();
      const width = openMenu.offsetWidth;
      const height = openMenu.offsetHeight;
      const viewportWidth = document.documentElement.clientWidth;
      const viewportHeight = document.documentElement.clientHeight;
      const below = anchor.bottom + 4 + height <= viewportHeight - 8;
      const top = below ? anchor.bottom + 4 : anchor.top - 4 - height;
      // Prefer right alignment with the button, but keep both edges inside the viewport.
      openMenu.style.left = `${Math.max(8, Math.min(anchor.right - width, viewportWidth - width - 8))}px`;
      openMenu.style.top = `${Math.max(8, Math.min(top, viewportHeight - height - 8))}px`;
      menuButton = button;
      button.setAttribute("aria-expanded", "true");
      openMenu.querySelector("button")?.focus({ preventScroll: true });
    });
    return holder;
  }

  function folderPicker(selected, exclude) {
    return h(
      "select",
      { id: "move-target", class: "outline-select outline-select-block" },
      h("option", { value: "" }, "Top level (no folder)"),
      catalog.folderOptions(state.folders, { exclude }).map((folder) =>
        h("option", { value: folder.id, selected: folder.id === selected }, folder.label),
      ),
    );
  }

  // Files: Rename (title), Move (folder), Trash (with Undo) ------------------------------------
  async function renameDocument(doc) {
    const name = field({ id: "rename-name", label: "Name", input: h("input", { type: "text", maxlength: 255, value: documentTitle(doc), required: true }) });
    const renamed = await openDialog({
      title: "Rename document",
      body: [name.element],
      confirmLabel: "Rename",
      onConfirm: async () => {
        const value = name.input.value.trim();
        if (!value) throw new Error("Enter a name.");
        await api(`/documents/${doc.id}`, { method: "PATCH", body: { title: value } });
      },
    });
    if (renamed) await load();
  }

  async function moveDocument(doc) {
    const select = folderPicker(doc.folder_id, new Set());
    const moved = await openDialog({
      title: `Move “${documentTitle(doc)}”`,
      body: [h("label", { for: "move-target", class: "field-label" }, "Move to"), select],
      confirmLabel: "Move",
      onConfirm: () => api(`/documents/${doc.id}`, { method: "PATCH", body: { folder_id: select.value || null } }),
    });
    if (moved) {
      toast("Document moved.");
      await reloadAll();
    }
  }

  async function trashDocument(doc) {
    try {
      await api(`/documents/${doc.id}`, { method: "DELETE" });
      toast(`Moved “${documentTitle(doc)}” to trash.`, {
        action: {
          label: "Undo",
          onClick: async () => {
            try {
              await api(`/documents/${doc.id}/restore`, { method: "POST" });
              toast(`Restored “${documentTitle(doc)}”.`);
              await reloadAll();
            } catch (error) {
              toast(error.friendly, { tone: "error" });
            }
          },
        },
      });
      await reloadAll();
    } catch (error) {
      toast(error.friendly, { tone: "error" });
    }
  }

  // Swatches are native radio buttons, so arrow keys and screen readers work as usual.
  function colorPicker(selected) {
    return h(
      "fieldset",
      { class: "color-picker" },
      h("legend", { class: "field-label" }, "Color"),
      h(
        "div",
        { class: "swatches" },
        Object.entries(FOLDER_COLORS).map(([key, [, body, label]]) =>
          h(
            "label",
            { class: "swatch", title: label },
            h("input", { type: "radio", name: "folder-color", value: key, checked: key === selected, class: "visually-hidden" }),
            h("span", { class: "swatch-chip", style: { background: body }, "aria-hidden": "true" }),
            h("span", { class: "visually-hidden" }, label),
          ),
        ),
      ),
    );
  }

  function folderDialog({ title, value = "", color = "olive", confirmLabel, request }) {
    const name = field({ id: "folder-name", label: "Name", input: h("input", { type: "text", maxlength: 100, value, required: true }) });
    const picker = colorPicker(color);
    return openDialog({
      title,
      body: [name.element, picker],
      confirmLabel,
      onConfirm: async () => {
        if (!name.input.value.trim()) throw new Error("Enter a name.");
        const chosen = picker.querySelector("input:checked")?.value || "olive";
        try {
          await request(name.input.value.trim(), chosen);
        } catch (error) {
          if (error instanceof ApiError && error.status === 409) throw new Error("A folder with this name already exists here.");
          throw error;
        }
      },
    });
  }

  async function newFolder() {
    const parentId = state.folderId || null;
    const created = await folderDialog({
      title: parentId ? `New folder in “${currentFolder()?.name || "this folder"}”` : "New folder",
      confirmLabel: "Create",
      request: (name, color) => api("/folders", { method: "POST", body: { name, color, parent_id: parentId } }),
    });
    if (created) {
      toast("Folder created.");
      await reloadAll();
    }
  }

  // Folders: Rename (name and color), Move (into another folder), Trash ------------------------
  async function renameFolder(folder) {
    const saved = await folderDialog({
      title: "Rename folder",
      value: folder.name,
      color: folder.color,
      confirmLabel: "Save",
      request: (name, color) => api(`/folders/${folder.id}`, { method: "PATCH", body: { name, color } }),
    });
    if (saved) await reloadAll();
  }

  async function moveFolder(folder) {
    // A folder can't go into itself or its own subfolders.
    const select = folderPicker(folder.parent_id, catalog.folderSubtree(state.folders, folder.id));
    const moved = await openDialog({
      title: `Move folder “${folder.name}”`,
      body: [h("label", { for: "move-target", class: "field-label" }, "Move into"), select],
      confirmLabel: "Move",
      onConfirm: async () => {
        try {
          await api(`/folders/${folder.id}`, { method: "PATCH", body: { parent_id: select.value || null } });
        } catch (error) {
          if (error instanceof ApiError && error.status === 409) {
            throw new Error(
              error.code === "invalid_move"
                ? "A folder can't be moved into itself or one of its subfolders."
                : "The destination already has a folder with this name.",
            );
          }
          throw error;
        }
      },
    });
    if (moved) {
      toast("Folder moved.");
      await reloadAll();
    }
  }

  async function trashFolder(folder) {
    const subtree = catalog.folderSubtree(state.folders, folder.id);
    const subfolders = subtree.size - 1;
    const documents = state.folders.filter((item) => subtree.has(item.id)).reduce((sum, item) => sum + item.document_count, 0);
    const parts = [
      documents ? `${plural(documents, "document")} will go to trash (restorable for 30 days, back at the top level).` : "It contains no documents.",
      subfolders ? `The folder and its ${plural(subfolders, "subfolder")} will be removed.` : "The folder will be removed.",
    ];
    const trashed = await openDialog({
      title: `Move “${folder.name}” to trash?`,
      body: [h("p", { class: "muted" }, parts.join(" "))],
      confirmLabel: "Move to trash",
      danger: true,
      onConfirm: () => api(`/folders/${folder.id}/trash`, { method: "POST" }),
    });
    if (trashed) {
      toast(`Moved “${folder.name}” to trash.`);
      if (subtree.has(state.folderId)) state.folderId = folder.parent_id || "";
      syncUrl();
      await reloadAll();
    }
  }

  const fileActions = (doc) => [
    ["Rename", () => renameDocument(doc)],
    ["Move", () => moveDocument(doc)],
    ["Trash", () => trashDocument(doc), true],
  ];
  const folderActions = (folder) => [
    ["Rename", () => renameFolder(folder)],
    ["Move", () => moveFolder(folder)],
    ["Trash", () => trashFolder(folder), true],
  ];
  const itemCount = (folder) => plural(folder.document_count + folder.folder_count, "item");

  // Rendering -------------------------------------------------------------------------------
  const me = () => h("span", { class: "owner" }, h("span", { class: "owner-avatar", "aria-hidden": "true" }, initials(session.user)), "me");

  function visibleFolders() {
    if (!showFolders()) return [];
    const parent = state.folderId || null;
    const sorted = state.folders.filter((folder) => (folder.parent_id || null) === parent).sort((a, b) => a.name.localeCompare(b.name));
    return state.sort === "nameDesc" ? sorted.reverse() : sorted;
  }

  function iconsView(folders, docs) {
    return h(
      "div",
      { class: "tile-grid" },
      folders.map((folder) =>
        h(
          "div",
          { class: "tile-wrap" },
          h(
            "button",
            { type: "button", class: "tile", onClick: () => openFolder(folder.id) },
            folderTile(folder.name, folder.color),
            h("span", { class: "tile-name" }, folder.name),
            h("span", { class: "tile-meta" }, itemCount(folder)),
          ),
          moreButton(`Actions for folder ${folder.name}`, folderActions(folder), "tile-more"),
        ),
      ),
      docs.map((doc) =>
        h(
          "div",
          { class: "tile-wrap" },
          h(
            "a",
            { class: "tile", href: `#/documents/${doc.id}` },
            documentTile(),
            h("span", { class: "tile-name tile-clamp" }, documentTitle(doc)),
            h("span", { class: "tile-meta" }, formatDate(doc.document_date || doc.created_at)),
          ),
          moreButton(`Actions for ${documentTitle(doc)}`, fileActions(doc), "tile-more"),
        ),
      ),
    );
  }

  function listView(folders, docs) {
    const sortButton = h(
      "button",
      {
        type: "button",
        class: "sort-name",
        onClick: () => {
          state.sort = state.sort === "name" ? "nameDesc" : "name";
          drawChrome();
          load();
        },
      },
      "Name ",
      h("span", { class: "sort-arrow", "aria-hidden": "true" }, state.sort === "name" ? "↑" : state.sort === "nameDesc" ? "↓" : "↕"),
    );
    return h(
      "div",
      { class: "file-table-wrap" },
      h(
        "div",
        { class: "file-table", role: "table", "aria-label": "Folder contents" },
        h(
          "div",
          { class: "file-row file-head", role: "row" },
          h("span", { role: "columnheader", "aria-sort": state.sort === "name" ? "ascending" : state.sort === "nameDesc" ? "descending" : "none" }, sortButton),
          h("span", { role: "columnheader" }, "Owner"),
          h("span", { role: "columnheader" }, "Modified"),
          h("span", { role: "columnheader" }, "File size"),
          h("span", { role: "columnheader", class: "visually-hidden" }, "Actions"),
        ),
        folders.map((folder) =>
          h(
            "div",
            { class: "file-row", role: "row" },
            h("button", { type: "button", role: "cell", class: "file-name", onClick: () => openFolder(folder.id) }, folderSmall(folder.color), h("span", {}, folder.name)),
            h("span", { role: "cell" }, me()),
            h("span", { role: "cell", class: "file-cell" }, formatDate(folder.last_added_at || folder.created_at)),
            h("span", { role: "cell", class: "file-cell" }, itemCount(folder)),
            h("span", { role: "cell" }, moreButton(`Actions for folder ${folder.name}`, folderActions(folder))),
          ),
        ),
        docs.map((doc) =>
          h(
            "div",
            { class: "file-row", role: "row" },
            h("a", { role: "cell", class: "file-name", href: `#/documents/${doc.id}` }, fileSmall(doc.media_type), h("span", {}, documentTitle(doc))),
            h("span", { role: "cell" }, me()),
            h("span", { role: "cell", class: "file-cell" }, formatDate(doc.updated_at)),
            h("span", { role: "cell", class: "file-cell" }, formatBytes(doc.size_bytes)),
            h("span", { role: "cell" }, moreButton(`Actions for ${documentTitle(doc)}`, fileActions(doc))),
          ),
        ),
      ),
    );
  }

  function draw() {
    closeMenu();
    if (state.error) {
      replace(content, h("div", { class: "empty" }, h("p", {}, state.error), h("button", { type: "button", class: "btn btn-outline", onClick: () => load() }, "Try again")));
      more.hidden = true;
      return;
    }
    if (state.loading && !state.items.length) {
      replace(content, h("p", { class: "empty muted" }, "Loading…"));
      return;
    }
    const folders = visibleFolders();
    const docs = state.items;
    if (!folders.length && !docs.length) {
      const message = filtering()
        ? "No documents match these filters."
        : state.folderId
          ? "This folder is empty."
          : "No documents yet.";
      replace(
        content,
        h(
          "div",
          { class: "empty" },
          h("p", { class: "muted" }, message),
          !filtering() ? h("a", { href: uploadLink.getAttribute("href"), class: "btn btn-primary" }, "Upload documents") : null,
        ),
      );
      more.hidden = true;
      return;
    }
    replace(content, state.view === "list" ? listView(folders, docs) : iconsView(folders, docs));
    more.hidden = docs.length >= state.total;
  }

  let requestId = 0;
  async function load({ append = false } = {}) {
    const current = ++requestId;
    if (!append) {
      state.loading = true;
      state.error = null;
      state.items = [];
      draw();
    }
    const [sortBy, sortOrder] = SORTS[state.sort];
    const placement = state.folderId ? { folder_id: state.folderId } : filtering() ? {} : { without_folder: true };
    try {
      const result = await api("/documents", {
        signal,
        query: {
          limit: PAGE_SIZE,
          offset: append ? state.items.length : 0,
          sort_by: sortBy,
          sort_order: sortOrder,
          document_type: state.type || undefined,
          tag_ids: state.tag || undefined,
          ...dateRange(state.date),
          ...placement,
        },
      });
      if (current !== requestId) return;
      state.items = append ? [...state.items, ...result.items] : result.items;
      state.total = result.total;
    } catch (error) {
      if (error.name === "AbortError" || current !== requestId) return;
      state.error = error.friendly || "Couldn't load your documents.";
    } finally {
      if (current === requestId) state.loading = false;
    }
    draw();
  }

  async function loadCatalog() {
    const [folders, tags, types] = await Promise.all([
      catalog.folders({ signal, fresh: true }),
      catalog.tags({ signal, fresh: true }),
      api("/document-types", { signal }),
    ]);
    state.folders = folders;
    state.tags = tags;
    state.types = types;
    if (state.folderId && !currentFolder()) {
      toast("That folder no longer exists.", { tone: "error" });
      state.folderId = "";
      syncUrl();
    }
    if (state.type && !types.includes(state.type)) state.type = "";
    drawChrome();
  }

  async function reloadAll() {
    try {
      await loadCatalog();
    } catch (error) {
      if (error.name !== "AbortError") toast(error.friendly || "Couldn't refresh folders.", { tone: "error" });
    }
    await load();
  }

  main.append(
    h(
      "div",
      { class: "documents" },
      h(
        "div",
        { class: "documents-head" },
        h("h1", { class: "display display-docs" }, "Documents"),
        h("div", { class: "button-row" }, h("button", { type: "button", class: "btn btn-soft", onClick: newFolder }, "+ New folder"), uploadLink),
      ),
      h("div", { class: "documents-toolbar" }, toolbar, viewToggle),
      crumbs,
      note,
      content,
      h("div", { class: "results-foot" }, more),
    ),
  );

  syncUrl();
  drawChrome();
  reloadAll();

  return {
    title: "Documents",
    cleanup() {
      closeMenu();
      document.removeEventListener("click", outside);
      document.removeEventListener("keydown", onEscape);
      removeEventListener("resize", onMove);
      removeEventListener("scroll", onMove, true);
    },
  };
}
