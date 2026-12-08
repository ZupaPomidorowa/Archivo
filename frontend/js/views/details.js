import { ApiError, api } from "../api.js";
import * as catalog from "../catalog.js";
import { field, h, replace } from "../dom.js";
import { formatDate, languageName, percent } from "../format.js";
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

const DATE = /^\d{4}-\d{2}-\d{2}$/;
const AMOUNT = /^(-?\d+(?:[.,]\d{1,4})?)(?:\s+([A-Za-z]{3}))?$/;

function lines(value) {
  return value
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);
}

function amountText(amount) {
  return amount.currency ? `${amount.value} ${amount.currency}` : String(amount.value);
}

/** Parse the metadata textareas; returns { metadata } or { error, field }. */
function parseMetadata(senders, dates, amounts) {
  const parsedDates = lines(dates);
  const badDate = parsedDates.find((value) => !DATE.test(value) || Number.isNaN(Date.parse(value)));
  if (badDate) return { error: `“${badDate}” is not a date. Use YYYY-MM-DD, one per line.`, field: "dates" };
  const parsedAmounts = [];
  for (const line of lines(amounts)) {
    const match = AMOUNT.exec(line);
    if (!match) return { error: `“${line}” is not an amount. Use e.g. 1842.00 PLN, one per line.`, field: "amounts" };
    parsedAmounts.push({ value: match[1].replace(",", "."), currency: match[2] ? match[2].toUpperCase() : null });
  }
  return { metadata: { senders: lines(senders), dates: parsedDates, amounts: parsedAmounts } };
}

// Compare by value; key order and number formatting differ between the API and the form.
function canonical(metadata) {
  const value = metadata || {};
  return JSON.stringify([
    [...(value.senders || [])],
    [...(value.dates || [])],
    (value.amounts || []).map((amount) => [Number(amount.value), amount.currency || null]),
  ]);
}

function sameMetadata(a, b) {
  return canonical(a) === canonical(b);
}

/**
 * Details tab: confirmed values are edited in a form; AI suggestions are listed separately and
 * applied only by an explicit "Accept" (never automatically, never over manual edits).
 */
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
  const senders = field({ id: "detail-senders", label: "Senders (one per line)", input: h("textarea", { rows: 2 }) });
  const dates = field({ id: "detail-dates", label: "Dates (YYYY-MM-DD, one per line)", input: h("textarea", { rows: 2 }) });
  const amounts = field({ id: "detail-amounts", label: "Amounts (e.g. 1842.00 PLN, one per line)", input: h("textarea", { rows: 2 }) });
  const save = h("button", { type: "submit", class: "btn btn-primary" }, "Save details");
  const formError = h("p", { class: "form-error", role: "alert", hidden: true });
  const suggestionsBox = h("section", { class: "suggestions", "aria-labelledby": "suggestions-heading" });

  function fill() {
    title.input.value = doc.title || "";
    documentDate.input.value = doc.document_date || "";
    documentType.input.value = doc.document_type || "";
    const metadata = doc.metadata || {};
    senders.input.value = (metadata.senders || []).join("\n");
    dates.input.value = (metadata.dates || []).join("\n");
    amounts.input.value = (metadata.amounts || []).map(amountText).join("\n");
    tagIds = [...doc.tag_ids];
    drawFolders();
    drawTags();
    drawSuggestions();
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
    for (const item of [dates, amounts, title]) item.setError("");
    const parsed = parseMetadata(senders.input.value, dates.input.value, amounts.input.value);
    if (parsed.error) {
      (parsed.field === "dates" ? dates : amounts).setError(parsed.error);
      return;
    }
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
    const empty = !parsed.metadata.senders.length && !parsed.metadata.dates.length && !parsed.metadata.amounts.length;
    const nextMetadata = empty && !doc.metadata ? null : parsed.metadata;
    if (!sameMetadata(nextMetadata, doc.metadata)) changes.metadata = nextMetadata;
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
          : "Some values are not valid. Check the dates and amounts.";
      } else {
        formError.textContent = error.friendly || "Couldn't save the details.";
      }
      formError.hidden = false;
    } finally {
      save.disabled = false;
    }
  }

  // Suggestions -------------------------------------------------------------------------------
  function suggestionRow(label, value, applied, accept) {
    return h(
      "div",
      { class: "suggestion-row" },
      h("span", { class: "suggestion-label" }, label),
      h("span", { class: "suggestion-value" }, value),
      applied
        ? h("span", { class: "check suggestion-state" }, "✓ Applied")
        : h(
            "button",
            {
              type: "button",
              class: "btn btn-soft btn-sm",
              onClick: async (event) => {
                const button = event.currentTarget;
                button.disabled = true;
                try {
                  await accept();
                } catch (error) {
                  toast(error.friendly || "Couldn't apply the suggestion.", { tone: "error" });
                  button.disabled = false;
                }
              },
            },
            "Accept",
          ),
    );
  }

  function drawSuggestions() {
    const suggestions = doc.ai_suggestions;
    if (!suggestions || !Object.keys(suggestions).length) {
      replace(
        suggestionsBox,
        h("span", { class: "eyebrow", id: "suggestions-heading" }, "AI suggestions"),
        h("p", { class: "muted" }, "None yet. Suggestions appear here after AI analysis; nothing is changed until you accept it."),
      );
      return;
    }
    const rows = [];
    if (suggestions.title) {
      rows.push(suggestionRow("Title", suggestions.title, doc.title === suggestions.title, () => patch({ title: suggestions.title }, "Title applied.")));
    }
    if (suggestions.document_type) {
      rows.push(
        suggestionRow("Type", suggestions.document_type, doc.document_type === suggestions.document_type, () =>
          patch({ document_type: suggestions.document_type }, "Type applied."),
        ),
      );
    }
    const metadata = suggestions.metadata;
    if (metadata && (metadata.dates?.length || metadata.amounts?.length || metadata.senders?.length)) {
      const summary = [
        ...(metadata.senders || []),
        ...(metadata.dates || []).map((value) => formatDate(value)),
        ...(metadata.amounts || []).map(amountText),
      ].join(" · ");
      const normalized = { dates: metadata.dates || [], amounts: metadata.amounts || [], senders: metadata.senders || [] };
      rows.push(
        suggestionRow("Fields", summary, sameMetadata(doc.metadata, normalized), () => patch({ metadata: normalized }, "Extracted fields applied.")),
      );
    }
    const assigned = new Set(doc.tag_ids.map((id) => (catalog.nameOf(tags, id) || "").toLocaleLowerCase()));
    const newTags = (suggestions.tags || []).filter((name) => !assigned.has(name.toLocaleLowerCase()));
    replace(
      suggestionsBox,
      h("span", { class: "eyebrow", id: "suggestions-heading" }, "AI suggestions · review before accepting"),
      suggestions.summary ? h("p", { class: "suggestion-summary" }, suggestions.summary) : null,
      rows,
      suggestions.tags?.length
        ? h(
            "div",
            { class: "chip-row suggestion-tags" },
            h("span", { class: "suggestion-label" }, "Tags"),
            suggestions.tags.map((name) =>
              newTags.includes(name)
                ? h(
                    "button",
                    {
                      type: "button",
                      class: "chip chip-soft",
                      onClick: async () => {
                        try {
                          const tag = await catalog.ensure("tags", name);
                          tags = await catalog.tags();
                          await patch({ tag_ids: [...new Set([...doc.tag_ids, tag.id])] }, `Tag “${name}” added.`);
                        } catch (error) {
                          toast(error.friendly || "Couldn't add the tag.", { tone: "error" });
                        }
                      },
                    },
                    `+ ${name}`,
                  )
                : h("span", { class: "chip chip-dark" }, `#${name}`),
            ),
          )
        : null,
    );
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
    suggestionsBox,
    h(
      "form",
      { class: "details-form", onSubmit: submit, novalidate: true },
      h("span", { class: "eyebrow" }, "Confirmed details"),
      title.element,
      h("div", { class: "field-pair" }, documentDate.element, documentType.element),
      folder.element,
      h("div", { class: "field" }, h("span", { class: "field-label" }, "Tags"), tagChips, h("div", { class: "tag-add" }, tagInput, tagOptions, h("button", { type: "button", class: "btn btn-outline btn-sm", onClick: addTag }, "Add"))),
      senders.element,
      h("div", { class: "field-pair" }, dates.element, amounts.element),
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
