import { ApiError, api } from "./api.js";

// Folders and tags of the current workspace, shared by several screens. Small lists, so the
// whole list is loaded (100 per request) and refreshed after any change.
const cache = { folders: null, tags: null };

async function loadAll(kind, signal) {
  const items = [];
  for (let offset = 0; ; offset += 100) {
    const page = await api(`/${kind}`, { signal, query: { limit: 100, offset } });
    items.push(...page.items);
    if (items.length >= page.total || !page.items.length) return items;
  }
}

export async function folders({ signal, fresh = false } = {}) {
  if (fresh || !cache.folders) cache.folders = await loadAll("folders", signal);
  return cache.folders;
}

export async function tags({ signal, fresh = false } = {}) {
  if (fresh || !cache.tags) cache.tags = await loadAll("tags", signal);
  return cache.tags;
}

export function forget() {
  cache.folders = null;
  cache.tags = null;
}

function sameName(a, b) {
  return a.trim().toLocaleLowerCase() === b.trim().toLocaleLowerCase();
}

/** Return the tag, or top-level folder, with this name, creating it if needed (names ignore case). */
export async function ensure(kind, name) {
  const clean = name.trim().slice(0, 100);
  const list = kind === "folders" ? await folders() : await tags();
  const topLevel = (item) => kind !== "folders" || !item.parent_id;
  const existing = list.find((item) => topLevel(item) && sameName(item.name, clean));
  if (existing) return existing;
  try {
    const created = await api(`/${kind}`, { method: "POST", body: { name: clean } });
    list.push(created);
    return created;
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 409) throw error;
    // Created meanwhile (another tab or upload): reload and use it.
    const fresh = kind === "folders" ? await folders({ fresh: true }) : await tags({ fresh: true });
    const match = fresh.find((item) => topLevel(item) && sameName(item.name, clean));
    if (!match) throw error;
    return match;
  }
}

export function nameOf(list, id) {
  return list?.find((item) => item.id === id)?.name || null;
}

/** "Car › Insurance" for a folder, following parent links (null for no folder). */
export function folderPath(list, id) {
  const byId = new Map((list || []).map((item) => [item.id, item]));
  const parts = [];
  let current = byId.get(id);
  while (current && parts.length < 50) {
    parts.unshift(current.name);
    current = current.parent_id ? byId.get(current.parent_id) : null;
  }
  return parts.length ? parts.join(" › ") : null;
}

/** IDs of a folder and everything inside it. */
export function folderSubtree(list, id) {
  const ids = new Set([id]);
  let grew = true;
  while (grew) {
    grew = false;
    for (const item of list) {
      if (item.parent_id && ids.has(item.parent_id) && !ids.has(item.id)) {
        ids.add(item.id);
        grew = true;
      }
    }
  }
  return ids;
}

/** [{ id, label }] for folder pickers, labelled by path and sorted so children follow parents. */
export function folderOptions(list, { exclude = new Set() } = {}) {
  return (list || [])
    .filter((item) => !exclude.has(item.id))
    .map((item) => ({ id: item.id, label: folderPath(list, item.id) }))
    .sort((a, b) => a.label.localeCompare(b.label));
}
