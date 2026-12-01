/* Regression test: the builder must render a default-collapsed visual guide
 * ("What each operation does") at the top of the pipeline rules, with an SVG
 * glyph + plain-English note for every operation. It is part of the builder,
 * so it shows in both the RBS pipeline form and the additional-structures
 * editor. It also verifies the SVG gradient/clip ids are instance-unique so
 * two builders on one page can't cross-reference each other's defs.
 *
 * Run: node static/js/tests/operation_help_test.js */
const fs = require("fs");
const path = require("path");
const { JSDOM } = require(path.join(process.cwd(), "node_modules/jsdom"));
const assert = require("assert");

const SCRIPT = path.join(__dirname, "..", "rule_based_pipeline_builder.js");
const script = fs.readFileSync(SCRIPT, "utf8");

function makeWindow(win) {
  if (!win.crypto || !win.crypto.getRandomValues) {
    win.crypto = {
      getRandomValues: (arr) => {
        for (let i = 0; i < arr.length; i++) arr[i] = Math.floor(Math.random() * 256);
        return arr;
      },
    };
  }
  win.confirm = () => true;
  win.alert = () => {};
}

const structures = (win) => ["CTV"].map((v) => ({ value: v, label: v, kind: "existing" }));

// ---- Single instance: structure of the guide --------------------------------
const dom = new JSDOM(
  `<!DOCTYPE html><html><body><div id="pipelineBuilder" data-roi-name-max-length="54"></div></body></html>`,
  { runScripts: "outside-only", pretendToBeVisual: true }
);
makeWindow(dom.window);
dom.window.eval(script);
const Builder = dom.window.RuleBasedPipelineBuilder;
assert.ok(Builder, "RuleBasedPipelineBuilder should be defined");

new Builder("pipelineBuilder", {
  existingRules: [], availableStructures: structures(dom.window), ruleTypes: [["MARGIN", "Margin"]],
});
const root = dom.window.document.getElementById("pipelineBuilder");

// 1. A collapsed <details> guide is present at the top.
const details = root.querySelector("details");
assert.ok(details, "help section <details> should be rendered");
assert.ok(!details.hasAttribute("open"), "help section should be collapsed by default");
const summary = details.querySelector("summary");
assert.ok(summary, "help section should have a <summary>");
assert.ok(/what each operation does/i.test(summary.textContent), "summary should label the guide");

// 2. It is the FIRST thing in the container (above the Pipeline Rules list).
assert.strictEqual(root.firstElementChild, details, "help section should render before the rules list");
assert.ok(root.querySelector("#rbs-rules-list"), "the rules list should still render after the help");

// 3. Every operation has a card with a title, a note and an SVG glyph.
const cards = details.querySelectorAll(".grid > div");
assert.ok(cards.length >= 20, `expected ~22 operation cards, got ${cards.length}`);
const titles = [...cards].map((c) => (c.querySelector("div.font-medium") || {}).textContent || "");

// Distinctive, dash-free substrings that must each appear in some card title.
const expectedSubstrings = [
  "Union (OR)", "Intersection (AND)", "Subtract (AND NOT)", "Exclusive OR (XOR)",
  "Subtract a Structure after Expanding Others", "Ring / Shell", "Expand a Structure and Subtract from Others",
  "Avoid with Margin", "Intensity Range",
  "Smooth Surface", "Gaussian Smooth", "Fill Holes",
  "Remove Small Components", "Keep Largest Component",
  "Keep N Largest Components", "Close Gaps", "Remove Protrusions",
  "Lattice Sphere", "Lattice Rods",
];
for (const t of expectedSubstrings) {
  assert.ok(
    titles.some((existing) => existing.includes(t)),
    `expected a card titled "${t}", got: ${titles.join(" | ")}`
  );
}
// Plain single-word cards (exact match, so "Margin" doesn't ride on "Avoid with Margin").
for (const t of ["Margin", "Overlap", "Empty"]) {
  assert.ok(
    titles.some((existing) => existing.trim() === t),
    `expected a card exactly titled "${t}", got: ${titles.join(" | ")}`
  );
}

// 4. Each card contains a well-formed SVG with child shapes (not empty).
let svgCount = 0;
cards.forEach((c) => {
  const svg = c.querySelector("svg");
  assert.ok(svg, "each card should contain an SVG glyph");
  const shapes = svg.querySelectorAll("rect, circle, ellipse, path, line, text");
  assert.ok(shapes.length > 1, "SVG glyph should contain shapes, not just an empty canvas");
  svgCount += 1;
});
assert.strictEqual(svgCount, cards.length, "every card should have exactly one SVG");

// 5. SVG ids (gradients / clip paths) are instance-unique. SVG ids are
// document-global, so if two builders ever share a page, their defs must not
// collide. Render one builder in each of two documents and check the help id
// sets are disjoint + every url(#...) reference resolves in its own document.
// (Two builders in ONE jsdom document would also duplicate the builder's own
// structural ids, which confuses jsdom's selector engine — a test artifact,
// not an app concern; each real page hosts at most one builder.)
assert.ok(!details.innerHTML.includes("__RH__"), "no unresolved __RH__ placeholders should remain");

function instantiateInFreshDoc(containerId) {
  const d = new JSDOM(
    `<html><body><div id="${containerId}"></div></body></html>`,
    { runScripts: "outside-only", pretendToBeVisual: true }
  );
  makeWindow(d.window);
  d.window.eval(script);
  new d.window.RuleBasedPipelineBuilder(containerId, { existingRules: [], availableStructures: structures(d.window), ruleTypes: [["MARGIN", "Margin"]] });
  return d.window.document;
}

const docA = instantiateInFreshDoc("builderA");
const docB = instantiateInFreshDoc("builderB");

const collectHelpIds = (doc) => [...doc.querySelectorAll("[id]")].map((el) => el.id).filter((id) => id.startsWith("rh"));
const idsA = collectHelpIds(docA);
const idsB = collectHelpIds(docB);
assert.ok(idsA.length >= 4, `expected >=4 def ids in instance A, found ${idsA.length}`);
assert.ok(idsB.length >= 4, `expected >=4 def ids in instance B, found ${idsB.length}`);
const overlap = idsA.filter((id) => idsB.includes(id));
assert.strictEqual(overlap.length, 0, `help-SVG ids must be disjoint across instances, got overlap: ${overlap.join(", ")}`);

const checkRefs = (doc, label) => {
  let refs = 0;
  doc.querySelectorAll("[fill], [clip-path]").forEach((el) => {
    for (const attr of [el.getAttribute("fill"), el.getAttribute("clip-path")]) {
      const m = attr && attr.match(/url\(#([^)]+)\)/);
      if (m) {
        refs += 1;
        assert.ok(doc.getElementById(m[1]), `url(#${m[1]}) reference should resolve in ${label}`);
      }
    }
  });
  return refs;
};
const refsA = checkRefs(docA, "instance A");
const refsB = checkRefs(docB, "instance B");
assert.ok(refsA >= 4 && refsB >= 4, `expected >=4 gradient/clip refs per instance, got A=${refsA} B=${refsB}`);

console.log(`operation help guide: ${cards.length} cards, collapsed by default, disjoint instance ids (${refsA}+${refsB} refs resolved): ALL PASS`);
