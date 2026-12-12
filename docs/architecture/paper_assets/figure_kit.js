// Shared drawing helpers for the paper's hand-built SVG figures.
"use strict";
const fs = require("fs");
const path = require("path");

const outDir = process.argv[2] || path.join(__dirname, "..", "figures");

// ---------- palette (matches the paper's existing blue figures) ----------
const C = {
  ink: "#1f2430", muted: "#5b6372", rule: "#c9ced8",
  blue: "#2f5a9e", blueFill: "#e8f0fa",
  green: "#2e7d4f", greenFill: "#e6f4ea",
  amber: "#a8650a", amberFill: "#fff4e0",
  red: "#b3261e", redFill: "#fdecea",
  violet: "#5b3fa0", violetFill: "#efeafa",
  grey: "#6b7280", greyFill: "#f3f4f6",
};
const FONT = `font-family="Helvetica Neue, Helvetica, Arial, sans-serif"`;

const esc = (s) => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

function text(x, y, lines, o = {}) {
  const size = o.size || 13, lh = o.lh || size * 1.28, anchor = o.anchor || "middle";
  const weight = o.bold ? ` font-weight="700"` : "";
  const style = o.italic ? ` font-style="italic"` : "";
  const fill = o.fill || C.ink;
  const mono = o.mono ? ` font-family="Menlo, Consolas, monospace"` : "";
  const arr = Array.isArray(lines) ? lines : [lines];
  const y0 = y - ((arr.length - 1) * lh) / 2;
  return arr.map((l, i) =>
    `<text x="${x}" y="${(y0 + i * lh).toFixed(1)}" font-size="${size}" text-anchor="${anchor}" dominant-baseline="middle" fill="${fill}"${weight}${style}${mono}>${esc(l)}</text>`
  ).join("\n");
}

function box(x, y, w, h, o = {}) {
  const fill = o.fill || C.blueFill, stroke = o.stroke || C.blue, r = o.r ?? 7;
  const dash = o.dash ? ` stroke-dasharray="${o.dash}"` : "";
  let s = `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="${r}" fill="${fill}" stroke="${stroke}" stroke-width="${o.sw || 1.6}"${dash}/>`;
  if (o.title) {
    const tl = Array.isArray(o.title) ? o.title : [o.title];
    const sub = o.sub ? (Array.isArray(o.sub) ? o.sub : [o.sub]) : [];
    const ts = o.size || 14, ss = o.subSize || 11.5;
    const total = tl.length * ts * 1.25 + (sub.length ? 6 + sub.length * ss * 1.3 : 0);
    let cy = y + h / 2 - total / 2;
    s += "\n" + text(x + w / 2, cy + (tl.length * ts * 1.25) / 2, tl, { size: ts, bold: true, fill: o.titleFill || C.ink });
    if (sub.length) {
      cy += tl.length * ts * 1.25 + 6;
      s += "\n" + text(x + w / 2, cy + (sub.length * ss * 1.3) / 2, sub, { size: ss, fill: o.subFill || C.muted, mono: o.mono });
    }
  }
  return s;
}

let markerId = 0;
const markers = new Set();
function arrowHead(color) {
  const id = "ah" + color.replace("#", "");
  if (!markers.has(id)) markers.add(id);
  return id;
}
function defs() {
  return `<defs>${[...markers].map((id) =>
    `<marker id="${id}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#${id.slice(2)}"/></marker>`).join("")}</defs>`;
}
function line(pts, o = {}) {
  const color = o.color || C.blue;
  const id = arrowHead(color);
  const d = pts.map((p, i) => (i ? "L" : "M") + p[0] + "," + p[1]).join(" ");
  const dash = o.dash ? ` stroke-dasharray="${o.dash}"` : "";
  const end = o.noHead ? "" : ` marker-end="url(#${id})"`;
  const start = o.both ? ` marker-start="url(#${id})"` : "";
  return `<path d="${d}" fill="none" stroke="${color}" stroke-width="${o.sw || 1.7}"${dash}${end}${start}/>`;
}
function label(x, y, s, o = {}) {
  return text(x, y, s, { size: o.size || 11, fill: o.fill || C.muted, anchor: o.anchor || "middle", italic: o.italic, bold: o.bold });
}
function pill(x, y, w, h, s, kind) {
  const k = { live: [C.greenFill, C.green], off: [C.amberFill, C.amber], dead: [C.redFill, C.red], info: [C.greyFill, C.grey] }[kind];
  return box(x, y, w, h, { fill: k[0], stroke: k[1], r: h / 2, sw: 1.2 }) + "\n" + text(x + w / 2, y + h / 2, s, { size: 10.5, fill: k[1], bold: true });
}

function svg(name, w, h, title, body) {
  const out = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${w} ${h}" width="${w}" height="${h}" ${FONT} role="img" aria-label="${esc(title)}">
<title>${esc(title)}</title>
${defs()}
<rect x="0" y="0" width="${w}" height="${h}" fill="#ffffff"/>
${text(w / 2, 30, title, { size: 19, bold: true })}
${body}
</svg>
`;
  fs.writeFileSync(path.join(outDir, name), out);
  markers.clear();
  console.log("wrote", name);
}

function legend(x, y) {
  return [
    pill(x, y, 120, 20, "live (default-on)", "live"),
    pill(x + 130, y, 150, 20, "built, default-off", "off"),
    pill(x + 290, y, 150, 20, "dead / unreachable", "dead"),
  ].join("\n");
}

module.exports = { C, FONT, esc, outDir, text, box, line, label, pill, svg, legend };
