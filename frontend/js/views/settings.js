import { ApiError, api } from "../api.js";
import { field, h, replace } from "../dom.js";
import { formatBytes, languageName, plural } from "../format.js";
import { session } from "../session.js";
import { toast } from "../toast.js";
import { chipPicker } from "./picker.js";
import { uploads } from "../uploads.js";

const MIN_PASSWORD = 12;

function section(id, title, ...children) {
  return h("section", { class: "settings-section", "aria-labelledby": id }, h("h2", { class: "settings-title", id }, title), children);
}

function row(label, ...content) {
  return h("div", { class: "setting-row" }, h("div", { class: "setting-label" }, label), h("div", { class: "setting-control" }, content));
}

export function renderSettings({ main, signal, navigate }) {
  const user = session.user;

  // Profile -----------------------------------------------------------------------------------
  const nameInput = h("input", {
    id: "settings-name",
    type: "text",
    maxlength: 100,
    placeholder: "e.g. Anna Kowalska",
    value: user.display_name || "",
  });
  const nameSave = h("button", { type: "submit", class: "btn btn-primary btn-sm" }, "Save");
  const nameForm = h(
    "form",
    {
      class: "inline-form",
      onSubmit: async (event) => {
        event.preventDefault();
        const value = nameInput.value.trim();
        if (value === (session.user.display_name || "")) {
          toast("Nothing changed.");
          return;
        }
        nameSave.disabled = true;
        try {
          session.user = await api("/auth/me", { method: "PATCH", workspace: false, body: { display_name: value || null } });
          nameInput.value = session.user.display_name || "";
          dispatchEvent(new Event("folio:user-changed"));
          toast(value ? "Name saved." : "Name removed.");
        } catch (error) {
          toast(error.status === 422 ? "Use at most 100 characters." : error.friendly, { tone: "error" });
        } finally {
          nameSave.disabled = false;
        }
      },
    },
    h("label", { for: "settings-name", class: "visually-hidden" }, "Name"),
    nameInput,
    nameSave,
  );

  // Password ----------------------------------------------------------------------------------
  const passwordBox = h("div", { class: "password-box" });
  function passwordForm() {
    const current = field({
      id: "settings-current",
      label: "Current password",
      input: h("input", { type: "password", required: true, maxlength: 128 }),
    });
    const next = field({
      id: "settings-new",
      label: "New password",
      hint: `At least ${MIN_PASSWORD} characters.`,
      input: h("input", { type: "password", required: true, maxlength: 128 }),
    });
    const repeat = field({
      id: "settings-repeat",
      label: "Repeat new password",
      input: h("input", { type: "password", required: true, maxlength: 128 }),
    });
    const hint = next.element.querySelector(".field-hint");
    next.input.addEventListener("input", () => {
      const length = next.input.value.length;
      const short = length > 0 && length < MIN_PASSWORD;
      next.input.classList.toggle("is-short", short);
      hint.classList.toggle("is-short", short);
      hint.classList.toggle("is-ok", length >= MIN_PASSWORD);
      const missing = MIN_PASSWORD - length;
      hint.textContent = !length
        ? `At least ${MIN_PASSWORD} characters.`
        : short
          ? `${missing} more character${missing === 1 ? "" : "s"} needed (${length} of ${MIN_PASSWORD}).`
          : `✓ At least ${MIN_PASSWORD} characters.`;
    });
    const save = h("button", { type: "submit", class: "btn btn-primary btn-sm" }, "Change password");
    const form = h(
      "form",
      {
        class: "stack-form",
        novalidate: true,
        onSubmit: async (event) => {
          event.preventDefault();
          for (const item of [current, next, repeat]) item.setError("");
          if (!current.input.value) return current.setError("Enter your current password.");
          if (next.input.value.length < MIN_PASSWORD) return next.setError(`Use at least ${MIN_PASSWORD} characters.`);
          if (next.input.value !== repeat.input.value) return repeat.setError("The passwords don't match.");
          save.disabled = true;
          try {
            await api("/auth/password", {
              method: "POST",
              workspace: false,
              body: { current_password: current.input.value, new_password: next.input.value },
            });
            toast("Password changed. Your other devices were signed out.");
            replace(passwordBox, openButton);
          } catch (error) {
            if (error.code === "incorrect_password") current.setError("This isn't your current password.");
            else toast(error.friendly, { tone: "error" });
            save.disabled = false;
          }
        },
      },
      current.element,
      next.element,
      repeat.element,
      h("div", { class: "button-row button-row-start" }, save, h("button", { type: "button", class: "btn btn-outline btn-sm", onClick: () => replace(passwordBox, openButton) }, "Cancel")),
    );
    replace(passwordBox, form);
    current.input.focus();
  }
  const openButton = h("button", { type: "button", class: "btn btn-outline btn-sm", onClick: passwordForm }, "Change password");
  passwordBox.append(openButton);

  // Server facts and usage --------------------------------------------------------------------
  // English is the initial choice; every supported language is available in the picker.
  const languagePicker = chipPicker({
    noun: "languages",
    max: 8,
    minOne: true,
    listOnFocus: true,
    items: () => supportedLanguages.map((code) => ({ id: code, name: languageName(code), hint: code })),
    chosen: () => chosenLanguages,
    onChange: async (next, message) => {
      const result = await saveSetting({ languages: supportedLanguages.filter((code) => next.has(code)) });
      if (result) toast(message);
    },
  });
  const languages = languagePicker.element;
  const drawLanguages = languagePicker.draw;

  const llmPicker = chipPicker({
    noun: "LLM models",
    listOnFocus: true,
    max: 8,
    items: () => llmCatalog.map((model) => ({ id: model.id, name: model.name, hint: model.summary })),
    chosen: () => chosenLlm,
    blocked: () => (openrouterConfigured ? "" : "Add an OpenRouter API key under AI provider first."),
    onChange: async (next, message) => {
      const result = await saveSetting({ llm_models: llmCatalog.filter((model) => next.has(model.id)).map((model) => model.id) });
      if (result) toast(message);
      refreshAssistant();
    },
  });

  // The model "Auto-LLM" uploads use: one of the picked LLM models. Saves as soon as it changes.
  const autoLlmSelect = h("select", {
    class: "outline-select",
    id: "auto-llm-model",
    "aria-label": "Auto-LLM model",
    disabled: true,
    onChange: async (event) => {
      const result = await saveSetting({ auto_llm_model: event.target.value });
      if (result) toast("Auto-LLM model saved.");
      drawAutoLlm();
      refreshAssistant();
    },
  });
  function drawAutoLlm() {
    const picked = llmCatalog.filter((model) => chosenLlm.has(model.id));
    autoLlmSelect.replaceChildren(
      ...(picked.length ? picked : [{ id: "", name: "Pick an LLM model first" }]).map((model) => h("option", { value: model.id }, model.name)),
    );
    autoLlmSelect.disabled = !picked.length;
    if (picked.length) autoLlmSelect.value = picked.some((model) => model.id === autoLlm) ? autoLlm : picked[0].id;
  }

  // OpenRouter key: write-only. The server never sends it back, so the page can only show
  // whether one is saved, replace it, or remove it.
  const keyInput = h("input", {
    type: "password",
    id: "openrouter-key",
    class: "language-search",
    autocomplete: "off",
    spellcheck: false,
    maxlength: 256,
    placeholder: "Paste your OpenRouter API key",
    "aria-label": "OpenRouter API key",
  });
  const keyStatus = h("span", { class: "setting-status" }, "Checking…");
  const keySave = h("button", { type: "submit", class: "btn btn-primary btn-sm" }, "Save key");
  const keyRemove = h("button", { type: "button", class: "btn btn-outline btn-sm", hidden: true }, "Remove key");
  // Who answers chat and makes suggestions: the server's model wins over the user's own key.
  const assistantNote = h("p", { class: "setting-note", "aria-live": "polite" });
  const ASSISTANT_NOTES = {
    server: () => "This server uses its own AI model for suggestions and chat, set by its administrator. Your key and models are used for OCR only.",
    own_key: (model) => `Suggestions and chat use your key with your Auto-LLM model (${model}).`,
    development_fake: () => "Suggestions and chat are labelled placeholders. Save a key and pick an LLM model to use a real model.",
    none: () => "Save a key and pick an LLM model to get AI suggestions and chat.",
  };
  async function refreshAssistant() {
    try {
      const status = await api("/ai/openrouter", { workspace: false, signal });
      assistantNote.textContent = (ASSISTANT_NOTES[status.assistant] || ASSISTANT_NOTES.none)(status.assistant_model);
    } catch (error) {
      if (error.name !== "AbortError") assistantNote.textContent = "";
    }
  }

  function drawKey() {
    refreshAssistant();
    keyStatus.textContent = openrouterConfigured ? "Key saved" : "No key saved";
    keySave.textContent = openrouterConfigured ? "Replace key" : "Save key";
    keyInput.placeholder = openrouterConfigured ? "Paste a new key to replace the saved one" : "Paste your OpenRouter API key";
    keyRemove.hidden = !openrouterConfigured;
    llmPicker.draw();
  }
  const keyForm = h(
    "form",
    {
      class: "stack-form",
      autocomplete: "off",
      onSubmit: async (event) => {
        event.preventDefault();
        const value = keyInput.value.trim();
        if (!value) return;
        keySave.disabled = true;
        try {
          await api("/ai/openrouter", { method: "PUT", workspace: false, body: { api_key: value } });
          openrouterConfigured = true;
          toast("OpenRouter key saved.");
        } catch (error) {
          toast(error.status === 422 ? "That doesn't look like an OpenRouter key." : error.friendly, { tone: "error" });
        } finally {
          keyInput.value = ""; // The key never stays on the page.
          keySave.disabled = false;
        }
        drawKey();
      },
    },
    keyInput,
    h("div", { class: "chip-row chip-row-start" }, keySave, keyRemove),
  );
  keyRemove.addEventListener("click", async () => {
    keyRemove.disabled = true;
    try {
      await api("/ai/openrouter", { method: "DELETE", workspace: false });
      openrouterConfigured = false;
      toast("OpenRouter key removed.");
    } catch (error) {
      toast(error.friendly, { tone: "error" });
    }
    keyRemove.disabled = false;
    drawKey();
  });
  const openrouterBox = h(
    "div",
    { class: "language-picker" },
    keyStatus,
    keyForm,
    assistantNote,
  );
  const limits = h("span", { class: "setting-note" });
  const stats = h("div", { class: "usage-panel", "aria-live": "polite" });

  function stat(value, label) {
    return h("div", { class: "usage-stat" }, h("span", { class: "usage-value" }, value), h("span", { class: "usage-label" }, label));
  }

  // OCR models --------------------------------------------------------------------------------
  // Models that run on the server. The user switches them on or off; new uploads use the saved set.
  const modelsBox = h("div", { class: "model-list" }, h("span", { class: "muted" }, "Checking…"));
  let modelChoice = new Set();
  let savedPreprocess = true;
  let chosenLanguages = new Set();
  let chosenLlm = new Set();
  let llmCatalog = [];
  let autoLlm = null;
  let openrouterConfigured = false;
  let supportedLanguages = [];
  let preprocess = true;
  const saveModels = h("button", { type: "button", class: "btn btn-primary btn-sm", disabled: true }, "Save models");

  function modelCard(model) {
    const on = modelChoice.has(model.id);
    const toggle = h(
      "button",
      {
        type: "button",
        class: "model-toggle",
        role: "switch",
        "aria-checked": String(on),
        "aria-label": `Use ${model.name}`,
        disabled: !model.available,
        onClick: () => {
          if (modelChoice.has(model.id)) modelChoice.delete(model.id);
          else modelChoice.add(model.id);
          drawModels(models);
        },
      },
      h("span", { class: "model-knob", "aria-hidden": "true" }),
    );
    return h(
      "div",
      { class: `model-card${model.available ? "" : " is-unavailable"}`, "data-on": String(on) },
      h(
        "div",
        { class: "model-head" },
        h("strong", { class: "model-name" }, model.name),
        h("span", { class: `badge ${model.available ? "badge-done" : "badge-warn"}` }, model.available ? (on ? "In use" : "Off") : "Not available"),
        toggle,
      ),
      h("p", { class: "model-summary" }, model.summary),
      h("div", { class: "chip-row chip-row-start" }, model.tags.map((tag) => h("span", { class: "chip chip-soft chip-static" }, tag))),
      model.available ? null : h("p", { class: "setting-note" }, model.unavailable_reason),
    );
  }

  // The preprocessing switch and languages save as soon as they change, together with the
  // models as they were last saved (the models have their own Save button).
  function applyLlm(result) {
    llmCatalog = result.llm_models;
    chosenLlm = new Set(result.llm_models.filter((model) => model.enabled).map((model) => model.id));
    openrouterConfigured = result.openrouter_configured;
    autoLlm = result.auto_llm_model;
    drawAutoLlm();
  }
  async function saveSetting(patch) {
    try {
      const enabled = models.filter((model) => model.enabled).map((model) => model.id);
      const result = await api("/ocr/models", { method: "PUT", workspace: false, body: { enabled, ...patch } });
      models = result.items;
      savedPreprocess = preprocess = result.preprocess;
      chosenLanguages = new Set(result.languages);
      applyLlm(result);
      return result;
    } catch (error) {
      toast(error.friendly || "Couldn't save the setting.", { tone: "error" });
      return null;
    }
  }
  const preprocessSwitch = h(
    "button",
    {
      type: "button",
      class: "model-toggle preprocess-switch",
      role: "switch",
      "aria-label": "Automatic preprocessing",
      disabled: true,
      onClick: async () => {
        const next = !preprocess;
        preprocessSwitch.disabled = true;
        const result = await saveSetting({ preprocess: next });
        if (result) toast(preprocess ? "Automatic preprocessing is on." : "Automatic preprocessing is off.");
        drawPreprocess();
        preprocessSwitch.disabled = false;
      },
    },
    h("span", { class: "model-knob", "aria-hidden": "true" }),
  );
  function drawPreprocess() {
    preprocessSwitch.setAttribute("aria-checked", String(preprocess));
  }
  drawPreprocess();

  let models = [];
  function drawModels(items) {
    models = items;
    replace(modelsBox, items.map(modelCard));
    const saved = new Set(items.filter((model) => model.enabled).map((model) => model.id));
    const changed = saved.size !== modelChoice.size || [...modelChoice].some((id) => !saved.has(id));
    saveModels.disabled = !changed || !modelChoice.size;
    modelHint.textContent = modelChoice.size ? "" : "Keep at least one model on.";
  }
  const modelHint = h("span", { class: "setting-note", role: "status" });
  saveModels.addEventListener("click", async () => {
    saveModels.disabled = true;
    try {
      const result = await api("/ocr/models", { method: "PUT", workspace: false, body: { enabled: [...modelChoice] } });
      modelChoice = new Set(result.items.filter((model) => model.enabled).map((model) => model.id));
      drawModels(result.items);
      toast("OCR models saved. New uploads use them.");
    } catch (error) {
      toast(error.friendly || "Couldn't save the models.", { tone: "error" });
      drawModels(models);
    }
  });
  api("/ocr/models", { signal, workspace: false })
    .then((result) => {
      modelChoice = new Set(result.items.filter((model) => model.enabled).map((model) => model.id));
      savedPreprocess = preprocess = result.preprocess;
      chosenLanguages = new Set(result.languages);
      applyLlm(result);
      drawLanguages();
      drawKey();
      drawPreprocess();
      preprocessSwitch.disabled = false;
      drawModels(result.items);
    })
    .catch((error) => {
      if (error.name !== "AbortError") replace(modelsBox, h("p", { class: "muted" }, error.friendly || "Couldn't load the models."));
    });

  // Delete account ----------------------------------------------------------------------------
  const deleteBox = h("div", { class: "delete-box" });
  let documentCount = null;
  function confirmDelete() {
    const password = field({
      id: "settings-delete-password",
      label: "Password",
      input: h("input", { type: "password", required: true, maxlength: 128 }),
    });
    const go = h("button", { type: "submit", class: "btn btn-danger btn-sm" }, "Delete my account");
    replace(
      deleteBox,
      h(
        "form",
        {
          class: "stack-form confirm-delete",
          novalidate: true,
          onSubmit: async (event) => {
            event.preventDefault();
            password.setError("");
            if (!password.input.value) return password.setError("Enter your password to confirm.");
            go.disabled = true;
            try {
              await api("/auth/me", { method: "DELETE", workspace: false, authRedirect: false, body: { password: password.input.value } });
              uploads.cancelAll();
              session.clear();
              navigate("#/login?deleted=1");
            } catch (error) {
              if (error.code === "incorrect_password") password.setError("This password is incorrect.");
              else toast(error.friendly, { tone: "error" });
              go.disabled = false;
            }
          },
        },
        h(
          "p",
          { class: "danger-text" },
          `This permanently deletes your account${documentCount === null ? ", your documents" : `, ${plural(documentCount, "document")}`}, their files, and your chats. It can't be undone.`,
        ),
        password.element,
        h("div", { class: "button-row button-row-start" }, go, h("button", { type: "button", class: "btn btn-outline btn-sm", onClick: () => replace(deleteBox, deleteButton) }, "Cancel")),
      ),
    );
    password.input.focus();
  }
  const deleteButton = h("button", { type: "button", class: "btn btn-danger-outline", onClick: confirmDelete }, "Delete account");
  deleteBox.append(deleteButton);

  main.append(
    h(
      "div",
      { class: "settings" },
      h(
        "div",
        { class: "page-intro" },
        h("h1", { class: "display display-md" }, "Settings"),
      ),
      section(
        "settings-account",
        "Your account",
        row(h("label", { for: "settings-name" }, "Name"), nameForm),
        row("Email", h("span", { class: "setting-mono" }, user.email)),
        row("Password", passwordBox),
      ),
      section(
        "settings-ocr",
        "OCR & languages",
        h("div", { class: "setting-block" }, h("div", { class: "setting-label" }, "OCR models"), modelsBox, h("div", { class: "model-actions" }, saveModels, modelHint)),
        row("LLM models", llmPicker.element),
        row("Auto-LLM model", autoLlmSelect),
        h(
          "div",
          { class: "setting-row" },
          h(
            "div",
            { class: "setting-label" },
            "Automatic preprocessing",
            h("p", { class: "setting-note" }, "Before reading, turn pages upright by the direction of the text, straighten tilted scans and improve contrast. Off reads pages exactly as uploaded."),
          ),
          h("div", { class: "setting-control" }, preprocessSwitch),
        ),
        row("Languages", languages),
        row("Upload limits", limits),
      ),
      section(
        "settings-ai",
        "AI provider & usage",
        row("OpenRouter", openrouterBox),
        stats,
      ),
      section("settings-delete", "Delete account", h("div", { class: "setting-block" }, deleteBox)),
    ),
  );

  Promise.all([api("/usage", { signal }), session.serviceInfo()])
    .then(([usage, info]) => {
      documentCount = usage.documents + usage.documents_in_trash;
      supportedLanguages = info.uploads.supported_ocr_languages;
      drawLanguages();
      limits.textContent = `Up to ${formatBytes(info.uploads.max_upload_bytes)} and ${info.uploads.max_document_pages} pages per file.`;
      const ai = usage.ai_this_month;
      const tokens = ai.input_tokens === null && ai.output_tokens === null ? "—" : ((ai.input_tokens || 0) + (ai.output_tokens || 0)).toLocaleString("en-GB");
      const spent = Number(ai.cost_usd);
      const cost = ai.cost_usd === null ? "—" : `$${spent > 0 && spent < 0.01 ? spent.toFixed(4) : spent.toFixed(2)}`;
      replace(
        stats,
        stat(String(ai.answers), "Answers this month"),
        stat(String(ai.ocr_requests), "LLM page reads this month"),
        stat(tokens, "Tokens this month"),
        stat(cost, "Spent this month"),
        stat(formatBytes(usage.storage_bytes) || "0 B", `Stored · ${plural(usage.documents, "document")}`),
      );
    })
    .catch((error) => {
      if (error.name === "AbortError") return;
      replace(stats, h("p", { class: "muted" }, error.friendly || "Couldn't load usage."));
    });

  return { title: "Settings" };
}
