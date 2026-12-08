import { ApiError, api, fetchBlob } from "../api.js";
import { openDialog } from "../dialog.js";
import { append, h, replace } from "../dom.js";
import { documentTitle, percent } from "../format.js";
import { icon } from "../icons.js";
import { ACTIVE_STATUSES, poller, statusBadge } from "../status.js";
import { toast } from "../toast.js";
import { detailsPanel } from "./details.js";
import { ocrOptions } from "./ocr_options.js";

const CHUNK = 100; // Pages fetched per request; also the API's maximum page size.
const PILL_LIMIT = 12; // More pages than this get a compact pager instead of pills.

// Preview strategies by media type. Each returns { element, showPage(number) }.
function pdfPreview(url, title) {
  const frame = h("iframe", { class: "scan-pdf", title: `Original PDF: ${title}`, src: `${url}#page=1` });
  return {
    element: frame,
    showPage(number) {
      frame.src = `${url}#page=${number}`;
    },
  };
}

function imagePreview(url, title, { pageCount, mediaType }) {
  const fallback = h(
    "div",
    { class: "scan-message" },
    h("p", {}, mediaType === "image/tiff" ? "This browser can't display TIFF images." : "This image can't be displayed here."),
    h("p", { class: "muted" }, "Download the original to view it. The extracted text is on the right."),
  );
  const image = h("img", { class: "scan-image", src: url, alt: `Original scan: ${title}` });
  const wrapper = h("div", { class: "scan-image-wrap" }, image);
  image.addEventListener("error", () => replace(wrapper, fallback));
  if (pageCount > 1) {
    wrapper.append(h("p", { class: "scan-caption" }, "The preview shows the first page of this multi-page image."));
  }
  return { element: wrapper, showPage() {} };
}

const PREVIEWS = {
  "application/pdf": pdfPreview,
  "image/jpeg": imagePreview,
  "image/png": imagePreview,
  "image/webp": imagePreview,
  "image/tiff": imagePreview,
};

function isTyping(target) {
  return target instanceof HTMLElement && (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName));
}

export function renderViewer({ main, signal, params, query, navigate }) {
  const documentId = params.id;
  const state = {
    document: null,
    job: null,
    page: Math.max(1, Number.parseInt(query.get("page"), 10) || 1),
    pages: new Map(),
    chunks: new Map(),
    blobUrl: null,
    previewUrl: null,
    preview: null,
    requested: 0,
    showOcr: false, // Show the OCR text instead of the user's correction (read-only).
  };

  const root = h("div", { class: "viewer" }, h("p", { class: "muted viewer-loading" }, "Loading document…"));
  main.append(root);

  // Elements filled once the document is known.
  const title = h("h1", { class: "display display-doc" });
  // One "Download" button with a menu: the original file, the text, or both as one PDF.
  const download = h(
    "button",
    { type: "button", class: "btn btn-outline", "aria-haspopup": "menu", "aria-expanded": "false", "aria-controls": "download-menu", onClick: () => setDownloadOpen(downloadMenu.hidden) },
    "Download",
  );
  const downloadMenu = h(
    "div",
    { class: "choose-menu download-menu", id: "download-menu", role: "menu", hidden: true },
    h("button", { type: "button", role: "menuitem", class: "menu-item", onClick: () => chooseDownload(downloadOriginal) }, "Original"),
    h("button", { type: "button", role: "menuitem", class: "menu-item", onClick: () => chooseDownload(downloadText) }, "Text"),
    h("button", { type: "button", role: "menuitem", class: "menu-item", onClick: () => chooseDownload(downloadBoth) }, "Both (PDF with text)"),
  );
  const downloadGroup = h("div", { class: "choose" }, download, downloadMenu);
  const downloadPdf = h("button", { type: "button", class: "btn btn-primary", onClick: () => downloadSearchablePdf() }, "Download PDF");
  const redoButton = h("button", { type: "button", class: "btn btn-outline", "aria-expanded": "false", onClick: () => toggleRedo() }, "Redo OCR");
  // Shown by "Redo OCR": read this document again with other settings. Built on first use.
  const redoPanel = h("section", { class: "sage-panel redo-panel", hidden: true, "aria-label": "Redo OCR" });
  let redo = null;
  const trashButton = h(
    "button",
    { type: "button", class: "btn btn-outline btn-icon", title: "Move to trash", "aria-label": "Move to trash", onClick: () => moveToTrash() },
    icon("trash", 20),
  );
  const textTab = h("button", { type: "button", role: "tab", class: "panel-tab", id: "tab-text", "aria-selected": "true", "aria-controls": "panel-text" }, "Page text");
  const detailsTab = h("button", { type: "button", role: "tab", class: "panel-tab", id: "tab-details", "aria-selected": "false", "aria-controls": "panel-details" }, "Details");
  const textPanel = h("div", { role: "tabpanel", id: "panel-text", "aria-labelledby": "tab-text" });
  const detailsHolder = h("div", { role: "tabpanel", id: "panel-details", "aria-labelledby": "tab-details", hidden: true });
  let details = null;
  const banner = h("div", { class: "status-banner", hidden: true, role: "status" });
  const pageNav = h("div", { class: "page-nav" });
  const scan = h("div", { class: "scan-frame" }, h("p", { class: "scan-message muted" }, "Loading the original…"));
  const textMeta = h("div", { class: "text-meta" });
  const textBody = h("div", { class: "page-text-wrap" });

  function pageCount() {
    return Math.max(1, state.document?.page_count || 1);
  }

  // Data --------------------------------------------------------------------------------------
  async function loadJob() {
    const result = await api("/jobs", { signal, query: { document_id: documentId, limit: 1 } });
    state.job = result.items[0] || null;
  }

  async function ensurePage(number) {
    const chunk = Math.floor((number - 1) / CHUNK);
    if (!state.chunks.has(chunk)) {
      const request = api(`/documents/${documentId}/pages`, { signal, query: { limit: CHUNK, offset: chunk * CHUNK } })
        .then((result) => {
          for (const page of result.items) state.pages.set(page.page_number, page);
          drawNav();
        })
        .catch((error) => {
          state.chunks.delete(chunk);
          throw error;
        });
      state.chunks.set(chunk, request);
    }
    await state.chunks.get(chunk);
    return state.pages.get(number) || null;
  }

  async function loadOriginal() {
    replace(scan, h("p", { class: "scan-message muted" }, "Loading the original…"));
    try {
      const blob = await fetchBlob(`/documents/${documentId}/original`, { signal });
      if (state.blobUrl) URL.revokeObjectURL(state.blobUrl);
      state.blobUrl = URL.createObjectURL(blob);
      // Browsers cannot show TIFF: display a JPEG copy, but keep the original for download.
      let displayUrl = state.blobUrl;
      if (state.document.media_type === "image/tiff") {
        try {
          const jpeg = await fetchBlob(`/documents/${documentId}/preview`, { signal });
          if (state.previewUrl) URL.revokeObjectURL(state.previewUrl);
          state.previewUrl = URL.createObjectURL(jpeg);
          displayUrl = state.previewUrl;
        } catch (error) {
          if (error.name === "AbortError") throw error;
        }
      }
      const strategy = PREVIEWS[state.document.media_type] || imagePreview;
      state.preview = strategy(displayUrl, documentTitle(state.document), {
        pageCount: pageCount(),
        mediaType: state.document.media_type,
      });
      replace(scan, state.preview.element);
      state.preview.showPage(state.page);
    } catch (error) {
      if (error.name === "AbortError") return;
      replace(
        scan,
        h(
          "div",
          { class: "scan-message" },
          h("p", {}, "Couldn't load the original file."),
          h("button", { type: "button", class: "btn btn-outline btn-sm", onClick: () => loadOriginal() }, "Try again"),
        ),
      );
    }
  }

  // Rendering ---------------------------------------------------------------------------------
  function drawHeader() {
    const doc = state.document;
    title.textContent = documentTitle(doc);
    downloadPdf.hidden = !doc.searchable_pdf_available;
    redoButton.disabled = ACTIVE_STATUSES.has(doc.status); // Wait for the running job to finish.
    download.className = `btn ${doc.searchable_pdf_available ? "btn-outline" : "btn-primary"}`;
  }

  function drawBanner() {
    const doc = state.document;
    const job = state.job;
    if (doc.status === "completed") {
      banner.hidden = true;
      return;
    }
    banner.hidden = false;
    banner.className = `status-banner ${doc.status === "failed" ? "status-banner-warn" : ""}`;
    if (doc.status === "failed") {
      replace(
        banner,
        h("div", { class: "stack-sm" }, h("strong", {}, "Processing failed"), h("span", {}, job?.error?.message || "The text could not be extracted.")),
        job?.can_resubmit ? h("button", { type: "button", class: "btn btn-outline btn-sm", onClick: () => resubmit() }, "Retry") : null,
      );
      return;
    }
    const progress = job?.progress;
    replace(
      banner,
      h(
        "div",
        { class: "stack-sm banner-main" },
        h("strong", {}, doc.status === "processing" ? "Reading text…" : "Waiting for a worker…"),
        h("span", { class: "muted" }, "The extracted text appears here when processing finishes. This page updates by itself."),
      ),
      progress === null || progress === undefined
        ? statusBadge(doc.status)
        : h(
            "div",
            { class: "queue-progress banner-progress" },
            h(
              "div",
              { class: "progress", role: "progressbar", "aria-label": "Processing progress", "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": String(progress) },
              h("div", { class: "progress-bar progress-busy", style: { width: `${progress}%` } }),
            ),
            h("span", { class: "progress-value" }, `${progress}%`),
          ),
    );
  }

  function pillLabel(number) {
    const page = state.pages.get(number);
    const confidence = page?.confidence;
    return [`p.${number}`, confidence === null || confidence === undefined ? null : h("span", { class: "pill-note" }, percent(confidence))];
  }

  function drawNav() {
    const total = pageCount();
    if (total === 1) {
      replace(pageNav);
      pageNav.hidden = true;
      return;
    }
    pageNav.hidden = false;
    if (state.document?.media_type === "application/pdf") {
      // A PDF gets a drop-down (styled like the other lists) that also drives the PDF frame.
      const select = h(
        "select",
        {
          class: "pill-select pill-select-white pager-select",
          "aria-label": "Page",
          onChange: (event) => setPage(Number.parseInt(event.target.value, 10) || state.page),
        },
        Array.from({ length: total }, (_, index) => {
          const number = index + 1;
          return h("option", { value: String(number), selected: number === state.page }, `Page ${number} of ${total}`);
        }),
      );
      select.value = String(state.page);
      replace(
        pageNav,
        h(
          "div",
          { class: "page-pills pager", role: "group", "aria-label": "Pages" },
          h("button", { type: "button", class: "page-pill", disabled: state.page <= 1, onClick: () => setPage(state.page - 1) }, "‹ Prev"),
          select,
          h("button", { type: "button", class: "page-pill", disabled: state.page >= total, onClick: () => setPage(state.page + 1) }, "Next ›"),
        ),
      );
      return;
    }
    if (total <= PILL_LIMIT) {
      replace(
        pageNav,
        h(
          "div",
          { class: "page-pills", role: "group", "aria-label": "Pages" },
          Array.from({ length: total }, (_, index) => {
            const number = index + 1;
            return h(
              "button",
              {
                type: "button",
                class: "page-pill",
                "aria-pressed": String(number === state.page),
                "aria-label": `Page ${number}`,
                onClick: () => setPage(number),
              },
              pillLabel(number),
            );
          }),
        ),
      );
      return;
    }
    const input = h("input", {
      type: "number",
      class: "pager-input",
      min: "1",
      max: String(total),
      value: String(state.page),
      "aria-label": "Page number",
      onChange: (event) => setPage(Number.parseInt(event.target.value, 10) || state.page),
    });
    replace(
      pageNav,
      h(
        "div",
        { class: "page-pills pager", role: "group", "aria-label": "Pages" },
        h("button", { type: "button", class: "page-pill", disabled: state.page <= 1, onClick: () => setPage(state.page - 1) }, "‹ Prev"),
        h("span", { class: "pager-label" }, "Page ", input, ` of ${total}`),
        h("button", { type: "button", class: "page-pill", disabled: state.page >= total, onClick: () => setPage(state.page + 1) }, "Next ›"),
      ),
    );
  }

  function drawText(page) {
    details?.setPage(page);
    replace(textMeta);
    const doc = state.document;
    if (!page) {
      textMeta.hidden = true;
      const message = ACTIVE_STATUSES.has(doc.status)
        ? "Text for this page appears when processing finishes."
        : doc.status === "failed"
          ? "No text is available because processing failed."
          : "No text was stored for this page.";
      replace(textBody, h("p", { class: "muted text-empty" }, message));
      return;
    }
    textMeta.hidden = false;
    if (state.job?.processing_mode === "development_fake") {
      append(textMeta, [h("span", { class: "badge badge-warn" }, "Development fake · no OCR")]);
    } else {
      textMeta.hidden = true;
    }
    const corrected = page.corrected_text !== null && page.corrected_text !== undefined;
    const showOcr = corrected && state.showOcr;
    const text = showOcr ? page.ocr_text : page.effective_text;
    replace(
      textBody,
      h(
        "div",
        { class: "text-tools" },
        h("button", { type: "button", class: "btn btn-outline btn-sm", onClick: () => editText(page) }, "Correct text"),
        corrected
          ? h(
              "button",
              {
                type: "button",
                class: "link-button",
                "aria-pressed": String(showOcr),
                onClick: () => {
                  state.showOcr = !state.showOcr;
                  drawText(page);
                },
              },
              showOcr ? "Show your correction" : "Compare with OCR text",
            )
          : null,
        corrected ? h("button", { type: "button", class: "link-button", onClick: () => restoreOcrText(page) }, "Restore OCR text") : null,
      ),
      showOcr ? h("p", { class: "text-note" }, "Showing the original OCR text (read-only).") : null,
      text.trim()
        ? h("div", { class: "page-text", tabindex: "0", "aria-label": `Text of page ${page.page_number}` }, text)
        : h("p", { class: "muted text-empty" }, corrected && !showOcr ? "You saved this page as empty." : "No text was found on this page."),
    );
  }

  // Removes only the user's correction; the OCR text itself is never changed.
  async function restoreOcrText(page) {
    const confirmed = await openDialog({
      title: "Restore OCR text?",
      body: [
        h(
          "p",
          {},
          `Your correction of page ${page.page_number} will be removed, and the page shows its OCR text again (also in search and Ask). This can't be undone.`,
        ),
      ],
      confirmLabel: "Restore OCR text",
      danger: true,
    });
    if (!confirmed) return;
    state.showOcr = false;
    await saveCorrection(page, null);
  }

  function editText(page) {
    const area = h("textarea", { class: "page-editor", "aria-label": `Corrected text of page ${page.page_number}`, maxlength: 1000000 });
    area.value = page.effective_text;
    const status = h("p", { class: "form-error", role: "alert", hidden: true });
    const save = h("button", { type: "submit", class: "btn btn-primary btn-sm" }, "Save correction");
    replace(
      textBody,
      h(
        "form",
        {
          class: "text-edit",
          onSubmit: async (event) => {
            event.preventDefault();
            save.disabled = true;
            const ok = await saveCorrection(page, area.value, status);
            if (!ok) save.disabled = false;
          },
        },
        area,
        status,
        h("div", { class: "button-row button-row-start" }, save, h("button", { type: "button", class: "btn btn-outline btn-sm", onClick: () => drawText(page) }, "Cancel")),
      ),
    );
    area.focus();
  }

  async function saveCorrection(page, value, status) {
    try {
      const saved = await api(`/documents/${documentId}/pages/${page.page_number}`, {
        method: "PATCH",
        body: { corrected_text: value, expected_revision: page.revision },
      });
      state.pages.set(saved.page_number, saved);
      toast(value === null ? "OCR text restored." : "Correction saved. Search uses it now.");
      if (saved.page_number === state.page) drawText(saved);
      refreshStatus().catch(() => {});
      return true;
    } catch (error) {
      const message =
        error instanceof ApiError && error.status === 409
          ? "This page changed since you opened it (another tab or reprocessing). Reload it, then apply your edit again."
          : error.friendly || "Couldn't save the correction.";
      if (status) {
        replace(
          status,
          message,
          " ",
          error.status === 409 ? h("button", { type: "button", class: "link-button", onClick: () => reloadPage(page.page_number) }, "Reload page") : null,
        );
        status.hidden = false;
      } else {
        toast(message, { tone: "error" });
      }
      return false;
    }
  }

  async function reloadPage(number) {
    try {
      const fresh = await api(`/documents/${documentId}/pages/${number}`, { signal });
      state.pages.set(number, fresh);
      if (number === state.page) drawText(fresh);
    } catch (error) {
      if (error.name !== "AbortError") toast(error.friendly, { tone: "error" });
    }
  }

  async function showText() {
    const requested = ++state.requested;
    if (state.document.status !== "completed" && !state.pages.size) {
      drawText(null);
      return;
    }
    replace(textBody, h("p", { class: "muted text-empty" }, "Loading text…"));
    try {
      const page = await ensurePage(state.page);
      if (requested === state.requested) drawText(page);
    } catch (error) {
      if (error.name === "AbortError" || requested !== state.requested) return;
      replace(
        textBody,
        h(
          "div",
          { class: "text-empty" },
          h("p", {}, error.friendly || "Couldn't load the page text."),
          h("button", { type: "button", class: "btn btn-outline btn-sm", onClick: () => showText() }, "Try again"),
        ),
      );
    }
  }

  function setPage(number) {
    const next = Math.min(Math.max(1, number), pageCount());
    if (next === state.page) {
      drawNav();
      return;
    }
    state.page = next;
    history.replaceState(null, "", `#/documents/${documentId}?page=${next}`);
    drawNav();
    state.preview?.showPage(next);
    showText();
  }

  // Actions -----------------------------------------------------------------------------------
  function setDownloadOpen(open) {
    downloadMenu.hidden = !open;
    download.setAttribute("aria-expanded", String(open));
    if (open) downloadMenu.querySelector(".menu-item").focus();
  }

  function chooseDownload(action) {
    setDownloadOpen(false);
    download.focus();
    action();
  }

  const closeDownloadMenu = (event) => {
    if (!downloadMenu.hidden && !downloadGroup.contains(event.target)) setDownloadOpen(false);
  };
  const closeDownloadOnEscape = (event) => {
    if (event.key === "Escape" && !downloadMenu.hidden) {
      setDownloadOpen(false);
      download.focus();
    }
  };
  document.addEventListener("click", closeDownloadMenu);
  document.addEventListener("keydown", closeDownloadOnEscape);

  function saveBlob(blob, filename) {
    const url = URL.createObjectURL(blob);
    const link = h("a", { href: url, download: filename, hidden: true });
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 30000);
  }

  const fileStem = () => state.document.original_filename.replace(/\.[^.]+$/, "");

  async function downloadText() {
    download.disabled = true;
    try {
      saveBlob(await fetchBlob(`/documents/${documentId}/text`, { signal }), `${fileStem()}.txt`);
    } catch (error) {
      if (error.name === "AbortError") return;
      toast(error.status === 409 ? "There is no text to download yet." : "Couldn't download the text.", { tone: "error" });
    } finally {
      download.disabled = false;
    }
  }

  async function downloadBoth() {
    download.disabled = true;
    try {
      saveBlob(await fetchBlob(`/documents/${documentId}/pdf-with-text`, { signal }), `${fileStem()} (with text).pdf`);
    } catch (error) {
      if (error.name !== "AbortError") toast("Couldn't download the PDF.", { tone: "error" });
    } finally {
      download.disabled = false;
    }
  }

  async function downloadOriginal() {
    download.disabled = true;
    try {
      if (!state.blobUrl) await loadOriginal();
      if (!state.blobUrl) throw new Error("unavailable");
      const link = h("a", { href: state.blobUrl, download: state.document.original_filename, hidden: true });
      document.body.append(link);
      link.click();
      link.remove();
    } catch (error) {
      if (error.name !== "AbortError") toast("Couldn't download the original. Try again.", { tone: "error" });
    } finally {
      download.disabled = false;
    }
  }

  async function downloadSearchablePdf() {
    downloadPdf.disabled = true;
    try {
      saveBlob(await fetchBlob(`/documents/${documentId}/searchable-pdf`, { signal }), `${fileStem()} (searchable).pdf`);
    } catch (error) {
      if (error.name === "AbortError") return;
      toast(error.code === "artifact_unavailable" ? "The searchable PDF isn't available yet." : "Couldn't download the PDF.", { tone: "error" });
    } finally {
      downloadPdf.disabled = false;
    }
  }

  async function moveToTrash() {
    trashButton.disabled = true;
    try {
      await api(`/documents/${documentId}`, { method: "DELETE" });
      toast(`Moved “${documentTitle(state.document)}” to trash. Restore it from Trash within 30 days.`);
      navigate("#/library");
    } catch (error) {
      trashButton.disabled = false;
      toast(error.friendly || "Couldn't move the document to trash.", { tone: "error" });
    }
  }

  function selectTab(name) {
    const text = name === "text";
    textTab.setAttribute("aria-selected", String(text));
    detailsTab.setAttribute("aria-selected", String(!text));
    textPanel.hidden = !text;
    detailsHolder.hidden = text;
    if (!text && !details) {
      details = detailsPanel({
        doc: state.document,
        signal,
        onSaved: (updated) => {
          state.document = updated;
          drawHeader();
          document.title = `${documentTitle(updated)} · Folio`;
        },
      });
      detailsHolder.append(details.element);
      details.setPage(state.pages.get(state.page) || null);
    }
  }
  textTab.addEventListener("click", () => selectTab("text"));
  detailsTab.addEventListener("click", () => selectTab("details"));
  for (const tab of [textTab, detailsTab]) {
    tab.addEventListener("keydown", (event) => {
      if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
      event.preventDefault();
      event.stopPropagation();
      const next = tab === textTab ? detailsTab : textTab;
      selectTab(next === textTab ? "text" : "details");
      next.focus();
    });
  }

  function toggleRedo(force) {
    const open = force ?? redoPanel.hidden;
    redoPanel.hidden = !open;
    redoButton.setAttribute("aria-expanded", String(open));
    if (!open || redo) return;
    redo = ocrOptions({ signal, idPrefix: "redo" });
    const start = h("button", { type: "button", class: "btn btn-primary", onClick: () => startRedo(start) }, "Start");
    replace(
      redoPanel,
      h("p", { class: "redo-note" }, "Redo OCR"),
      h(
        "div",
        { class: "chip-row upload-controls" },
        h("label", { for: "redo-text-type", class: "panel-label" }, "Mode"),
        redo.mode,
        h("label", { for: "redo-language", class: "panel-label" }, "Language"),
        redo.language,
        start,
        h("button", { type: "button", class: "btn btn-outline", onClick: () => toggleRedo(false) }, "Cancel"),
      ),
      redo.advancedPanel,
    );
  }

  async function startRedo(button) {
    const problem = redo.problem();
    if (problem) {
      toast(problem, { tone: "error" });
      return;
    }
    const choice = redo.options();
    button.disabled = true;
    try {
      await api(`/documents/${documentId}/reprocess`, {
        method: "POST",
        body: { ocr_mode: choice.ocrMode, ocr_models: choice.ocrModels, ocr_languages: choice.ocrLanguages, ocr_preprocess: choice.ocrPreprocess },
      });
      toast("Reading the document again.");
      toggleRedo(false);
      await refreshStatus();
      statusPoller.schedule();
    } catch (error) {
      if (!(error instanceof ApiError)) throw error;
      toast(error.status === 409 ? "This document is still being processed." : error.status === 503 ? "Processing is unavailable. Try again later." : error.friendly, { tone: "error" });
    } finally {
      button.disabled = false;
    }
  }

  async function resubmit() {
    try {
      await api(`/jobs/${state.job.id}/resubmit`, { method: "POST" });
      toast("Sent to processing again.");
    } catch (error) {
      if (!(error instanceof ApiError)) throw error;
      toast(error.status === 503 ? "Processing is still unavailable. Try again later." : error.friendly, { tone: "error" });
    }
    await refreshStatus();
    statusPoller.schedule();
  }

  async function refreshStatus() {
    const before = state.document.status;
    const [doc] = await Promise.all([api(`/documents/${documentId}`, { signal }), loadJob()]);
    state.document = doc;
    drawHeader();
    drawBanner();
    details?.update(doc);
    if (before !== doc.status && doc.status === "completed") {
      state.pages.clear();
      state.chunks.clear();
      drawNav();
      showText();
    }
  }

  const statusPoller = poller(refreshStatus, {
    interval: 2000,
    shouldContinue: () => ACTIVE_STATUSES.has(state.document?.status),
  });

  function onKey(event) {
    if (event.altKey || event.ctrlKey || event.metaKey || isTyping(event.target)) return;
    if (event.key === "ArrowLeft") setPage(state.page - 1);
    if (event.key === "ArrowRight") setPage(state.page + 1);
  }

  // Start -------------------------------------------------------------------------------------
  (async () => {
    try {
      state.document = await api(`/documents/${documentId}`, { signal });
    } catch (error) {
      if (error.name === "AbortError") return;
      const missing = error.status === 404;
      replace(
        root,
        h(
          "div",
          { class: "page-intro" },
          h("span", { class: "eyebrow" }, missing ? "Not found" : "Error"),
          h("h1", { class: "display display-md", tabindex: "-1" }, missing ? "Document not found." : "Couldn't open this document."),
          h("p", { class: "muted" }, missing ? "It may have been moved to trash, or it isn't in your archive." : error.friendly),
          h("a", { href: "#/library", class: "btn btn-primary" }, "Back to search"),
        ),
      );
      return;
    }
    state.page = Math.min(state.page, pageCount());
    document.title = `${documentTitle(state.document)} · Folio`;
    try {
      await loadJob();
    } catch (error) {
      if (error.name === "AbortError") return;
      state.job = null;
    }
    drawHeader();
    drawBanner();
    drawNav();
    replace(
      root,
      h(
        "div",
        { class: "viewer-head" },
        h("div", { class: "stack" }, h(
            "button",
            {
              type: "button",
              class: "crumb crumb-back",
              "aria-label": "Back",
              title: "Back",
              // Go back to wherever the document was opened from; a direct link has no history.
              onClick: () => (history.length > 1 ? history.back() : navigate("#/documents")),
            },
            icon("arrowLeft", 28),
          ), title),
      ),
      banner,
      redoPanel,
      h(
        "div",
        { class: "viewer-body" },
        h("section", { class: "scan-panel", "aria-label": "Original document" }, scan),
        h(
          "div",
          { class: "text-column" },
          h(
            "aside",
            { class: "text-panel", "aria-labelledby": "text-panel-title" },
            h("h2", { id: "text-panel-title", class: "visually-hidden" }, "Document text and details"),
            h("div", { class: "panel-tabs", role: "tablist", "aria-label": "Document panel" }, textTab, detailsTab),
            textPanel,
            detailsHolder,
          ),
          h("div", { class: "button-row viewer-actions" }, redoButton, downloadPdf, downloadGroup, trashButton),
        ),
      ),
    );
    textPanel.append(pageNav, textMeta, textBody);
    if (query.get("tab") === "details") selectTab("details");
    title.setAttribute("tabindex", "-1");
    title.focus({ preventScroll: true });
    addEventListener("keydown", onKey);
    loadOriginal();
    showText();
    statusPoller.schedule();
  })();

  return {
    title: "Document",
    cleanup() {
      statusPoller.stop();
      removeEventListener("keydown", onKey);
      document.removeEventListener("click", closeDownloadMenu);
      document.removeEventListener("keydown", closeDownloadOnEscape);
      if (state.blobUrl) URL.revokeObjectURL(state.blobUrl);
      if (state.previewUrl) URL.revokeObjectURL(state.previewUrl);
    },
  };
}
