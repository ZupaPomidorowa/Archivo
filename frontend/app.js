import { ApiError, api, onUnauthorized } from "./js/api.js";
import { h, replace } from "./js/dom.js";
import { initials } from "./js/format.js";
import { installSelects } from "./js/select.js";
import { icon } from "./js/icons.js";
import { session } from "./js/session.js";
import { toast } from "./js/toast.js";
import { uploads } from "./js/uploads.js";
import { renderAuth } from "./js/views/auth.js";
import { renderChat } from "./js/views/chat.js";
import { renderDocuments } from "./js/views/documents.js";
import { renderLibrary } from "./js/views/library.js";
import { renderOrganize } from "./js/views/organize.js";
import { renderProcessing } from "./js/views/processing.js";
import { renderScan } from "./js/views/scan.js";
import { renderSettings } from "./js/views/settings.js";
import { renderTrash } from "./js/views/trash.js";
import { renderViewer } from "./js/views/viewer.js";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const RETURN_KEY = "folio.returnTo";
const PUBLIC_ROUTES = new Set(["signin", "signup", "reset", "resetConfirm"]);
const NAV = [
  ["documents", "#/documents", "Documents"],
  ["processing", "#/processing", "Upload"],
  ["library", "#/library", "Search"],
  ["ask", "#/ask", "Ask"],
];
// Screens without their own navigation entry highlight their parent.
const NAV_PARENT = { organize: "library", scan: "processing" };
const VIEWS = {
  library: renderLibrary,
  ask: renderChat,
  documents: renderDocuments,
  processing: renderProcessing,
  viewer: renderViewer,
  trash: renderTrash,
  organize: renderOrganize,
  scan: renderScan,
  settings: renderSettings,
};

let current = null; // { cleanup, controller } of the visible view
let renderCount = 0;
let closeAccountMenu = null; // document click listener of the current header

function parseRoute() {
  const raw = location.hash.startsWith("#/") ? location.hash.slice(1) : "/";
  const [path, queryString = ""] = raw.split("?");
  const query = new URLSearchParams(queryString);
  const parts = path.split("/").filter(Boolean);
  const [first, second] = parts;
  if (!first) return { name: "documents", query };
  if (first === "library" && parts.length === 1) return { name: "library", query };
  if (parts.length === 1 && ["documents", "processing", "ask", "trash", "organize", "scan", "settings"].includes(first)) {
    return { name: first, query };
  }
  if (first === "documents" && parts.length === 2 && UUID.test(second)) {
    return { name: "viewer", params: { id: second.toLowerCase() }, query };
  }
  if (first === "login" && parts.length === 1) return { name: "signin", query };
  if (first === "register" && parts.length === 1) return { name: "signup", query };
  if (first === "reset" && parts.length === 1) return { name: "reset", query };
  if (first === "reset" && second === "confirm" && parts.length === 2) return { name: "resetConfirm", query };
  return { name: "notFound", query };
}

export function navigate(hash) {
  if (location.hash === hash) render();
  else location.hash = hash;
}

function rememberReturn() {
  try {
    sessionStorage.setItem(RETURN_KEY, location.hash);
  } catch {
    // Returning to the original page after sign-in is only a convenience.
  }
}

function takeReturn() {
  try {
    const value = sessionStorage.getItem(RETURN_KEY);
    sessionStorage.removeItem(RETURN_KEY);
    return value && value.startsWith("#/") && !/^#\/(login|register|reset)/.test(value) ? value : null;
  } catch {
    return null;
  }
}

async function signOut() {
  try {
    await api("/auth/logout", { method: "POST", workspace: false, authRedirect: false });
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 401) {
      toast("Couldn't reach the server, but you were signed out on this device.", { tone: "error" });
    }
  }
  uploads.cancelAll();
  session.clear();
  navigate("#/login");
}

function accountMenu() {
  const user = session.user;
  const name = user.display_name || null;
  const setOpen = (open) => {
    menu.hidden = !open;
    toggle.setAttribute("aria-expanded", String(open));
    toggle.classList.toggle("is-open", open);
  };
  const menu = h(
    "div",
    { class: "account-menu", id: "account-menu", hidden: true },
    h(
      "div",
      { class: "account-head" },
      h("span", { class: "avatar avatar-static", "aria-hidden": "true" }, initials(user)),
      h(
        "div",
        { class: "account-identity" },
        h("span", { class: "account-name" }, name || user.email),
        name ? h("span", { class: "account-email" }, user.email) : null,
      ),
    ),
    h(
      "div",
      { class: "account-items" },
      h("a", { href: "#/settings", class: "menu-item", onClick: () => setOpen(false) }, icon("sliders"), "Settings"),
      h("a", { href: "#/trash", class: "menu-item", onClick: () => setOpen(false) }, icon("trash"), "Trash"),
      h("button", { type: "button", class: "menu-item menu-item-danger", onClick: signOut }, icon("signOut"), "Sign out"),
    ),
  );
  const toggle = h(
    "button",
    {
      type: "button",
      class: "avatar",
      "aria-label": `Account: ${name || user.email}`,
      "aria-expanded": "false",
      "aria-controls": "account-menu",
      onClick: () => {
        setOpen(menu.hidden);
        if (!menu.hidden) menu.querySelector(".menu-item")?.focus();
      },
    },
    initials(user),
  );
  const close = (event) => {
    if (!menu.hidden && !wrapper.contains(event.target)) setOpen(false);
  };
  const wrapper = h("div", { class: "account" }, toggle, menu);
  wrapper.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !menu.hidden) {
      setOpen(false);
      toggle.focus();
    }
  });
  closeAccountMenu = close;
  document.addEventListener("click", close);
  return wrapper;
}

// The image is decorative here because the visible "Archivo" text names the link.
function logoMark() {
  return h("img", { src: "/static/img/archivo-logo.svg", alt: "", class: "brand-mark", width: 36, height: 32 });
}

function renderHeader(route) {
  const header = document.getElementById("site-header");
  if (closeAccountMenu) document.removeEventListener("click", closeAccountMenu);
  closeAccountMenu = null;
  const brand = h("a", { href: "#/documents", class: "brand brand-logo" }, logoMark(), "Archivo");
  if (!session.user) {
    // Sign-in screens: logo only; the card links between sign in and sign up.
    replace(header, h("a", { href: "#/login", class: "brand brand-logo" }, logoMark(), "Archivo"));
    return;
  }
  const active = NAV_PARENT[route.name] || route.name;
  replace(
    header,
    brand,
    h(
      "nav",
      { class: "site-nav", "aria-label": "Main" },
      NAV.map(([name, href, label]) =>
        h("a", { href, class: "nav-link", "aria-current": name === active ? "page" : null }, label),
      ),
    ),
    h(
      "div",
      { class: "header-actions" },
      accountMenu(),
    ),
  );
}

function renderNotFound({ main }) {
  main.append(
    h(
      "div",
      { class: "page-intro" },
      h("span", { class: "eyebrow" }, "Not found"),
      h("h1", { class: "display display-md" }, "This page doesn't exist."),
      h("a", { href: "#/library", class: "btn btn-primary" }, "Go to your library"),
    ),
  );
  return { title: "Not found" };
}

function renderStartupError(main, error) {
  replace(
    main,
    h(
      "div",
      { class: "page-intro" },
      h("span", { class: "eyebrow" }, "Unavailable"),
      h("h1", { class: "display display-md" }, "Folio can't reach its server."),
      h("p", { class: "muted" }, error.friendly || "The server isn't responding."),
      h("button", { type: "button", class: "btn btn-primary", onClick: () => location.reload() }, "Try again"),
    ),
  );
}

async function render() {
  const token = ++renderCount;
  current?.controller.abort();
  current?.cleanup?.();
  current = null;

  const main = document.getElementById("main");
  const route = parseRoute();
  if (!session.loaded) {
    try {
      await session.load();
    } catch (error) {
      renderStartupError(main, error);
      return;
    }
  }
  if (token !== renderCount) return;

  if (!session.user && !PUBLIC_ROUTES.has(route.name)) {
    rememberReturn();
    navigate("#/login");
    return;
  }
  if (session.user && (route.name === "signin" || route.name === "signup")) {
    navigate("#/documents");
    return;
  }

  const header = document.getElementById("site-header");
  header.hidden = false;
  header.dataset.variant = session.user ? "app" : "public";
  renderHeader(route);
  document.body.dataset.route = route.name;

  const controller = new AbortController();
  const context = { main, route, query: route.query, params: route.params, navigate, signal: controller.signal };
  main.replaceChildren();
  let view;
  if (PUBLIC_ROUTES.has(route.name)) {
    view = renderAuth({
      ...context,
      mode: route.name,
      onSignedIn: async () => {
        await session.load();
        navigate(takeReturn() || "#/documents");
      },
    });
  } else {
    view = (VIEWS[route.name] || renderNotFound)(context);
  }

  current = { controller, cleanup: view?.cleanup };
  document.title = view?.title ? `${view.title} · Folio` : "Folio";
  // Move focus to the new page's heading so screen readers announce the navigation.
  if (renderCount > 1 && route.name !== "viewer") {
    // (The viewer focuses its own heading once the document has loaded.)
    const heading = main.querySelector("h1");
    if (heading) {
      heading.setAttribute("tabindex", "-1");
      heading.focus({ preventScroll: true });
    }
  }
  scrollTo(0, 0);
}

// Profile changes (Settings) update the avatar and menu without reloading the page.
addEventListener("folio:user-changed", () => renderHeader(parseRoute()));

onUnauthorized(() => {
  if (!session.user) return;
  uploads.cancelAll();
  session.clear();
  rememberReturn();
  toast("Your session ended. Sign in again to continue.", { tone: "error" });
  navigate("#/login?expired=1");
});

document.querySelector(".skip-link")?.addEventListener("click", (event) => {
  event.preventDefault();
  const main = document.getElementById("main");
  main.focus();
});

addEventListener("hashchange", () => {
  if (location.hash.startsWith("#/") || location.hash === "") render();
});
installSelects();
render();
