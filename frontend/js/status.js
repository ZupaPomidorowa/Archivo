import { h } from "./dom.js";

const STATUS = {
  queued: { label: "Queued", tone: "light" },
  processing: { label: "Processing", tone: "busy" },
  completed: { label: "Ready", tone: "done" },
  failed: { label: "Failed", tone: "warn" },
};

export const ACTIVE_STATUSES = new Set(["queued", "processing"]);

export function statusBadge(status, label) {
  const info = STATUS[status] || { label: status, tone: "light" };
  return h("span", { class: `badge badge-${info.tone}` }, label || info.label);
}

/** Poll with setTimeout while `shouldContinue()` holds; pauses while the tab is hidden. */
export function poller(task, { interval = 2000, shouldContinue }) {
  let timer = null;
  let stopped = false;
  const schedule = () => {
    clearTimeout(timer);
    if (stopped || document.hidden || !shouldContinue()) return;
    timer = setTimeout(run, interval);
  };
  const run = async () => {
    if (stopped) return;
    try {
      await task();
    } catch (error) {
      if (error.name === "AbortError") return;
    }
    schedule();
  };
  const onVisibility = () => {
    if (!document.hidden) schedule();
  };
  document.addEventListener("visibilitychange", onVisibility);
  return {
    schedule,
    stop() {
      stopped = true;
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    },
  };
}
