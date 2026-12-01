/**
 * Rule-based segmentation pipeline builder.
 *
 * This module provides a UI for creating and editing reusable segmentation
 * pipelines. It supports boolean rules with nested groups, intensity range
 * rules, margin rules, crop rules, and cleanup rules.
 *
 * The builder serializes the pipeline to JSON and stores it in a hidden form
 * field named `pipeline_data` before the form is submitted.
 */
(function () {
  "use strict";

  const RULE_TYPES = {
    BOOLEAN: "Boolean Expression",
    INTENSITY: "Intensity Range",
    MARGIN: "Margin",
    CROP: "Subtract a Structure after Expanding Others",
    CLEANUP: "Cleanup / Refinement",
    RING: "Ring / Shell",
    OVERLAP: "Overlap",
    EXPAND_SUBTRACT: "Expand a Structure and Subtract from Others",
    AVOID_MARGIN: "Avoid with Margin",
    LATTICE_SPHERE: "Lattice Sphere (SFRT)",
    LATTICE_RODS: "Lattice Rods (SFRT)",
  };

  const BOOLEAN_OPERATIONS = {
    UNION: "Union",
    INTERSECTION: "Intersection",
    SUBTRACT: "Subtract",
    XOR: "Exclusive OR",
  };

  const ROI_TYPES = [
    "EXTERNAL", "PTV", "CTV", "GTV", "TREATED_VOLUME", "IRRAD_VOLUME",
    "OAR", "BOLUS", "AVOIDANCE", "ORGAN", "MARKER", "REGISTRATION",
    "ISOCENTER", "CONTRAST_AGENT", "CAVITY", "BRACHY_CHANNEL",
    "BRACHY_ACCESSORY", "BRACHY_SRC_APP", "BRACHY_CHNL_SHLD", "SUPPORT",
    "FIXATION", "DOSE_REGION", "CONTROL", "DOSE_MEASUREMENT",
  ];

  const CLEANUP_OPERATIONS = {
    SMOOTH_STRUCTURE: { label: "Smooth Surface", params: ["smoothing_mm", "iterations"] },
    GAUSSIAN_SMOOTH: { label: "Gaussian Smooth", params: ["sigma_mm", "threshold"] },
    FILL_HOLES: { label: "Fill Holes", params: ["fully_connected"] },
    REMOVE_SMALL_COMPONENTS: { label: "Remove Small Components", params: ["min_size_mm3"] },
    KEEP_LARGEST_COMPONENT: { label: "Keep Largest Component", params: [] },
    KEEP_N_LARGEST_COMPONENT: { label: "Keep N Largest Components", params: ["n"] },
    CLOSE_GAPS: { label: "Close Gaps", params: ["gap_size_mm"] },
    REMOVE_PROTRUSIONS: { label: "Remove Protrusions", params: ["protrusion_size_mm"] },
  };

  // -----------------------------------------------------------------------
  // Operation help: a small self-contained visual guide (SVG glyph +
  // plain-English description) so a user can see, at a glance, what each
  // operation does to the structures. Rendered inside a default-collapsed
  // <details> at the top of the builder (see _renderOperationHelp). It is
  // part of the builder, so it appears in BOTH the RBS pipeline form and the
  // template "additional structures" editor (which reuse this class).
  //
  // Visual language: blue = source/primary structure, amber = the second /
  // boundary / avoid structure, green = the operation's result. The left
  // shows the input, the right shows the expected output.
  // -----------------------------------------------------------------------
  const HELP_BLUE = "#3b82f6", HELP_BLUE_S = "#1d4ed8";
  const HELP_AMBER = "#f59e0b", HELP_AMBER_S = "#b45309";
  const HELP_GREEN = "#10b981", HELP_GREEN_S = "#047857";
  const HELP_ARROW = "#9ca3af";

  function helpSvg(inner) {
    return '<svg viewBox="0 0 250 100" xmlns="http://www.w3.org/2000/svg" class="w-full h-auto" role="img" aria-hidden="true">' + inner + "</svg>";
  }
  const HELP_ARROW_PATH =
    '<path d="M100 50 H132 M126 44 L134 50 L126 56" fill="none" stroke="' + HELP_ARROW + '" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>';
  // The shared pair of overlapping boxes used by the boolean glyphs.
  const HELP_TWO_BOXES =
    '<rect x="14" y="26" width="36" height="36" rx="3" fill="' + HELP_BLUE + '" stroke="' + HELP_BLUE_S + '" stroke-width="1.5"/>' +
    '<rect x="34" y="40" width="36" height="36" rx="3" fill="' + HELP_AMBER + '" stroke="' + HELP_AMBER_S + '" stroke-width="1.5" fill-opacity="0.9"/>';
  // Result silhouettes of that box pair (in the input coordinate space;
  // wrapped in a translate(140,0) group when drawn as the output).
  const HELP_OUT_UNION = "M14,26 L50,26 L50,40 L70,40 L70,76 L34,76 L34,62 L14,62 Z";
  const HELP_OUT_A_MINUS_B = "M14,26 L50,26 L50,40 L34,40 L34,62 L14,62 Z";
  const HELP_OUT_B_MINUS_A = "M50,40 L70,40 L70,76 L34,76 L34,62 L50,62 Z";
  function helpOutPath(d, extra) {
    return '<g transform="translate(140,0)">' +
      (extra || "") +
      '<path d="' + d + '" fill="' + HELP_GREEN + '" stroke="' + HELP_GREEN_S + '" stroke-width="1.5"/></g>';
  }

  const _OP_HELP = [
    {
      title: "Boolean — Union (OR)",
      note: "Keep any voxel that is in at least one of the selected structures. The result is everything all of them cover, combined.",
      svg: helpSvg(HELP_TWO_BOXES + HELP_ARROW_PATH +
        '<g transform="translate(140,0)"><path d="' + HELP_OUT_UNION + '" fill="' + HELP_GREEN + '" stroke="' + HELP_GREEN_S + '" stroke-width="1.5"/></g>'),
    },
    {
      title: "Boolean — Intersection (AND)",
      note: "Keep only the voxels that every selected structure shares. The result is the region they all overlap.",
      svg: helpSvg(HELP_TWO_BOXES + HELP_ARROW_PATH +
        '<g transform="translate(140,0)"><rect x="34" y="40" width="16" height="22" rx="2" fill="' + HELP_GREEN + '" stroke="' + HELP_GREEN_S + '" stroke-width="1.5"/></g>'),
    },
    {
      title: "Boolean — Subtract (AND NOT)",
      note: "Keep the first structure with the second structure removed. The result is \u201cfirst minus the rest\u201d.",
      svg: helpSvg(HELP_TWO_BOXES + HELP_ARROW_PATH + helpOutPath(HELP_OUT_A_MINUS_B)),
    },
    {
      title: "Boolean — Exclusive OR (XOR)",
      note: "Keep voxels that are in one structure but not both. The result is the non-overlapping parts of the combined shapes.",
      svg: helpSvg(HELP_TWO_BOXES + HELP_ARROW_PATH +
        '<g transform="translate(140,0)">' +
        '<path d="' + HELP_OUT_A_MINUS_B + '" fill="' + HELP_GREEN + '" stroke="' + HELP_GREEN_S + '" stroke-width="1.5"/>' +
        '<path d="' + HELP_OUT_B_MINUS_A + '" fill="' + HELP_GREEN + '" stroke="' + HELP_GREEN_S + '" stroke-width="1.5"/></g>'),
    },
    {
      title: "Margin",
      note: "Grow (positive mm) or shrink (negative mm) the source by a per-direction distance (L/R, A/P, superior/inferior). 0 leaves a side unchanged; the same value in all six directions gives a uniform margin.",
      svg: helpSvg(
        '<rect x="26" y="34" width="24" height="24" rx="3" fill="' + HELP_BLUE + '" stroke="' + HELP_BLUE_S + '" stroke-width="1.5"/>' +
        HELP_ARROW_PATH +
        '<g transform="translate(140,0)">' +
        '<rect x="18" y="26" width="40" height="40" rx="4" fill="' + HELP_GREEN + '" fill-opacity="0.35" stroke="' + HELP_GREEN_S + '" stroke-width="1.5"/>' +
        '<rect x="26" y="34" width="24" height="24" rx="3" fill="none" stroke="' + HELP_GREEN_S + '" stroke-width="1.2" stroke-dasharray="3 2"/>' +
        '<path d="M38 26 v-6 m-3 3 l3 -3 l3 3" stroke="' + HELP_GREEN_S + '" stroke-width="1.5" fill="none" stroke-linecap="round" stroke-linejoin="round"/>' +
        '<path d="M38 66 v6 m-3 -3 l3 3 l3 -3" stroke="' + HELP_GREEN_S + '" stroke-width="1.5" fill="none" stroke-linecap="round" stroke-linejoin="round"/>' +
        '<path d="M18 46 h-6 m3 -3 l-3 3 l3 3" stroke="' + HELP_GREEN_S + '" stroke-width="1.5" fill="none" stroke-linecap="round" stroke-linejoin="round"/>' +
        '<path d="M58 46 h6 m-3 -3 l3 3 l3 -3" stroke="' + HELP_GREEN_S + '" stroke-width="1.5" fill="none" stroke-linecap="round" stroke-linejoin="round"/>' +
        "</g>"),
    },
    {
      title: "Subtract a Structure after Expanding Others",
      note: "The other structure(s) are expanded (or contracted) by the per-direction margins, then subtracted from the source. Result = source − expand(others). Positive margin = bigger cut-out; negative = smaller cut-out; 0 = plain subtract. (To grow the source and cut the others out of it, use “Expand a Structure and Subtract from Others”.)",
      svg: helpSvg(
        '<rect x="14" y="22" width="42" height="42" rx="4" fill="' + HELP_BLUE + '" stroke="' + HELP_BLUE_S + '" stroke-width="1.5"/>' +
        '<rect x="36" y="42" width="26" height="26" rx="3" fill="none" stroke="' + HELP_AMBER_S + '" stroke-width="1.2" stroke-dasharray="3 2"/>' +
        '<rect x="40" y="46" width="18" height="18" rx="3" fill="' + HELP_AMBER + '" stroke="' + HELP_AMBER_S + '" stroke-width="1.5" fill-opacity="0.9"/>' +
        HELP_ARROW_PATH +
        '<g transform="translate(140,0)"><path d="M14,22 L56,22 L56,42 L36,42 L36,64 L14,64 Z" fill="' + HELP_GREEN + '" stroke="' + HELP_GREEN_S + '" stroke-width="1.5"/></g>'),
    },
    {
      title: "Ring / Shell",
      note: "Grow the source by a per-direction thickness, then remove the original source. The result is a hollow shell — the margin band around the source.",
      svg: helpSvg(
        '<rect x="24" y="30" width="28" height="28" rx="3" fill="' + HELP_BLUE + '" stroke="' + HELP_BLUE_S + '" stroke-width="1.5"/>' +
        HELP_ARROW_PATH +
        '<g transform="translate(140,0)"><path fill-rule="evenodd" d="M18,24 h40 v40 h-40 Z M28,34 h20 v20 h-20 Z" fill="' + HELP_GREEN + '" stroke="' + HELP_GREEN_S + '" stroke-width="1.5"/></g>'),
    },
    {
      title: "Overlap",
      note: "Keep the part of the source that overlaps any of the other structures. Result = source \u2229 (the other structures combined).",
      svg: helpSvg(HELP_TWO_BOXES + HELP_ARROW_PATH +
        '<g transform="translate(140,0)"><rect x="34" y="40" width="16" height="22" rx="2" fill="' + HELP_GREEN + '" stroke="' + HELP_GREEN_S + '" stroke-width="1.5"/></g>'),
    },
    {
      title: "Expand a Structure and Subtract from Others",
      note: "Expand the source by the per-direction distances, then remove the other structure(s) from the expanded result. Result = expand(source) − (others). Positive distance = bigger source; negative = smaller; 0 = plain subtract. (To instead grow the others and cut them from the source, use “Subtract a Structure after Expanding Others”.)",
      svg: helpSvg(
        '<rect x="24" y="34" width="22" height="22" rx="3" fill="' + HELP_BLUE + '" stroke="' + HELP_BLUE_S + '" stroke-width="1.5"/>' +
        '<rect x="42" y="42" width="24" height="24" rx="3" fill="' + HELP_AMBER + '" stroke="' + HELP_AMBER_S + '" stroke-width="1.5" fill-opacity="0.9"/>' +
        HELP_ARROW_PATH +
        '<g transform="translate(140,0)"><path d="M18,28 L52,28 L52,42 L42,42 L42,62 L18,62 Z" fill="' + HELP_GREEN + '" stroke="' + HELP_GREEN_S + '" stroke-width="1.5"/></g>'),
    },
    {
      title: "Avoid with Margin",
      note: "Remove a per-direction margin around the \u201cavoid\u201d structure from the source — it carves a safety gap around the avoided structure.",
      svg: helpSvg(
        '<rect x="16" y="24" width="40" height="40" rx="4" fill="' + HELP_BLUE + '" stroke="' + HELP_BLUE_S + '" stroke-width="1.5"/>' +
        '<circle cx="36" cy="44" r="5" fill="' + HELP_AMBER + '" stroke="' + HELP_AMBER_S + '" stroke-width="1.2"/>' +
        HELP_ARROW_PATH +
        '<g transform="translate(140,0)">' +
        '<path fill-rule="evenodd" d="M16,24 h40 v40 h-40 Z M36,44 m-12,0 a12,12 0 1,0 24,0 a12,12 0 1,0 -24,0 Z" fill="' + HELP_GREEN + '" stroke="' + HELP_GREEN_S + '" stroke-width="1.5"/>' +
        '<circle cx="36" cy="44" r="5" fill="' + HELP_AMBER + '" stroke="' + HELP_AMBER_S + '" stroke-width="1.2"/>' +
        "</g>"),
    },
    {
      title: "Intensity Range",
      note: "Select voxels whose CT/HU values fall inside the given range(s), optionally limited by a seed or boundary structure. The result is the intensity-based region.",
      svg: helpSvg(
        '<defs><linearGradient id="__RH__-int" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#000000"/><stop offset="0.5" stop-color="#888888"/><stop offset="1" stop-color="#ffffff"/></linearGradient></defs>' +
        '<rect x="12" y="30" width="54" height="30" rx="3" fill="url(#__RH__-int)" stroke="#6b7280" stroke-width="1"/>' +
        '<rect x="30" y="30" width="20" height="30" fill="' + HELP_GREEN + '" fill-opacity="0.5" stroke="' + HELP_GREEN_S + '" stroke-width="1"/>' +
        '<line x1="30" y1="26" x2="30" y2="64" stroke="' + HELP_GREEN_S + '" stroke-width="1.5"/>' +
        '<line x1="50" y1="26" x2="50" y2="64" stroke="' + HELP_GREEN_S + '" stroke-width="1.5"/>' +
        HELP_ARROW_PATH +
        '<g transform="translate(140,0)"><ellipse cx="36" cy="45" rx="18" ry="14" fill="' + HELP_GREEN + '" fill-opacity="0.85" stroke="' + HELP_GREEN_S + '" stroke-width="1.5"/></g>'),
    },
    {
      title: "Cleanup — Smooth Surface",
      note: "Smooth the contour surface to remove small jaggies while keeping the overall shape.",
      svg: helpSvg(
        '<path d="M20,50 L26,34 L34,44 L42,30 L50,44 L58,34 L62,50 L54,60 L40,54 L28,60 Z" fill="' + HELP_BLUE + '" stroke="' + HELP_BLUE_S + '" stroke-width="1.5"/>' +
        HELP_ARROW_PATH +
        '<ellipse cx="176" cy="45" rx="16" ry="13" fill="' + HELP_GREEN + '" stroke="' + HELP_GREEN_S + '" stroke-width="1.5"/>'),
    },
    {
      title: "Cleanup — Gaussian Smooth",
      note: "Apply a Gaussian blur to soften the contour edges (a softer, more gradual boundary).",
      svg: helpSvg(
        '<defs><radialGradient id="__RH__-gs" cx="0.5" cy="0.5" r="0.6"><stop offset="0.55" stop-color="' + HELP_GREEN + '"/><stop offset="1" stop-color="' + HELP_GREEN + '" stop-opacity="0.15"/></radialGradient></defs>' +
        '<ellipse cx="36" cy="45" rx="14" ry="11" fill="' + HELP_BLUE + '" stroke="' + HELP_BLUE_S + '" stroke-width="1.5"/>' +
        HELP_ARROW_PATH +
        '<ellipse cx="176" cy="45" rx="16" ry="13" fill="url(#__RH__-gs)"/>'),
    },
    {
      title: "Cleanup — Fill Holes",
      note: "Fill enclosed empty regions (holes) inside the structure so it becomes solid.",
      svg: helpSvg(
        '<path fill-rule="evenodd" d="M36,45 m-15,0 a15,12 0 1,0 30,0 a15,12 0 1,0 -30,0 Z M36,45 m-6,0 a6,5 0 1,0 12,0 a6,5 0 1,0 -12,0 Z" fill="' + HELP_BLUE + '" stroke="' + HELP_BLUE_S + '" stroke-width="1.5"/>' +
        HELP_ARROW_PATH +
        '<ellipse cx="176" cy="45" rx="15" ry="12" fill="' + HELP_GREEN + '" stroke="' + HELP_GREEN_S + '" stroke-width="1.5"/>'),
    },
    {
      title: "Cleanup — Remove Small Components",
      note: "Drop disconnected fragments smaller than the size threshold, keeping the main body.",
      svg: helpSvg(
        '<ellipse cx="30" cy="45" rx="13" ry="11" fill="' + HELP_BLUE + '" stroke="' + HELP_BLUE_S + '" stroke-width="1.5"/>' +
        '<ellipse cx="58" cy="30" rx="4" ry="3" fill="' + HELP_BLUE + '" stroke="' + HELP_BLUE_S + '" stroke-width="1.2"/>' +
        HELP_ARROW_PATH +
        '<ellipse cx="176" cy="45" rx="13" ry="11" fill="' + HELP_GREEN + '" stroke="' + HELP_GREEN_S + '" stroke-width="1.5"/>'),
    },
    {
      title: "Cleanup — Keep Largest Component",
      note: "Keep only the largest connected fragment; everything else is removed.",
      svg: helpSvg(
        '<ellipse cx="30" cy="48" rx="13" ry="11" fill="' + HELP_BLUE + '" stroke="' + HELP_BLUE_S + '" stroke-width="1.5"/>' +
        '<ellipse cx="58" cy="32" rx="8" ry="6" fill="' + HELP_BLUE + '" stroke="' + HELP_BLUE_S + '" stroke-width="1.2"/>' +
        HELP_ARROW_PATH +
        '<ellipse cx="176" cy="45" rx="13" ry="11" fill="' + HELP_GREEN + '" stroke="' + HELP_GREEN_S + '" stroke-width="1.5"/>'),
    },
    {
      title: "Cleanup — Keep N Largest Components",
      note: "Keep the N largest connected fragments and remove the rest.",
      svg: helpSvg(
        '<ellipse cx="28" cy="48" rx="12" ry="10" fill="' + HELP_BLUE + '" stroke="' + HELP_BLUE_S + '" stroke-width="1.5"/>' +
        '<ellipse cx="56" cy="32" rx="7" ry="5" fill="' + HELP_BLUE + '" stroke="' + HELP_BLUE_S + '" stroke-width="1.2"/>' +
        '<circle cx="60" cy="58" r="3" fill="' + HELP_BLUE + '" stroke="' + HELP_BLUE_S + '" stroke-width="1.2"/>' +
        HELP_ARROW_PATH +
        '<ellipse cx="170" cy="48" rx="12" ry="10" fill="' + HELP_GREEN + '" stroke="' + HELP_GREEN_S + '" stroke-width="1.5"/>' +
        '<ellipse cx="192" cy="34" rx="7" ry="5" fill="' + HELP_GREEN + '" stroke="' + HELP_GREEN_S + '" stroke-width="1.2"/>'),
    },
    {
      title: "Cleanup — Close Gaps",
      note: "Bridge narrow gaps between parts of the structure so they merge into one.",
      svg: helpSvg(
        '<ellipse cx="26" cy="45" rx="10" ry="9" fill="' + HELP_BLUE + '" stroke="' + HELP_BLUE_S + '" stroke-width="1.5"/>' +
        '<ellipse cx="52" cy="45" rx="10" ry="9" fill="' + HELP_BLUE + '" stroke="' + HELP_BLUE_S + '" stroke-width="1.5"/>' +
        HELP_ARROW_PATH +
        '<ellipse cx="176" cy="45" rx="20" ry="10" fill="' + HELP_GREEN + '" stroke="' + HELP_GREEN_S + '" stroke-width="1.5"/>'),
    },
    {
      title: "Cleanup — Remove Protrusions",
      note: "Cut off small spikes or protrusions that stick out from the surface.",
      svg: helpSvg(
        '<ellipse cx="32" cy="46" rx="12" ry="10" fill="' + HELP_BLUE + '" stroke="' + HELP_BLUE_S + '" stroke-width="1.5"/>' +
        '<path d="M40,40 L58,34 L44,48 Z" fill="' + HELP_BLUE + '" stroke="' + HELP_BLUE_S + '" stroke-width="1.2"/>' +
        HELP_ARROW_PATH +
        '<ellipse cx="176" cy="45" rx="13" ry="10" fill="' + HELP_GREEN + '" stroke="' + HELP_GREEN_S + '" stroke-width="1.5"/>'),
    },
    {
      title: "Lattice Sphere (SFRT)",
      note: "Fill the source PTV with a 3D lattice of equal-radius spheres. Can also create high/low spheres and void structures.",
      svg: helpSvg(
        '<rect x="20" y="28" width="32" height="32" rx="3" fill="' + HELP_BLUE + '" stroke="' + HELP_BLUE_S + '" stroke-width="1.5"/>' +
        HELP_ARROW_PATH +
        '<defs><clipPath id="__RH__-ls"><rect x="156" y="24" width="40" height="40" rx="4"/></clipPath></defs>' +
        '<rect x="156" y="24" width="40" height="40" rx="4" fill="#d1fae5" stroke="' + HELP_GREEN_S + '" stroke-width="1.5"/>' +
        '<g clip-path="url(#__RH__-ls)" fill="' + HELP_GREEN + '">' +
        '<circle cx="164" cy="32" r="6"/><circle cx="180" cy="32" r="6"/><circle cx="196" cy="32" r="6"/>' +
        '<circle cx="164" cy="48" r="6"/><circle cx="180" cy="48" r="6"/><circle cx="196" cy="48" r="6"/>' +
        '<circle cx="164" cy="64" r="6"/><circle cx="180" cy="64" r="6"/>' +
        "</g>"),
    },
    {
      title: "Lattice Rods (SFRT)",
      note: "Fill the source PTV with a 2D grid of cylindrical rods. Can also create an inverse ROI (the part not covered by the rods).",
      svg: helpSvg(
        '<rect x="20" y="28" width="32" height="32" rx="3" fill="' + HELP_BLUE + '" stroke="' + HELP_BLUE_S + '" stroke-width="1.5"/>' +
        HELP_ARROW_PATH +
        '<defs><clipPath id="__RH__-lr"><rect x="156" y="24" width="40" height="40" rx="4"/></clipPath></defs>' +
        '<rect x="156" y="24" width="40" height="40" rx="4" fill="#d1fae5" stroke="' + HELP_GREEN_S + '" stroke-width="1.5"/>' +
        '<g clip-path="url(#__RH__-lr)" fill="' + HELP_GREEN + '">' +
        '<rect x="162" y="18" width="6" height="52" rx="3"/><rect x="176" y="18" width="6" height="52" rx="3"/><rect x="190" y="18" width="6" height="52" rx="3"/>' +
        "</g>"),
    },
    {
      title: "Empty",
      note: "Create an empty ROI (no voxels). Used to add a placeholder structure with a specific name, colour and type.",
      svg: helpSvg(
        '<text x="38" y="50" font-size="16" fill="' + HELP_ARROW + '" text-anchor="middle">\u2205</text>' +
        HELP_ARROW_PATH +
        '<rect x="166" y="28" width="32" height="32" rx="4" fill="none" stroke="' + HELP_ARROW + '" stroke-width="1.5" stroke-dasharray="4 3"/>'),
    },
  ];

  function uuidv4() {
    return "10000000-1000-4000-8000-100000000000".replace(/[018]/g, (c) =>
      (c ^ (crypto.getRandomValues(new Uint8Array(1))[0] & (15 >> (c / 4)))).toString(16)
    );
  }

  // Build a {value: label} map from the backend's RULE_TYPE_CHOICES
  // (an array of [value, label] pairs). Returns null when absent/empty so the
  // caller can fall back to the built-in list.
  function buildRuleTypeMap(pairs) {
    if (!Array.isArray(pairs) || pairs.length === 0) return null;
    const map = {};
    for (const pair of pairs) {
      const [value, label] = pair;
      if (value != null) map[value] = label != null ? label : value;
    }
    return Object.keys(map).length ? map : null;
  }

  class RuleBasedPipelineBuilder {
    constructor(containerId, options) {
      this.container = document.getElementById(containerId);
      if (!this.container) {
        throw new Error(`Builder container #${containerId} not found`);
      }

      this.options = options || {};
      this.existingRules = this.options.existingRules || [];
      this.availableStructures = this.options.availableStructures || [];
      // Prefer the backend-provided rule types (single source of truth);
      // fall back to the built-in list if none were supplied.
      this.ruleTypes = buildRuleTypeMap(this.options.ruleTypes) || RULE_TYPES;
      this.sampleRtstructUrl = this.options.sampleRtstructUrl || null;
      // Unique per-instance prefix for the operation-help SVG ids (gradients /
      // clip paths are document-global in SVG; this keeps two builders on one
      // page from pointing at each other's defs).
      this._helpId = "rh" + uuidv4().replace(/-/g, "").slice(0, 8);

      this.state = {
        rules: this.existingRules.map((r) => this._normalizeRule(r)),
      };

      this._init();
    }

    _init() {
      this.container.innerHTML = `
        ${this._renderOperationHelp()}
        <div class="space-y-4">
          <div class="flex flex-col sm:flex-row sm:justify-between sm:items-center gap-3">
            <h3 class="text-lg font-semibold">Pipeline Rules</h3>
            <div class="flex items-center gap-2">
              <label for="rbs-add-rule-type" class="text-sm font-medium text-gray-700 whitespace-nowrap">Operation</label>
              <select id="rbs-add-rule-type" class="form-select h-10 px-3 text-sm border border-gray-300 rounded-md focus:outline-none focus:ring-2 focus:ring-primary-500">
                ${Object.entries(this.ruleTypes)
                  .map(([key, label]) => `<option value="${key}">${label}</option>`)
                  .join("")}
              </select>
              <button type="button" id="rbs-add-rule" class="inline-flex items-center h-10 px-3 border border-transparent text-sm font-medium rounded-md text-white bg-primary-600 hover:bg-primary-700 focus:outline-none focus:ring-2 focus:ring-offset-2 focus:ring-primary-500">
                + Add Rule
              </button>
            </div>
          </div>
          <div id="rbs-rules-list" class="space-y-3"></div>
        </div>
      `;

      this.container.querySelector("#rbs-add-rule").addEventListener("click", () => {
        const type = this.container.querySelector("#rbs-add-rule-type").value;
        this.addRule(type);
      });

      this._renderRulesList();
    }

    _normalizeRule(rule) {
      const isLattice =
        rule.rule_type === "LATTICE_SPHERE" || rule.rule_type === "LATTICE_RODS";
      const normalized = {
        tempId: rule.tempId || uuidv4(),
        rule_type: rule.rule_type,
        name: rule.name || "",
        output_action: rule.output_action || "CREATE_NEW",
        output_color: rule.output_color || "#FFFF00",
        output_roi_type: rule.output_roi_type || (isLattice ? "PTV" : "ORGAN"),
        config: this._normalizeRuleConfig(
          rule.rule_type,
          rule.config || this._defaultConfig(rule.rule_type)
        ),
      };
      return normalized;
    }

    _normalizeRuleConfig(ruleType, config) {
      // Convert legacy margin-like configs (variant/uniform_mm or x/y/z) onto
      // the six-directional form so previously-saved rules keep working.
      if (!config) return config;
      // Migrate a legacy single `subtract` (EXPAND_SUBTRACT) onto the new
      // multi-`others` form so the editor always works from config.others.
      if (ruleType === "EXPAND_SUBTRACT" &&
          ((!config.others || config.others.length === 0) && config.subtract)) {
        config = Object.assign({}, config, { others: [config.subtract] });
      }
      const prefix = {
        MARGIN: "margin",
        RING: "thickness",
        EXPAND_SUBTRACT: "distance",
        AVOID_MARGIN: "margin",
      }[ruleType];
      if (!prefix) return config;
      const keys = ["l", "r", "a", "p", "h", "f"];
      if (keys.some((k) => config[`${prefix}_${k}_mm`] !== undefined && config[`${prefix}_${k}_mm`] !== null)) {
        return config;
      }
      const hasLegacy =
        config[`${prefix}_mm`] !== undefined ||
        config[`${prefix}_x_mm`] !== undefined ||
        config[`${prefix}_y_mm`] !== undefined ||
        config[`${prefix}_z_mm`] !== undefined;
      if (!hasLegacy) return config;
      let directional;
      if (config.variant === "ANISOTROPIC" && (config[`${prefix}_x_mm`] !== undefined || config[`${prefix}_y_mm`] !== undefined || config[`${prefix}_z_mm`] !== undefined)) {
        const x = config[`${prefix}_x_mm`] || 0,
              y = config[`${prefix}_y_mm`] || 0,
              z = config[`${prefix}_z_mm`] || 0;
        directional = { h: x, f: x, a: y, p: y, l: z, r: z };
      } else {
        const m = config[`${prefix}_mm`] || 0;
        directional = { l: m, r: m, a: m, p: m, h: m, f: m };
      }
      const out = {};
      for (const k of Object.keys(config)) {
        if (k === "variant" || k === "kernel_type" || k === `${prefix}_mm` ||
            k === `${prefix}_x_mm` || k === `${prefix}_y_mm` || k === `${prefix}_z_mm`) {
          continue;
        }
        out[k] = config[k];
      }
      for (const k of keys) out[`${prefix}_${k}_mm`] = directional[k];
      return out;
    }

    _defaultConfig(ruleType) {
      switch (ruleType) {
        case "BOOLEAN":
          return { operation: "UNION", operands: [] };
        case "INTENSITY":
          return {
            seed_type: "IMAGE",
            seed_roi: "",
            boundary_roi: "",
            modality_hint: "CT",
            ranges: [{ min: -1000, max: -400 }],
          };
        case "MARGIN":
          return {
            source: "",
            margin_l_mm: 0.0,
            margin_r_mm: 0.0,
            margin_a_mm: 0.0,
            margin_p_mm: 0.0,
            margin_h_mm: 0.0,
            margin_f_mm: 0.0,
          };
        case "CROP":
          return {
            source: "",
            margin_l_mm: 0.0,
            margin_r_mm: 0.0,
            margin_a_mm: 0.0,
            margin_p_mm: 0.0,
            margin_h_mm: 0.0,
            margin_f_mm: 0.0,
            boundaries: [""],
          };
        case "CLEANUP":
          return { operation: "SMOOTH_STRUCTURE", source: "", smoothing_mm: 2.0, iterations: 1 };
        case "RING":
          return {
            source: "",
            thickness_l_mm: 0.0,
            thickness_r_mm: 0.0,
            thickness_a_mm: 0.0,
            thickness_p_mm: 0.0,
            thickness_h_mm: 0.0,
            thickness_f_mm: 0.0,
          };
        case "OVERLAP":
          return { source: "", others: [""] };
        case "EXPAND_SUBTRACT":
          return {
            source: "",
            others: [""],
            distance_l_mm: 0.0,
            distance_r_mm: 0.0,
            distance_a_mm: 0.0,
            distance_p_mm: 0.0,
            distance_h_mm: 0.0,
            distance_f_mm: 0.0,
          };
        case "AVOID_MARGIN":
          return {
            source: "",
            avoid: "",
            margin_l_mm: 0.0,
            margin_r_mm: 0.0,
            margin_a_mm: 0.0,
            margin_p_mm: 0.0,
            margin_h_mm: 0.0,
            margin_f_mm: 0.0,
          };
        case "LATTICE_SPHERE":
          return {
            source: "",
            pattern: "HCP",
            radius_mm: 7.5,
            spacing_mm: 30.0,
            x_shift_mm: 0.0,
            y_shift_mm: 0.0,
            lateral_spacing_factor: 1.0,
            full_sphere_pct: 100.0,
            create_voids: true,
            optimize_high_spheres: true,
            optimize_seed: 0,
            optimize_coarse: 30,
            optimize_fine: 15,
          };
        case "LATTICE_RODS":
          return {
            source: "",
            radius_mm: 10.0,
            spacing_x_mm: 30.0,
            spacing_y_mm: 30.0,
            offset_x_mm: 0.0,
            offset_y_mm: 0.0,
            tilt_x_deg: 0.0,
            tilt_y_deg: 0.0,
            center_x_mm: null,
            center_y_mm: null,
            z_start: null,
            z_end: null,
            create_inverse: false,
          };
        default:
          return {};
      }
    }

    addRule(ruleType) {
      const rule = this._normalizeRule({ rule_type: ruleType });
      this.state.rules.push(rule);
      this._setEditing(rule.tempId);
    }

    deleteRule(tempId) {
      this.state.rules = this.state.rules.filter((r) => r.tempId !== tempId);
      this._hideEditor();
      this._renderRulesList();
    }

    moveRule(tempId, direction) {
      const idx = this.state.rules.findIndex((r) => r.tempId === tempId);
      if (idx === -1) return;
      const newIdx = idx + direction;
      if (newIdx < 0 || newIdx >= this.state.rules.length) return;

      // Guard: block a move that would place a dependent ROI above the rule
      // that produces the structure it references (a forward reference).
      const trial = this.state.rules.slice();
      const [moved] = trial.splice(idx, 1);
      trial.splice(newIdx, 0, moved);
      const violations = this._validateRuleOrder(trial);
      if (violations.length > 0) {
        this._showMoveBlocked(
          `Can't move that rule: ${violations[0]}`
        );
        return;
      }

      this.state.rules.splice(idx, 1);
      this.state.rules.splice(newIdx, 0, moved);
      this._renderRulesList();
    }

    _showMoveBlocked(message) {
      // Transient banner explaining why a move was blocked.
      let box = this.container.querySelector("#rbs-move-blocked");
      if (!box) {
        box = document.createElement("div");
        box.id = "rbs-move-blocked";
        box.className =
          "hidden rounded-md bg-amber-50 border border-amber-200 p-3 text-sm text-amber-800";
        box.setAttribute("role", "alert");
        const list = this.container.querySelector("#rbs-rules-list");
        list.parentNode.insertBefore(box, list);
      }
      box.textContent = message;
      box.classList.remove("hidden");
      box.scrollIntoView({ behavior: "smooth", block: "center" });
      clearTimeout(this._moveBlockedTimer);
      this._moveBlockedTimer = setTimeout(() => {
        box.classList.add("hidden");
      }, 6000);
    }

    // Collect the structure names a rule references as INPUTS (mirrors the
    // server-side _collect_required_structure_names).
    _collectRequiredStructureNames(rule) {
      const names = new Set();
      const cfg = rule.config || {};
      const rt = rule.rule_type;
      const add = (n) => {
        if (n) names.add(n);
      };
      if (rt === "BOOLEAN") {
        this._collectBooleanOperandNames(cfg, names);
      } else if (rt === "INTENSITY") {
        if (cfg.seed_type === "STRUCTURE") add(cfg.seed_roi);
        add(cfg.boundary_roi);
      } else if (rt === "MARGIN" || rt === "CLEANUP" || rt === "RING") {
        add(cfg.source);
      } else if (rt === "CROP") {
        add(cfg.source);
        (cfg.boundaries || []).forEach(add);
      } else if (rt === "OVERLAP") {
        add(cfg.source);
        (cfg.others || []).forEach(add);
      } else if (rt === "EXPAND_SUBTRACT") {
        add(cfg.source);
        (cfg.others || []).forEach(add);
      } else if (rt === "AVOID_MARGIN") {
        add(cfg.source);
        add(cfg.avoid);
      } else if (rt === "LATTICE_SPHERE" || rt === "LATTICE_RODS") {
        add(cfg.source);
      }
      return [...names];
    }

    _collectBooleanOperandNames(node, names) {
      if (node && node.operation) {
        (node.operands || []).forEach((op) => this._collectBooleanOperandNames(op, names));
      } else if (node && node.name) {
        names.add(node.name);
      }
    }

    // Return forward-reference violations for an ordered rule list: a rule may
    // not reference a structure produced by the same or a later rule.
    _validateRuleOrder(rules) {
      const violations = [];
      const producedBy = {};
      rules.forEach((r, i) => {
        const n = (r.name || "").trim();
        if (n) producedBy[n] = i;
      });
      rules.forEach((rule, i) => {
        for (const required of this._collectRequiredStructureNames(rule)) {
          const srcIdx = producedBy[required];
          if (srcIdx !== undefined && srcIdx >= i) {
            violations.push(
              `rule '${rule.name || i + 1}' references '${required}', which is produced by rule ${
                srcIdx + 1
              }` +
                (srcIdx === i ? " (itself)" : " (a later step)") +
                ". The producing rule must come first."
            );
          }
        }
      });
      return violations;
    }

    editRule(tempId) {
      const rule = this.state.rules.find((r) => r.tempId === tempId);
      if (!rule) return;
      this._setEditing(tempId);
    }

    _setEditing(tempId) {
      this.editingRuleId = tempId;
      this._renderRulesList();
    }

    // A default-collapsed visual guide to every operation. Rendered once, at
    // the top of the builder, so it shows in both the RBS pipeline form and
    // the template "additional structures" editor (both use this builder).
    _renderOperationHelp() {
      const cards = _OP_HELP
        .map(
          (op) => `
            <div class="border border-gray-200 rounded-md p-3 bg-white">
              ${op.svg}
              <div class="text-sm font-medium text-gray-800 mt-2">${op.title}</div>
              <div class="text-xs text-gray-600 mt-1 leading-relaxed">${op.note}</div>
            </div>`
        )
        .join("");
      const html = `
        <details class="mb-4 border border-gray-200 rounded-md bg-gray-50">
          <summary class="cursor-pointer px-4 py-3 text-sm font-medium text-gray-800 flex items-center gap-2">
            <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M13 16h-1v-4h-1m1-4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z"></path></svg>
            What each operation does (visual guide)
          </summary>
          <div class="px-4 pb-4 pt-1">
            <p class="text-xs text-gray-600 mb-3 leading-relaxed">
              Each card shows the input structure(s) on the left — blue is the
              source/primary, amber is the second / boundary / avoid structure —
              and the expected result on the right in green. Expand any rule to
              set its exact values; this guide is a quick visual reference only.
            </p>
            <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">${cards}</div>
          </div>
        </details>
      `;
      return html.split("__RH__").join(this._helpId);
    }

    _renderRulesList() {
      const list = this.container.querySelector("#rbs-rules-list");
      if (this.state.rules.length === 0) {
        list.innerHTML = `
          <div class="text-center text-gray-500 py-8 border-2 border-dashed border-gray-300 rounded-md">
            No rules yet. Click "Add Rule" to create one.
          </div>
        `;
        return;
      }

      list.innerHTML = this.state.rules
        .map((rule, index) => {
          const summary = this._summarizeRule(rule);
          const isEditing = rule.tempId === this.editingRuleId;
          const inlineEditor = isEditing
            ? `\n              <div class="mt-3 border-t border-gray-200 pt-3">${this._renderRuleEditorContent(rule)}</div>`
            : "";
          return `
            <div class="bg-white border rounded-md p-3 shadow-sm ${isEditing ? "ring-2 ring-primary-500" : ""}" data-temp-id="${rule.tempId}">
              <div class="flex items-start justify-between">
              <div class="flex items-start space-x-3">
                <div class="cursor-move text-gray-400 hover:text-gray-600" title="Drag to reorder">
                  <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 8h16M4 16h16"></path></svg>
                </div>
                <div>
                  <div class="flex items-center space-x-2">
                    <span class="text-xs font-mono text-gray-500">${index + 1}</span>
                    ${rule.output_action !== "INTERMEDIATE" ? `<span class="w-3 h-3 rounded-full border border-gray-300" style="background-color: ${this._escapeHtml(rule.output_color)}" title="ROI colour: ${this._escapeHtml(rule.output_color)}"></span>` : ""}
                    <span class="font-medium">${this._escapeHtml(rule.name || "Unnamed")}</span>
                    <span class="inline-flex items-center px-2 py-0.5 rounded text-xs font-medium bg-blue-100 text-blue-800">${this.ruleTypes[rule.rule_type] || rule.rule_type}</span>
                    <span class="inline-flex items-center px-2 py-0.5 rounded text-xs font-medium ${rule.output_action === "CREATE_NEW" ? "bg-green-100 text-green-800" : "bg-yellow-100 text-yellow-800"}">${rule.output_action === "CREATE_NEW" ? "Create" : "Replace"}</span>
                  </div>
                  <div class="text-sm text-gray-600 mt-1">${this._escapeHtml(summary)}</div>
                </div>
              </div>
              <div class="flex items-center space-x-1">
                <button type="button" class="rbs-move-up p-1 text-gray-500 hover:text-gray-700 disabled:opacity-40" title="Move up" ${isEditing || index === 0 ? "disabled" : ""}>
                  <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M5 15l7-7 7 7"></path></svg>
                </button>
                <button type="button" class="rbs-move-down p-1 text-gray-500 hover:text-gray-700 disabled:opacity-40" title="Move down" ${isEditing || index === this.state.rules.length - 1 ? "disabled" : ""}>
                  <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 9l-7 7-7-7"></path></svg>
                </button>
                <button type="button" class="rbs-edit-rule p-1 text-blue-600 hover:text-blue-800" title="Edit">
                  <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15.232 5.232l3.536 3.536m-2.036-5.036a2.5 2.5 0 113.536 3.536L6.5 21.036H3v-3.572L16.732 3.732z"></path></svg>
                </button>
                <button type="button" class="rbs-delete-rule p-1 text-red-600 hover:text-red-800" title="Delete">
                  <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16"></path></svg>
                </button>
              </div>
              </div>${inlineEditor}
            </div>
          `;
        })
        .join("");

      this._attachRuleListEvents();
      if (this.editingRuleId) {
        const editing = this.state.rules.find((r) => r.tempId === this.editingRuleId);
        if (editing) this._attachRuleEditorEvents(editing);
      }
    }

    _attachRuleListEvents() {
      const list = this.container.querySelector("#rbs-rules-list");
      list.querySelectorAll(".rbs-move-up").forEach((btn) => {
        btn.addEventListener("click", (e) => {
          const tempId = e.currentTarget.closest("[data-temp-id]").dataset.tempId;
          this.moveRule(tempId, -1);
        });
      });
      list.querySelectorAll(".rbs-move-down").forEach((btn) => {
        btn.addEventListener("click", (e) => {
          const tempId = e.currentTarget.closest("[data-temp-id]").dataset.tempId;
          this.moveRule(tempId, 1);
        });
      });
      list.querySelectorAll(".rbs-edit-rule").forEach((btn) => {
        btn.addEventListener("click", (e) => {
          const tempId = e.currentTarget.closest("[data-temp-id]").dataset.tempId;
          this.editRule(tempId);
        });
      });
      list.querySelectorAll(".rbs-delete-rule").forEach((btn) => {
        btn.addEventListener("click", (e) => {
          const tempId = e.currentTarget.closest("[data-temp-id]").dataset.tempId;
          if (confirm("Delete this rule?")) {
            this.deleteRule(tempId);
          }
        });
      });
    }

    _summarizeRule(rule) {
      const cfg = rule.config;
      switch (rule.rule_type) {
        case "BOOLEAN":
          return this._summarizeBooleanPlain(cfg);
        case "INTENSITY":
          return `Intensity ranges: ${cfg.ranges.map((r) => `${r.min} to ${r.max}`).join(", ")}`;
        case "MARGIN": {
          const labels = { l: "L", r: "R", a: "A", p: "P", h: "S", f: "I" };
          const dirs = ["l", "r", "a", "p", "h", "f"].filter((k) => cfg[`margin_${k}_mm`]);
          if (!dirs.length) return `No margin on ${cfg.source}`;
          const parts = dirs
            .map((k) => `${labels[k]} ${cfg[`margin_${k}_mm`] > 0 ? "+" : ""}${cfg[`margin_${k}_mm`]}mm`)
            .join(", ");
          return `Margin on ${cfg.source}: ${parts}`;
        }
        case "CROP": {
          const d = this._summarizeDirectionalValues(cfg, "margin");
          const margins = d ? ` (margins: ${d})` : "";
          return `Subtract ${cfg.boundaries.join(", ")} from ${cfg.source}${margins}`;
        }
        case "CLEANUP":
          return `${CLEANUP_OPERATIONS[cfg.operation].label} on ${cfg.source}`;
        case "RING":
          return this._summarizeDirectional(cfg, "thickness", `Ring around ${cfg.source}`);
        case "OVERLAP": {
          const n = (cfg.others || []).length;
          return `Overlap ${cfg.source} with ${n} structure(s)`;
        }
        case "EXPAND_SUBTRACT": {
          const d = this._summarizeDirectionalValues(cfg, "distance");
          const others = (cfg.others || []).join(", ");
          return d ? `Expand ${cfg.source} by ${d}, subtract ${others}` : `No expansion on ${cfg.source}, subtract ${others}`;
        }
        case "AVOID_MARGIN": {
          const d = this._summarizeDirectionalValues(cfg, "margin");
          return d ? `Avoid ${cfg.avoid} by ${d} from ${cfg.source}` : `No avoidance margin around ${cfg.avoid} from ${cfg.source}`;
        }
        case "LATTICE_SPHERE": {
          const r = this._latticePackingRatio(cfg.pattern, cfg.radius_mm, cfg.spacing_mm, cfg.lateral_spacing_factor);
          const packing = r != null ? ` · ~${(r * 100).toFixed(1)}% fill` : "";
          const aux = cfg.optimize_high_spheres ? ", high/low" : "";
          const rr = parseFloat(cfg.radius_mm), ss = parseFloat(cfg.spacing_mm);
          const voids = (rr > 0 && ss > 2 * rr + 1e-9) ? ", voids" : "";
          return `Lattice sphere (${cfg.pattern || "HCP"}) in ${cfg.source}, r=${cfg.radius_mm}mm s=${cfg.spacing_mm}mm${packing}${aux}${voids}`;
        }
        case "LATTICE_RODS": {
          const inv = cfg.create_inverse ? ", + inverse" : "";
          return `Lattice rods in ${cfg.source}, r=${cfg.radius_mm}mm grid ${cfg.spacing_x_mm}×${cfg.spacing_y_mm}mm${inv}`;
        }
        case "EMPTY":
          return "Empty ROI";
        default:
          return "";
      }
    }

    // Plain-language description of a boolean expression, in words (or / and /
    // minus) with round brackets around nested groups, so any user can read what
    // the operation will produce. Used by both the live editor preview and the
    // collapsed rule-card summary.
    _summarizeBooleanPlain(node) {
      if (!node) return "(empty)";
      if (!node.operation) return node.name || "(unselected)";
      const parts = (node.operands || []).map((op) =>
        op.operation
          ? "(" + this._summarizeBooleanPlain(op) + ")"
          : (op.name || "(unselected)")
      );
      if (!parts.length) return "(no structures yet)";
      switch (node.operation) {
        case "UNION":
          return parts.join(" or ");
        case "INTERSECTION":
          return parts.join(" and ");
        case "SUBTRACT":
          // Left-associative, matching the engine's fold: A minus B minus C.
          return parts.slice(1).reduce((acc, p) => acc + " minus " + p, parts[0]);
        case "XOR":
          return parts.join(" or ") + " (but not both)";
        default:
          return parts.join(" ");
      }
    }

    _updateBooleanPreview() {
      const root = this.container.querySelector("#rbs-boolean-root");
      const box = this.container.querySelector("#rbs-boolean-preview .rbs-boolean-preview-text");
      if (!root || !box) return;
      let text;
      try {
        text = this._summarizeBooleanPlain(this._serializeBooleanNode(root));
      } catch (e) {
        text = "";
      }
      box.textContent = text || "(empty expression)";
    }

    _renderRuleEditorContent(rule) {
      let configHtml = "";
      switch (rule.rule_type) {
        case "BOOLEAN":
          configHtml = this._renderBooleanEditor(rule.config);
          break;
        case "INTENSITY":
          configHtml = this._renderIntensityEditor(rule.config);
          break;
        case "MARGIN":
          configHtml = this._renderMarginEditor(rule.config);
          break;
        case "CROP":
          configHtml = this._renderCropEditor(rule.config);
          break;
        case "CLEANUP":
          configHtml = this._renderCleanupEditor(rule.config);
          break;
        case "RING":
          configHtml = this._renderRingEditor(rule.config);
          break;
        case "OVERLAP":
          configHtml = this._renderOverlapEditor(rule.config);
          break;
        case "EXPAND_SUBTRACT":
          configHtml = this._renderExpandSubtractEditor(rule.config);
          break;
        case "AVOID_MARGIN":
          configHtml = this._renderAvoidMarginEditor(rule.config);
          break;
        case "LATTICE_SPHERE":
          configHtml = this._renderLatticeSphereEditor(rule.config);
          break;
        case "LATTICE_RODS":
          configHtml = this._renderLatticeRodsEditor(rule.config);
          break;
        case "EMPTY":
          configHtml = `<p class="text-sm text-gray-500">Creates an empty (zero-voxel) ROI. No input structure or parameters are required.</p>`;
          break;
      }

      const isLattice =
        rule.rule_type === "LATTICE_SPHERE" || rule.rule_type === "LATTICE_RODS";
      const headerHtml = isLattice
        ? this._renderLatticeHeaderFields(rule)
        : this._renderStandardHeaderFields(rule);

      return `
        <div class="space-y-4">
          <div class="flex justify-between items-center">
            <h4 class="font-semibold">Edit Rule: ${this._escapeHtml(rule.name || "Unnamed")}</h4>
            <button type="button" id="rbs-close-editor" class="text-gray-500 hover:text-gray-700">
              <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12"></path></svg>
            </button>
          </div>
          ${headerHtml}
          <div id="rbs-rule-config">${configHtml}</div>
          <div class="flex justify-end space-x-2">
            <button type="button" id="rbs-cancel-edit" class="px-4 py-2 border border-gray-300 rounded-md text-sm font-medium text-gray-700 hover:bg-gray-50">Cancel</button>
            <button type="button" id="rbs-save-rule" class="px-4 py-2 border border-transparent rounded-md text-sm font-medium text-white bg-primary-600 hover:bg-primary-700">Save Rule</button>
          </div>
        </div>
      `;

    }

    // ---- Rule-editor header fields ---------------------------------------
    // Standard rules keep the four classic fields (name / action / colour / type).
    _renderStandardHeaderFields(rule) {
      return `
        <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
          <div>
            <label class="block text-sm font-medium text-gray-700">Output ROI Name</label>
            <input type="text" id="rbs-rule-name" value="${this._escapeHtml(rule.name)}" class="mt-1 block w-full border border-gray-300 rounded-md focus:outline-none focus:ring-2 focus:ring-primary-500 text-sm px-3 py-2" maxlength="${this._roiNameMaxLength()}">
            <div id="rbs-aux-name-hint" class="text-xs text-gray-500 mt-1"></div>
          </div>
          <div>
            <label class="block text-sm font-medium text-gray-700">Output Action</label>
            <select id="rbs-rule-output-action" class="mt-1 block w-full border border-gray-300 rounded-md focus:outline-none focus:ring-2 focus:ring-primary-500 text-sm px-3 py-2">
              <option value="CREATE_NEW" ${rule.output_action === "CREATE_NEW" ? "selected" : ""}>Create new ROI</option>
              <option value="REPLACE_EXISTING" ${rule.output_action === "REPLACE_EXISTING" ? "selected" : ""}>Replace existing ROI</option>
              <option value="INTERMEDIATE" ${rule.output_action === "INTERMEDIATE" ? "selected" : ""}>Intermediate (not exported)</option>
            </select>
          </div>
          <div>
            <label class="block text-sm font-medium text-gray-700">Color (RGB hex)</label>
            <input type="color" id="rbs-rule-color" value="${this._escapeHtml(rule.output_color)}" class="mt-1 block w-full border border-gray-300 rounded-md focus:outline-none focus:ring-2 focus:ring-primary-500 text-sm px-3 py-2 h-10">
          </div>
          <div>
            <label class="block text-sm font-medium text-gray-700">ROI Type</label>
            <select id="rbs-rule-roi-type" class="mt-1 block w-full border border-gray-300 rounded-md focus:outline-none focus:ring-2 focus:ring-primary-500 text-sm px-3 py-2">
              ${ROI_TYPES.map((t) => `<option value="${t}" ${rule.output_roi_type === t ? "selected" : ""}>${t}</option>`).join("")}
            </select>
          </div>
        </div>
      `;
    }

    // Lattice rules: one name + one base colour. The Output Action and ROI Type
    // pickers are dropped (fixed to Create-new / PTV); the derived ROIs are
    // coloured triadically from the base colour (previewed below the picker).
    _renderLatticeHeaderFields(rule) {
      return `
        <div class="space-y-4">
          <div>
            <label class="block text-sm font-medium text-gray-700">Lattice name</label>
            <input type="text" id="rbs-rule-name" value="${this._escapeHtml(rule.name)}" class="mt-1 block w-full border border-gray-300 rounded-md focus:outline-none focus:ring-2 focus:ring-primary-500 text-sm px-3 py-2" maxlength="${this._roiNameMaxLength()}">
            <div id="rbs-aux-name-hint" class="text-xs text-gray-600 mt-1 font-medium"></div>
          </div>
          <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <label class="block text-sm font-medium text-gray-700">Base colour</label>
              <input type="color" id="rbs-rule-color" value="${this._escapeHtml(rule.output_color)}" class="mt-1 block w-full border border-gray-300 rounded-md focus:outline-none focus:ring-2 focus:ring-primary-500 text-sm px-3 py-2 h-10">
              <p class="text-xs text-gray-500 mt-1">Pick one colour. The ROIs the rule creates are coloured from a triadic set derived from it.</p>
            </div>
            <div>
              <label class="block text-sm font-medium text-gray-700">Derived colours</label>
              <div id="rbs-lattice-swatches" class="mt-1 flex flex-wrap items-center gap-3"></div>
            </div>
          </div>
        </div>
      `;
    }

    // The triadic swatches for the lattice header (live-updated from the base
    // colour). Mirrors sfert.lattice_aux_color exactly.
    _latticeSwatchesHtml(ruleType, baseHex) {
      const tri = this._triadicRgb(baseHex);
      const items = ruleType === "LATTICE_SPHERE"
        ? [["All spheres", tri[0]], ["High", tri[1]], ["Low", tri[2]]]
        : [["Rods", tri[0]], ["Inverse", tri[1]]];
      return items.map(([label, hex]) => `
        <span class="inline-flex items-center gap-1.5">
          <span class="w-4 h-4 rounded border border-gray-300" style="background:${hex}"></span>
          <span class="text-xs text-gray-600">${label} <code class="text-gray-400">${hex}</code></span>
        </span>`).join("");
    }

    _updateLatticeSwatches() {
      const box = this.container.querySelector("#rbs-lattice-swatches");
      if (!box) return;
      const rule = this.state.rules.find((r) => r.tempId === this.editingRuleId);
      if (!rule) return;
      const colorInput = this.container.querySelector("#rbs-rule-color");
      const base = (colorInput && colorInput.value) || rule.output_color || "#FFFF00";
      box.innerHTML = this._latticeSwatchesHtml(rule.rule_type, base);
    }

    // ---- Triadic colour helpers (mirror sfert._rgb_to_hsl/_hsl_to_rgb) ----
    _hexToRgb(hex) {
      hex = String(hex || "").replace("#", "");
      if (hex.length === 3) hex = hex.split("").map((c) => c + c).join("");
      const n = parseInt(hex, 16);
      if (Number.isNaN(n)) return [255, 255, 0];
      return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
    }
    _rgbToHex(rgb) {
      return "#" + rgb
        .map((v) => Math.max(0, Math.min(255, Math.round(v))).toString(16).padStart(2, "0"))
        .join("");
    }
    _rgbToHsl(r, g, b) {
      r /= 255; g /= 255; b /= 255;
      const mx = Math.max(r, g, b), mn = Math.min(r, g, b);
      const l = (mx + mn) / 2;
      let h = 0, s = 0;
      if (mx !== mn) {
        const d = mx - mn;
        s = l > 0.5 ? d / (2 - mx - mn) : d / (mx + mn);
        if (mx === r) h = (g - b) / d + (g < b ? 6 : 0);
        else if (mx === g) h = (b - r) / d + 2;
        else h = (r - g) / d + 4;
        h *= 60;
      }
      return [h, s, l];
    }
    _hslToRgb(h, s, l) {
      h = (((h % 360) + 360) % 360) / 360;
      if (s === 0) { const v = Math.round(l * 255); return [v, v, v]; }
      const f = (p, q, t) => {
        if (t < 0) t += 1;
        if (t > 1) t -= 1;
        if (t < 1 / 6) return p + (q - p) * 6 * t;
        if (t < 1 / 2) return q;
        if (t < 2 / 3) return p + (q - p) * (2 / 3 - t) * 6;
        return p;
      };
      const q = l < 0.5 ? l * (1 + s) : l + s - l * s;
      const p = 2 * l - q;
      return [f(p, q, h + 1 / 3) * 255, f(p, q, h) * 255, f(p, q, h - 1 / 3) * 255];
    }
    _rotateHue(hex, deg) {
      const [r, g, b] = this._hexToRgb(hex);
      const [h, s, l] = this._rgbToHsl(r, g, b);
      return this._rgbToHex(this._hslToRgb(h + deg, s, l));
    }
    _triadicRgb(hex) {
      return [String(hex).toLowerCase(), this._rotateHue(hex, 120), this._rotateHue(hex, 240)];
    }

    _attachRuleEditorEvents(rule) {
      this.container.querySelector("#rbs-close-editor").addEventListener("click", () => this._hideEditor());
      this.container.querySelector("#rbs-cancel-edit").addEventListener("click", () => this._hideEditor());
      this.container.querySelector("#rbs-save-rule").addEventListener("click", () => this._saveCurrentRule());
      this._attachConfigEventListeners(rule.rule_type);
      // Live auxiliary-ROI name hint (Lattice rules) under the name field.
      const nameInput = this.container.querySelector("#rbs-rule-name");
      if (nameInput) {
        nameInput.addEventListener("input", () => this._updateAuxNameHint());
        this._updateAuxNameHint();
      }
    }

    _hideEditor() {
      this._setEditing(null);
    }

    _saveCurrentRule() {
      const rule = this.state.rules.find((r) => r.tempId === this.editingRuleId);
      if (!rule) return;

      const newName = this.container.querySelector("#rbs-rule-name").value.trim();
      if (!newName) {
        alert("Output ROI name is required");
        return;
      }
      const maxLen = this._roiNameMaxLength();
      if (newName.length > maxLen) {
        alert(
          `Output ROI name '${newName}' is too long (${newName.length} characters); the maximum is ${maxLen} characters.`
        );
        return;
      }

      const duplicate = this.state.rules.find((r) => r.tempId !== this.editingRuleId && r.name === newName);
      if (duplicate) {
        alert(`Output ROI name '${newName}' is already used by another rule. Names must be unique.`);
        return;
      }

      rule.name = newName;
      rule.output_color = this.container.querySelector("#rbs-rule-color").value;
      const isLattice =
        rule.rule_type === "LATTICE_SPHERE" || rule.rule_type === "LATTICE_RODS";
      if (isLattice) {
        // Lattice rules are fixed: always create new PTV ROIs (the Output Action
        // and ROI Type pickers are hidden in the editor).
        rule.output_action = "CREATE_NEW";
        rule.output_roi_type = "PTV";
      } else {
        rule.output_action = this.container.querySelector("#rbs-rule-output-action").value;
        rule.output_roi_type = this.container.querySelector("#rbs-rule-roi-type").value;
      }

      this._collectConfigFromEditor(rule);

      this._hideEditor();
    }

    _renderBooleanEditor(config) {
      return `
        <div class="space-y-2">
          <label class="block text-sm font-medium text-gray-700">Boolean Expression</label>
          <div id="rbs-boolean-root" class="rbs-boolean-node border border-gray-200 rounded-md p-3 bg-white" data-node-type="operation" data-operation="${config.operation || 'UNION'}">
            <div class="flex items-center space-x-2 mb-2">
              <span class="text-sm text-gray-600">Operation</span>
              ${this._renderOperationSelect(config.operation || "UNION", "rbs-boolean-op")}
            </div>
            ${this._renderBooleanNodeChildren(config, true)}
          </div>
          <div id="rbs-boolean-preview" class="rbs-boolean-preview mt-1 rounded-md bg-gray-50 border border-gray-200 px-3 py-2">
            <div class="text-xs uppercase tracking-wide text-gray-500 mb-1">Result</div>
            <div class="rbs-boolean-preview-text text-sm text-gray-800" role="status" aria-live="polite">(no structures yet)</div>
          </div>
        </div>
      `;
    }

    _renderBooleanNodeChildren(config, isRoot = false) {
      const hasOperands = config.operands && config.operands.length > 0;
      const childrenHtml = hasOperands
        ? config.operands.map((op, idx) => this._renderBooleanOperand(op, idx)).join("")
        : `<div class="text-sm text-gray-500 italic p-2 rbs-boolean-empty-msg">No operands. Add structures or groups below.</div>`;
      return `
        <div class="rbs-boolean-children ${isRoot ? '' : 'pl-4 border-l-2 border-gray-200'} space-y-2">
          ${childrenHtml}
        </div>
        <div class="rbs-boolean-add-controls mt-2 flex flex-wrap gap-2">
          <button type="button" class="rbs-add-operand inline-flex items-center px-2 py-1 border border-transparent text-xs font-medium rounded text-primary-700 bg-primary-100 hover:bg-primary-200">
            + Add structure
          </button>
          <button type="button" class="rbs-add-group inline-flex items-center px-2 py-1 border border-transparent text-xs font-medium rounded text-blue-700 bg-blue-100 hover:bg-blue-200">
            + Add group
          </button>
        </div>
      `;
    }

    _renderBooleanOperand(operand, index) {
      const isGroup = !!operand.operation;
      const header = isGroup
        ? `<span class="text-xs font-semibold text-gray-600">Group</span>`
        : `<span class="text-xs font-semibold text-gray-600">Structure</span>`;

      const content = isGroup
        ? `
          <div class="flex items-center space-x-2 mb-1">
            ${this._renderOperationSelect(operand.operation || "UNION", "rbs-boolean-op")}
            <button type="button" class="rbs-remove-operand text-xs text-red-600 hover:text-red-800">Remove group</button>
          </div>
          ${this._renderBooleanNodeChildren(operand, false)}
        `
        : `
          <div class="flex items-center space-x-2">
            ${this._renderStructureSelect("rbs-boolean-operand-" + index, operand.name || "", false, "rbs-boolean-roi")}
            <button type="button" class="rbs-convert-to-group text-xs text-primary-600 hover:text-primary-800">Group</button>
            <button type="button" class="rbs-remove-operand text-xs text-red-600 hover:text-red-800">Remove</button>
          </div>
        `;

      return `
        <div class="rbs-boolean-operand bg-white border rounded-md p-2 ${isGroup ? 'border-blue-200 bg-blue-50' : 'border-gray-200'}" data-index="${index}" data-operation="${operand.operation || ''}">
          <div class="flex justify-between items-center mb-1">
            ${header}
          </div>
          ${content}
        </div>
      `;
    }

    _renderOperationSelect(selectedValue, className) {
      return `
        <select class="${className} border border-gray-300 rounded-md focus:outline-none focus:ring-2 focus:ring-primary-500 text-sm px-3 py-2">
          ${Object.entries(BOOLEAN_OPERATIONS).map(([key, label]) => `<option value="${key}" ${key === selectedValue ? "selected" : ""}>${label}</option>`).join("")}
        </select>
      `;
    }

    _renderIntensityEditor(config) {
      const rangesHtml = config.ranges
        .map(
          (r, idx) => `
          <div class="flex items-center space-x-2 rbs-intensity-range">
            <input type="number" step="any" class="rbs-range-min border border-gray-300 rounded-md focus:outline-none focus:ring-2 focus:ring-primary-500 text-sm px-3 py-2 w-32" value="${r.min}" placeholder="Min">
            <span>to</span>
            <input type="number" step="any" class="rbs-range-max border border-gray-300 rounded-md focus:outline-none focus:ring-2 focus:ring-primary-500 text-sm px-3 py-2 w-32" value="${r.max}" placeholder="Max">
            <button type="button" class="rbs-remove-range text-red-600 hover:text-red-800" title="Remove range">×</button>
          </div>
        `
        )
        .join("");

      return `
        <div class="space-y-4">
          <div>
            <label class="block text-sm font-medium text-gray-700">Seed Region</label>
            <select id="rbs-intensity-seed-type" class="mt-1 block w-full border border-gray-300 rounded-md focus:outline-none focus:ring-2 focus:ring-primary-500 text-sm px-3 py-2">
              <option value="IMAGE" ${config.seed_type === "IMAGE" ? "selected" : ""}>Full image</option>
              <option value="STRUCTURE" ${config.seed_type === "STRUCTURE" ? "selected" : ""}>Structure</option>
              <option value="BOUNDARY" ${config.seed_type === "BOUNDARY" ? "selected" : ""}>Boundary structure</option>
            </select>
          </div>
          <div id="rbs-intensity-seed-selector" class="${config.seed_type === "IMAGE" ? "hidden" : ""}">
            <label class="block text-sm font-medium text-gray-700">Structure</label>
            ${this._renderStructureSelect("rbs-intensity-seed-roi", config.seed_roi)}
          </div>
          <div>
            <label class="block text-sm font-medium text-gray-700">Boundary (optional)</label>
            ${this._renderStructureSelect("rbs-intensity-boundary-roi", config.boundary_roi, true)}
          </div>
          <div>
            <label class="block text-sm font-medium text-gray-700">Intensity Ranges</label>
            <div id="rbs-intensity-ranges" class="space-y-2 mt-1">${rangesHtml}</div>
            <button type="button" id="rbs-add-range" class="mt-2 text-sm text-primary-600 hover:text-primary-800">+ Add range</button>
          </div>
        </div>
      `;
    }

    _renderMarginEditor(config) {
      const dirs = [
        ["l", "Left"], ["r", "Right"], ["a", "Anterior"],
        ["p", "Posterior"], ["h", "Superior (Head)"], ["f", "Inferior (Feet)"],
      ];
      const inputs = dirs.map(
        ([k, label]) => `
          <div>
            <label class="block text-sm font-medium text-gray-700">${label} (mm)</label>
            <input type="number" step="any" id="rbs-margin-${k}" value="${config[`margin_${k}_mm`] ?? 0}" class="mt-1 block w-full border border-gray-300 rounded-md focus:outline-none focus:ring-2 focus:ring-primary-500 text-sm px-3 py-2">
          </div>`
      ).join("");
      return `
        <div class="space-y-4">
          <div>
            <label class="block text-sm font-medium text-gray-700">Source Structure</label>
            ${this._renderStructureSelect("rbs-margin-source", config.source)}
          </div>
          <div class="rounded-md bg-amber-50 border border-amber-200 px-3 py-2 text-xs text-amber-800 leading-relaxed">
            Set a margin in millimetres for each direction. A <b>positive</b> value
            expands (grows) the structure toward that side; a <b>negative</b> value
            contracts (shrinks) it. Leave at 0 to leave that side unchanged.
          </div>
          <div class="grid grid-cols-2 gap-3">${inputs}</div>
        </div>
      `;
    }

    // Summary fragment for the non-zero directions of a six-directional
    // config, e.g. "L 5mm, R 3mm". Returns null when no direction is set.
    _summarizeDirectionalValues(cfg, prefix) {
      const labels = { l: "L", r: "R", a: "A", p: "P", h: "S", f: "I" };
      const dirs = ["l", "r", "a", "p", "h", "f"].filter((k) => cfg[`${prefix}_${k}_mm`]);
      if (!dirs.length) return null;
      return dirs.map((k) => `${labels[k]} ${cfg[`${prefix}_${k}_mm`]}mm`).join(", ");
    }

    _summarizeDirectional(cfg, prefix, prefixLabel) {
      const d = this._summarizeDirectionalValues(cfg, prefix);
      return d ? `${prefixLabel}: ${d}` : `${prefixLabel} (no thickness set)`;
    }

    // Six per-direction number inputs, ids `${idPrefix}-${k}`.
    _directionalInputGrid(idPrefix, prefix, cfg, allowNegative = false) {
      const dirs = [
        ["l", "Left"], ["r", "Right"], ["a", "Anterior"],
        ["p", "Posterior"], ["h", "Superior (Head)"], ["f", "Inferior (Feet)"],
      ];
      const inputs = dirs.map(
        ([k, label]) => `
          <div>
            <label class="block text-sm font-medium text-gray-700">${label} (mm)</label>
            <input type="number" step="any" ${allowNegative ? "" : 'min="0"'} id="${idPrefix}-${k}" value="${cfg[`${prefix}_${k}_mm`] ?? 0}"
                   class="mt-1 block w-full border border-gray-300 rounded-md focus:outline-none focus:ring-2 focus:ring-primary-500 text-sm px-3 py-2">
          </div>`
      ).join("");
      return `<div class="grid grid-cols-2 gap-3">${inputs}</div>`;
    }

    _directionalHelpBox(expandWord) {
      return `
        <div class="rounded-md bg-amber-50 border border-amber-200 px-3 py-2 text-xs text-amber-800 leading-relaxed">
          Set a distance in millimetres for each direction. A value expands
          (${expandWord}) the structure toward that side; leave at <b>0</b> to
          leave that side unchanged. Set the same value in all six directions
          for a uniform margin.
        </div>`;
    }

    _renderRingEditor(config) {
      return `
        <div class="space-y-4">
          <div>
            <label class="block text-sm font-medium text-gray-700">Source Structure</label>
            ${this._renderStructureSelect("rbs-ring-source", config.source)}
          </div>
          ${this._directionalHelpBox("thicken")}
          <div class="rounded-md border border-gray-200 px-3 py-2 text-xs text-gray-600">
            The source structure itself is removed — the result is a shell of the
            given thickness around it.
          </div>
          ${this._directionalInputGrid("rbs-ring", "thickness", config)}
        </div>
      `;
    }

    _renderOverlapEditor(config) {
      const othersHtml = (config.others || [])
        .map(
          (name, idx) => `
          <div class="flex items-center space-x-2 rbs-overlap-other">
            ${this._renderStructureSelect("rbs-overlap-other-" + idx, name, true, "rbs-overlap-other-select")}
            <button type="button" class="rbs-remove-overlap text-red-600 hover:text-red-800" title="Remove structure">×</button>
          </div>
        `)
        .join("");

      return `
        <div class="space-y-4">
          <div>
            <label class="block text-sm font-medium text-gray-700">Source Structure</label>
            ${this._renderStructureSelect("rbs-overlap-source", config.source)}
          </div>
          <div>
            <label class="block text-sm font-medium text-gray-700">Overlapping Structures</label>
            <div id="rbs-overlap-others" class="space-y-2 mt-1">${othersHtml}</div>
            <button type="button" id="rbs-add-overlap-other" class="mt-2 text-sm text-primary-600 hover:text-primary-800">+ Add structure</button>
          </div>
        </div>
      `;
    }

    _renderExpandSubtractEditor(config) {
      const othersHtml = (config.others || []).map(
        (b, idx) => `
          <div class="flex items-center space-x-2 rbs-es-other">
            ${this._renderStructureSelect("rbs-es-other-" + idx, b, true, "rbs-es-other-select")}
            <button type="button" class="rbs-remove-es-other text-red-600 hover:text-red-800" title="Remove structure">×</button>
          </div>
        `
      ).join("");
      return `
        <div class="space-y-4">
          <div>
            <label class="block text-sm font-medium text-gray-700">Source Structure (expanded, then kept)</label>
            ${this._renderStructureSelect("rbs-es-source", config.source)}
          </div>
          <div class="rounded-md bg-amber-50 border border-amber-200 px-3 py-2 text-xs text-amber-800 leading-relaxed">
            The source is first <b>expanded (or contracted)</b> by the
            per-direction distances below, then each <b>other</b> structure is
            <b>subtracted</b> from it — result&nbsp;=&nbsp;expanded
            source&nbsp;−&nbsp;(others). A <b>positive</b> distance expands the
            source toward that side; a <b>negative</b> distance contracts it; 0
            leaves that side unchanged. (To keep the source and instead cut a
            margin <i>around</i> the other structures, use “Subtract a
            Structure after Expanding Others”.)
          </div>
          <div>
            <label class="block text-sm font-medium text-gray-700">Distances (expand / contract the source)</label>
            ${this._directionalInputGrid("rbs-es", "distance", config, true)}
          </div>
          <div>
            <label class="block text-sm font-medium text-gray-700">Others (subtracted from the expanded source)</label>
            <div id="rbs-es-others" class="space-y-2 mt-1">${othersHtml}</div>
            <button type="button" id="rbs-add-es-other" class="mt-2 text-sm text-primary-600 hover:text-primary-800">+ Add other structure</button>
          </div>
        </div>
      `;
    }

    _renderAvoidMarginEditor(config) {
      return `
        <div class="space-y-4">
          <div>
            <label class="block text-sm font-medium text-gray-700">Structure to Keep</label>
            ${this._renderStructureSelect("rbs-am-source", config.source)}
          </div>
          <div>
            <label class="block text-sm font-medium text-gray-700">Structure to Avoid</label>
            ${this._renderStructureSelect("rbs-am-avoid", config.avoid, true)}
          </div>
          ${this._directionalHelpBox("expand")}
          ${this._directionalInputGrid("rbs-am", "margin", config)}
        </div>
      `;
    }

    // Theoretical (closed-form) close-packing fraction for a lattice pattern.
    // Mirrors sfert.theoretical_packing_ratio. Returns null when undefined.
    _latticePackingRatio(pattern, radius_mm, spacing_mm, L = 1.0) {
      const p = (pattern || "HCP").toUpperCase();
      const r = parseFloat(radius_mm), s = parseFloat(spacing_mm), Lf = parseFloat(L) || 1.0;
      if (!(s > 0) || !(r > 0) || !(Lf > 0)) return null;
      const q = Math.pow(r / s, 3) / (Lf * Lf);
      if (p === "HCP") return (8.0 / (3.0 * Math.sqrt(2.0))) * Math.PI * q;
      if (p === "SCP") return (4.0 / 3.0) * Math.PI * q;
      if (p === "AC") return (2.0 / 3.0) * Math.PI * q;
      return null;
    }

    // Read-only hint of the ROIs a Lattice rule will create from its name, so
    // the user can see exactly which independent ROIs appear (e.g. "Lattice"
    // -> Lattice (all), Lattice_High, Lattice_Low, ...).
    _auxNameHint(rule) {
      if (!rule) return "";
      const cfg = rule.config || {};
      const base = (rule.name || "").trim();
      if (!base) return "";
      let items = null;
      if (rule.rule_type === "LATTICE_SPHERE") {
        items = [`${base} (all spheres)`];
        if (cfg.optimize_high_spheres !== false) items.push(`${base}_High`, `${base}_Low`);
        const r = parseFloat(cfg.radius_mm), s = parseFloat(cfg.spacing_mm);
        if (r > 0 && s > 2 * r + 1e-9) items.push(`${base}_Voids`);
      } else if (rule.rule_type === "LATTICE_RODS") {
        items = [`${base} (rods)`];
        if (cfg.create_inverse) items.push(`${base}_Inverse`);
      }
      if (!items) return "";
      return `Creates ${items.length} independent ROI${items.length > 1 ? "s" : ""}: ` + items.join(", ");
    }

    _renderLatticeSphereEditor(config) {
      const cfg = Object.assign({}, this._defaultConfig("LATTICE_SPHERE"), config || {});
      const num = "mt-1 block w-full border border-gray-300 rounded-md focus:outline-none focus:ring-2 focus:ring-primary-500 text-sm px-3 py-2";
      const label = "block text-sm font-medium text-gray-700";
      const help = (t) => `<p class="text-xs text-gray-500 mt-1 leading-relaxed">${t}</p>`;
      const patterns = [
        ["HCP", "Hexagonal close-packed (default)"],
        ["SCP", "Simple cubic"],
        ["AC", "Alternating cubic (FCC)"],
      ];
      const optOpen = cfg.optimize_high_spheres ? "" : "hidden";
      return `
        <div class="space-y-4">
          <div>
            <label class="${label}">Source structure (PTV)</label>
            ${this._renderStructureSelect("rbs-ls-source", cfg.source)}
            ${help("The ROI to fill with the sphere lattice. This should be the planning target (PTV).")}
          </div>
          <div class="grid grid-cols-1 md:grid-cols-3 gap-4">
            <div>
              <label class="${label}">Pattern</label>
              <select id="rbs-ls-pattern" class="${num}">
                ${patterns.map(([v, l]) => `<option value="${v}" ${cfg.pattern === v ? "selected" : ""}>${l}</option>`).join("")}
              </select>
              ${help("How the spheres are stacked. HCP = hexagonal close packing (densest, the default). SCP = simple cubic. AC = alternating cubic (FCC).")}
            </div>
            <div>
              <label class="${label}">Sphere radius (mm)</label>
              <input type="number" step="0.5" min="1" id="rbs-ls-radius" value="${cfg.radius_mm}" class="${num}">
              ${help("The radius of every sphere in the lattice.")}
            </div>
            <div>
              <label class="${label}">Lattice spacing (mm)</label>
              <input type="number" step="0.5" min="1" id="rbs-ls-spacing" value="${cfg.spacing_mm}" class="${num}">
              ${help("Centre-to-centre distance between neighbouring spheres. Must be at least 2× the radius, or the spheres overlap. spacing = 2× radius → the spheres just touch (no gaps). A larger spacing leaves gaps (voids) between the spheres.")}
            </div>
          </div>
          <div id="rbs-ls-packing" class="rounded-md bg-blue-50 border border-blue-200 px-3 py-2 text-xs text-blue-800 leading-relaxed"></div>
          <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <label class="${label}">Full-sphere threshold (%)</label>
              <input type="number" step="1" min="0" max="100" id="rbs-ls-full-pct" value="${cfg.full_sphere_pct}" class="${num}">
              ${help("A sphere is kept only if at least this fraction of its volume lies inside the source. 100 = keep only fully-inside spheres (the lattice is trimmed to the structure's shape). Lower it to also keep spheres that are partly inside — more of the structure is filled, but the edge spheres clip the boundary.")}
            </div>
            <div class="flex items-center space-x-2 pt-6 text-sm text-gray-600">
              <svg class="w-4 h-4 text-blue-500" fill="currentColor" viewBox="0 0 20 20"><path fill-rule="evenodd" d="M18 10a8 8 0 11-16 0 8 8 0 0116 0zm-7-4a1 1 0 11-2 0 1 1 0 012 0zM9 9a1 1 0 000 2v3a1 1 0 001 1h1a1 1 0 100-2v-3a1 1 0 00-1-1H9z" clip-rule="evenodd"></path></svg>
              Void (valley) spheres are created automatically when the spacing leaves gaps (spacing &gt; 2× radius).
            </div>
          </div>
          <details class="border border-gray-200 rounded-md p-3">
            <summary class="text-sm font-medium text-gray-800 cursor-pointer">Advanced placement (shifts, lateral factor)</summary>
            <div class="mt-3 grid grid-cols-1 md:grid-cols-3 gap-4">
              <div>
                <label class="${label}">X shift (mm)</label>
                <input type="number" step="0.5" id="rbs-ls-x-shift" value="${cfg.x_shift_mm}" class="${num}">
                ${help("Offsets the whole lattice along X (mm). 0 = centred on the structure's centroid. Fine-tune where the lattice sits.")}
              </div>
              <div>
                <label class="${label}">Y shift (mm)</label>
                <input type="number" step="0.5" id="rbs-ls-y-shift" value="${cfg.y_shift_mm}" class="${num}">
                ${help("Offsets the whole lattice along Y (mm). 0 = centred on the structure's centroid.")}
              </div>
              <div>
                <label class="${label}">Lateral spacing factor (X/Y)</label>
                <input type="number" step="0.05" min="0.1" id="rbs-ls-lateral" value="${cfg.lateral_spacing_factor}" class="${num}">
                ${help("Scales the in-plane (X/Y) lattice pitch relative to the slice (Z) pitch. 1.0 = normal. &gt;1 spreads the spheres apart in-plane, &lt;1 packs them tighter. Rarely needs changing.")}
              </div>
            </div>
          </details>
          <div class="border border-gray-200 rounded-md p-3">
            <div class="flex items-start space-x-2">
              <input type="checkbox" id="rbs-ls-optimize" ${cfg.optimize_high_spheres ? "checked" : ""} class="mt-0.5 rounded border-gray-300">
              <div>
                <label for="rbs-ls-optimize" class="text-sm font-medium text-gray-800">Optimize high-sphere placement</label>
                ${help("Splits the lattice into a <b>High</b> and a <b>Low</b> ROI. <b>Which spheres are High</b> is a fixed maximum-density pattern — no two neighbouring spheres are both High (about 1 in 4 for HCP/FCC, 1 in 2 for simple cubic). <b>Where the lattice sits</b> is then optimised: the whole lattice is slid within one lattice spacing, and the offset that places the High spheres <i>deepest inside the organ</i> (farthest from its boundary) is kept. It starts from the centred position, so the result is never worse than simply centring the lattice. When on, a <b>High</b> and a <b>Low</b> ROI are created.")}
              </div>
            </div>
            <details id="rbs-ls-optimizer-details" class="mt-3 ${optOpen}">
              <summary class="text-sm text-gray-700 cursor-pointer">Optimizer settings (advanced)</summary>
              <div class="mt-3 grid grid-cols-2 md:grid-cols-3 gap-4">
                <div>
                  <label class="${label}">Optimizer seed</label>
                  <input type="number" step="1" min="0" id="rbs-ls-opt-seed" value="${cfg.optimize_seed}" class="${num}">
                  ${help("Random seed for the shift search. The same seed always gives the same result.")}
                </div>
                <div>
                  <label class="${label}">Coarse search trials</label>
                  <input type="number" step="1" min="0" id="rbs-ls-opt-coarse" value="${cfg.optimize_coarse}" class="${num}">
                  ${help("How many random lattice shifts to try in the initial (coarse) search.")}
                </div>
                <div>
                  <label class="${label}">Fine refinement steps</label>
                  <input type="number" step="1" min="0" id="rbs-ls-opt-fine" value="${cfg.optimize_fine}" class="${num}">
                  ${help("How many local refinement steps to run around the best shift found.")}
                </div>
              </div>
            </details>
          </div>
        </div>
      `;
    }

    _renderLatticeRodsEditor(config) {
      const cfg = Object.assign({}, this._defaultConfig("LATTICE_RODS"), config || {});
      const num = "mt-1 block w-full border border-gray-300 rounded-md focus:outline-none focus:ring-2 focus:ring-primary-500 text-sm px-3 py-2";
      const label = "block text-sm font-medium text-gray-700";
      const help = (t) => `<p class="text-xs text-gray-500 mt-1 leading-relaxed">${t}</p>`;
      const opt = (v) => (v === null || v === undefined || v === "") ? "" : v;
      return `
        <div class="space-y-4">
          <div>
            <label class="${label}">Source structure (PTV)</label>
            ${this._renderStructureSelect("rbs-lr-source", cfg.source)}
            ${help("The ROI to fill with the rod grid. This should be the planning target (PTV).")}
          </div>
          <div class="grid grid-cols-1 md:grid-cols-3 gap-4">
            <div>
              <label class="${label}">Rod radius (mm)</label>
              <input type="number" step="0.5" min="1" id="rbs-lr-radius" value="${cfg.radius_mm}" class="${num}">
              ${help("The radius of each cylindrical rod.")}
            </div>
            <div>
              <label class="${label}">Spacing X (mm)</label>
              <input type="number" step="0.5" min="1" id="rbs-lr-spacing-x" value="${cfg.spacing_x_mm}" class="${num}">
              ${help("Centre-to-centre distance between rods along X. Must be at least 2× the radius, or the rods overlap.")}
            </div>
            <div>
              <label class="${label}">Spacing Y (mm)</label>
              <input type="number" step="0.5" min="1" id="rbs-lr-spacing-y" value="${cfg.spacing_y_mm}" class="${num}">
              ${help("Centre-to-centre distance between rods along Y. Must be at least 2× the radius.")}
            </div>
          </div>
          <div class="grid grid-cols-1 md:grid-cols-3 gap-4">
            <div>
              <label class="${label}">Offset X (mm)</label>
              <input type="number" step="0.5" id="rbs-lr-offset-x" value="${cfg.offset_x_mm}" class="${num}">
              ${help("Shifts the whole rod grid along X (mm) from its centred position.")}
            </div>
            <div>
              <label class="${label}">Offset Y (mm)</label>
              <input type="number" step="0.5" id="rbs-lr-offset-y" value="${cfg.offset_y_mm}" class="${num}">
              ${help("Shifts the whole rod grid along Y (mm) from its centred position.")}
            </div>
            <div></div>
          </div>
          <div class="grid grid-cols-1 md:grid-cols-3 gap-4">
            <div>
              <label class="${label}">Tilt X (deg)</label>
              <input type="number" step="0.5" id="rbs-lr-tilt-x" value="${cfg.tilt_x_deg}" class="${num}">
              ${help("Tilts the rods about the X axis (degrees). 0 = rods run straight along the slice (Z) direction.")}
            </div>
            <div>
              <label class="${label}">Tilt Y (deg)</label>
              <input type="number" step="0.5" id="rbs-lr-tilt-y" value="${cfg.tilt_y_deg}" class="${num}">
              ${help("Tilts the rods about the Y axis (degrees). 0 = rods run straight along Z.")}
            </div>
            <div></div>
          </div>
          <div class="grid grid-cols-1 md:grid-cols-3 gap-4">
            <div>
              <label class="${label}">Centre X (mm, blank = auto)</label>
              <input type="number" step="0.5" id="rbs-lr-center-x" value="${opt(cfg.center_x_mm)}" class="${num}" placeholder="auto">
              ${help("X position of the grid centre (mm). Leave blank to centre on the structure.")}
            </div>
            <div>
              <label class="${label}">Centre Y (mm, blank = auto)</label>
              <input type="number" step="0.5" id="rbs-lr-center-y" value="${opt(cfg.center_y_mm)}" class="${num}" placeholder="auto">
              ${help("Y position of the grid centre (mm). Leave blank to centre on the structure.")}
            </div>
            <div>
              <label class="${label}">Z start (slice, blank = auto)</label>
              <input type="number" step="1" id="rbs-lr-z-start" value="${opt(cfg.z_start)}" class="${num}" placeholder="auto">
              ${help("First slice the rods extend to. Leave blank to span the whole structure.")}
            </div>
          </div>
          <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <label class="${label}">Z end (slice, blank = auto)</label>
              <input type="number" step="1" id="rbs-lr-z-end" value="${opt(cfg.z_end)}" class="${num}" placeholder="auto">
              ${help("Last slice the rods extend to. Leave blank to span the whole structure.")}
            </div>
            <div class="flex items-center space-x-2 pt-6">
              <input type="checkbox" id="rbs-lr-create-inverse" ${cfg.create_inverse ? "checked" : ""} class="rounded border-gray-300">
              <label for="rbs-lr-create-inverse" class="text-sm text-gray-700">Create inverse ROI (source − rods)</label>
            </div>
          </div>
          <div>
            ${help("The <b>inverse</b> is the part of the source that the rods do <b>not</b> cover (source minus rods). It is written as a separate ROI and is useful as an avoidance structure between the rods. Leave unchecked if you only need the rods.")}
          </div>
        </div>
      `;
    }

    _renderCropEditor(config) {
      const dirs = [
        ["l", "Left"], ["r", "Right"], ["a", "Anterior"],
        ["p", "Posterior"], ["h", "Superior (Head)"], ["f", "Inferior (Feet)"],
      ];
      const inputs = dirs.map(
        ([k, label]) => `
          <div>
            <label class="block text-sm font-medium text-gray-700">${label} (mm)</label>
            <input type="number" step="any" id="rbs-crop-margin-${k}" value="${config[`margin_${k}_mm`] ?? 0}" class="mt-1 block w-full border border-gray-300 rounded-md focus:outline-none focus:ring-2 focus:ring-primary-500 text-sm px-3 py-2">
          </div>`
      ).join("");
      const boundariesHtml = config.boundaries
        .map(
          (b, idx) => `
          <div class="flex items-center space-x-2 rbs-crop-boundary">
            ${this._renderStructureSelect("rbs-crop-boundary-" + idx, b, true, "rbs-crop-boundary-select")}
            <button type="button" class="rbs-remove-boundary text-red-600 hover:text-red-800" title="Remove crop-out structure">×</button>
          </div>
        `
        )
        .join("");

      return `
        <div class="space-y-4">
          <div>
            <label class="block text-sm font-medium text-gray-700">Source Structure (kept)</label>
            ${this._renderStructureSelect("rbs-crop-source", config.source)}
          </div>
          <div class="rounded-md bg-amber-50 border border-amber-200 px-3 py-2 text-xs text-amber-800 leading-relaxed">
            The <b>other</b> structures are first <b>expanded (or contracted)</b>
            by the per-direction margins below, then that union is
            <b>subtracted</b> from the source — result&nbsp;=&nbsp;source&nbsp;−&nbsp;expand(others).
            A <b>positive</b> margin grows the others (a bigger cut-out); a
            <b>negative</b> margin contracts them (a smaller cut-out); 0 leaves a
            side unchanged. (To instead grow the source and cut the others out
            of it, use “Expand a Structure and Subtract from Others”.)
          </div>
          <div>
            <label class="block text-sm font-medium text-gray-700">Others (expanded, then subtracted from the source)</label>
            <div id="rbs-crop-boundaries" class="space-y-2 mt-1">${boundariesHtml}</div>
            <button type="button" id="rbs-add-boundary" class="mt-2 text-sm text-primary-600 hover:text-primary-800">+ Add other structure</button>
          </div>
          <div>
            <label class="block text-sm font-medium text-gray-700">Margins (expand / contract the others above)</label>
            <div class="grid grid-cols-2 gap-3 mt-1">${inputs}</div>
          </div>
        </div>
      `;
    }

    _renderCleanupEditor(config) {
      const op = CLEANUP_OPERATIONS[config.operation];
      return `
        <div class="space-y-4">
          <div>
            <label class="block text-sm font-medium text-gray-700">Operation</label>
            <select id="rbs-cleanup-operation" class="mt-1 block w-full border border-gray-300 rounded-md focus:outline-none focus:ring-2 focus:ring-primary-500 text-sm px-3 py-2">
              ${Object.entries(CLEANUP_OPERATIONS)
                .map(([key, info]) => `<option value="${key}" ${config.operation === key ? "selected" : ""}>${info.label}</option>`)
                .join("")}
            </select>
          </div>
          <div>
            <label class="block text-sm font-medium text-gray-700">Source Structure</label>
            ${this._renderStructureSelect("rbs-cleanup-source", config.source)}
          </div>
          <div id="rbs-cleanup-params">
            ${this._renderCleanupParams(config)}
          </div>
        </div>
      `;
    }

    _renderCleanupParams(config) {
      const params = CLEANUP_OPERATIONS[config.operation].params;
      let html = "";
      if (params.includes("smoothing_mm")) {
        html += `
          <label class="block text-sm font-medium text-gray-700">Smoothing (mm)</label>
          <input type="number" step="any" id="rbs-cleanup-smoothing-mm" value="${config.smoothing_mm || 2.0}" class="mt-1 block w-full border border-gray-300 rounded-md focus:outline-none focus:ring-2 focus:ring-primary-500 text-sm px-3 py-2">
        `;
      }
      if (params.includes("iterations")) {
        html += `
          <label class="block text-sm font-medium text-gray-700 mt-2">Iterations</label>
          <input type="number" step="1" id="rbs-cleanup-iterations" value="${config.iterations || 1}" class="mt-1 block w-full border border-gray-300 rounded-md focus:outline-none focus:ring-2 focus:ring-primary-500 text-sm px-3 py-2">
        `;
      }
      if (params.includes("sigma_mm")) {
        html += `
          <label class="block text-sm font-medium text-gray-700">Sigma (mm)</label>
          <input type="number" step="any" id="rbs-cleanup-sigma-mm" value="${config.sigma_mm || 1.0}" class="mt-1 block w-full border border-gray-300 rounded-md focus:outline-none focus:ring-2 focus:ring-primary-500 text-sm px-3 py-2">
        `;
      }
      if (params.includes("threshold")) {
        html += `
          <label class="block text-sm font-medium text-gray-700 mt-2">Threshold</label>
          <input type="number" step="any" id="rbs-cleanup-threshold" value="${config.threshold || 0.5}" class="mt-1 block w-full border border-gray-300 rounded-md focus:outline-none focus:ring-2 focus:ring-primary-500 text-sm px-3 py-2">
        `;
      }
      if (params.includes("min_size_mm3")) {
        html += `
          <label class="block text-sm font-medium text-gray-700">Min Size (mm³)</label>
          <input type="number" step="any" id="rbs-cleanup-min-size" value="${config.min_size_mm3 || 100.0}" class="mt-1 block w-full border border-gray-300 rounded-md focus:outline-none focus:ring-2 focus:ring-primary-500 text-sm px-3 py-2">
        `;
      }
      if (params.includes("fully_connected")) {
        html += `
          <label class="flex items-center mt-2">
            <input type="checkbox" id="rbs-cleanup-fully-connected" class="rounded border-gray-300 text-primary-600 shadow-sm" ${config.fully_connected ? "checked" : ""}>
            <span class="ml-2 text-sm text-gray-700">Fully connected</span>
          </label>
        `;
      }
      if (params.includes("n")) {
        html += `
          <label class="block text-sm font-medium text-gray-700">Keep (N)</label>
          <input type="number" step="1" id="rbs-cleanup-n" value="${config.n || 1}" class="mt-1 block w-full border border-gray-300 rounded-md focus:outline-none focus:ring-2 focus:ring-primary-500 text-sm px-3 py-2">
        `;
      }
      if (params.includes("gap_size_mm")) {
        html += `
          <label class="block text-sm font-medium text-gray-700">Gap Size (mm)</label>
          <input type="number" step="any" id="rbs-cleanup-gap-size-mm" value="${config.gap_size_mm || 2.0}" class="mt-1 block w-full border border-gray-300 rounded-md focus:outline-none focus:ring-2 focus:ring-primary-500 text-sm px-3 py-2">
        `;
      }
      if (params.includes("protrusion_size_mm")) {
        html += `
          <label class="block text-sm font-medium text-gray-700">Protrusion Size (mm)</label>
          <input type="number" step="any" id="rbs-cleanup-protrusion-size-mm" value="${config.protrusion_size_mm || 2.0}" class="mt-1 block w-full border border-gray-300 rounded-md focus:outline-none focus:ring-2 focus:ring-primary-500 text-sm px-3 py-2">
        `;
      }
      return html;
    }

    _renderStructureSelect(id, value, allowEmpty = false, className = "") {
      // Free-text structure entry: an <input> with a <datalist> of suggestions.
      // Suggestions come from (a) ROIs generated by earlier rules and (b) the
      // available structures (persisted catalog / live sample). The user may
      // also type any custom name (e.g. a structure that exists only in the
      // target RTStruct).
      const currentIndex = this.state.rules.findIndex((r) => r.tempId === this.editingRuleId);
      const suggestions = [];
      if (currentIndex > 0) {
        for (let i = 0; i < currentIndex; i++) {
          const r = this.state.rules[i];
          if (r.name) {
            suggestions.push({ value: r.name, label: `${r.name} (generated)` });
          }
        }
      }
      for (const s of this.availableStructures) {
        suggestions.push({ value: s.value, label: s.label || s.value });
      }

      const datalistId = id + "-datalist";
      const optionsHtml = suggestions
        .map(
          (s) =>
            `<option value="${this._escapeHtml(s.value)}">${this._escapeHtml(s.label)}</option>`
        )
        .join("");

      const placeholder = allowEmpty
        ? "Select or type a structure name"
        : "Structure name (select or type)";

      return `
        <input type="text" id="${id}" list="${datalistId}"
          value="${this._escapeHtml(value || "")}"
          class="${className} mt-1 block w-full border border-gray-300 rounded-md focus:outline-none focus:ring-2 focus:ring-primary-500 text-sm px-3 py-2"
          placeholder="${placeholder}" autocomplete="off" spellcheck="false">
        <datalist id="${datalistId}">${optionsHtml}</datalist>
      `;
    }

    _attachRangeRemoveListeners() {
      this.container.querySelectorAll(".rbs-remove-range").forEach((btn) => {
        btn.onclick = () => btn.closest(".rbs-intensity-range").remove();
      });
    }

    _attachBoundaryRemoveListeners() {
      this.container.querySelectorAll(".rbs-remove-boundary").forEach((btn) => {
        btn.onclick = () => btn.closest(".rbs-crop-boundary").remove();
      });
    }
    _attachOverlapRemoveListeners() {
      this.container.querySelectorAll(".rbs-remove-overlap").forEach((btn) => {
        btn.onclick = () => btn.closest(".rbs-overlap-other").remove();
      });
    }
    _attachEsOtherRemoveListeners() {
      this.container.querySelectorAll(".rbs-remove-es-other").forEach((btn) => {
        btn.onclick = () => btn.closest(".rbs-es-other").remove();
      });
    }

    _collectConfigFromEditor(rule) {
      let cfg = rule.config;
      switch (rule.rule_type) {
        case "BOOLEAN": {
          const root = this.container.querySelector("#rbs-boolean-root");
          rule.config = this._serializeBooleanNode(root);
          return;
        }
        case "INTENSITY":
          cfg.seed_type = this.container.querySelector("#rbs-intensity-seed-type").value;
          cfg.seed_roi = this.container.querySelector("#rbs-intensity-seed-roi")?.value || "";
          cfg.boundary_roi = this.container.querySelector("#rbs-intensity-boundary-roi")?.value || "";
          cfg.ranges = [];
          this.container.querySelectorAll(".rbs-intensity-range").forEach((div) => {
            const min = parseFloat(div.querySelector(".rbs-range-min").value);
            const max = parseFloat(div.querySelector(".rbs-range-max").value);
            if (!isNaN(min) && !isNaN(max)) {
              cfg.ranges.push({ min, max });
            }
          });
          break;
        case "MARGIN":
          cfg.source = this.container.querySelector("#rbs-margin-source").value;
          for (const k of ["l", "r", "a", "p", "h", "f"]) {
            cfg[`margin_${k}_mm`] =
              parseFloat(this.container.querySelector(`#rbs-margin-${k}`).value) || 0;
          }
          break;
        case "CROP":
          cfg.source = this.container.querySelector("#rbs-crop-source").value;
          for (const k of ["l", "r", "a", "p", "h", "f"]) {
            cfg[`margin_${k}_mm`] =
              parseFloat(this.container.querySelector(`#rbs-crop-margin-${k}`).value) || 0;
          }
          cfg.boundaries = [];
          this.container.querySelectorAll(".rbs-crop-boundary-select").forEach((select) => {
            if (select.value) cfg.boundaries.push(select.value);
          });
          break;
        case "RING":
          cfg.source = this._getValue("#rbs-ring-source");
          for (const k of ["l", "r", "a", "p", "h", "f"]) {
            cfg[`thickness_${k}_mm`] =
              parseFloat(this._getValue(`#rbs-ring-${k}`)) || 0;
          }
          break;
        case "OVERLAP":
          cfg.source = this._getValue("#rbs-overlap-source");
          cfg.others = [];
          this.container.querySelectorAll(".rbs-overlap-other-select").forEach((select) => {
            if (select.value) cfg.others.push(select.value);
          });
          break;
        case "EXPAND_SUBTRACT":
          cfg.source = this._getValue("#rbs-es-source");
          cfg.others = [];
          this.container.querySelectorAll(".rbs-es-other-select").forEach((select) => {
            if (select.value) cfg.others.push(select.value);
          });
          for (const k of ["l", "r", "a", "p", "h", "f"]) {
            cfg[`distance_${k}_mm`] = parseFloat(this._getValue(`#rbs-es-${k}`)) || 0;
          }
          delete cfg.subtract;
          delete cfg.variant;
          delete cfg.kernel_type;
          delete cfg.distance_mm;
          delete cfg.distance_x_mm;
          delete cfg.distance_y_mm;
          delete cfg.distance_z_mm;
          break;
        case "AVOID_MARGIN":
          cfg.source = this._getValue("#rbs-am-source");
          cfg.avoid = this._getValue("#rbs-am-avoid");
          for (const k of ["l", "r", "a", "p", "h", "f"]) {
            cfg[`margin_${k}_mm`] = parseFloat(this._getValue(`#rbs-am-${k}`)) || 0;
          }
          delete cfg.variant;
          delete cfg.kernel_type;
          delete cfg.margin_mm;
          delete cfg.margin_x_mm;
          delete cfg.margin_y_mm;
          delete cfg.margin_z_mm;
          break;
        case "CLEANUP":
          cfg.operation = this.container.querySelector("#rbs-cleanup-operation").value;
          cfg.source = this.container.querySelector("#rbs-cleanup-source").value;
          cfg.smoothing_mm = parseFloat(this._getValue("#rbs-cleanup-smoothing-mm")) || null;
          cfg.iterations = parseInt(this._getValue("#rbs-cleanup-iterations")) || null;
          cfg.min_size_mm3 = parseFloat(this._getValue("#rbs-cleanup-min-size")) || null;
          cfg.sigma_mm = parseFloat(this._getValue("#rbs-cleanup-sigma-mm")) || null;
          cfg.threshold = parseFloat(this._getValue("#rbs-cleanup-threshold")) || null;
          const fullyConnected = this.container.querySelector("#rbs-cleanup-fully-connected");
          cfg.fully_connected = fullyConnected ? fullyConnected.checked : null;
          cfg.n = parseInt(this._getValue("#rbs-cleanup-n")) || null;
          cfg.gap_size_mm = parseFloat(this._getValue("#rbs-cleanup-gap-size-mm")) || null;
          cfg.protrusion_size_mm = parseFloat(this._getValue("#rbs-cleanup-protrusion-size-mm")) || null;
          break;
        case "LATTICE_SPHERE": {
          cfg.source = this._getValue("#rbs-ls-source");
          cfg.pattern = this._getValue("#rbs-ls-pattern") || "HCP";
          cfg.radius_mm = parseFloat(this._getValue("#rbs-ls-radius")) || 0;
          cfg.spacing_mm = parseFloat(this._getValue("#rbs-ls-spacing")) || 0;
          cfg.x_shift_mm = parseFloat(this._getValue("#rbs-ls-x-shift")) || 0;
          cfg.y_shift_mm = parseFloat(this._getValue("#rbs-ls-y-shift")) || 0;
          cfg.lateral_spacing_factor = parseFloat(this._getValue("#rbs-ls-lateral")) || 1.0;
          cfg.full_sphere_pct = parseFloat(this._getValue("#rbs-ls-full-pct")) || 0;
          // Void (valley) spheres are always attempted (no UI toggle).
          cfg.create_voids = true;
          const opt = this.container.querySelector("#rbs-ls-optimize");
          cfg.optimize_high_spheres = opt ? opt.checked : true;
          cfg.optimize_seed = parseInt(this._getValue("#rbs-ls-opt-seed")) || 0;
          cfg.optimize_coarse = parseInt(this._getValue("#rbs-ls-opt-coarse")) || 0;
          cfg.optimize_fine = parseInt(this._getValue("#rbs-ls-opt-fine")) || 0;
          break;
        }
        case "LATTICE_RODS": {
          const numOrNull = (sel) => {
            const v = this._getValue(sel).trim();
            return v === "" ? null : (parseFloat(v) || null);
          };
          cfg.source = this._getValue("#rbs-lr-source");
          cfg.radius_mm = parseFloat(this._getValue("#rbs-lr-radius")) || 0;
          cfg.spacing_x_mm = parseFloat(this._getValue("#rbs-lr-spacing-x")) || 0;
          cfg.spacing_y_mm = parseFloat(this._getValue("#rbs-lr-spacing-y")) || 0;
          cfg.offset_x_mm = parseFloat(this._getValue("#rbs-lr-offset-x")) || 0;
          cfg.offset_y_mm = parseFloat(this._getValue("#rbs-lr-offset-y")) || 0;
          cfg.tilt_x_deg = parseFloat(this._getValue("#rbs-lr-tilt-x")) || 0;
          cfg.tilt_y_deg = parseFloat(this._getValue("#rbs-lr-tilt-y")) || 0;
          cfg.center_x_mm = numOrNull("#rbs-lr-center-x");
          cfg.center_y_mm = numOrNull("#rbs-lr-center-y");
          cfg.z_start = numOrNull("#rbs-lr-z-start");
          cfg.z_end = numOrNull("#rbs-lr-z-end");
          const inv = this.container.querySelector("#rbs-lr-create-inverse");
          cfg.create_inverse = inv ? inv.checked : false;
          break;
        }
      }
    }

    _getValue(selector) {
      const el = this.container.querySelector(selector);
      return el ? el.value : "";
    }

    _attachConfigEventListeners(ruleType) {
      if (ruleType === "BOOLEAN") {
        this._attachBooleanEditorListeners(this.container.querySelector("#rbs-boolean-root"));
      }
      if (ruleType === "INTENSITY") {
        this.container.querySelector("#rbs-add-range").addEventListener("click", () => {
          const rangesDiv = this.container.querySelector("#rbs-intensity-ranges");
          const div = document.createElement("div");
          div.className = "flex items-center space-x-2 rbs-intensity-range";
          div.innerHTML = `
            <input type="number" step="any" class="rbs-range-min border border-gray-300 rounded-md focus:outline-none focus:ring-2 focus:ring-primary-500 text-sm px-3 py-2 w-32" placeholder="Min">
            <span>to</span>
            <input type="number" step="any" class="rbs-range-max border border-gray-300 rounded-md focus:outline-none focus:ring-2 focus:ring-primary-500 text-sm px-3 py-2 w-32" placeholder="Max">
            <button type="button" class="rbs-remove-range text-red-600 hover:text-red-800" title="Remove range">×</button>
          `;
          rangesDiv.appendChild(div);
          this._attachRangeRemoveListeners();
        });
        this._attachRangeRemoveListeners();

        const seedType = this.container.querySelector("#rbs-intensity-seed-type");
        seedType.addEventListener("change", () => {
          const selector = this.container.querySelector("#rbs-intensity-seed-selector");
          selector.classList.toggle("hidden", seedType.value === "IMAGE");
        });
      }

      if (ruleType === "RING") {
        // Six-directional ring thickness; nothing to wire up.
      }
      if (ruleType === "OVERLAP") {
        this.container.querySelector("#rbs-add-overlap-other").addEventListener("click", () => {
          const othersDiv = this.container.querySelector("#rbs-overlap-others");
          const div = document.createElement("div");
          div.className = "flex items-center space-x-2 rbs-overlap-other";
          div.innerHTML = `
            ${this._renderStructureSelect("rbs-overlap-other-" + Date.now(), "", true, "rbs-overlap-other-select")}
            <button type="button" class="rbs-remove-overlap text-red-600 hover:text-red-800" title="Remove structure">×</button>
          `;
          othersDiv.appendChild(div);
          this._attachOverlapRemoveListeners();
        });
        this._attachOverlapRemoveListeners();
      }
      if (ruleType === "EXPAND_SUBTRACT") {
        this.container.querySelector("#rbs-add-es-other").addEventListener("click", () => {
          const othersDiv = this.container.querySelector("#rbs-es-others");
          const div = document.createElement("div");
          div.className = "flex items-center space-x-2 rbs-es-other";
          div.innerHTML = `
            ${this._renderStructureSelect("rbs-es-other-" + Date.now(), "", true, "rbs-es-other-select")}
            <button type="button" class="rbs-remove-es-other text-red-600 hover:text-red-800" title="Remove structure">×</button>
          `;
          othersDiv.appendChild(div);
          this._attachEsOtherRemoveListeners();
        });
        this._attachEsOtherRemoveListeners();
      }
      if (ruleType === "AVOID_MARGIN") {
        // Six-directional margins; nothing to wire up.
      }

      if (ruleType === "CROP") {
        this.container.querySelector("#rbs-add-boundary").addEventListener("click", () => {
          const boundariesDiv = this.container.querySelector("#rbs-crop-boundaries");
          const div = document.createElement("div");
          div.className = "flex items-center space-x-2 rbs-crop-boundary";
          div.innerHTML = `
            ${this._renderStructureSelect("rbs-crop-boundary-" + Date.now(), "", true, "rbs-crop-boundary-select")}
            <button type="button" class="rbs-remove-boundary text-red-600 hover:text-red-800" title="Remove boundary">×</button>
          `;
          boundariesDiv.appendChild(div);
          this._attachBoundaryRemoveListeners();
        });
        this._attachBoundaryRemoveListeners();
      }

      if (ruleType === "CLEANUP") {
        this.container.querySelector("#rbs-cleanup-operation").addEventListener("change", () => {
          const op = this.container.querySelector("#rbs-cleanup-operation").value;
          this.container.querySelector("#rbs-cleanup-params").innerHTML = this._renderCleanupParams({ operation: op });
        });
      }

      if (ruleType === "LATTICE_SPHERE") {
        this._updateLatticeSpherePacking();
        for (const sel of ["#rbs-ls-pattern", "#rbs-ls-radius", "#rbs-ls-spacing", "#rbs-ls-lateral"]) {
          const el = this.container.querySelector(sel);
          if (el) el.addEventListener("input", () => {
            this._updateLatticeSpherePacking();
            this._updateAuxNameHint();
          });
        }
        const opt = this.container.querySelector("#rbs-ls-optimize");
        if (opt) opt.addEventListener("change", () => {
          const details = this.container.querySelector("#rbs-ls-optimizer-details");
          if (details) details.classList.toggle("hidden", !opt.checked);
          this._updateAuxNameHint();
        });
      }
      if (ruleType === "LATTICE_RODS") {
        const inv = this.container.querySelector("#rbs-lr-create-inverse");
        if (inv) inv.addEventListener("change", () => this._updateAuxNameHint());
      }
      // Lattice rules: live triadic colour swatches from the base colour picker.
      if (ruleType === "LATTICE_SPHERE" || ruleType === "LATTICE_RODS") {
        const colorInput = this.container.querySelector("#rbs-rule-color");
        if (colorInput) colorInput.addEventListener("input", () => this._updateLatticeSwatches());
        this._updateLatticeSwatches();
      }
    }

    // Refresh the Lattice-Sphere theoretical packing-ratio label from the
    // current pattern / radius / spacing / lateral-factor inputs.
    _updateLatticeSpherePacking() {
      const box = this.container.querySelector("#rbs-ls-packing");
      if (!box) return;
      const pattern = this._getValue("#rbs-ls-pattern") || "HCP";
      const radius = parseFloat(this._getValue("#rbs-ls-radius"));
      const spacing = parseFloat(this._getValue("#rbs-ls-spacing"));
      const L = parseFloat(this._getValue("#rbs-ls-lateral")) || 1.0;
      const ratio = this._latticePackingRatio(pattern, radius, spacing, L);
      let html;
      if (ratio == null) {
        html = "Enter a valid radius and spacing to see the theoretical packing ratio.";
      } else {
        const pct = (ratio * 100).toFixed(2);
        const touching = spacing > 0 && radius > 0 && spacing <= 2 * radius + 1e-9;
        const warn = ratio > 0.7405;
        html = `Theoretical packing ratio: <b>${pct}%</b> of space filled by spheres (pattern ${this._escapeHtml(pattern)}).` +
          (touching ? ` Spheres touch at this spacing (spacing ≤ 2·radius) — high/low split applies and no voids are created.` : "") +
          (warn ? ` <span class="text-blue-700">This exceeds the HCP close-packing maximum (74.05%) — spheres would overlap.</span>` : "");
      }
      box.innerHTML = html;
    }

    // Refresh the read-only auxiliary-ROI hint under the Lattice name field.
    // Syncs the live inputs that affect which ROIs are created (name, the
    // optimizer toggle, radius/spacing for voids, inverse for rods) so the hint
    // stays accurate as the user edits.
    _updateAuxNameHint() {
      const hint = this.container.querySelector("#rbs-aux-name-hint");
      if (!hint) return;
      const rule = this.state.rules.find((r) => r.tempId === this.editingRuleId);
      if (!rule) return;
      const nameInput = this.container.querySelector("#rbs-rule-name");
      if (nameInput) rule.name = nameInput.value.trim();
      if (rule.rule_type === "LATTICE_SPHERE" && rule.config) {
        const r = this.container.querySelector("#rbs-ls-radius");
        const s = this.container.querySelector("#rbs-ls-spacing");
        const opt = this.container.querySelector("#rbs-ls-optimize");
        if (r) rule.config.radius_mm = parseFloat(r.value);
        if (s) rule.config.spacing_mm = parseFloat(s.value);
        if (opt) rule.config.optimize_high_spheres = opt.checked;
      } else if (rule.rule_type === "LATTICE_RODS" && rule.config) {
        const inv = this.container.querySelector("#rbs-lr-create-inverse");
        if (inv) rule.config.create_inverse = inv.checked;
      }
      const text = this._auxNameHint(rule);
      hint.textContent = text || "";
      hint.style.display = text ? "block" : "none";
    }

    _attachBooleanEditorListeners(rootElement) {
      if (!rootElement) return;
      // Event delegation: the root element is (re)created every time the editor
      // re-renders, so we attach ONE delegated listener here and never re-attach
      // when operands are added/removed/converted. The previous implementation
      // re-attached click handlers to buttons that were already listening after
      // every add/convert, so the number of handlers (and therefore the number
      // of rows appended per click) multiplied on each click.
      if (rootElement.dataset.rbsDelegated === "true") return;
      rootElement.dataset.rbsDelegated = "true";

      rootElement.addEventListener("click", (e) => {
        if (e.target.closest(".rbs-add-operand")) {
          this._addBooleanOperand(e, false);
        } else if (e.target.closest(".rbs-add-group")) {
          this._addBooleanOperand(e, true);
        } else if (e.target.closest(".rbs-remove-operand")) {
          this._removeBooleanOperand(e);
        } else if (e.target.closest(".rbs-convert-to-group")) {
          this._convertToGroup(e);
        }
      });

      // "change" events bubble, so delegate the operation-select + structure-select
      // changes too.
      rootElement.addEventListener("change", (e) => {
        if (e.target.classList && e.target.classList.contains("rbs-boolean-op")) {
          const node = e.target.closest(".rbs-boolean-node, .rbs-boolean-operand");
          if (node) node.dataset.operation = e.target.value;
          this._updateBooleanPreview();
        } else if (e.target.classList && e.target.classList.contains("rbs-boolean-roi")) {
          this._updateBooleanPreview();
        }
      });

      // Show the current expression right after the editor opens.
      this._updateBooleanPreview();
    }

    _addBooleanOperand(e, isGroup) {
      const container = e.target.closest(".rbs-boolean-node, .rbs-boolean-operand");
      const children = container && container.querySelector(":scope > .rbs-boolean-children");
      if (!children) return;
      const emptyMsg = children.querySelector(".rbs-boolean-empty-msg");
      if (emptyMsg) emptyMsg.remove();
      const index = children.children.length;
      const operand = isGroup ? { operation: "UNION", operands: [] } : { name: "" };
      const wrapper = document.createElement("div");
      wrapper.innerHTML = this._renderBooleanOperand(operand, index);
      children.appendChild(wrapper.firstElementChild);
      this._updateBooleanPreview();
      // No re-attach: the delegated listeners on the root already cover the new
      // operand's buttons, including a group's nested add/remove controls.
    }

    _removeBooleanOperand(e) {
      const operand = e.target.closest(".rbs-boolean-operand");
      if (!operand) return;
      const children = operand.parentElement;
      operand.remove();
      if (children && children.children.length === 0) {
        children.innerHTML = `<div class="text-sm text-gray-500 italic p-2 rbs-boolean-empty-msg">No operands. Add structures or groups below.</div>`;
      }
      this._updateBooleanPreview();
    }

    _convertToGroup(e) {
      const operand = e.target.closest(".rbs-boolean-operand");
      if (!operand) return;
      const groupConfig = { operation: "UNION", operands: [{ name: "" }] };
      const wrapper = document.createElement("div");
      wrapper.innerHTML = this._renderBooleanOperand(groupConfig, parseInt(operand.dataset.index));
      operand.replaceWith(wrapper.firstElementChild);
      this._updateBooleanPreview();
      // No re-attach: delegation covers the new group's controls.
    }

    _serializeBooleanNode(element) {
      const childrenContainer = element.querySelector(":scope > .rbs-boolean-children");
      const operation = element.dataset.operation || "UNION";
      const operands = [];

      if (childrenContainer) {
        childrenContainer.querySelectorAll(":scope > .rbs-boolean-operand").forEach((operand) => {
          const isGroup = operand.querySelector(":scope > .rbs-boolean-children") !== null;
          if (isGroup) {
            operands.push(this._serializeBooleanNode(operand));
          } else {
            const select = operand.querySelector(".rbs-boolean-roi");
            operands.push({ name: select ? select.value : "" });
          }
        });
      }

      return { operation, operands };
    }

    _escapeHtml(text) {
      const div = document.createElement("div");
      div.textContent = String(text ?? "");
      // Also escape quotes so the result is safe inside HTML attribute values
      // (used for free-text structure names, which may contain quotes).
      return div.innerHTML.replace(/"/g, "&quot;").replace(/'/g, "&#39;");
    }

    setAvailableStructures(structures) {
      this.availableStructures = structures || [];
      this._renderRulesList();
    }

    getRules() {
      return this.state.rules.map((r) => ({ ...r }));
    }

    _roiNameMaxLength() {
      const raw = this.container.getAttribute("data-roi-name-max-length");
      const n = parseInt(raw, 10);
      return Number.isFinite(n) && n > 0 ? n : 54;
    }

    validate() {
      // Mirror the server-side _validate_pipeline_rules name checks so the
      // user sees problems before the form is submitted (the server is still
      // the source of truth; this only improves the experience).
      const errors = [];
      const maxLen = this._roiNameMaxLength();
      const firstSeen = new Map();
      this.state.rules.forEach((rule, idx) => {
        const name = (rule.name || "").trim();
        const label = `Rule ${idx + 1}`;
        if (!name) {
          errors.push(`${label}: an output ROI name is required.`);
        } else if (name.length > maxLen) {
          errors.push(
            `${label}: output ROI name '${name}' is too long (${name.length} characters); the maximum is ${maxLen} characters.`
          );
        } else if (firstSeen.has(name)) {
          errors.push(
            `Output ROI name '${name}' is used more than once (rules ${firstSeen.get(name) + 1} and ${idx + 1}). Names must be unique.`
          );
        } else {
          firstSeen.set(name, idx);
        }

        // Required input: a source-based rule must reference a structure.
        const reqErr = this._requiredInputError(rule);
        if (reqErr) {
          errors.push(
            `${label}${name ? ` ('${name}')` : ""}: ${reqErr}.`
          );
        }
      });

      // Ordering: no rule may reference a ROI produced by the same or a later
      // rule (forward reference). Mirrors the server-side check.
      const orderViolations = this._validateRuleOrder(this.state.rules);
      for (const v of orderViolations) {
        errors.push(`Ordering: ${v}`);
      }

      return errors;
    }

    _requiredInputError(rule) {
      // Mirror the server-side `_required_input_error` so the user sees a
      // missing input before the form is submitted.
      const cfg = rule.config || {};
      const has = (v) => !!(v || "").trim();
      switch (rule.rule_type) {
        case "MARGIN":
        case "CLEANUP":
        case "RING":
          return has(cfg.source) ? null : `needs a source structure (${rule.rule_type})`;
        case "CROP":
          if (!has(cfg.source)) return "needs a source structure (Crop)";
          if (!(cfg.boundaries || []).some(has))
            return "needs at least one boundary structure (Crop)";
          return null;
        case "OVERLAP":
          if (!has(cfg.source)) return "needs a source structure (Overlap)";
          if (!(cfg.others || []).some(has))
            return "needs at least one other structure (Overlap)";
          return null;
        case "EXPAND_SUBTRACT":
          if (!has(cfg.source)) return "needs a source structure (Expand & Subtract)";
          if (!(cfg.others || []).some(has))
            return "needs at least one other structure (Expand & Subtract)";
          return null;
        case "AVOID_MARGIN":
          if (!has(cfg.source)) return "needs a source structure (Avoid-with-Margin)";
          if (!has(cfg.avoid)) return "needs an avoid structure (Avoid-with-Margin)";
          return null;
        case "INTENSITY":
          if (cfg.seed_type === "STRUCTURE" && !has(cfg.seed_roi))
            return "needs a seed structure (Intensity)";
          if (cfg.seed_type === "BOUNDARY" && !has(cfg.boundary_roi))
            return "needs a boundary structure (Intensity)";
          return null;
        case "LATTICE_SPHERE":
          if (!has(cfg.source)) return "needs a source structure (Lattice Sphere)";
          return null;
        case "LATTICE_RODS":
          if (!has(cfg.source)) return "needs a source structure (Lattice Rods)";
          return null;
        default:
          return null;
      }
    }

    showValidationErrors(errors) {
      this.clearValidationErrors();
      if (!errors.length) return;
      const box = document.createElement("div");
      box.id = "rbs-validation-errors";
      box.className = "rounded-md bg-red-50 border border-red-200 p-4 mb-4";
      box.setAttribute("role", "alert");
      box.innerHTML = `
        <div class="text-sm font-medium text-red-800">Please fix the following before saving:</div>
        <ul class="mt-2 text-sm text-red-700 list-disc list-inside space-y-1">
          ${errors.map((e) => `<li>${this._escapeHtml(e)}</li>`).join("")}
        </ul>
      `;
      this.container.insertBefore(box, this.container.firstChild);
      box.scrollIntoView({ behavior: "smooth", block: "center" });
    }

    clearValidationErrors() {
      const box = this.container.querySelector("#rbs-validation-errors");
      if (box) box.remove();
    }

    serialize() {
      return {
        rules: this.state.rules.map((r) => ({
          rule_type: r.rule_type,
          name: r.name,
          output_action: r.output_action,
          output_color: r.output_color,
          output_roi_type: r.output_roi_type,
          config: r.config,
        })),
        // Persist the structure snapshot (names + colors + types) so the
        // pipeline's structure inputs can be re-populated when edited later.
        structures: this.availableStructures.map((s) => ({
          name: s.value,
          color: s.color || null,
          roi_type: s.roi_type || null,
        })),
      };
    }
  }

  window.RuleBasedPipelineBuilder = RuleBasedPipelineBuilder;
})();
