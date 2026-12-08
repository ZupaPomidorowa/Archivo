// Minimal PDF writer: one JPEG per page, embedded unchanged (DCTDecode). No dependencies.

const encoder = new TextEncoder();
const PAGE_WIDTH = 595.28; // A4 width in points; height follows the photo's aspect ratio.

function ascii(text) {
  return encoder.encode(text);
}

/**
 * @param {{bytes: Uint8Array, width: number, height: number}[]} images JPEG data and pixel size
 * @returns {Blob} application/pdf
 */
export function jpegsToPdf(images) {
  const objects = []; // index + 1 is the object number
  const add = (parts) => {
    objects.push(parts);
    return objects.length;
  };
  const catalogId = add(null);
  const pagesId = add(null);
  const pageIds = [];
  images.forEach((image, index) => {
    const height = (PAGE_WIDTH * image.height) / image.width;
    const imageId = add([
      ascii(
        `<< /Type /XObject /Subtype /Image /Width ${image.width} /Height ${image.height} ` +
          `/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length ${image.bytes.length} >>\nstream\n`,
      ),
      image.bytes,
      ascii("\nendstream"),
    ]);
    const content = ascii(`q ${PAGE_WIDTH.toFixed(2)} 0 0 ${height.toFixed(2)} 0 0 cm /Im${index} Do Q`);
    const contentId = add([ascii(`<< /Length ${content.length} >>\nstream\n`), content, ascii("\nendstream")]);
    pageIds.push(
      add([
        ascii(
          `<< /Type /Page /Parent ${pagesId} 0 R /MediaBox [0 0 ${PAGE_WIDTH.toFixed(2)} ${height.toFixed(2)}] ` +
            `/Resources << /XObject << /Im${index} ${imageId} 0 R >> >> /Contents ${contentId} 0 R >>`,
        ),
      ]),
    );
  });
  objects[catalogId - 1] = [ascii(`<< /Type /Catalog /Pages ${pagesId} 0 R >>`)];
  objects[pagesId - 1] = [ascii(`<< /Type /Pages /Kids [${pageIds.map((id) => `${id} 0 R`).join(" ")}] /Count ${pageIds.length} >>`)];

  const chunks = [ascii("%PDF-1.4\n%âãÏÓ\n")];
  let offset = chunks[0].length;
  const offsets = [];
  objects.forEach((parts, index) => {
    offsets.push(offset);
    const all = [ascii(`${index + 1} 0 obj\n`), ...parts, ascii("\nendobj\n")];
    for (const part of all) {
      chunks.push(part);
      offset += part.length;
    }
  });
  const xref = [`xref\n0 ${objects.length + 1}\n`, "0000000000 65535 f \n"];
  for (const value of offsets) xref.push(`${String(value).padStart(10, "0")} 00000 n \n`);
  xref.push(`trailer\n<< /Size ${objects.length + 1} /Root ${catalogId} 0 R >>\nstartxref\n${offset}\n%%EOF\n`);
  chunks.push(ascii(xref.join("")));
  return new Blob(chunks, { type: "application/pdf" });
}
