import { api } from "../api.js";
import { h } from "../dom.js";
import { languageName } from "../format.js";
import { session } from "../session.js";

/**
 * The controls that choose how a document is read: Mode, Language and, for Manual, the
 * preprocessing switch and one model. The upload page and the viewer's "Redo OCR" share them.
 * They start as the account's choices (Settings → OCR & languages) and apply to one run only.
 *
 * Returns the elements, a `ready` promise, `options()` (the values to send) and `problem()`
 * (a message when the choice cannot be run, otherwise null).
 */
export function ocrOptions({ signal, idPrefix = "upload" }) {
  const language = h("select", { id: `${idPrefix}-language`, class: "pill-select pill-select-white" }, h("option", { value: "" }, "Auto-detect"));
  // What the pages contain: auto-detect decides per page; the others force a way of reading.
  const textType = h(
    "select",
    { id: `${idPrefix}-text-type`, class: "pill-select pill-select-white" },
    h("option", { value: "auto" }, "Auto-detect"),
    h("option", { value: "printed" }, "Auto-printed"),
    h("option", { value: "handwritten" }, "Auto-handwritten"),
    h("option", { value: "llm" }, "Auto-LLM"),
    h("option", { value: "mix" }, "Auto-mix"),
    h("option", { value: "manual" }, "Manual"),
  );
  const ocr = { loaded: false, models: [], hasKey: false, preprocess: true };
  // One model for a run (Manual mode): the ones picked in Settings.
  const modelSelect = h("select", { id: `${idPrefix}-model`, class: "pill-select pill-select-white", "aria-label": "Model", disabled: true });
  const preprocessSwitch = h(
    "button",
    {
      type: "button",
      class: "model-toggle preprocess-switch",
      role: "switch",
      "aria-label": "Automatic preprocessing",
      onClick: () => {
        ocr.preprocess = !ocr.preprocess;
        preprocessSwitch.setAttribute("aria-checked", String(ocr.preprocess));
      },
    },
    h("span", { class: "model-knob", "aria-hidden": "true" }),
  );
  preprocessSwitch.setAttribute("aria-checked", "true");
  // Preprocessing and model, shown below the controls in Manual mode.
  const advancedPanel = h(
    "div",
    { class: "upload-advanced", id: `${idPrefix}-advanced`, hidden: true },
    h("div", { class: "chip-row preprocess-control" }, h("span", { class: "panel-label" }, "Preprocessing"), preprocessSwitch),
    h("div", { class: "chip-row" }, h("label", { for: `${idPrefix}-model`, class: "panel-label" }, "Model"), modelSelect),
  );
  function syncMode() {
    advancedPanel.hidden = textType.value !== "manual";
  }
  textType.addEventListener("change", syncMode);
  // Only offer the ways of reading the picked models can do.
  function gateTextType() {
    const picked = ocr.models; // What Settings allows; Manual mode has its own model choice.
    const local = (model) => model.hint === "Local";
    const rules = {
      printed: (list) => list.some((model) => model.reads_print),
      handwritten: (list) => list.some((model) => model.reads_handwriting),
      llm: (list) => list.some((model) => model.hint === "LLM"),
      // Auto-mix reads locally first, then an LLM corrects the text.
      mix: (list) => list.some(local) && list.some((model) => model.hint === "LLM"),
    };
    const reasons = { llm: "no LLM model", mix: "needs a local and an LLM model" };
    for (const option of textType.options) {
      const rule = rules[option.value];
      option.dataset.label ||= option.textContent;
      const blocked = Boolean(ocr.loaded && rule && !rule(picked));
      option.disabled = blocked;
      option.textContent = blocked ? `${option.dataset.label} (${reasons[option.value] || "no model on"})` : option.dataset.label;
    }
    if (textType.selectedOptions[0]?.disabled) textType.value = "auto";
    syncMode();
  }
  const ready = Promise.all([api("/ocr/models", { signal, workspace: false }), session.serviceInfo()])
    .then(([settings, info]) => {
      ocr.hasKey = settings.openrouter_configured;
      // Only the models picked in Settings are offered; Manual mode picks one of them.
      ocr.models = [
        ...settings.items
          .filter((model) => model.available && model.enabled)
          .map((model) => ({ id: model.id, name: model.name, hint: "Local", reads_handwriting: model.handwriting, reads_print: !model.handwriting })),
        ...(ocr.hasKey
          ? settings.llm_models
              .filter((model) => model.enabled)
              .map((model) => ({ id: model.id, name: model.name, hint: "LLM", reads_handwriting: true, reads_print: true }))
          : []),
      ];
      for (const model of ocr.models) modelSelect.append(h("option", { value: model.id }, model.name));
      modelSelect.disabled = !ocr.models.length;
      // The languages chosen in Settings; "Auto-detect" uses all of them.
      for (const code of info.uploads.supported_ocr_languages.filter((item) => settings.languages.includes(item))) {
        language.append(h("option", { value: code }, languageName(code)));
      }
      ocr.preprocess = settings.preprocess;
      preprocessSwitch.setAttribute("aria-checked", String(ocr.preprocess));
      ocr.loaded = true;
      gateTextType();
    })
    .catch(() => {}); // The server then uses the account's saved choices.
  return {
    mode: textType,
    language,
    advancedPanel,
    ready,
    problem() {
      return textType.value === "manual" && ocr.loaded && !modelSelect.value ? "No model is switched on. Pick one in Settings first." : null;
    },
    options() {
      const manual = textType.value === "manual";
      return {
        // Manual reads like Auto-detect, with the model and preprocessing chosen below.
        ocrMode: manual ? "auto" : textType.value,
        ocrLanguages: language.value ? [language.value] : [],
        ocrModels: manual && ocr.loaded ? [modelSelect.value] : [],
        ocrPreprocess: manual && ocr.loaded ? ocr.preprocess : null,
      };
    },
  };
}
