// Shared API helper: same-origin session cookie, CSRF tokens, workspace header, readable errors.

const BASE = "/api/v1";
const UNSAFE_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);

let csrfToken = null;
let csrfRequest = null; // One shared fetch: each /auth/csrf call replaces the CSRF cookie.
let workspaceId = null;
let unauthorizedHandler = () => {};

export class ApiError extends Error {
  constructor(status, body = null, { network = false, retryAfter = null } = {}) {
    const error = body?.error ?? {};
    super(error.message || (network ? "Network error" : `HTTP ${status}`));
    this.status = status;
    this.code = network ? "network" : error.code || "http_error";
    this.details = error.details || [];
    this.requestId = error.request_id || null;
    this.body = body;
    this.retryAfter = retryAfter;
  }

  /** A sentence that is safe and useful to show to the user. */
  get friendly() {
    switch (this.code) {
      case "network":
        return "Can't reach the server. Check your connection and try again.";
      case "too_many_requests": {
        const minutes = Math.max(1, Math.ceil((this.retryAfter || 60) / 60));
        return `Too many attempts. Try again in ${minutes} minute${minutes === 1 ? "" : "s"}.`;
      }
      case "not_found":
        return "This item doesn't exist or isn't in your archive.";
      case "unauthorized":
        return "Your session has ended. Sign in again.";
      case "forbidden":
        return "You don't have access to this workspace.";
      default:
        if (this.status >= 500) {
          const reference = this.requestId ? ` Reference: ${this.requestId}.` : "";
          return `Something went wrong on the server.${reference}`;
        }
        return this.message;
    }
  }

  get retryable() {
    return this.code === "network" || this.status >= 500 || this.status === 429;
  }

  static async from(response) {
    let body = null;
    try {
      body = await response.json();
    } catch {
      body = null;
    }
    const retryAfter = Number(response.headers.get("Retry-After")) || null;
    return new ApiError(response.status, body, { retryAfter });
  }
}

export function setWorkspace(id) {
  workspaceId = id;
}

export function resetCsrf() {
  csrfToken = null;
  csrfRequest = null;
}

// Forget the token only if no other request has already replaced it.
function invalidateCsrf(token) {
  if (csrfToken === token) csrfToken = null;
}

/** Called when a protected request returns 401, for example after the session expired. */
export function onUnauthorized(handler) {
  unauthorizedHandler = handler;
}

async function getCsrfToken() {
  if (csrfToken) return csrfToken;
  // Concurrent callers (e.g. three uploads right after sign-in) must share one token: a second
  // fetch would replace the cookie and invalidate the token the first caller already sent.
  csrfRequest ??= api("/auth/csrf", { workspace: false, authRedirect: false })
    .then((result) => {
      csrfToken = result.csrf_token;
      return csrfToken;
    })
    .finally(() => {
      csrfRequest = null;
    });
  return csrfRequest;
}

function buildUrl(path, query) {
  const url = new URL(BASE + path, location.origin);
  for (const [key, value] of Object.entries(query || {})) {
    if (value === undefined || value === null || value === "") continue;
    for (const item of [value].flat()) url.searchParams.append(key, String(item));
  }
  return url.pathname + url.search;
}

/**
 * Call the JSON API. Options: method, body, query, signal, workspace (send X-Workspace-ID),
 * authRedirect (treat 401 as an expired session), raw (return the Response).
 */
export async function api(path, options = {}) {
  const {
    method = "GET",
    body,
    query,
    signal,
    workspace = true,
    authRedirect = true,
    raw = false,
    csrfRetry = true,
  } = options;
  const headers = { Accept: "application/json" };
  if (workspace) {
    if (!workspaceId) throw new ApiError(0, { error: { message: "No workspace is selected." } });
    headers["X-Workspace-ID"] = workspaceId;
  }
  const unsafe = UNSAFE_METHODS.has(method);
  const token = unsafe ? await getCsrfToken() : null;
  if (unsafe) headers["X-CSRF-Token"] = token;
  let payload;
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    payload = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch(buildUrl(path, query), {
      method,
      headers,
      body: payload,
      credentials: "same-origin",
      cache: "no-store",
      signal,
    });
  } catch (error) {
    if (error.name === "AbortError") throw error;
    throw new ApiError(0, null, { network: true });
  }
  // CSRF tokens expire after an hour and are replaced at login: refresh once, then retry.
  if (response.status === 403 && unsafe && csrfRetry) {
    invalidateCsrf(token);
    return api(path, { ...options, csrfRetry: false });
  }
  if (!response.ok) {
    const error = await ApiError.from(response);
    if (response.status === 401 && authRedirect) unauthorizedHandler(error);
    throw error;
  }
  if (raw) return response;
  if (response.status === 204) return null;
  return response.json();
}

/** Fetch a protected file as a Blob; browsers cannot add X-Workspace-ID to <img>/<iframe>. */
export async function fetchBlob(path, { signal } = {}) {
  const response = await api(path, { signal, raw: true });
  return response.blob();
}

/**
 * Upload one file with byte progress (fetch has no upload progress events).
 * Resolves with { status, body } for any HTTP response, so callers can handle 409/503 details.
 */
export function uploadDocument(
  file,
  { ocrLanguages = [], ocrMode = "auto", ocrModels = [], ocrPreprocess = null, folderId = null, onProgress, signal } = {},
) {
  const send = async (retry) => {
    const token = await getCsrfToken();
    const form = new FormData();
    form.append("file", file, file.name);
    for (const language of ocrLanguages) form.append("ocr_languages", language);
    if (ocrMode && ocrMode !== "auto") form.append("ocr_mode", ocrMode);
    for (const model of ocrModels) form.append("ocr_models", model);
    if (ocrPreprocess !== null && ocrPreprocess !== undefined) form.append("ocr_preprocess", String(ocrPreprocess));
    if (folderId) form.append("folder_id", folderId);
    return new Promise((resolve, reject) => {
      const request = new XMLHttpRequest();
      request.open("POST", `${BASE}/documents`);
      request.setRequestHeader("Accept", "application/json");
      request.setRequestHeader("X-Workspace-ID", workspaceId);
      request.setRequestHeader("X-CSRF-Token", token);
      request.upload.addEventListener("progress", (event) => {
        if (event.lengthComputable) onProgress?.(event.loaded / event.total);
      });
      request.addEventListener("load", () => {
        let body = null;
        try {
          body = JSON.parse(request.responseText);
        } catch {
          body = null;
        }
        const retryAfter = Number(request.getResponseHeader("Retry-After")) || null;
        resolve({ status: request.status, body, retryAfter });
      });
      request.addEventListener("error", () => reject(new ApiError(0, null, { network: true })));
      request.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")));
      signal?.addEventListener("abort", () => request.abort(), { once: true });
      request.send(form);
    }).then((result) => {
      if (result.status === 403 && retry) {
        invalidateCsrf(token);
        return send(false);
      }
      if (result.status === 401) unauthorizedHandler(new ApiError(401, result.body));
      return result;
    });
  };
  return send(true);
}
