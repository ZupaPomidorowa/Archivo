// Small inline stroke icons (SVG built with DOM APIs, never from HTML strings).
const SVG = "http://www.w3.org/2000/svg";

const ICONS = {
  sliders: [
    ["path", { d: "M4 7h9M17 7h3M4 12h3M11 12h9M4 17h11M19 17h1" }],
    ["circle", { cx: 15, cy: 7, r: 2 }],
    ["circle", { cx: 9, cy: 12, r: 2 }],
    ["circle", { cx: 17, cy: 17, r: 2 }],
  ],
  trash: [
    ["path", { d: "M4 7h16M10 11v6M14 11v6M6 7l1 12a2 2 0 0 0 2 2h6a2 2 0 0 0 2-2l1-12M9 7V4h6v3" }],
  ],
  arrowLeft: [["path", { d: "M19 12H5M11 6l-6 6 6 6" }]],
  search: [
    ["circle", { cx: 11, cy: 11, r: 7 }],
    ["path", { d: "m20 20-3.5-3.5" }],
  ],
  signOut: [
    ["path", { d: "M10 4H6.5A1.5 1.5 0 0 0 5 5.5v13A1.5 1.5 0 0 0 6.5 20H10" }],
    ["path", { d: "M14 8l4 4-4 4M18 12H9" }],
  ],
};

export function icon(name, size = 18) {
  const svg = document.createElementNS(SVG, "svg");
  for (const [key, value] of Object.entries({
    width: size,
    height: size,
    viewBox: "0 0 24 24",
    fill: "none",
    stroke: "currentColor",
    "stroke-width": 1.7,
    "stroke-linecap": "round",
    "stroke-linejoin": "round",
    "aria-hidden": "true",
    class: "icon",
  })) {
    svg.setAttribute(key, value);
  }
  for (const [tag, attributes] of ICONS[name]) {
    const shape = document.createElementNS(SVG, tag);
    for (const [key, value] of Object.entries(attributes)) shape.setAttribute(key, value);
    svg.append(shape);
  }
  return svg;
}

// Documents page artwork ------------------------------------------------

function shape(tag, attributes) {
  const element = document.createElementNS(SVG, tag);
  for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
  return element;
}

function svg(width, height, viewBox, children, className) {
  const root = shape("svg", { width, height, viewBox, "aria-hidden": "true", class: className || "icon" });
  root.append(...children);
  return root;
}

// Small white symbols drawn on folder tiles, chosen from words in the folder name.
const FOLDER_GLYPHS = [
  [/insur/, "M12 4l7 3v5c0 4-3 7-7 8-4-1-7-4-7-8V7z"],
  [/repair|service/, "M15 5a4 4 0 0 0-5 5l-5 5 2 2 5-5a4 4 0 0 0 5-5l-2 2-2-2z"],
  [/car|auto|vehicle/, "M5 13l2-5h10l2 5M4 13h16v4H4zM7 17v2M17 17v2"],
  [/home|house|lease|flat|rent/, "M4 11l8-6 8 6v8H4zM10 19v-5h4v5"],
  [/bank|statement/, "M4 10l8-5 8 5M6 10v7M10 10v7M14 10v7M18 10v7M4 19h16"],
  [/payslip|salary|wage/, "M6 4h12v16l-3-2-3 2-3-2-3 2zM9 9h6M9 13h6"],
  [/financ|money|invoice|bill/, "M4 7h16v10H4zM4 11h16M8 15h3"],
  [/medic|health|doctor/, "M12 6v12M6 12h12"],
  [/tax/, "M7 4h10v16H7zM10 9h4M10 13h4"],
  [/utilit|electric|energy/, "M13 3L6 13h5l-1 8 7-10h-5z"],
  [/warrant|guarantee/, "M12 4l2.5 5 5.5.8-4 3.9 1 5.3-5-2.6-5 2.6 1-5.3-4-3.9 5.5-.8z"],
  [/inbox|scan/, "M4 13l3-7h10l3 7v6H4zM4 13h5l1 2h4l1-2h5"],
];

// Folder palette (must match FolderColor in app/schemas/folders.py): [tab, body, label].
export const FOLDER_COLORS = {
  olive: ["#4B5B1C", "#8C9A74", "Olive"],
  blue: ["#2F5D8A", "#7FA3C7", "Blue"],
  teal: ["#1F6F66", "#6FAAA2", "Teal"],
  amber: ["#9A6A12", "#D9AE55", "Amber"],
  terracotta: ["#A8432F", "#D98B76", "Terracotta"],
  plum: ["#6B3F6E", "#A985AC", "Plum"],
  slate: ["#454B53", "#959CA5", "Slate"],
};

function folderShades(color) {
  return FOLDER_COLORS[color] || FOLDER_COLORS.olive;
}

export function folderTile(name, color) {
  const [tab, body] = folderShades(color);
  const glyph = FOLDER_GLYPHS.find(([pattern]) => pattern.test(name.toLowerCase()))?.[1];
  const children = [
    shape("path", { d: "M4 10 Q4 6 8 6 H27 Q29 6 30.4 7.4 L35 12 H72 Q76 12 76 16 V56 Q76 60 72 60 H8 Q4 60 4 56 Z", fill: tab }),
    shape("path", { d: "M4 21 Q4 18 7 18 H73 Q76 18 76 21 V56 Q76 60 72 60 H8 Q4 60 4 56 Z", fill: body }),
  ];
  if (glyph) {
    const group = shape("g", { transform: "translate(29 28) scale(0.92)", fill: "none", stroke: "#FFFFFF", "stroke-width": 1.8, "stroke-linecap": "round", "stroke-linejoin": "round" });
    group.append(shape("path", { d: glyph }));
    children.push(group);
  }
  return svg(84, 68, "0 0 80 64", children, "tile-art");
}

export function documentTile() {
  return svg(58, 72, "0 0 48 60", [
    shape("path", { d: "M6 2 H31 L44 15 V55 Q44 58 41 58 H6 Q3 58 3 55 V5 Q3 2 6 2 Z", fill: "#FFFFFF", stroke: "#8C9A74", "stroke-width": 2, "stroke-linejoin": "round" }),
    shape("path", { d: "M31 2 V12 Q31 15 34 15 H44", fill: "#E1EBCB", stroke: "#8C9A74", "stroke-width": 2, "stroke-linejoin": "round" }),
    shape("path", { d: "M11 24 H34 M11 30 H34 M11 36 H27", stroke: "#C9CFBC", "stroke-width": 2, "stroke-linecap": "round" }),
    shape("rect", { x: 9, y: 43, width: 24, height: 9, rx: 4.5, fill: "#4B5B1C" }),
  ], "tile-art");
}

export function folderSmall(color) {
  const [tab, body] = folderShades(color);
  return svg(24, 20, "0 0 24 20", [
    shape("path", { d: "M1 3 Q1 1 3 1 H8.5 L10.5 3 H21 Q23 3 23 5 V17 Q23 19 21 19 H3 Q1 19 1 17 Z", fill: tab }),
    shape("path", { d: "M1 6.5 Q1 5 2.5 5 H21.5 Q23 5 23 6.5 V17 Q23 19 21 19 H3 Q1 19 1 17 Z", fill: body }),
  ]);
}

export function fileSmall(mediaType) {
  if (mediaType?.startsWith("image/")) {
    return svg(22, 22, "0 0 22 22", [
      shape("rect", { x: 2, y: 2, width: 18, height: 18, rx: 4, fill: "#4B5B1C" }),
      shape("circle", { cx: 8, cy: 8, r: 1.6, fill: "#FFFFFF" }),
      shape("path", { d: "M5 16l4-4 3 3 2-2 3 3", fill: "none", stroke: "#FFFFFF", "stroke-width": 1.6, "stroke-linecap": "round", "stroke-linejoin": "round" }),
    ]);
  }
  return svg(22, 22, "0 0 22 22", [
    shape("rect", { x: 2, y: 2, width: 18, height: 18, rx: 4, fill: "#A8432F" }),
    shape("path", { d: "M7 8h8M7 11h8M7 14h5", stroke: "#FFFFFF", "stroke-width": 1.6, "stroke-linecap": "round" }),
  ]);
}

export function kebab() {
  return svg(18, 18, "0 0 24 24", [
    shape("circle", { cx: 12, cy: 5, r: 1.8, fill: "currentColor" }),
    shape("circle", { cx: 12, cy: 12, r: 1.8, fill: "currentColor" }),
    shape("circle", { cx: 12, cy: 19, r: 1.8, fill: "currentColor" }),
  ]);
}
