import { ApiError, api, uploadDocument } from "./api.js";
import { formatBytes } from "./format.js";

const ACCEPTED_TYPES = new Set(["application/pdf", "image/jpeg", "image/png", "image/tiff", "image/webp"]);
const ACCEPTED_EXTENSIONS = /\.(pdf|jpe?g|png|tiff?|webp)$/i;
export const ACCEPT_ATTRIBUTE = ".pdf,.jpg,.jpeg,.png,.tif,.tiff,.webp,application/pdf,image/jpeg,image/png,image/tiff,image/webp";

/**
 * Observable upload queue (Observer pattern). Views subscribe while visible; uploads keep
 * running across screens. At most `concurrency` files are sent at the same time.
 *
 * Item states: waiting → uploading → accepted | duplicate | rejected | queue_failed
 */
class UploadQueue {
  constructor({ concurrency = 3 } = {}) {
    this.concurrency = concurrency;
    this.items = [];
    this.listeners = new Set();
    this.active = 0;
    this.nextId = 1;
    this.limits = { maxBytes: Infinity };
  }

  subscribe(listener) {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  emit(item) {
    for (const listener of this.listeners) listener(this.items, item);
  }

  configure({ maxBytes }) {
    this.limits.maxBytes = maxBytes ?? Infinity;
  }

  get busy() {
    return this.items.some((item) => item.state === "waiting" || item.state === "uploading" || item.cancellation);
  }

  /**
   * Queue files. `folderId` is the destination folder; `paths` optionally maps a file to its
   * relative path inside an uploaded folder (shown for reference, never used as a file path).
   */
  add(files, { ocrLanguages = [], ocrMode = "auto", ocrModels = [], ocrPreprocess = null, folderId = null, folderName = null, paths = null } = {}) {
    for (const file of files) {
      const item = {
        id: this.nextId++,
        file,
        name: file.name,
        path: paths?.get(file) || null,
        size: file.size,
        ocrLanguages,
        ocrMode,
        ocrModels,
        ocrPreprocess,
        folderId,
        folderName,
        state: "waiting",
        progress: 0,
        error: null,
        retryable: false,
        documentId: null,
        jobId: null,
        inTrash: false,
        controller: null,
      };
      const problem = this.precheck(file);
      if (problem) Object.assign(item, { state: "rejected", error: problem });
      this.items.unshift(item);
    }
    this.emit();
    this.pump();
  }

  // Cheap checks that save a pointless upload; the server still validates the content itself.
  precheck(file) {
    if (file.size === 0) return "This file is empty.";
    if (file.size > this.limits.maxBytes) {
      return `Larger than the ${formatBytes(this.limits.maxBytes)} limit.`;
    }
    if (!ACCEPTED_TYPES.has(file.type) && !ACCEPTED_EXTENSIONS.test(file.name)) {
      return "Unsupported file type. Use PDF, JPEG, PNG, TIFF, or WebP.";
    }
    return null;
  }

  retry(id) {
    const item = this.items.find((candidate) => candidate.id === id);
    if (!item || item.state !== "rejected" || !item.retryable) return;
    Object.assign(item, { state: "waiting", progress: 0, error: null, retryable: false, uncertain: false, cancelRequested: false, cancelError: null });
    this.emit(item);
    this.pump();
  }

  dismiss(id) {
    this.items = this.items.filter((item) => item.id !== id);
    this.emit();
  }

  async cancel(id) {
    const item = this.items.find((candidate) => candidate.id === id);
    if (!item) return null;
    if (item.cancellation) return item.cancellation;
    item.cancelRequested = true;
    item.cancelError = null;
    item.cancellation = this.cancelItem(item);
    this.emit(item);
    try {
      return await item.cancellation;
    } catch (error) {
      item.cancelError = error.friendly || error.message || "Couldn't cancel this upload. Try again.";
      throw error;
    } finally {
      item.cancellation = null;
      this.emit(item);
    }
  }

  async cancelItem(item) {
    // Do not abort an in-flight upload: the server may already have saved it. Wait for
    // its IDs, then delete exactly that upload, even if processing has finished meanwhile.
    if (item.state === "uploading") await item.uploadTask;
    if (!this.items.includes(item)) return null; // Signed out while waiting.
    let documentId = null;
    if (item.state === "accepted" || item.state === "queue_failed") {
      try {
        await api(`/jobs/${item.jobId}/cancel`, { method: "POST" });
      } catch (error) {
        if (error.status !== 404) throw error; // Already removed in another tab.
      }
      documentId = item.documentId;
    } else if (item.uncertain) {
      throw new Error("Couldn't confirm the upload outcome. Refresh the queue and cancel the saved file if it appears.");
    }
    // A duplicate refers to an existing document, which cancelling this upload must not delete.
    this.dismiss(item.id);
    return { documentId };
  }

  /** Remove local rows the server now reports as jobs. */
  forgetAccepted(jobIds) {
    const before = this.items.length;
    this.items = this.items.filter(
      (item) => !(item.jobId && jobIds.has(item.jobId) && item.state !== "duplicate" && !item.cancelRequested),
    );
    if (this.items.length !== before) this.emit();
  }

  cancelAll() {
    for (const item of this.items) item.controller?.abort();
    this.items = [];
    this.emit();
  }

  pump() {
    while (this.active < this.concurrency) {
      const next = [...this.items].reverse().find((item) => item.state === "waiting");
      if (!next) return;
      next.uploadTask = this.start(next);
    }
  }

  async start(item) {
    this.active += 1;
    item.state = "uploading";
    item.controller = new AbortController();
    this.emit(item);
    try {
      const result = await uploadDocument(item.file, {
        ocrLanguages: item.ocrLanguages,
        ocrMode: item.ocrMode,
        ocrModels: item.ocrModels,
        ocrPreprocess: item.ocrPreprocess,
        folderId: item.folderId,
        signal: item.controller.signal,
        onProgress: (fraction) => {
          item.progress = fraction;
          this.emit(item);
        },
      });
      this.settle(item, result);
    } catch (error) {
      if (error.name === "AbortError") return;
      const failure = error instanceof ApiError ? error : new ApiError(0, null, { network: true });
      Object.assign(item, { state: "rejected", error: failure.friendly, retryable: true, uncertain: true });
    } finally {
      item.controller = null;
      this.active -= 1;
      this.emit(item);
      this.pump();
    }
  }

  settle(item, { status, body, retryAfter }) {
    const error = body?.error ?? {};
    if (status === 202) {
      Object.assign(item, { state: "accepted", progress: 1, documentId: body.document_id, jobId: body.job_id });
    } else if (status === 409 && error.code === "duplicate_document") {
      Object.assign(item, {
        state: "duplicate",
        documentId: error.existing_document_id,
        inTrash: Boolean(error.in_trash),
      });
    } else if (status === 503 && error.job_id) {
      // The original and job are saved; the job row offers "Retry" through resubmission.
      Object.assign(item, { state: "queue_failed", documentId: error.document_id, jobId: error.job_id });
    } else {
      const failure = new ApiError(status, body, { retryAfter });
      Object.assign(item, {
        state: "rejected",
        error: status === 400 || status === 413 || status === 415 ? error.message : failure.friendly,
        retryable: failure.retryable,
        uncertain: status >= 500,
      });
    }
  }
}

export const uploads = new UploadQueue({ concurrency: 3 });

addEventListener("beforeunload", (event) => {
  if (uploads.busy) event.preventDefault();
});
