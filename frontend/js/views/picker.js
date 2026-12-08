import { h, replace } from "../dom.js";
import { toast } from "../toast.js";

/**
 * A chip list with a search box: the chosen items show as removable chips; typing in the search
 * box lists the others in a scrollable list, and clicking one adds it.
 *
 * `items()` gives `[{ id, name, hint }]` and `chosen()` the chosen ids as a Set; both are read on
 * every draw. `onChange(nextSet, message)` saves a change and returns when it is done. The
 * picker redraws afterwards, so `chosen()` should then report the saved state. `blocked()` may
 * return a note that disables the picker (for example, "Add an API key first"). With

 * `inline` lays the chips and the search box out in one row, with the list as a popover below.
 * With `listOnFocus` the whole list opens when the search box is focused, before anything is typed.
 */
export function chipPicker({ noun, max, minOne = false, listOnFocus = false, inline = false, items, chosen, onChange, blocked = () => "" }) {
  const chips = h("div", { class: "chip-row chip-row-start", "aria-label": `Chosen ${noun}` });
  const search = h("input", {
    type: "search",
    class: "language-search",
    autocomplete: "off",
    "aria-label": `Search ${noun} to add`,
    onInput: () => draw(),
    onFocus: () => {
      focused = true;
      draw();
    },
    onBlur: () => {
      focused = false;
      draw();
    },
  });
  let focused = false;
  const results = h("ul", {
    class: "language-results",
    "aria-label": `${noun} you can add`,
    // Keep the search box focused while a result is clicked, so the list stays open.
    onMousedown: (event) => event.preventDefault(),
  });
  const element = h("div", { class: `language-picker${inline ? " is-inline" : ""}` }, chips, search, results);

  async function change(next, message) {
    await onChange(next, message);
    draw();
  }

  function draw() {
    const all = items();
    const picked = chosen();
    const note = blocked();
    const full = picked.size >= max;
    replace(
      chips,
      all
        .filter((item) => picked.has(item.id))
        .map((item) =>
          h(
            "span",
            { class: "chip chip-dark chip-static language-chip" },
            item.name,
            h(
              "button",
              {
                type: "button",
                class: "chip-remove",
                "aria-label": `Remove ${item.name}`,
                onClick: () => {
                  if (minOne && picked.size === 1) {
                    toast(`Keep at least one of the ${noun}.`, { tone: "error" });
                    return;
                  }
                  const next = new Set(picked);
                  next.delete(item.id);
                  change(next, `${item.name} removed.`);
                },
              },
              "×",
            ),
          ),
        ),
    );
    const needle = search.value.trim().toLowerCase();
    search.disabled = full || Boolean(note);
    search.placeholder = note || (full ? `Up to ${max}. Remove one to add another.` : `Search ${noun}…`);
    const matches = all.filter((item) => !picked.has(item.id) && `${item.name} ${item.hint || ""}`.toLowerCase().includes(needle));
    replace(
      results,
      full || note || (!needle && !(listOnFocus && focused))
        ? []
        : matches.length
          ? matches.map((item) =>
              h(
                "li",
                {},
                h(
                  "button",
                  { type: "button", class: "language-option", onClick: () => change(new Set([...picked, item.id]), `${item.name} added.`) },
                  h("span", {}, item.name),
                  h("span", { class: "muted" }, item.hint || ""),
                ),
              ),
            )
          : [h("li", { class: "muted language-empty" }, `No ${noun} match.`)],
    );
  }

  return { element, draw };
}
