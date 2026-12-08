import { api } from "../api.js";
import * as catalog from "../catalog.js";
import { h, replace } from "../dom.js";
import { icon } from "../icons.js";
import { documentTitle, formatBytes, formatDate, mediaLabel, plural } from "../format.js";
import { ACTIVE_STATUSES, poller, statusBadge } from "../status.js";

const PAGE_SIZE = 20;
const VIEW_KEY = "folio.libraryView";
const BROWSE_SORTS = {
  newest: ["created_at", "desc", "Newest uploads"],
  oldest: ["created_at", "asc", "Oldest uploads"],
  title: ["name", "asc", "Name A–Z"],
  dated: ["document_date", "desc", "Document date"],
};
const SEARCH_SORTS = {
  relevance: ["relevance", "desc", "Best match"],
  dated: ["document_date", "desc", "Document date"],
  newest: ["created_at", "desc", "Newest uploads"],
};

function storedView() {
  try {
    return localStorage.getItem(VIEW_KEY) === "grid" ? "grid" : "list";
  } catch {
    return "list";
  }
}

function pagesLabel(doc) {
  return doc.page_count ? plural(doc.page_count, "page") : formatBytes(doc.size_bytes);
}

/** Wrap query words found in a plain-text snippet in <mark>, without parsing any HTML. */
export function highlight(text, query) {
  const words = (query.match(/[\p{L}\p{N}]+/gu) || []).filter((word) => word.length > 1);
  if (!words.length) return [text];
  const escaped = words.map((word) => word.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  const pattern = new RegExp(`(${escaped.join("|")})`, "giu");
  return text.split(pattern).map((part, index) => (index % 2 ? h("mark", {}, part) : part));
}

// Date inputs give local days; the API's upload filter takes instants (inclusive).
function startOfDay(value) {
  return value ? new Date(`${value}T00:00:00`).toISOString() : undefined;
}

function endOfDay(value) {
  return value ? new Date(`${value}T23:59:59.999`).toISOString() : undefined;
}

export function renderLibrary({ main, signal, query }) {
  const state = {
    q: query.get("q") || "",
    sort: query.get("sort") || "",
    folderId: query.get("folder_id") || "",
    tagIds: query.getAll("tag_ids"),
    documentType: query.get("document_type") || "",
    uploadedFrom: query.get("uploaded_from") || "",
    uploadedTo: query.get("uploaded_to") || "",
    dateFrom: query.get("document_date_from") || "",
    dateTo: query.get("document_date_to") || "",
    view: storedView(),
    items: [],
    total: 0,
    loading: true,
    error: null,
    folders: [],
    tags: [],
    types: [],
  };
  const searching = () => Boolean(state.q);
  const sorts = () => (searching() ? SEARCH_SORTS : BROWSE_SORTS);
  if (!sorts()[state.sort]) state.sort = Object.keys(sorts())[0];

  // Keep filters in the URL so "back" from a result returns to the same search.
  function syncUrl() {
    const params = new URLSearchParams();
    const values = {
      q: state.q,
      sort: state.sort === Object.keys(sorts())[0] ? "" : state.sort,
      folder_id: state.folderId,
      document_type: state.documentType,
      uploaded_from: state.uploadedFrom,
      uploaded_to: state.uploadedTo,
      document_date_from: state.dateFrom,
      document_date_to: state.dateTo,
    };
    for (const [key, value] of Object.entries(values)) if (value) params.set(key, value);
    for (const tag of state.tagIds) params.append("tag_ids", tag);
    const suffix = params.toString();
    history.replaceState(null, "", `#/library${suffix ? `?${suffix}` : ""}`);
  }

  // Search form -------------------------------------------------------------------------------
  const searchInput = h("input", {
    id: "library-search",
    type: "search",
    value: state.q,
    placeholder: "Search the words inside your documents",
    maxlength: 500,
  });
  const searchForm = h(
    "form",
    {
      class: "search-bar",
      role: "search",
      onSubmit: (event) => {
        event.preventDefault();
        const next = searchInput.value.trim();
        if (next !== state.q) {
          state.q = next;
          state.sort = Object.keys(sorts())[0];
        }
        refreshControls();
        load();
      },
    },
    h("span", { class: "search-icon", "aria-hidden": "true" }, icon("search", 20)),
    h("label", { for: "library-search", class: "visually-hidden" }, "Search inside your documents"),
    searchInput,
    h("button", { type: "submit", class: "btn btn-primary" }, "Search"),
  );

  // Filters ---------------------------------------------------------------------------------
  const folderSelect = h("select", { class: "pill-select", id: "filter-folder", "aria-label": "Folder" });
  const tagSelect = h("select", { class: "pill-select", id: "filter-tag", "aria-label": "Add a tag filter" });
  const typeSelect = h("select", { class: "pill-select", id: "filter-type", "aria-label": "Document type" });
  const sortSelect = h("select", { class: "pill-select", id: "library-sort", "aria-label": "Sort" });
  const datesToggle = h("button", { type: "button", class: "pill-select dates-toggle", "aria-expanded": "false", "aria-controls": "date-filters" }, "Dates");
  const dateInput = (value, label, key) =>
    h("label", { class: "date-field" }, h("span", {}, label), h("input", { type: "date", value, dataset: { key } }));
  const datePanel = h(
    "div",
    { class: "date-panel", id: "date-filters", hidden: true },
    h(
      "fieldset",
      {},
      h("legend", {}, "Uploaded (when you added it)"),
      dateInput(state.uploadedFrom, "From", "uploadedFrom"),
      dateInput(state.uploadedTo, "To", "uploadedTo"),
    ),
    h(
      "fieldset",
      {},
      h("legend", {}, "Document date (written on it)"),
      dateInput(state.dateFrom, "From", "dateFrom"),
      dateInput(state.dateTo, "To", "dateTo"),
    ),
  );
  const tagChips = h("div", { class: "chip-row", "aria-label": "Selected tags" });
  const clearLink = h("button", { type: "button", class: "link-button", hidden: true }, "Clear filters");

  datesToggle.addEventListener("click", () => {
    datePanel.hidden = !datePanel.hidden;
    datesToggle.setAttribute("aria-expanded", String(!datePanel.hidden));
  });
  datePanel.addEventListener("change", (event) => {
    const key = event.target.dataset.key;
    if (!key) return;
    state[key] = event.target.value;
    refreshControls();
    load();
  });
  folderSelect.addEventListener("change", () => {
    state.folderId = folderSelect.value;
    refreshControls();
    load();
  });
  tagSelect.addEventListener("change", () => {
    if (tagSelect.value && !state.tagIds.includes(tagSelect.value)) state.tagIds.push(tagSelect.value);
    tagSelect.value = "";
    refreshControls();
    load();
  });
  typeSelect.addEventListener("change", () => {
    state.documentType = typeSelect.value;
    refreshControls();
    load();
  });
  sortSelect.addEventListener("change", () => {
    state.sort = sortSelect.value;
    syncUrl();
    load();
  });
  clearLink.addEventListener("click", () => {
    Object.assign(state, {
      folderId: "",
      tagIds: [],
      documentType: "",
      uploadedFrom: "",
      uploadedTo: "",
      dateFrom: "",
      dateTo: "",
    });
    for (const input of datePanel.querySelectorAll("input")) input.value = "";
    refreshControls();
    load();
  });

  function filtersActive() {
    return Boolean(
      state.folderId ||
        state.tagIds.length ||
        state.documentType ||
        state.uploadedFrom ||
        state.uploadedTo ||
        state.dateFrom ||
        state.dateTo,
    );
  }

  function refreshControls() {
    replace(
      folderSelect,
      h("option", { value: "" }, "All folders"),
      catalog.folderOptions(state.folders).map((folder) => h("option", { value: folder.id, selected: folder.id === state.folderId }, folder.label)),
    );
    const types = state.documentType && !state.types.includes(state.documentType)
      ? [...state.types, state.documentType]
      : state.types;
    replace(
      typeSelect,
      h("option", { value: "" }, "Any type"),
      types.map((type) => h("option", { value: type, selected: type === state.documentType }, type)),
    );
    const available = state.tags.filter((tag) => !state.tagIds.includes(tag.id));
    replace(
      tagSelect,
      h("option", { value: "" }, state.tags.length ? "Add tag…" : "No tags yet"),
      available.map((tag) => h("option", { value: tag.id }, tag.name)),
    );
    tagSelect.disabled = !available.length;
    replace(
      tagChips,
      state.tagIds.map((id) => {
        const name = catalog.nameOf(state.tags, id) || "tag";
        return h(
          "button",
          {
            type: "button",
            class: "chip",
            "aria-pressed": "true",
            "aria-label": `Remove tag filter ${name}`,
            onClick: () => {
              state.tagIds = state.tagIds.filter((tag) => tag !== id);
              refreshControls();
              load();
            },
          },
          `#${name} ×`,
        );
      }),
    );
    replace(
      sortSelect,
      Object.entries(sorts()).map(([value, [, , label]]) => h("option", { value, selected: value === state.sort }, label)),
    );
    const dated = state.uploadedFrom || state.uploadedTo || state.dateFrom || state.dateTo;
    datesToggle.setAttribute("aria-pressed", String(Boolean(dated)));
    clearLink.hidden = !filtersActive();
    syncUrl();
  }

  // Results ---------------------------------------------------------------------------------
  const heading = h("h2", { class: "section-title", id: "results-heading" }, "Loading…");
  const body = h("div", { class: "results-body", "aria-live": "polite", "aria-busy": "true" });
  const more = h("button", { type: "button", class: "btn btn-outline", hidden: true, onClick: () => load({ append: true }) }, "Show more");
  const viewButtons = ["list", "grid"].map((view) =>
    h(
      "button",
      {
        type: "button",
        class: "segment",
        "aria-pressed": String(state.view === view),
        dataset: { view },
        onClick: () => {
          state.view = view;
          try {
            localStorage.setItem(VIEW_KEY, view);
          } catch {
            // Remembering the view is only a convenience.
          }
          for (const button of viewButtons) button.setAttribute("aria-pressed", String(button.dataset.view === view));
          draw();
        },
      },
      view === "list" ? "List" : "Grid",
    ),
  );
  const viewToggle = h("div", { class: "segmented", role: "group", "aria-label": "View" }, viewButtons);

  function listRow(doc) {
    const folder = catalog.folderPath(state.folders, doc.folder_id);
    return h(
      "a",
      { class: "doc-row", href: `#/documents/${doc.id}` },
      h(
        "div",
        { class: "doc-main" },
        h("span", { class: "doc-title" }, documentTitle(doc)),
        h("span", { class: "doc-sub" }, doc.title ? doc.original_filename : `${mediaLabel(doc.media_type)} · ${formatBytes(doc.size_bytes)}`),
        doc.tag_ids.length
          ? h("span", { class: "doc-tags" }, doc.tag_ids.map((id) => `#${catalog.nameOf(state.tags, id) || "tag"}`).join(" "))
          : null,
      ),
      h(
        "div",
        { class: "doc-meta" },
        h("span", {}, doc.document_type || mediaLabel(doc.media_type)),
        h(
          "span",
          { class: "muted" },
          [folder, doc.document_date ? formatDate(doc.document_date) : `Uploaded ${formatDate(doc.created_at)}`, pagesLabel(doc)]
            .filter(Boolean)
            .join(" · "),
        ),
        doc.status === "completed" ? null : statusBadge(doc.status),
      ),
    );
  }

  function gridCard(doc) {
    return h(
      "a",
      { class: "doc-card", href: `#/documents/${doc.id}` },
      h(
        "div",
        { class: "doc-thumb", "aria-hidden": "true" },
        h("span", { class: "thumb-line thumb-head" }),
        h("span", { class: "thumb-line" }),
        h("span", { class: "thumb-line" }),
        h("span", { class: "thumb-line thumb-mark" }),
        h("span", { class: "thumb-line thumb-short" }),
      ),
      h("span", { class: "doc-title" }, documentTitle(doc)),
      h(
        "span",
        { class: "doc-card-meta" },
        `${formatDate(doc.document_date || doc.created_at)} · ${pagesLabel(doc)}`,
        doc.status === "completed" ? null : statusBadge(doc.status),
      ),
    );
  }

  function resultRow(result) {
    return h(
      "a",
      { class: "doc-row", href: `#/documents/${result.document_id}?page=${result.page_number}` },
      h(
        "div",
        { class: "doc-main" },
        h("span", { class: "doc-title" }, result.document_title),
        h("span", { class: "doc-sub snippet" }, highlight(result.snippet, state.q)),
      ),
      h("div", { class: "doc-meta" }, h("span", {}, `Page ${result.page_number}`), h("span", { class: "muted" }, "Open this page ↗")),
    );
  }

  function draw() {
    body.setAttribute("aria-busy", String(state.loading));
    viewToggle.hidden = searching();
    if (state.error) {
      replace(
        body,
        h("div", { class: "empty" }, h("p", {}, state.error), h("button", { type: "button", class: "btn btn-outline", onClick: () => load() }, "Try again")),
      );
      more.hidden = true;
      return;
    }
    if (state.loading && !state.items.length) {
      replace(body, h("p", { class: "empty muted" }, searching() ? "Searching…" : "Loading your documents…"));
      return;
    }
    if (searching()) {
      heading.textContent = `${plural(state.total, "matching page")} for “${state.q}”`;
    } else {
      heading.textContent = `${plural(state.total, "document")}${filtersActive() ? " (filtered)" : ""}`;
    }
    if (!state.items.length) {
      const filtered = searching() || filtersActive();
      replace(
        body,
        filtered
          ? h(
              "div",
              { class: "empty" },
              h("p", {}, searching() ? "No page contains all of these words." : "No documents match these filters."),
              searching()
                ? h("p", { class: "muted" }, "Search matches word beginnings, including accents. Try fewer or different words, or clear the filters.")
                : null,
            )
          : h(
              "div",
              { class: "empty" },
              h("p", { class: "empty-title" }, "Nothing here yet."),
              h("p", { class: "muted" }, "Upload a scan or a PDF and its text will be ready to search here."),
              h("a", { href: "#/processing", class: "btn btn-primary" }, "Upload your first document"),
            ),
      );
      more.hidden = true;
      return;
    }
    replace(
      body,
      searching()
        ? h("div", { class: "doc-list" }, state.items.map(resultRow))
        : state.view === "grid"
          ? h("div", { class: "doc-grid" }, state.items.map(gridCard))
          : h("div", { class: "doc-list" }, state.items.map(listRow)),
    );
    more.hidden = state.items.length >= state.total;
  }

  function filterQuery() {
    const [sortBy, sortOrder] = sorts()[state.sort];
    return {
      folder_id: state.folderId || undefined,
      tag_ids: state.tagIds.length ? state.tagIds : undefined,
      document_type: state.documentType || undefined,
      uploaded_from: startOfDay(state.uploadedFrom),
      uploaded_to: endOfDay(state.uploadedTo),
      document_date_from: state.dateFrom || undefined,
      document_date_to: state.dateTo || undefined,
      sort_by: sortBy,
      sort_order: sortOrder,
    };
  }

  let requestId = 0;
  async function load({ append = false, silent = false } = {}) {
    const current = ++requestId;
    const offset = append ? state.items.length : 0;
    // A silent refresh re-reads everything already shown so statuses update in place.
    const limit = silent ? Math.min(100, Math.max(PAGE_SIZE, state.items.length)) : PAGE_SIZE;
    if (!silent) {
      state.loading = true;
      state.error = null;
      if (!append) state.items = [];
      draw();
    }
    more.disabled = true;
    try {
      const result = searching()
        ? await api("/search", { signal, query: { q: state.q, limit, offset, ...filterQuery() } })
        : await api("/documents", { signal, query: { limit, offset, ...filterQuery() } });
      if (current !== requestId) return;
      state.items = append ? [...state.items, ...result.items] : result.items;
      state.total = result.total;
      state.error = null;
    } catch (error) {
      if (error.name === "AbortError" || current !== requestId) return;
      if (!silent) {
        state.error = error.status === 422 ? "Check the filters: a date range may be reversed." : error.friendly || "Couldn't load your documents.";
      }
    } finally {
      if (current === requestId) {
        state.loading = false;
        more.disabled = false;
      }
    }
    draw();
    refresher.schedule();
  }

  const refresher = poller(() => load({ silent: true }), {
    interval: 3000,
    shouldContinue: () => !searching() && state.items.some((doc) => ACTIVE_STATUSES.has(doc.status)),
  });

  api("/usage", { signal })
    .then((usage) => {
      if (usage.documents) searchInput.placeholder = `Search the words inside ${usage.documents.toLocaleString("en")} ${usage.documents === 1 ? "document" : "documents"}`;
    })
    .catch(() => {});

  Promise.all([catalog.folders({ signal, fresh: true }), catalog.tags({ signal, fresh: true }), api("/document-types", { signal })])
    .then(([folders, tags, types]) => {
      state.folders = folders;
      state.tags = tags;
      state.types = types;
      refreshControls();
      if (state.items.length) draw();
    })
    .catch(() => {});

  main.append(
    h(
      "div",
      { class: "library" },
      h("h1", { class: "display library-title" }, "Search"),
      h(
        "section",
        { class: "sage-panel library-panel", "aria-label": "Search and filters" },
        searchForm,
        h(
          "div",
          { class: "chip-row filter-row" },
          folderSelect,
          tagSelect,
          typeSelect,
          datesToggle,
          sortSelect,
          clearLink,
        ),
        tagChips,
        datePanel,
      ),
      h(
        "section",
        { class: "results-card", "aria-labelledby": "results-heading" },
        h("div", { class: "results-head" }, h("div", { class: "stack-sm" }, heading), viewToggle),
        body,
        h("div", { class: "results-foot" }, more),
      ),
    ),
  );

  refreshControls();
  load();
  return { title: "Search", cleanup: () => refresher.stop() };
}
