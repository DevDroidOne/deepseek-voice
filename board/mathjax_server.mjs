// Persistent MathJax TeX -> SVG helper for the chat UI.
// Reads one JSON object per line on stdin: {id, tex, display}
// Writes one JSON object per line on stdout: {id, ok, svg} or {id, ok:false, error}
import { mathjax } from "mathjax-full/js/mathjax.js";
import { TeX } from "mathjax-full/js/input/tex.js";
import { SVG } from "mathjax-full/js/output/svg.js";
import { liteAdaptor } from "mathjax-full/js/adaptors/liteAdaptor.js";
import { RegisterHTMLHandler } from "mathjax-full/js/handlers/html.js";
import { AllPackages } from "mathjax-full/js/input/tex/AllPackages.js";
import readline from "node:readline";

const adaptor = liteAdaptor();
RegisterHTMLHandler(adaptor);
const tex = new TeX({ packages: AllPackages });
const svg = new SVG({ fontCache: "none" });
const doc = mathjax.document("", { InputJax: tex, OutputJax: svg });

const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
rl.on("line", (line) => {
  let req = {};
  try {
    req = JSON.parse(line);
    const node = doc.convert(String(req.tex || ""), {
      display: !!req.display,
      em: 16,
      ex: 8,
      containerWidth: 1000,
    });
    // liteAdaptor gives an <mjx-container> wrapping the <svg>; return just the svg.
    let svgNode = node;
    try {
      const children = adaptor.childNodes(node);
      if (children && children.length) svgNode = children[0];
    } catch (e) {}
    const out = adaptor.outerHTML(svgNode);
    process.stdout.write(JSON.stringify({ id: req.id, ok: true, svg: out }) + "\n");
  } catch (e) {
    process.stdout.write(
      JSON.stringify({ id: req.id, ok: false, error: String((e && e.message) || e) }) + "\n"
    );
  }
});
