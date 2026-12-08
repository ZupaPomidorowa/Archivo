import { ApiError, api } from "../api.js";
import * as catalog from "../catalog.js";
import { field, h, replace } from "../dom.js";
import { languageName, percent } from "../format.js";
import { toast } from "../toast.js";

const OCR_MODEL_NAMES = {
  tesseract: "Tesseract",
  trocr: "TrOCR",
  doctr: "docTR",
  easyocr: "EasyOCR",
  or_gemini_flash: "Gemini 3.5 Flash Lite (OpenRouter)",
  or_gemini_pro: "Gemini 3.1 Pro Preview (OpenRouter)",
  or_gpt4o_mini: "GPT-4o mini (OpenRouter)",
  or_gpt4o: "GPT-4o (OpenRouter)",
  or_claude_sonnet: "Claude Sonnet (OpenRouter)",
  or_claude_haiku: "Claude Haiku (OpenRouter)",
  or_qwen_vl: "Qwen2.5 VL 72B (OpenRouter)",
  vision_llm: "Configured vision model",
};

/** Details tab: the confirmed values of a document, edited in a form. */
export function detailsPanel({ doc: initial, signal, onSaved }) {
  let doc = initial;
  let folders = [];
  let tags = [];
  let tagIds = [...doc.tag_ids];
  const root = h("div", { class: "details" });

  const title = field({ id: "detail-title", label: "Title", input: h("input", { type: "text", maxlength: 255, placeholder: doc.original_filename }) });
  const documentDate = field({ id: "detail-date", label: "Document date (written on it)", input: h("input", { type: "date" }) });
  const documentType = field({ id: "detail-type", label: "Document type", input: h("input", { type: "text", maxlength: 100, placeholder: "e.g. Invoice" }) });
  const folder = field({ id: "detail-folder", label: "Folder", input: h("select", {}) });
  const tagChips = h("div", { class: "chip-row tag-editor", "aria-label": "Assigned tags" });
  const tagInput = h("input", { type: "text", maxlength: 100, list: "detail-tag-options", placeholder: "Add a tag", "aria-label": "Add a tag" });
  const tagOptions = h("datalist", { id: "detail-tag-options" });
  const save = h("button", { type: "submit", class: "btn btn-primary" }, "Save details");
  const formError = h("p", { class: "form-error", role: "alert", hidden: true });

  function fill() {
    title.input.value = doc.title || "";
    documentDate.input.value = doc.document_date || "";
    documentType.input.value = doc.document_type || "";
    tagIds = [...doc.tag_ids];
    drawFolders();
    drawTags();
  }

  function drawFolders() {
    replace(
      folder.input,
      h("option", { value: "" }, "No folder"),
      catalog.folderOptions(folders).map((item) => h("option", { value: item.id, selected: item.id === doc.folder_id }, item.label)),
    );
  }

  function drawTags() {
    replace(
      tagChips,
      tagIds.length
        ? tagIds.map((id) =>
            h(
              "button",
              {
                type: "button",
                class: "chip chip-dark",
                "aria-label": `Remove tag ${catalog.nameOf(tags, id) || ""}`,
                onClick: () => {
                  tagIds = tagIds.filter((tag) => tag !== id);
                  drawTags();
                },
              },
              `#${catalog.nameOf(tags, id) || "tag"} ×`,
            ),
          )
        : h("span", { class: "muted" }, "No tags."),
    );
    replace(tagOptions, tags.filter((tag) => !tagIds.includes(tag.id)).map((tag) => h("option", { value: tag.name })));
  }

  async function addTag() {
    const name = tagInput.value.trim();
    if (!name) return;
    try {
      const tag = await catalog.ensure("tags", name);
      tags = await catalog.tags();
      if (!tagIds.includes(tag.id)) tagIds.push(tag.id);
      tagInput.value = "";
      drawTags();
    } catch (error) {
      toast(error.friendly || "Couldn't add the tag.", { tone: "error" });
    }
  }

  tagInput.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      addTag();
    }
  });

  async function patch(changes, successMessage) {
    const updated = await api(`/documents/${doc.id}`, { method: "PATCH", body: changes });
    doc = updated;
    fill();
    onSaved(updated);
    if (successMessage) toast(successMessage);
    return updated;
  }

  async function submit(event) {
    event.preventDefault();
    formError.hidden = true;
    title.setError("");
    const changes = {};
    const nextTitle = title.input.value.trim() || null;
    if (nextTitle !== (doc.title || null)) changes.title = nextTitle;
    const nextDate = documentDate.input.value || null;
    if (nextDate !== (doc.document_date || null)) changes.document_date = nextDate;
    const nextType = documentType.input.value.trim() || null;
    if (nextType !== (doc.document_type || null)) changes.document_type = nextType;
    const nextFolder = folder.input.value || null;
    if (nextFolder !== (doc.folder_id || null)) changes.folder_id = nextFolder;
    if ([...tagIds].sort().join() !== [...doc.tag_ids].sort().join()) changes.tag_ids = tagIds;
    if (!Object.keys(changes).length) {
      toast("Nothing changed.");
      return;
    }
    save.disabled = true;
    try {
      await patch(changes, "Details saved.");
    } catch (error) {
      if (error instanceof ApiError && error.status === 422 && error.details.length) {
        formError.textContent = error.code === "validation_error" && error.message.includes("folder or tag")
          ? "A selected folder or tag was deleted meanwhile. Reload and try again."
          : "Some values are not valid. Check the values and try again.";
      } else {
        formError.textContent = error.friendly || "Couldn't save the details.";
      }
      formError.hidden = false;
    } finally {
      save.disabled = false;
    }
  }

  // Read-only OCR facts for the page being viewed (the viewer keeps them current).
  const languageValue = h("dd", {});
  const confidenceValue = h("dd", {});
  const modelValue = h("dd", {});
  const ocrFacts = h(
    "dl",
    { class: "ocr-facts" },
    h("div", {}, h("dt", {}, "OCR language"), languageValue),
    h("div", {}, h("dt", {}, "OCR confidence"), confidenceValue),
    h("div", {}, h("dt", {}, "Text OCR model"), modelValue),
  );
  function setPage(page) {
    const of = page ? ` (page ${page.page_number})` : "";
    languageValue.textContent = page?.language ? `${languageName(page.language)} · ${page.language}${of}` : "Unknown";
    confidenceValue.textContent =
      page && page.confidence !== null && page.confidence !== undefined ? `${percent(page.confidence)}${of}` : "Unavailable";
    // Auto-mix pages keep both: the local reader, then the LLM that corrected it ("trocr+or_gpt4o").
    const names = page?.ocr_model?.split("+").map((id) => OCR_MODEL_NAMES[id] || id).join(" → corrected by ");
    modelValue.textContent = names ? `${names}${of}` : "Unavailable";
  }
  setPage(null);

  root.append(
    ocrFacts,
    h(
      "form",
      { class: "details-form", onSubmit: submit, novalidate: true },
      h("span", { class: "eyebrow" }, "Confirmed details"),
      title.element,
      h("div", { class: "field-pair" }, documentDate.element, documentType.element),
      folder.element,
      h("div", { class: "field" }, h("span", { class: "field-label" }, "Tags"), tagChips, h("div", { class: "tag-add" }, tagInput, tagOptions, h("button", { type: "button", class: "btn btn-outline btn-sm", onClick: addTag }, "Add"))),
      formError,
      save,
    ),
  );

  Promise.all([catalog.folders({ signal, fresh: true }), catalog.tags({ signal, fresh: true })])
    .then(([folderList, tagList]) => {
      folders = folderList;
      tags = tagList;
      fill();
    })
    .catch(() => fill());
  fill();

  return {
    element: root,
    setPage,
    update(next) {
      doc = next;
      fill();
    },
  };
}
