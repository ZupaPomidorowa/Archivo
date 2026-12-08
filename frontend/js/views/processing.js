import { ApiError, api } from "../api.js";
import * as catalog from "../catalog.js";
import { h, replace } from "../dom.js";
import { formatBytes, plural } from "../format.js";
import { icon } from "../icons.js";
import { session } from "../session.js";
import { ACTIVE_STATUSES, poller, statusBadge } from "../status.js";
import { toast } from "../toast.js";
import { ACCEPT_ATTRIBUTE, uploads } from "../uploads.js";
import { ocrOptions } from "./ocr_options.js";

const JOB_LIMIT = 50;
const TABS = [
  ["all", "All"],
  ["active", "Active"],
  ["attention", "Needs attention"],
  ["done", "Done"],
];

function progressCell(value, tone = "busy") {
  if (value === null || value === undefined) {
    return h("div", { class: "queue-progress" }, h("span", { class: "muted" }, "—"));
  }
  const rounded = Math.round(value);
  return h(
    "div",
    { class: "queue-progress" },
    h(
      "div",
      { class: "progress", role: "progressbar", "aria-label": "Progress", "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": String(rounded) },
      h("div", { class: `progress-bar progress-${tone}`, style: { width: `${rounded}%` } }),
    ),
    h("span", { class: "progress-value" }, `${rounded}%`),
  );
}

function actionButton(label, onClick, { primary = false } = {}) {
  return h("button", { type: "button", class: `btn btn-sm ${primary ? "btn-primary" : "btn-outline"}`, onClick }, label);
}

const MAX_FOLDER_FILES = 1000;
// Operating-system clutter inside folders is skipped silently instead of listed as errors.
const IGNORED_NAMES = /^(\.|thumbs\.db$|desktop\.ini$|__macosx$)/i;

function ignored(path) {
  return path.split("/").some((part) => IGNORED_NAMES.test(part));
}

// A dropped directory is read recursively; readEntries returns batches until an empty one.
async function readEntry(entry, prefix, out) {
  if (out.length >= MAX_FOLDER_FILES) return;
  if (entry.isFile) {
    const file = await new Promise((resolve, reject) => entry.file(resolve, reject));
    out.push({ file, path: `${prefix}${file.name}` });
    return;
  }
  const reader = entry.createReader();
  for (;;) {
    const batch = await new Promise((resolve, reject) => reader.readEntries(resolve, reject));
    if (!batch.length) return;
    for (const child of batch) await readEntry(child, `${prefix}${entry.name}/`, out);
  }
}

/** Split a drop into loose files and folders: { files, groups: Map(folder name -> [{file, path}]) }. */
async function readDroppedFiles(event) {
  const files = [];
  const directories = [];
  const items = event.dataTransfer?.items;
  if (items && items.length && typeof items[0].webkitGetAsEntry === "function") {
    // Entries must be taken synchronously, before the drop event ends.
    for (const item of items) {
      if (item.kind !== "file") continue;
      const entry = item.webkitGetAsEntry();
      if (entry?.isDirectory) directories.push(entry);
      else {
        const file = item.getAsFile();
        if (file) files.push(file);
      }
    }
  } else {
    files.push(...(event.dataTransfer?.files || []));
  }
  const groups = new Map();
  for (const directory of directories) {
    const found = [];
    await readEntry(directory, "", found);
    groups.set(directory.name, found);
  }
  return { files, groups };
}

/**
 * Queue folder uploads. Each top-level folder maps to an archive folder of the same name
 * (created if needed). Archive folders are flat, so files in subfolders join the top-level
 * folder; their relative path is shown for reference only, never used as a storage path.
 * Returns [{ name, folder, count, skipped, capped, error }] for user feedback.
 */
export async function queueFolders(groups, options = {}) {
  const results = [];
  for (const [name, entries] of groups) {
    const usable = entries.filter((entry) => !ignored(entry.path));
    const result = { name, folder: null, count: usable.length, skipped: entries.length - usable.length, capped: entries.length >= MAX_FOLDER_FILES, error: null };
    results.push(result);
    if (!usable.length) continue;
    try {
      result.folder = await catalog.ensure("folders", name);
    } catch (error) {
      result.error = error.friendly || "try again";
      continue;
    }
    const paths = new Map(usable.map((entry) => [entry.file, entry.path]));
    uploads.add(
      usable.map((entry) => entry.file),
      { ...options, folderId: result.folder.id, folderName: result.folder.name, paths },
    );
  }
  return results;
}

/** Group <input webkitdirectory> files by their top-level folder. */
export function groupByFolder(fileList) {
  const groups = new Map();
  for (const file of fileList) {
    const path = file.webkitRelativePath || file.name;
    const top = path.includes("/") ? path.split("/")[0] : "Upload";
    if (!groups.has(top)) groups.set(top, []);
    groups.get(top).push({ file, path });
  }
  return groups;
}

export function renderProcessing({ main, signal, navigate, query }) {
  const state = { tab: "all", jobs: [], totalJobs: 0, documents: new Map(), error: null, loaded: false };
  const pendingDocuments = new Set();
  // Ignore snapshots from polls that started before a successful cancel/trash request.
  const removedDocuments = new Set();

  // Upload panel ----------------------------------------------------------------------------
  const fileInput = h("input", {
    type: "file",
    multiple: true,
    accept: ACCEPT_ATTRIBUTE,
    class: "visually-hidden",
    tabindex: "-1",
    "aria-hidden": "true",
    onChange: (event) => {
      addFiles([...event.target.files]);
      event.target.value = "";
    },
  });
  const folderInput = h("input", {
    type: "file",
    multiple: true,
    webkitdirectory: true,
    class: "visually-hidden",
    tabindex: "-1",
    "aria-hidden": "true",
    onChange: (event) => {
      addFolders(groupByFolder([...event.target.files]));
      event.target.value = "";
    },
  });
  const folderSupported = "webkitdirectory" in HTMLInputElement.prototype;
  const options = ocrOptions({ signal });
  const { mode: textType, language, advancedPanel } = options;
  const destination = h("select", { id: "upload-folder", class: "pill-select pill-select-white" }, h("option", { value: "" }, "No folder"));
  catalog
    .folders({ signal, fresh: true })
    .then((list) => {
      // "Upload" from inside a folder on the Documents page preselects that folder.
      const preselected = query?.get("folder");
      for (const item of catalog.folderOptions(list)) {
        destination.append(h("option", { value: item.id, selected: item.id === preselected }, item.label));
      }
    })
    .catch(() => {});
  // One button for both: a browser file picker cannot select files and folders together,
  // so the button opens a small menu when folders are supported.
  const chooseMenu = h(
    "div",
    { class: "choose-menu", id: "choose-menu", role: "menu", hidden: true },
    h("button", { type: "button", role: "menuitem", class: "menu-item", onClick: () => pick(fileInput) }, "Files"),
    h("button", { type: "button", role: "menuitem", class: "menu-item", onClick: () => pick(folderInput) }, "Folder"),
  );
  const chooseButton = h(
    "button",
    {
      type: "button",
      class: "btn btn-primary",
      "aria-haspopup": folderSupported ? "menu" : null,
      "aria-expanded": "false",
      "aria-controls": "choose-menu",
      onClick: () => {
        if (!folderSupported) return fileInput.click();
        setChooseOpen(chooseMenu.hidden);
        if (!chooseMenu.hidden) chooseMenu.querySelector(".menu-item").focus();
      },
    },
    "Choose files or folder",
  );
  const chooser = h("div", { class: "choose" }, chooseButton, folderSupported ? chooseMenu : null);
  function setChooseOpen(open) {
    chooseMenu.hidden = !open;
    chooseButton.setAttribute("aria-expanded", String(open));
  }
  function pick(input) {
    setChooseOpen(false);
    input.click();
  }
  const closeChooser = (event) => {
    if (!chooseMenu.hidden && !chooser.contains(event.target)) setChooseOpen(false);
  };
  const closeChooserOnEscape = (event) => {
    if (event.key === "Escape" && !chooseMenu.hidden) {
      setChooseOpen(false);
      chooseButton.focus();
    }
  };
  document.addEventListener("click", closeChooser);
  document.addEventListener("keydown", closeChooserOnEscape);
  const dropzone = h(
    "div",
    { class: "dropzone" },
    h("span", { class: "dropzone-title" }, "Drag files or whole folders here"),
    h(
      "div",
      { class: "button-row" },
      chooser,
      h("a", { href: "#/scan", class: "btn btn-outline" }, "Scan with phone ↗"),
    ),
    fileInput,
    folderInput,
  );

  let selected = [];
  let starting = false;
  const selection = h("div", { class: "upload-selection", hidden: true });
  const startButton = h("button", { type: "button", class: "btn btn-primary upload-start", disabled: true, onClick: startSelected }, "Start");

  function drawSelection() {
    selection.hidden = selected.length === 0;
    startButton.disabled = starting || selected.length === 0;
    startButton.textContent = starting ? "Starting…" : "Start";
    replace(selection,
      h("p", { class: "upload-selection-title", role: "status" }, `${plural(selected.length, "file")} selected`),
      h("ul", { class: "upload-selection-list" }, selected.map((entry) => {
        const problem = uploads.precheck(entry.file);
        return h("li", { class: "upload-selection-item" },
          h("div", { class: "upload-selection-info" },
            h("span", { class: "upload-selection-name" }, entry.path || entry.file.name),
            h("span", { class: "muted" }, problem || formatBytes(entry.file.size))),
          h("button", {
            type: "button", class: "btn btn-sm btn-outline queue-trash", disabled: starting,
            "aria-label": `Remove ${entry.file.name} from selection`, title: "Remove from selection",
            onClick: () => { selected = selected.filter((item) => item !== entry); drawSelection(); },
          }, icon("trash")));
      })),
    );
  }

  function addFiles(files) {
    selected.push(...files.map((file) => ({ file, path: file.name, folder: null })));
    drawSelection();
  }

  function addFolders(groups) {
    for (const [folder, entries] of groups) {
      const usable = entries.filter((entry) => !ignored(entry.path));
      selected.push(...usable.map((entry) => ({ ...entry, folder })));
      if (!usable.length) toast(`Folder “${folder}” has no files to upload.`, { tone: "error" });
      if (entries.length >= MAX_FOLDER_FILES) toast(`Folder “${folder}”: only the first ${MAX_FOLDER_FILES} files were selected.`);
    }
    drawSelection();
  }

  async function startSelected() {
    if (starting || !selected.length) return;
    starting = true;
    const batch = [...selected];
    const problem = options.problem();
    if (problem) {
      toast(problem, { tone: "error" });
      starting = false;
      return;
    }
    const ocrChoice = options.options();
    const folderId = destination.value || null;
    const folderName = folderId ? destination.selectedOptions[0]?.textContent : null;
    drawSelection();
    try {
      const loose = batch.filter((entry) => !entry.folder);
      if (loose.length) {
        uploads.add(loose.map((entry) => entry.file), { ...ocrChoice, folderId, folderName });
        selected = selected.filter((entry) => !loose.includes(entry));
      }
      const groups = new Map();
      for (const entry of batch.filter((entry) => entry.folder)) {
        if (!groups.has(entry.folder)) groups.set(entry.folder, []);
        groups.get(entry.folder).push(entry);
      }
      const results = await queueFolders(groups, ocrChoice);
      for (const result of results) {
        if (result.error) {
          toast(`Couldn't create the folder “${result.name}”: ${result.error}.`, { tone: "error" });
        } else {
          const sent = groups.get(result.name);
          selected = selected.filter((entry) => !sent.includes(entry));
          if (result.folder && ![...destination.options].some((option) => option.value === result.folder.id)) {
            destination.append(h("option", { value: result.folder.id }, result.folder.name));
          }
        }
      }
    } catch (error) {
      toast(error.friendly || "Couldn't start the upload. Try again.", { tone: "error" });
    } finally {
      starting = false;
      drawSelection();
    }
  }

  let dragDepth = 0;
  dropzone.addEventListener("dragenter", (event) => {
    event.preventDefault();
    dragDepth += 1;
    dropzone.classList.add("is-dragging");
  });
  dropzone.addEventListener("dragover", (event) => {
    event.preventDefault();
    event.dataTransfer.dropEffect = "copy";
  });
  dropzone.addEventListener("dragleave", () => {
    dragDepth = Math.max(0, dragDepth - 1);
    if (!dragDepth) dropzone.classList.remove("is-dragging");
  });
  dropzone.addEventListener("drop", (event) => {
    event.preventDefault();
    dragDepth = 0;
    dropzone.classList.remove("is-dragging");
    readDroppedFiles(event)
      .then(({ files, groups }) => {
        addFiles(files);
        return addFolders(groups);
      })
      .catch(() => toast("Couldn't read the dropped items. Try “Choose files” instead.", { tone: "error" }));
  });
  // A file dropped next to the drop zone must not replace the app with the file itself.
  const blockStrayDrop = (event) => {
    if (!dropzone.contains(event.target)) event.preventDefault();
  };
  addEventListener("dragover", blockStrayDrop);
  addEventListener("drop", blockStrayDrop);

  session
    .serviceInfo()
    .then((info) => {
      uploads.configure({ maxBytes: info.uploads.max_upload_bytes });
    })
    .catch(() => {
      // Defaults still work; the server enforces the real limits.
    });

  // Queue -----------------------------------------------------------------------------------
  const tabButtons = TABS.map(([key, label]) =>
    h(
      "button",
      {
        type: "button",
        role: "tab",
        class: "segment",
        "aria-selected": String(state.tab === key),
        dataset: { tab: key },
        onClick: () => {
          state.tab = key;
          draw();
        },
      },
      label,
    ),
  );
  const rowsContainer = h("div", { class: "queue-rows", role: "rowgroup" });
  const note = h("p", { class: "muted queue-note", hidden: true });

  function localRow(item) {
    const meta = [formatBytes(item.size), item.path || (item.folderName ? `to ${item.folderName}` : null)].filter(Boolean).join(" · ");
    const dismiss = actionButton("Dismiss", () => uploads.dismiss(item.id));
    const cancel = actionButton("Cancel", () => cancelUpload(item));
    cancel.title = "Cancel upload and permanently delete the file";
    if (item.cancelRequested) {
      return {
        key: `u${item.id}`, kind: item.cancelError ? "attention" : "active", name: item.name, meta,
        stage: item.cancelError || "Cancelling and deleting the upload…",
        progress: progressCell(null), badge: statusBadge(item.cancelError ? "failed" : "queued", item.cancelError ? "Cancel failed" : "Cancelling"),
        actions: item.cancelError ? [item.jobId ? cancel : dismiss] : [],
      };
    }
    switch (item.state) {
      case "waiting":
        return { key: `u${item.id}`, kind: "active", name: item.name, meta, stage: "Waiting to upload", progress: progressCell(0), badge: statusBadge("queued", "Waiting"), actions: [cancel] };
      case "uploading": {
        const sent = item.progress >= 1;
        return {
          key: `u${item.id}`,
          kind: "active",
          name: item.name,
          meta,
          stage: sent ? "Checking the file…" : "Uploading",
          progress: progressCell(item.progress * 100),
          badge: statusBadge("processing", "Uploading"),
          actions: [cancel],
        };
      }
      case "accepted":
      case "queue_failed":
        return { key: `u${item.id}`, kind: "active", name: item.name, meta, stage: "Saved, starting processing…", progress: progressCell(100, "muted"), badge: statusBadge("queued", "Queued"), actions: [cancel] };
      case "duplicate":
        return {
          key: `u${item.id}`,
          kind: "attention",
          name: item.name,
          meta,
          stage: item.inTrash ? "Already in your archive (in trash)" : "Already in your archive",
          progress: progressCell(100, "muted"),
          badge: statusBadge("failed", "Duplicate"),
          actions: [item.inTrash ? null : actionButton("Open", () => navigate(`#/documents/${item.documentId}`)), dismiss],
        };
      default:
        return {
          key: `u${item.id}`,
          kind: "attention",
          name: item.name,
          meta,
          stage: item.error || "Upload failed.",
          progress: progressCell(null),
          badge: statusBadge("failed", "Not uploaded"),
          actions: [item.retryable ? actionButton("Retry", () => uploads.retry(item.id)) : null, dismiss],
        };
    }
  }

  function jobRow(job) {
    const doc = state.documents.get(job.document_id);
    const fake = job.processing_mode === "development_fake";
    const metaParts = [];
    if (doc?.page_count) metaParts.push(plural(doc.page_count, "page"));
    if (doc) metaParts.push(formatBytes(doc.size_bytes));
    if (fake) metaParts.push("development fake");
    const base = { key: `j${job.id}`, name: doc?.original_filename || "Document", meta: metaParts.join(" · ") };
    const open = actionButton("Open", () => navigate(`#/documents/${job.document_id}`));
    const retry = job.can_resubmit ? actionButton("Retry", () => resubmit(job)) : null;
    const active = ACTIVE_STATUSES.has(job.status);
    const label = active ? "Cancel processing and permanently delete file" : "Move file to trash";
    const remove = h("button", {
      type: "button",
      class: `btn btn-sm btn-outline${active ? "" : " queue-trash"}`,
      title: label,
      "aria-label": `${label}: ${base.name}`,
      disabled: pendingDocuments.has(job.document_id),
      onClick: () => removeJob(job, base.name, active),
    }, active ? "Cancel" : icon("trash"));
    if (pendingDocuments.has(job.document_id)) {
      open.disabled = true;
      if (retry) retry.disabled = true;
    }
    switch (job.status) {
      case "queued": {
        const undispatched = job.can_resubmit && !fake;
        return {
          ...base,
          kind: undispatched ? "attention" : "active",
          stage: undispatched ? "Not sent to processing yet" : "Waiting for a worker",
          progress: progressCell(job.progress),
          badge: statusBadge("queued"),
          actions: [undispatched ? retry : null, remove],
        };
      }
      case "processing":
        return { ...base, kind: "active", stage: "Reading text", progress: progressCell(job.progress), badge: statusBadge("processing"), actions: [remove] };
      case "completed":
        return {
          ...base,
          kind: "done",
          stage: doc?.page_count ? `Text extracted · ${plural(doc.page_count, "page")}` : "Text extracted",
          progress: progressCell(100, "done"),
          badge: statusBadge("completed", "Done"),
          actions: [open, remove],
        };
      default:
        return {
          ...base,
          kind: "attention",
          stage: job.error?.message || "Processing failed.",
          progress: progressCell(null),
          badge: statusBadge("failed"),
          actions: [retry, open, remove],
        };
    }
  }

  function rows() {
    const jobIds = new Set(state.jobs.map((job) => job.id));
    const local = uploads.items.filter((item) => !(item.jobId && jobIds.has(item.jobId) && item.state !== "duplicate" && !item.cancelRequested));
    const cancellingJobs = new Set(local.filter((item) => item.cancelRequested).map((item) => item.jobId));
    const jobs = state.jobs.filter((job) => !removedDocuments.has(job.document_id) && !cancellingJobs.has(job.id));
    return [...local.map(localRow), ...jobs.map(jobRow)];
  }

  function renderRow(row) {
    return h(
      "div",
      { class: "queue-row", role: "row" },
      h(
        "div",
        { class: "queue-file", role: "cell" },
        h("span", { class: "queue-name", title: row.name }, row.name),
        h("span", { class: "queue-meta" }, [row.meta, row.stage].filter(Boolean).join(" · ")),
      ),
      h("div", { role: "cell" }, row.progress),
      h("div", { role: "cell", class: "queue-status" }, row.badge, (row.actions || []).filter(Boolean)),
    );
  }

  // Keyed update: unchanged rows keep their DOM nodes, so keyboard focus survives polling.
  const rowCache = new Map();
  function reconcile(visible) {
    const keep = new Set();
    visible.forEach((row, index) => {
      const fresh = renderRow(row);
      const existing = rowCache.get(row.key);
      const node = existing && existing.outerHTML === fresh.outerHTML ? existing : fresh;
      rowCache.set(row.key, node);
      keep.add(row.key);
      const current = rowsContainer.children[index];
      if (current !== node) rowsContainer.insertBefore(node, current || null);
    });
    while (rowsContainer.children.length > visible.length) rowsContainer.lastElementChild.remove();
    for (const key of rowCache.keys()) if (!keep.has(key)) rowCache.delete(key);
  }

  let frame = null;
  function scheduleDraw() {
    if (frame === null) {
      frame = requestAnimationFrame(() => {
        frame = null;
        draw();
      });
    }
  }

  function draw() {
    if (signal.aborted) return;
    const all = rows();
    const counts = { all: all.length, active: 0, attention: 0, done: 0 };
    for (const row of all) counts[row.kind] += 1;
    for (const button of tabButtons) {
      const key = button.dataset.tab;
      button.setAttribute("aria-selected", String(state.tab === key));
      const label = TABS.find(([tab]) => tab === key)[1];
      button.textContent = `${label} ${counts[key]}`;
    }
    const visible = state.tab === "all" ? all : all.filter((row) => row.kind === state.tab);
    if (state.error && !all.length) {
      rowCache.clear();
      replace(rowsContainer, h("div", { class: "empty" }, h("p", {}, state.error), actionButton("Try again", () => refresh())));
    } else if (!visible.length) {
      rowCache.clear();
      replace(
        rowsContainer,
        h("p", { class: "empty muted" }, state.loaded ? (state.tab === "all" ? "No uploads yet. Files you add appear here while they are processed." : "Nothing in this list.") : "Loading…"),
      );
    } else {
      reconcile(visible);
    }
    note.hidden = state.totalJobs <= JOB_LIMIT;
    note.textContent = `Showing the latest ${JOB_LIMIT} of ${state.totalJobs} jobs.`;
  }

  async function ensureDocuments(jobs) {
    const missing = jobs.filter((job) => {
      const doc = state.documents.get(job.document_id);
      return !doc || doc.status !== job.status;
    });
    const ids = [...new Set(missing.map((job) => job.document_id))];
    const results = await Promise.allSettled(ids.map((id) => api(`/documents/${id}`, { signal })));
    results.forEach((result, index) => {
      if (result.status === "fulfilled") state.documents.set(ids[index], result.value);
    });
  }

  async function refresh() {
    try {
      const result = await api("/jobs", { signal, query: { limit: JOB_LIMIT } });
      await ensureDocuments(result.items);
      state.jobs = result.items.filter((job) => !removedDocuments.has(job.document_id));
      state.totalJobs = result.total;
      state.error = null;
      uploads.forgetAccepted(new Set(result.items.map((job) => job.id)));
    } catch (error) {
      if (error.name === "AbortError") throw error;
      state.error = error.friendly || "Couldn't load the processing queue.";
    }
    state.loaded = true;
    draw();
  }

  function forgetDocument(documentId) {
    removedDocuments.add(documentId);
    state.jobs = state.jobs.filter((job) => job.document_id !== documentId);
    state.documents.delete(documentId);
    for (const item of [...uploads.items]) {
      if (item.documentId === documentId && item.state !== "duplicate") uploads.dismiss(item.id);
    }
    draw();
  }

  async function cancelUpload(item) {
    try {
      const result = await uploads.cancel(item.id);
      if (!result) return;
      if (result.documentId) forgetDocument(result.documentId);
      toast("Upload cancelled. Upload the file again to process it.");
    } catch (error) {
      toast(error.friendly || error.message || "Couldn't cancel the upload. Try again.", { tone: "error" });
    }
    await refresh().catch(() => {});
    polling.schedule();
  }

  async function removeJob(job, name, cancel) {
    if (pendingDocuments.has(job.document_id)) return;
    pendingDocuments.add(job.document_id);
    draw();
    try {
      try {
        await api(cancel ? `/jobs/${job.id}/cancel` : `/documents/${job.document_id}`, { method: cancel ? "POST" : "DELETE" });
      } catch (error) {
        if (error.status !== 404) throw error;
      }
      forgetDocument(job.document_id);
      toast(cancel ? `Cancelled “${name}” and deleted its files.` : `Moved “${name}” to trash.`);
    } catch (error) {
      toast(error.friendly || "Couldn't remove the file. Try again.", { tone: "error" });
    } finally {
      pendingDocuments.delete(job.document_id);
      draw();
    }
    await refresh().catch(() => {});
    polling.schedule();
  }

  async function resubmit(job) {
    try {
      await api(`/jobs/${job.id}/resubmit`, { method: "POST" });
      toast("Sent to processing again.");
    } catch (error) {
      if (!(error instanceof ApiError)) throw error;
      if (error.status === 503) toast("Processing is still unavailable. Try again later.", { tone: "error" });
      else if (error.status === 409) toast("This job can't be retried.", { tone: "error" });
      else toast(error.friendly, { tone: "error" });
    }
    await refresh();
    polling.schedule();
  }

  const polling = poller(refresh, {
    interval: 2000,
    shouldContinue: () => uploads.busy || state.jobs.some((job) => ACTIVE_STATUSES.has(job.status)),
  });

  let pendingRefresh = null;
  const unsubscribe = uploads.subscribe((_, item) => {
    scheduleDraw();
    // Show the server job as soon as an upload is accepted, then keep polling.
    if (item && (item.state === "accepted" || item.state === "queue_failed") && !pendingRefresh) {
      pendingRefresh = setTimeout(async () => {
        pendingRefresh = null;
        await refresh().catch(() => {});
        polling.schedule();
      }, 150);
    } else {
      polling.schedule();
    }
  });

  main.append(
    h(
      "div",
      { class: "processing" },
      h(
        "div",
        { class: "page-intro page-intro-start" },
        h("h1", { class: "display display-md" }, "Upload"),
      ),
      h(
        "section",
        { class: "sage-panel upload-panel", "aria-label": "Upload area" },
        dropzone,
        selection,
        h(
          "div",
          { class: "chip-row upload-controls" },
          h("label", { for: "upload-folder", class: "panel-label" }, "Save to"),
          destination,
          h("label", { for: "upload-text-type", class: "panel-label" }, "Mode"),
          textType,
          h("label", { for: "upload-language", class: "panel-label" }, "Language"),
          language,
          startButton,
        ),
        advancedPanel,
      ),
      h(
        "section",
        { class: "queue", "aria-labelledby": "queue-heading" },
        h(
          "div",
          { class: "queue-head" },
          h("div", { class: "stack-sm" }, h("h2", { class: "section-title section-title-lg", id: "queue-heading" }, "Processing queue")),
          h("div", { class: "segmented", role: "tablist", "aria-label": "Filter queue" }, tabButtons),
        ),
        h(
          "div",
          { class: "queue-table", role: "table", "aria-labelledby": "queue-heading" },
          h(
            "div",
            { class: "queue-row queue-header", role: "row" },
            ["File", "Progress", "Status"].map((label) => h("span", { role: "columnheader" }, label)),
          ),
          rowsContainer,
        ),
        note,
      ),
    ),
  );

  draw();
  refresh()
    .then(() => polling.schedule())
    .catch(() => {});

  return {
    title: "Upload",
    cleanup() {
      polling.stop();
      unsubscribe();
      if (frame !== null) cancelAnimationFrame(frame);
      clearTimeout(pendingRefresh);
      document.removeEventListener("click", closeChooser);
      document.removeEventListener("keydown", closeChooserOnEscape);
      removeEventListener("dragover", blockStrayDrop);
      removeEventListener("drop", blockStrayDrop);
    },
  };
}
