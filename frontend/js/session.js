import { api, resetCsrf, setWorkspace } from "./api.js";
import { forget as forgetCatalog } from "./catalog.js";

const WORKSPACE_KEY = "folio.workspace";

function remembered() {
  try {
    return sessionStorage.getItem(WORKSPACE_KEY);
  } catch {
    return null;
  }
}

function remember(id) {
  try {
    if (id) sessionStorage.setItem(WORKSPACE_KEY, id);
    else sessionStorage.removeItem(WORKSPACE_KEY);
  } catch {
    // Storage can be unavailable (private mode); the first workspace is used instead.
  }
}

/** The signed-in user and their selected workspace. The server checks membership on every call. */
export const session = {
  user: null,
  workspace: null,
  info: null,
  loaded: false,

  async load() {
    try {
      this.user = await api("/auth/me", { workspace: false, authRedirect: false });
    } catch (error) {
      if (error.status !== 401) throw error;
      this.user = null;
    }
    forgetCatalog();
    if (this.user) await this.selectWorkspace();
    this.loaded = true;
  },

  async selectWorkspace() {
    const result = await api("/workspaces", { workspace: false, query: { limit: 100 } });
    const items = result.items;
    const saved = remembered();
    this.workspace =
      items.find((item) => item.id === saved) ||
      items.find((item) => item.role === "owner") ||
      items[0] ||
      null;
    setWorkspace(this.workspace?.id ?? null);
    remember(this.workspace?.id ?? null);
  },

  async serviceInfo() {
    this.info ??= await api("/info", { workspace: false, authRedirect: false });
    return this.info;
  },

  clear() {
    this.user = null;
    this.workspace = null;
    setWorkspace(null);
    remember(null);
    resetCsrf();
    forgetCatalog(); // Never show one account's folder/tag names to the next one in this tab.
  },
};
