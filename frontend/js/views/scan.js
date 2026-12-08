import { h, replace } from "../dom.js";
import { plural } from "../format.js";
import { jpegsToPdf } from "../pdfwriter.js";
import { toast } from "../toast.js";
import { uploads } from "../uploads.js";

const MAX_SIDE = 2480; // About A4 at 300 dpi: enough for OCR, small enough to upload quickly.
const MAX_PHOTOS = 50;

/** Decode a photo upright (EXIF orientation applied), downscale it, and re-encode as JPEG. */
async function preparePhoto(file) {
  const bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
  const scale = Math.min(1, MAX_SIDE / Math.max(bitmap.width, bitmap.height));
  const width = Math.round(bitmap.width * scale);
  const height = Math.round(bitmap.height * scale);
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const context = canvas.getContext("2d");
  context.fillStyle = "#ffffff";
  context.fillRect(0, 0, width, height);
  context.drawImage(bitmap, 0, 0, width, height);
  bitmap.close();
  const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.88));
  if (!blob) throw new Error("encode");
  return { blob, width, height, url: URL.createObjectURL(blob) };
}

function timestamp() {
  const now = new Date();
  const pad = (value) => String(value).padStart(2, "0");
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())} ${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}`;
}

export function renderScan({ main, navigate }) {
  const state = { photos: [], mode: "combined", busy: false };
  const camera = h("input", { type: "file", accept: "image/*", capture: "environment", id: "scan-camera", class: "visually-hidden" });
  const picker = h("input", { type: "file", accept: "image/*", multiple: true, id: "scan-picker", class: "visually-hidden" });
  const strip = h("ol", { class: "scan-strip", "aria-label": "Captured pages" });
  const uploadButton = h("button", { type: "button", class: "btn btn-primary", disabled: true }, "Upload");
  const hint = h("p", { class: "muted scan-hint" });
  const modeButtons = [
    ["separate", "Separate photos"],
    ["combined", "One PDF"],
  ].map(([mode, label]) =>
    h(
      "button",
      {
        type: "button",
        class: "segment",
        "aria-pressed": String(state.mode === mode),
        dataset: { mode },
        onClick: () => {
          state.mode = mode;
          for (const button of modeButtons) button.setAttribute("aria-pressed", String(button.dataset.mode === mode));
          draw();
        },
      },
      label,
    ),
  );

  async function addPhotos(files) {
    for (const file of files) {
      if (state.photos.length >= MAX_PHOTOS) {
        toast(`Up to ${MAX_PHOTOS} photos per scan.`, { tone: "error" });
        break;
      }
      try {
        state.photos.push(await preparePhoto(file));
      } catch {
        toast(`“${file.name}” can't be read in this browser. Try a JPEG or PNG photo.`, { tone: "error" });
      }
      draw();
    }
  }

  camera.addEventListener("change", () => {
    addPhotos([...camera.files]);
    camera.value = "";
  });
  picker.addEventListener("change", () => {
    addPhotos([...picker.files]);
    picker.value = "";
  });

  function draw() {
    const count = state.photos.length;
    replace(
      strip,
      state.photos.map((photo, index) =>
        h(
          "li",
          { class: "scan-thumb" },
          h("img", { src: photo.url, alt: `Page ${index + 1}` }),
          h("span", { class: "scan-thumb-number" }, String(index + 1)),
          h(
            "button",
            {
              type: "button",
              class: "scan-remove",
              "aria-label": `Remove page ${index + 1}`,
              onClick: () => {
                URL.revokeObjectURL(photo.url);
                state.photos.splice(index, 1);
                draw();
              },
            },
            "×",
          ),
        ),
      ),
    );
    uploadButton.disabled = !count || state.busy;
    uploadButton.textContent = count ? `Upload ${count} ↗` : "Upload";
    hint.textContent = !count
      ? "Hold the page flat in good light, then take a photo. Add more photos for more pages."
      : state.mode === "combined"
        ? `${plural(count, "page")} will become one PDF document.`
        : `${plural(count, "photo")} will become ${plural(count, "document")}.`;
  }

  uploadButton.addEventListener("click", async () => {
    if (!state.photos.length) return;
    state.busy = true;
    draw();
    const name = `Scan ${timestamp()}`;
    try {
      if (state.mode === "combined") {
        const images = await Promise.all(
          state.photos.map(async (photo) => ({ bytes: new Uint8Array(await photo.blob.arrayBuffer()), width: photo.width, height: photo.height })),
        );
        uploads.add([new File([jpegsToPdf(images)], `${name}.pdf`, { type: "application/pdf" })]);
      } else {
        uploads.add(state.photos.map((photo, index) => new File([photo.blob], `${name} (${index + 1}).jpg`, { type: "image/jpeg" })));
      }
      for (const photo of state.photos) URL.revokeObjectURL(photo.url);
      state.photos = [];
      toast("Scan added to the processing queue.");
      navigate("#/processing");
    } catch {
      toast("Couldn't prepare the scan. Try again.", { tone: "error" });
      state.busy = false;
      draw();
    }
  });

  main.append(
    h(
      "div",
      { class: "scan" },
      h(
        "div",
        { class: "page-intro" },
        h("a", { href: "#/processing", class: "crumb" }, "← Upload"),
        h("h1", { class: "display display-md" }, "Scan."),
      ),
      h(
        "section",
        { class: "sage-panel scan-stage", "aria-label": "Camera" },
        h("label", { for: "scan-camera", class: "shutter", role: "button", tabindex: "0", "aria-label": "Take a photo" }, h("span", { class: "shutter-dot" })),
        camera,
        h("label", { for: "scan-picker", class: "btn btn-outline btn-sm scan-pick" }, "Choose photos instead"),
        picker,
      ),
      hint,
      strip,
      h("div", { class: "segmented scan-mode", role: "group", "aria-label": "How to save the photos" }, modeButtons),
      h("div", { class: "scan-actions" }, uploadButton),
    ),
  );
  // Keyboard users: the label acts as a button.
  main.querySelector(".shutter").addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      camera.click();
    }
  });
  draw();
  return {
    title: "Scan",
    cleanup() {
      if (!state.busy) for (const photo of state.photos) URL.revokeObjectURL(photo.url);
    },
  };
}
