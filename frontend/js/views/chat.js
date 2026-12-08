/**
 * Ask: questions about the whole archive, answered by the AI from the user's own pages.
 * Each answer lists the pages it used; a citation opens that page in the viewer. Answers and
 * citations are API data and are inserted as text only.
 */
import { ApiError, api } from "../api.js";
import { h, replace } from "../dom.js";
import { formatDateTime, plural } from "../format.js";

function unavailableMessage(error) {
  if (error instanceof ApiError && error.status === 503) {
    return "No AI model is available for chat yet. Save an OpenRouter key and pick an LLM model in Settings, or ask the server's administrator to set one up.";
  }
  return error.friendly || "Couldn't get an answer. Try again.";
}

function citationList(citations) {
  if (!citations.length) return null;
  return h(
    "ol",
    { class: "citations", "aria-label": "Sources" },
    citations.map((citation, index) =>
      h(
        "li",
        {},
        h(
          "a",
          { class: "citation", href: `#/documents/${citation.document_id}?page=${citation.page_number}` },
          h("span", { class: "citation-number" }, String(index + 1)),
          h("span", { class: "citation-title" }, citation.document_title),
          h("span", { class: "citation-quote" }, citation.quote ? `“${citation.quote}”` : ""),
          h("span", { class: "citation-page" }, `p.${citation.page_number} ↗`),
        ),
      ),
    ),
  );
}

function messageElement(message) {
  if (message.role === "user") {
    return h("div", { class: "chat-question" }, h("p", {}, message.content));
  }
  return h(
    "article",
    { class: "chat-answer", "aria-label": "Answer" },
    h("div", { class: "chat-answer-text" }, message.content),
    citationList(message.citations),
    message.citations.length ? null : h("p", { class: "chat-answer-note" }, "No source pages were cited."),
  );
}

export function renderChat({ main, signal, query }) {
  // `asked` stops the initial load from replacing a conversation the user already started.
  const state = { conversations: [], current: query.get("c") || null, sending: false, asked: false };
  const thread = h("div", { class: "chat-thread", "aria-live": "polite" });
  const picker = h("select", { class: "pill-select", id: "chat-picker", "aria-label": "Conversation" });
  const counter = h("span", { class: "eyebrow" }, "Ask");
  const input = h("textarea", {
    id: "chat-input",
    rows: 1,
    maxlength: 8000,
    placeholder: "Ask anything about your documents…",
    "aria-label": "Your question",
  });
  const send = h("button", { type: "submit", class: "btn btn-primary" }, "Ask", h("span", { class: "arrow", "aria-hidden": "true" }, " ↗"));
  const error = h("p", { class: "form-error", role: "alert", hidden: true });

  function setUrl() {
    history.replaceState(null, "", state.current ? `#/ask?c=${state.current}` : "#/ask");
  }

  function drawPicker() {
    replace(
      picker,
      h("option", { value: "" }, "New conversation"),
      state.conversations.map((item) =>
        h("option", { value: item.id, selected: item.id === state.current }, `${item.title || "Untitled"} · ${formatDateTime(item.updated_at)}`),
      ),
    );
  }

  function emptyThread() {
    replace(
      thread,
      h(
        "div",
        { class: "chat-empty" },
        h("p", {}, "Try questions like:"),
        h(
          "ul",
          {},
          ["How much was the car insurance in 2026?", "When does my lease end?", "Which invoices mention Nordwave?"].map((example) =>
            h(
              "li",
              {},
              h(
                "button",
                {
                  type: "button",
                  class: "link-button",
                  onClick: () => {
                    input.value = example;
                    input.focus();
                  },
                },
                example,
              ),
            ),
          ),
        ),
      ),
    );
  }

  async function loadConversations() {
    const page = await api("/conversations", { signal, query: { limit: 50 } });
    state.conversations = page.items;
    drawPicker();
  }

  async function loadMessages() {
    if (!state.current) {
      emptyThread();
      return;
    }
    replace(thread, h("p", { class: "muted" }, "Loading conversation…"));
    const messages = [];
    for (let offset = 0; ; offset += 100) {
      const page = await api(`/conversations/${state.current}/messages`, { signal, query: { limit: 100, offset } });
      messages.push(...page.items);
      if (messages.length >= page.total || !page.items.length) break;
    }
    replace(thread, messages.length ? messages.map(messageElement) : null);
    if (!messages.length) emptyThread();
  }

  picker.addEventListener("change", async () => {
    state.current = picker.value || null;
    setUrl();
    error.hidden = true;
    await loadMessages().catch((failure) => replace(thread, h("p", {}, failure.friendly)));
  });

  async function ask(event) {
    event.preventDefault();
    const content = input.value.trim();
    if (!content || state.sending) return;
    state.sending = true;
    state.asked = true;
    send.disabled = true;
    error.hidden = true;
    if (thread.querySelector(".chat-empty")) replace(thread);
    const pendingQuestion = messageElement({ role: "user", content });
    const thinking = h("article", { class: "chat-answer chat-thinking", "aria-label": "Answer" }, h("p", { class: "muted" }, "Reading your documents…"));
    thread.append(pendingQuestion, thinking);
    thinking.scrollIntoView({ behavior: "smooth", block: "nearest" });
    try {
      if (!state.current) {
        const conversation = await api("/conversations", { method: "POST", body: {} });
        state.current = conversation.id;
        setUrl();
      }
      const reply = await api(`/conversations/${state.current}/messages`, { method: "POST", body: { content } });
      thinking.replaceWith(messageElement(reply.assistant_message));
      input.value = "";
      await loadConversations().catch(() => {});
    } catch (failure) {
      if (failure.name === "AbortError") return;
      pendingQuestion.remove();
      thinking.remove();
      if (!thread.children.length) emptyThread();
      error.textContent = unavailableMessage(failure);
      error.hidden = false;
    } finally {
      state.sending = false;
      send.disabled = false;
      input.focus();
    }
  }

  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      form.requestSubmit();
    }
  });
  const form = h("form", { class: "chat-composer", onSubmit: ask }, input, send);

  main.append(
    h(
      "div",
      { class: "chat" },
      h(
        "div",
        { class: "page-intro" },
        counter,
        h("h1", { class: "display display-md" }, "Ask your archive."),
        h("p", { class: "muted chat-lead" }, "Answers come only from your documents, with a link to the exact page each fact was taken from."),
      ),
      h("div", { class: "chat-toolbar" }, picker, h("button", { type: "button", class: "btn btn-outline btn-sm", onClick: () => {
        state.current = null;
        picker.value = "";
        setUrl();
        emptyThread();
        input.focus();
      } }, "New conversation")),
      thread,
      error,
      form,
    ),
  );

  api("/documents", { signal, query: { limit: 1 } })
    .then((page) => (counter.textContent = `Ask · ${plural(page.total, "document")}`))
    .catch(() => {});
  loadConversations()
    .then(() => {
      if (state.asked) return undefined;
      if (state.current && !state.conversations.some((item) => item.id === state.current)) {
        state.current = null; // Unknown or another account's conversation in the URL.
        drawPicker();
      }
      setUrl();
      return loadMessages();
    })
    .catch((failure) => {
      if (failure.name !== "AbortError") replace(thread, h("p", {}, failure.friendly || "Couldn't load your conversations."));
    });
  return { title: "Ask" };
}
