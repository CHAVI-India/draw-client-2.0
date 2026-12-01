/* Regression test: the pipeline rule list must show each exported rule's
 * assigned ROI colour as a small coloured dot next to the ROI name.
 *
 *   - CREATE_NEW / REPLACE_EXISTING rules: dot present, coloured with the rule
 *     output colour.
 *   - INTERMEDIATE rules (not exported): no dot.
 *
 * Run: node static/js/tests/color_swatch_test.js */
const fs = require("fs");
const path = require("path");
const { JSDOM } = require(path.join(process.cwd(), "node_modules/jsdom"));
const assert = require("assert");

const SCRIPT = path.join(__dirname, "..", "rule_based_pipeline_builder.js");
const script = fs.readFileSync(SCRIPT, "utf8");

const dom = new JSDOM(
  `<!DOCTYPE html><html><body>
    <div id="pipelineBuilder" data-roi-name-max-length="54"></div>
  </body></html>`,
  { runScripts: "outside-only", pretendToBeVisual: true }
);
const { window } = dom;
if (!window.crypto || !window.crypto.getRandomValues) {
  window.crypto = {
    getRandomValues: (arr) => {
      for (let i = 0; i < arr.length; i++) arr[i] = Math.floor(Math.random() * 256);
      return arr;
    },
  };
}
window.confirm = () => true;
window.alert = () => {};
window.eval(script);
const Builder = window.RuleBasedPipelineBuilder;
assert.ok(Builder, "RuleBasedPipelineBuilder should be defined");

const structures = ["CTV"].map((v) => ({ value: v, label: v, kind: "existing" }));
const ruleTypes = [["MARGIN", "Margin"], ["CROP", "Crop to Boundary"]];

const existingRules = [
  {
    rule_type: "MARGIN",
    name: "PTV",
    output_action: "CREATE_NEW",
    output_color: "#FF0000",
    output_roi_type: "PTV",
    config: { source: "CTV", margin_l_mm: 5, margin_r_mm: 5, margin_a_mm: 5, margin_p_mm: 5, margin_h_mm: 5, margin_f_mm: 5 },
  },
  {
    rule_type: "MARGIN",
    name: "Shell",
    output_action: "REPLACE_EXISTING",
    output_color: "#00AA00",
    output_roi_type: "AVOIDANCE",
    config: { source: "CTV", margin_l_mm: 2, margin_r_mm: 2, margin_a_mm: 2, margin_p_mm: 2, margin_h_mm: 2, margin_f_mm: 2 },
  },
  {
    rule_type: "MARGIN",
    name: "mid",
    output_action: "INTERMEDIATE",
    output_color: "#0000FF",
    output_roi_type: "ORGAN",
    config: { source: "CTV", margin_l_mm: 1, margin_r_mm: 1, margin_a_mm: 1, margin_p_mm: 1, margin_h_mm: 1, margin_f_mm: 1 },
  },
];

const builder = new Builder("pipelineBuilder", {
  existingRules, availableStructures: structures, ruleTypes,
});

const list = window.document.querySelector("#rbs-rules-list");
assert.ok(list, "rules list should be rendered");

// The colour dots are the rounded-full spans with an inline background-color.
const swatches = [...window.document.querySelectorAll("#rbs-rules-list span.rounded-full")];
const styleText = swatches.map((s) => s.getAttribute("style")).join(" ");
console.log(`swatches rendered: ${swatches.length}; styles: ${styleText}`);

assert.strictEqual(swatches.length, 2, "exactly the two exported rules should show a colour dot");
assert.ok(/#FF0000/i.test(styleText), `CREATE_NEW red swatch should be present, got: ${styleText}`);
assert.ok(/#00AA00/i.test(styleText), `REPLACE green swatch should be present, got: ${styleText}`);
assert.ok(!/#0000FF/i.test(styleText), `INTERMEDIATE blue swatch must NOT be present, got: ${styleText}`);

console.log("Color swatch regression: ALL PASS");
