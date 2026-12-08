/* The graph canvas.
 *
 * A plain 2D force-directed knowledge graph. Deliberately unremarkable:
 * two-dimensional positions, one solid circle per node, one hairline per
 * relationship, and text labels placed by a small search that tries not to
 * put two of them on top of each other.
 *
 * What the layout does:
 * - Each company is a cluster. Its members are seeded on a small disc around
 *   a slot on a grid, and a soft radial force keeps them there, so a company
 *   reads as one blob rather than being smeared across the canvas.
 * - The grid slots are pushed apart by a collision force sized to the cluster,
 *   which is what stops two companies from fusing into a single tangle.
 * - Within a cluster, a link force holds related nodes at a short, readable
 *   distance and a collision force keeps circles from overlapping. The result
 *   packs tightly without the "hairball" that pure repulsion tends toward.
 *
 * The simulation runs until it settles and then stops. Nothing loops forever:
 * once alpha decays, the render loop shuts itself down.
 *
 * Answer state is a render-time filter, not a data mutation. `allNodes` and
 * `allLinks` keep every entity the server sent; `#filterAndApply` narrows the
 * rendered set to the answer subgraph so unrelated nodes and edges are simply
 * not drawn. Clearing the answer brings the full graph back.
 */

import { svgEl, prettyType, escapeHtml, $, typeColor as utilTypeColor } from "./util.js";

/** Which way a relationship points from the node being described. */
const directionIcon = (outgoing) =>
  `<svg class="rel-arrow" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${outgoing ? "M5 12h14M13 6l6 6-6 6" : "M19 12H5M11 6l-6 6 6 6"}"/></svg><span class="sr-only">${outgoing ? "to" : "from"}</span>`;

export const FLASH_MS = 1500;
export const FLOW_MS = 2000;

const EDGE_KEY = (l) => `${l.source?.id || l.source}|${l.target?.id || l.target}|${l.relation || ""}`;
const BEND = 0.06;

/** Default physics values, restored by the "Reset Physics" control. */
const PHYSICS_DEFAULTS = Object.freeze({
  repulsion: -150,
  gravity: 0.05,
  linkDistance: 46,
  collision: 1.0,
});

/** Slider/value-element ids for the physics controls. */
const PHYSICS_CONTROLS = Object.freeze({
  repulsion: { input: "side-phys-repulsion", value: "phys-repulsion-val" },
  gravity: { input: "side-phys-gravity", value: "phys-gravity-val" },
  linkDistance: { input: "side-phys-link", value: "phys-link-val" },
  collision: { input: "side-phys-collision", value: "phys-collision-val" },
});

function formatPhysicsValue(key, value) {
  if (key === "gravity") return Number(value).toFixed(2);
  if (key === "collision") return Number(value).toFixed(1);
  return String(Math.round(value));
}

// How many degree-1 leaf labels get drawn when nothing is hovered. A filing
// reports enough metrics that labelling every one of them is the fastest way to
// destroy an otherwise clean layout, so the tail competes for a fixed budget.
// Hover or select a node and its label bypasses the cap entirely.
const SMART_LABEL_CAP = 18;
const ANSWER_LABEL_CAP = 14;

/**
 * How many force ticks may run before the first paint.
 *
 * The layout is settled off-screen rather than animated in, so this only needs
 * to be large enough to reach rest. The cap is a guard against a pathological
 * graph turning page load into a long block; a few hundred ticks of a force
 * layout is milliseconds, not seconds.
 */
const SETTLE_TICKS = 400;

/** Clear space kept between two node circles when one is dragged past another. */
const DRAG_CLEARANCE = 6;

/* Companies carry the brand accent; every other node takes its type's colour.
 * The palette itself lives in util.js so the graph and every legend agree. */
const ACCENT = "#F36712";

function typeColor(nodeOrType) {
  const type = typeof nodeOrType === "string" ? nodeOrType : nodeOrType?.type;
  return utilTypeColor(type);
}

function hexToRgb(hex) {
  const h = String(hex).replace("#", "");
  const full = h.length === 3 ? h.split("").map((c) => c + c).join("") : h;
  const n = parseInt(full.slice(0, 6), 16);
  return { r: (n >> 16) & 255, g: (n >> 8) & 255, b: n & 255 };
}

function rgbToCss({ r, g, b }) {
  return `rgb(${Math.round(r)},${Math.round(g)},${Math.round(b)})`;
}

function mix(hex, toward, amount) {
  const a = hexToRgb(hex);
  const b = hexToRgb(toward);
  return rgbToCss({
    r: a.r + (b.r - a.r) * amount,
    g: a.g + (b.g - a.g) * amount,
    b: a.b + (b.b - a.b) * amount,
  });
}

/* Obsidian rule: a node's size says how connected it is, not how long its
 * name is. Base radius is small; degree adds to it in nodeRadius(). */
function getNodeBaseRadius(...__rest: any[]) {
  return 3;
}

/** Radius from link count (sqrt, capped). A company is the anchor of its
 *  cluster, so it is always drawn larger than anything degree alone can reach
 *  (a busy 10-K hub tops out at base + 10). */
function nodeRadius(n, scale = 1) {
  const r = n.baseRadius + Math.min(10, Math.sqrt(n.degree || 0) * 1.5);
  return (n.isCompany ? Math.max(15, r + 3) : r) * scale;
}

/* Short, readable relationship distances. Kept in one place so the same
 * relation reads the same length everywhere in the graph. */
function linkDistance(relation) {
  switch (relation) {
    case "SUBMITTED":
    case "FILED":
      return 90;
    case "REPORTS_METRIC":
    case "CONTAINS_CHUNK":
    case "DISCLOSES_EVENT":
      return 34;
    case "DISAGGREGATED_BY":
      return 34;
    default:
      return 46;
  }
}

/* Label geometry, shared by the layout and the label placer so the spacing a
 * node is given and the space its caption is assumed to need cannot drift
 * apart. */
const LABEL_CHAR_W = 6.4;
const LABEL_PAD = 10;

function labelText(name) {
  return name.length > 26 ? `${name.slice(0, 25)}…` : name;
}

function estimateLabelWidth(nodes) {
  let widest = 0;
  for (const n of nodes) {
    widest = Math.max(widest, labelText(n.name).length * LABEL_CHAR_W + LABEL_PAD);
  }
  return widest;
}

/** Filings are squares, everything else a circle: shape tells document from
 *  fact before colour does. */
function d3Shape(d) {
  return svgEl(d.type === "Filing" ? "rect" : "circle");
}

/** Fiscal year ("2025") read from a node's name or description, or null. */
function fiscalYearOf(n) {
  const m = /\bFY\s?(\d{4})\b|Fiscal Year (\d{4})/i.exec(`${n.name || ""} ${n.description || ""}`);
  return m ? (m[1] || m[2]) : null;
}

/** SEC form type ("10-K") read from a filing's name or description, or null. */
function formOf(n) {
  const m = /\b(10-K|10-Q|8-K|20-F|40-F|6-K|S-1|DEF 14A)\b/i.exec(`${n.name || ""} ${n.description || ""}`);
  return m ? m[1].toUpperCase() : null;
}

/** Plain-English reason two entities are joined, built only from what the
 *  edge and its endpoints actually say. */
function l_rel(l) {
  return String(l.relation).replace(/_/g, " ").toLowerCase();
}

function explainLink(l) {
  const a = l.source.name;
  const b = l.target.name;
  const detail = l.description ? ` (${l.description})` : "";
  switch (l.relation) {
    case "SUBMITTED":
    case "FILED":
      return `${a} filed ${b} with the SEC. Everything reported in that filing is anchored to this company.${detail}`;
    case "REPORTS_METRIC":
      return `${a} reports the figure “${b}”. The value is read directly from that filing's financial statements${l.description ? `: ${l.description}` : ""}.`;
    default:
      return `${a} is linked to ${b} by the relationship ${l.relation.replace(/_/g, " ").toLowerCase()}.${detail}`;
  }
}

/* Deterministic hash → [0,1). Used to seed the initial scatter so a reload
 * lays the graph out the same way instead of jumping to a new arrangement. */
function hashUnit(key) {
  let h = 2166136261;
  const s = String(key);
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return ((h >>> 8) & 0xffff) / 0xffff;
}

export class GraphView {
  _draggedNode: any;
  _entranceTimer: any;
  _neighbourCache: any;
  _resizeTimer: any;
  _sidePanelStaticWired: any;
  allLinks: any;
  allNodes: any;
  answerCompanyIds: any;
  answerPathEdges: any;
  answerPathNodes: any;
  autoFit: any;
  byId: any;
  canvas: any;
  cited: any;
  companyClusters: any;
  companyFilter: any;
  connectedOnly: any;
  disposed: any;
  docTypeFilter: any;
  drag: any;
  dragOrigin: any;
  dragTravel: any;
  expansions: any;
  filterFabEl: any;
  fitted: any;
  flashTimer: any;
  flowLinks: any;
  flowTimer: any;
  frame: any;
  fresh: any;
  handlers: any;
  hiddenRelations: any;
  hiddenTypes: any;
  hopCache: any;
  hovered: any;
  inspectorEl: any;
  labelsMode: any;
  layerCluster: any;
  layerEdgeFlow: any;
  layerEdgeGlow: any;
  layerEdgeHit: any;
  layerEdgeLabels: any;
  layerEdges: any;
  layerNodes: any;
  linkScale: any;
  links: any;
  maxHops: any;
  nodeDragging: any;
  nodeScale: any;
  nodes: any;
  observer: any;
  periodFilter: any;
  physics: any;
  root: any;
  searchPathEdges: any;
  searchPathNodes: any;
  searchPathTargetId: any;
  seeds: any;
  selected: any;
  selectedEdge: any;
  showArrows: any;
  sidePanelEl: any;
  simulation: any;
  springFrame: any;
  suppressClick: any;
  tickCount: any;
  view: any;
  zoom: any;
  /**
   * @param {SVGSVGElement} canvas
   * @param {{
   *   onSelect?: (node: any) => void,
   *   tooltip?: HTMLElement,
   *   tooltipHost?: HTMLElement,
   *   inspector?: HTMLElement,
   *   sidePanel?: HTMLElement
   * }} handlers
   */
  constructor(canvas, handlers = {}) {
    this.canvas = canvas;
    this.handlers = handlers;

    // Master graph data — never mutated by filtering or by answer state.
    this.allNodes = [];
    this.allLinks = [];
    this.byId = new Map();
    this.companyClusters = new Map(); // ticker -> { color, radius, cx, cy, nodes }

    // Rendered subset of the above.
    this.nodes = [];
    this.links = [];

    // Interaction & highlighting state.
    this.seeds = new Set();
    this.cited = new Set();
    this.fresh = new Set();
    this.selected = null;
    this.hovered = null;
    this.searchPathNodes = null;
    this.searchPathEdges = null;
    this.searchPathTargetId = null;
    this.answerPathNodes = null;
    this.answerPathEdges = null;
    this.answerCompanyIds = new Set();
    this.hopCache = new Map();
    this.maxHops = 3;

    // Filters & display options.
    this.companyFilter = "ALL";
    this.hiddenTypes = new Set();
    this.hiddenRelations = new Set();
    this.nodeScale = 1.0;
    this.linkScale = 1.0;
    this.labelsMode = "smart"; // "smart" | "all" | "none"
    this.showArrows = true; // relationships are directed: filing → metric, company → filing
    this.connectedOnly = false;
    this.docTypeFilter = "ALL";
    this.periodFilter = "ALL";
    this.selectedEdge = null;
    this.expansions = new Map(); // node id -> { nodes, links } added by expanding it

    // Viewport & simulation.
    this.view = { x: 0, y: 0, k: 1 };
    this.frame = null;
    this.nodeDragging = false;
    this.suppressClick = false;
    this.dragTravel = 0;
    this.dragOrigin = null;
    this.flashTimer = 0;
    this.flowTimer = 0;
    this.flowLinks = null;
    this.springFrame = null;
    this._entranceTimer = null;
    this.fitted = false;
    this.autoFit = true;
    this.disposed = false;

    // Physics configuration — exposed to the UI for live tuning.
    // These mirror the d3 force parameters and are applied on every (re)layout.
    this.physics = {
      repulsion: -150,      // charge strength (negative = repel)
      repulsionRadius: 320, // max distance charge acts over
      gravity: 0.05,        // centre gravity pull
      linkDistance: 46,     // ideal link length
      linkStrength: 0.4,    // link elasticity
      collision: 1.0,       // node collision radius multiplier
      cooling: 0.978,       // alpha decay per tick (<1 = cool, =1 = never settle)
      velocityDecay: 0.4,   // velocity damping (0 = none, 1 = full stop)
    };

    // Track direct neighbours for drag-follow behaviour.
    this._neighbourCache = new Map();
    this._draggedNode = null;

    this.#buildSkeleton();
    this.#buildBehaviours();
    this.#buildUIOverlays();

    this.observer = new ResizeObserver(() => this.#onResize());
    this.observer.observe(canvas);
  }

  /* ── DOM Skeleton ──────────────────────────────────────────────────────── */

  #buildSkeleton() {
    this.root = svgEl("g", { class: "g-root" });
    this.layerCluster = d3.select(svgEl("g", { class: "g-clusters" }));
    this.layerEdgeGlow = d3.select(svgEl("g", { class: "g-edge-glows" }));
    this.layerEdges = d3.select(svgEl("g", { class: "g-edges" }));
    this.layerEdgeFlow = d3.select(svgEl("g", { class: "g-edge-flows" }));
    this.layerEdgeLabels = d3.select(svgEl("g", { class: "g-edge-labels" }));
    this.layerEdgeHit = d3.select(svgEl("g", { class: "g-edge-hits" }));
    this.layerNodes = d3.select(svgEl("g", { class: "g-nodes" }));

    this.root.append(
      this.layerCluster.node(),
      this.layerEdgeGlow.node(),
      this.layerEdges.node(),
      this.layerEdgeFlow.node(),
      this.layerEdgeLabels.node(),
      this.layerEdgeHit.node(),
      this.layerNodes.node(),
    );
    this.canvas.append(this.root);

    const defs = svgEl("defs");
    const markers = [
      { id: "arrow", color: "var(--border-strong, #3a3f4d)", opacity: 0.55 },
      { id: "arrow-hot", color: "currentColor", opacity: 0.95 },
    ];

    for (const m of markers) {
      const marker = svgEl("marker", {
        id: m.id,
        viewBox: "0 0 10 10",
        refX: 8,
        refY: 5,
        markerWidth: 4.5,
        markerHeight: 4.5,
        orient: "auto-start-reverse",
        markerUnits: "userSpaceOnUse",
      });
      marker.append(svgEl("path", {
        d: "M 0 1.5 L 9 5 L 0 8.5 z",
        fill: m.color,
        opacity: m.opacity,
      }));
      defs.append(marker);
    }

    this.canvas.insertBefore(defs, this.root);
  }

  /* ── Interactive Behaviours ─────────────────────────────────────────────── */

  #buildBehaviours() {
    this.zoom = d3.zoom()
      .scaleExtent([0.1, 3])
      .filter((event) => !this.nodeDragging && !event.button)
      .on("start", () => this.canvas.classList.add("dragging"))
      .on("zoom", (event) => {
        if (event.sourceEvent) this.autoFit = false; // the reader took over the camera
        this.view = { x: event.transform.x, y: event.transform.y, k: event.transform.k };
        this.#applyView();
        this.#computeLabelPlacements();
      })
      .on("end", () => this.canvas.classList.remove("dragging"));

    d3.select(this.canvas)
      .call(this.zoom)
      .on("dblclick.zoom", null)
      .on("click", (event) => {
        if (event.target === this.canvas || event.target.tagName === "svg" || event.target.classList.contains("g-root")) {
          this.clearSelection();
        }
      });

    // Dragging moves one node and pulls its direct neighbours along with it,
    // giving the organic, "sticky" feel of Obsidian's graph. Connected nodes
    // follow with damping so the cluster stretches but doesn't tear apart.
    //
    // The simulation stays warm while dragging and cools back down after release,
    // so the graph keeps settling naturally instead of freezing in place.
    this.drag = d3.drag()
      .on("start", (event, d) => {
        this.nodeDragging = true;
        this._draggedNode = d;
        this.suppressClick = false;
        this.dragTravel = 0;
        this.dragOrigin = { x: event.x, y: event.y };
        d.fx = d.x;
        d.fy = d.y;
        // Keep the simulation warm for the whole gesture. `alphaTarget` holds
        // the temperature while the pointer is down; the manual render loop is
        // the only ticker, so d3's own timer is never started.
        if (this.simulation) this.simulation.alphaTarget(0.25);
        this.#reheat(0.6);
        this.canvas.classList.add("dragging");
        this.#hideTooltip();

        // Pre-compute direct neighbours so we can pull them during the drag.
        this._rebuildNeighbourCache();
      })
      .on("drag", (event, d) => {
        let targetX = event.x;
        let targetY = event.y;

        // Collision prevention for Company nodes during drag
        if (d.type === "Company" && this.nodes) {
          const minDist = (d.r || 9) * 3.5;
          for (const other of this.nodes) {
            if (other === d || other.type !== "Company") continue;
            const dx = other.x - targetX;
            const dy = other.y - targetY;
            const dist = Math.hypot(dx, dy);
            if (dist < minDist && dist > 0.001) {
              const pushStrength = 0.3;
              const pushX = (dx / dist) * (minDist - dist) * pushStrength;
              const pushY = (dy / dist) * (minDist - dist) * pushStrength;
              other.x += pushX;
              other.y += pushY;
              other.vx += pushX * 0.5;
              other.vy += pushY * 0.5;
              targetX -= pushX * 0.3;
              targetY -= pushY * 0.3;
            }
          }
        }

        if (this.#positionIsClear(d, targetX, targetY)) {
          d.fx = targetX;
          d.fy = targetY;
          d.x = targetX;
          d.y = targetY;
        }
        this.dragTravel = Math.max(
          this.dragTravel,
          Math.hypot(event.x - this.dragOrigin.x, event.y - this.dragOrigin.y)
        );
        this.#reheat(0.4);

        // Pull direct neighbours along with the dragged node (damped).
        const neighbours = this._neighbourCache.get(d.id) || [];
        const follow = 0.18; // how strongly neighbours follow (0 = none, 1 = lockstep)
        for (const nb of neighbours) {
          if (nb.fx != null || nb.fy != null) continue; // don't fight another drag
          const dx = d.x - nb.x;
          const dy = d.y - nb.y;
          const dist = Math.hypot(dx, dy) || 1;
          const pull = Math.min(dist * follow, (d.r || 8) + (nb.r || 8) + 12);
          nb.x += (dx / dist) * pull;
          nb.y += (dy / dist) * pull;
          nb.vx = 0;
          nb.vy = 0;
        }

        this.#updatePositions();
        this.#computeLabelPlacements();
      })
      .on("end", (event, d) => {
        if (this.simulation) this.simulation.alphaTarget(0);
        d.fx = null;
        d.fy = null;
        this._draggedNode = null;
        this.nodeDragging = false;
        this.canvas.classList.remove("dragging");
        this.suppressClick = this.dragTravel > 4;
        if (this.suppressClick) {
          setTimeout(() => { this.suppressClick = false; }, 0);
        }

        // A company that was dragged has genuinely moved: adopt the new spot
        // as its slot so the layout does not yank it back on the next tick.
        if (d.isCompany) {
          const dx = (d.x || 0) - (Number.isFinite(d.slotX) ? d.slotX : d.x || 0);
          const dy = (d.y || 0) - (Number.isFinite(d.slotY) ? d.slotY : d.y || 0);
          d.slotX = d.x;
          d.slotY = d.y;
          const cluster = this.companyClusters.get(d.clusterId);
          if (cluster) {
            cluster.cx = d.x;
            cluster.cy = d.y;
            for (const id of cluster.nodes) {
              const member = this.byId.get(id);
              if (!member || member === d || member.parentId) continue;
              if (Number.isFinite(member.slotX)) member.slotX += dx;
              if (Number.isFinite(member.slotY)) member.slotY += dy;
            }
          }
        }

        // Let the warm simulation settle naturally after release.
        this.#reheat(0.5);
        this.#computeLabelPlacements();

        // Spring-back: animate a quick peek back toward the node's anchor so a
        // short drag reads as a peek, not a permanent move.
        if (!d.isCompany && this.dragTravel < 60 && this.dragTravel > 4) {
          const parent = d.parentId ? this.byId.get(d.parentId) : null;
          let targetX = d.slotX ?? d.x;
          let targetY = d.slotY ?? d.y;
          if (parent && Number.isFinite(parent.x) && Number.isFinite(parent.y)) {
            const angle = Number.isFinite(d.parentAngle) ? d.parentAngle : 0;
            const radius = d.parentRadius || 40;
            targetX = parent.x + Math.cos(angle) * radius;
            targetY = parent.y + Math.sin(angle) * radius;
          }
          const startX = d.x;
          const startY = d.y;
          const duration = 450;
          const startTime = performance.now();
          const spring = (now) => {
            const elapsed = now - startTime;
            const t = Math.min(1, elapsed / duration);
            const ease = 1 - Math.pow(1 - t, 3);
            d.x = startX + (targetX - startX) * ease;
            d.y = startY + (targetY - startY) * ease;
            this.#updatePositions();
            if (t < 1) {
              this.springFrame = requestAnimationFrame(spring);
            } else {
              this.springFrame = null;
              this.#computeLabelPlacements();
            }
          };
          this.springFrame = requestAnimationFrame(spring);
        }
      });
  }

  /**
   * Whether a node may sit at this point without touching another one.
   *
   * Only other nodes count. Edges are free to cross, and a node is still held
   * inside its own company bench by the usual clamp, so this is purely the
   * "two circles on top of each other" check.
   */
  #positionIsClear(node, x, y) {
    if (!Number.isFinite(x) || !Number.isFinite(y)) return false;
    const r = node.r || 8;

    for (const other of this.nodes) {
      if (other === node) continue;
      const need = r + (other.r || 8) + DRAG_CLEARANCE;
      const dx = x - (other.x || 0);
      const dy = y - (other.y || 0);
      if (dx * dx + dy * dy < need * need) return false;
    }
    return true;
  }

  /** Build a lookup of each node's direct neighbours for drag-follow behaviour. */
  _rebuildNeighbourCache() {
    this._neighbourCache.clear();
    for (const n of this.nodes) this._neighbourCache.set(n.id, []);
    for (const l of this.links) {
      if (!l.source || !l.target) continue;
      this._neighbourCache.get(l.source.id)?.push(l.target);
      this._neighbourCache.get(l.target.id)?.push(l.source);
    }
  }

  /* ── Overlays: Inspector and Side Control Panel ─────────────────────────── */

  #buildUIOverlays() {
    const host = this.handlers.tooltipHost || this.canvas.parentElement;
    if (!host) return;

    if (!this.handlers.inspector) {
      let inspector = host.querySelector("#graph-inspector");
      if (!inspector) {
        inspector = document.createElement("div");
        inspector.id = "graph-inspector";
        inspector.className = "graph-inspector";
        inspector.hidden = true;
        host.append(inspector);
      }
      this.inspectorEl = inspector;
    } else {
      this.inspectorEl = this.handlers.inspector;
    }

    if (!this.handlers.sidePanel) {
      let panel = host.querySelector("#graph-side-panel");
      if (!panel) {
        panel = document.createElement("aside");
        panel.id = "graph-side-panel";
        panel.className = "graph-side-panel";
        host.append(panel);
      }
      this.sidePanelEl = panel;
    } else {
      this.sidePanelEl = this.handlers.sidePanel;
    }

    let fab = host.querySelector("#graph-filter-fab");
    if (!fab) {
      fab = document.createElement("button");
      fab.id = "graph-filter-fab";
      fab.className = "graph-filter-fab";
      fab.type = "button";
      fab.title = "Open graph panel";
      fab.setAttribute("aria-label", "Open graph panel");
      fab.hidden = true;
      fab.innerHTML = `<img class="graph-filter-fab__logo" src="/static/fingraph-logo.png" alt="" width="22" height="22">`;
      host.append(fab);
    }
    this.filterFabEl = fab;
    this.filterFabEl.addEventListener("click", () => this.openSidePanel());

    this.sidePanelEl?.querySelector("#side-panel-search-btn")
      ?.addEventListener("click", () => this.toggleSearchBox());
    this.#wireExtraFilters();

    window.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        if (this.selected || this.searchPathNodes) {
          this.clearSelection();
        } else if (this.sidePanelEl && !this.sidePanelEl.classList.contains("is-collapsed")) {
          this.closeSidePanel();
        }
      }
    });
  }

  openSidePanel() {
    if (!this.sidePanelEl) return;
    this.sidePanelEl.classList.remove("is-collapsed");
    this.sidePanelEl.inert = false;
    const fromFab = document.activeElement === this.filterFabEl;
    if (this.filterFabEl) this.filterFabEl.hidden = true;
    if (fromFab) this.sidePanelEl.querySelector("button")?.focus();
    $("g-filter-btn")?.setAttribute("aria-pressed", "true");
    const legend = $("legend");
    if (legend) legend.style.display = "none";
  }

  closeSidePanel() {
    if (!this.sidePanelEl) return;
    const hadFocus = this.sidePanelEl.contains(document.activeElement);
    this.sidePanelEl.classList.add("is-collapsed");
    this.sidePanelEl.inert = true;
    if (this.filterFabEl) this.filterFabEl.hidden = false;
    if (hadFocus) this.filterFabEl?.focus();
    $("g-filter-btn")?.setAttribute("aria-pressed", "false");
    // Lift the panel's override only: the legend's own `hidden` says whether it shows.
    const legend = $("legend");
    if (legend) legend.style.display = "";
  }

  /** Reveal the entity search inside the side panel and focus its input. */
  showSearchBox({ focus = true } = {}) {
    this.openSidePanel();
    const box = this.sidePanelEl?.querySelector("#side-panel-search");
    if (box) box.hidden = false;
    this.sidePanelEl?.querySelector("#side-panel-search-btn")?.setAttribute("aria-pressed", "true");
    if (focus) {
      const input = this.sidePanelEl?.querySelector("#entity-search");
      input?.focus();
      input?.select();
    }
  }

  hideSearchBox() {
    const box = this.sidePanelEl?.querySelector("#side-panel-search");
    if (box) box.hidden = true;
    this.sidePanelEl?.querySelector("#side-panel-search-btn")?.setAttribute("aria-pressed", "false");
  }

  toggleSearchBox() {
    const box = this.sidePanelEl?.querySelector("#side-panel-search");
    if (box && !box.hidden) this.hideSearchBox();
    else this.showSearchBox();
  }

  toggleSidePanel() {
    if (this.sidePanelEl?.classList.contains("is-collapsed")) {
      this.openSidePanel();
    } else {
      this.closeSidePanel();
    }
  }

  /* ── Data Ingestion & Cluster Partitioning ─────────────────────────────── */

  setData(payload, { cited = [], fresh = false } = {}) {
    const rawNodes = payload?.nodes || [];
    const rawEdges = payload?.edges || [];
    this.expansions.clear();
    this.selectedEdge = null;
    const prev = new Map(this.allNodes.map((n) => [n.id, n]));

    this.allNodes = rawNodes
      .filter((n) => n && n.id !== undefined && n.id !== null)
      .map((n) => {
        const type = n.entity_type || n.type || "Unspecified";
        const name = n.name || String(n.id);
        const before: any = prev.get(String(n.id));
        const baseRadius = getNodeBaseRadius(name);
        const hadPosition = Number.isFinite(before?.x) && Number.isFinite(before?.y);

        return {
          ...n,
          id: String(n.id),
          type,
          name,
          baseRadius,
          r: baseRadius,
          x: hadPosition ? before.x : null,
          y: hadPosition ? before.y : null,
          vx: 0,
          vy: 0,
          degree: 0,
          clusterId: null,
          companyColor: null,
          nodeColor: null,
          isCompany: type === "Company",
          // Layout anchors survive a data refresh, so a re-fetch does not
          // rearrange a graph the reader is already looking at.
          slotX: before?.slotX ?? null,
          slotY: before?.slotY ?? null,
          parentId: before?.parentId ?? null,
          parentAngle: before?.parentAngle ?? null,
          parentRadius: before?.parentRadius ?? null,
          _initialized: hadPosition,
        };
      });

    this.byId = new Map(this.allNodes.map((n) => [n.id, n]));

    this.allLinks = rawEdges
      .filter((e) => this.byId.has(String(e.source)) && this.byId.has(String(e.target)))
      .map((e) => ({
        ...e,
        source: this.byId.get(String(e.source)),
        target: this.byId.get(String(e.target)),
        relation: e.relation || "RELATED_TO",
        description: e.description || "",
      }));

    for (const link of this.allLinks) {
      link.source.degree += 1;
      link.target.degree += 1;
    }

    for (const n of this.allNodes) {
      n.r = nodeRadius(n, this.nodeScale);
    }

    // Parallel edges get a small offset so they don't draw on top of each other.
    const pairGroups = new Map();
    for (const link of this.allLinks) {
      const key = link.source.id < link.target.id
        ? `${link.source.id}|${link.target.id}`
        : `${link.target.id}|${link.source.id}`;
      if (!pairGroups.has(key)) pairGroups.set(key, []);
      pairGroups.get(key).push(link);
    }
    for (const group of pairGroups.values()) {
      group.forEach((l, i) => {
        l.curve = (i - (group.length - 1) / 2) * 1.5;
      });
    }

    this.#partitionCompanyClusters();

    this.seeds = new Set((payload?.seeds || []).map(String).filter((id) => this.byId.has(id)));
    const nextCited = new Set(cited.map(String).filter((id) => this.byId.has(id)));
    this.#flash(nextCited);
    this.cited = nextCited;

    this.#computeHopDistances();
    this.#filterAndApply();

    // Let a fresh graph breathe into place instead of appearing frozen. This
    // is a short, gentle reheat; the layout is already settled off-screen.
    if (fresh) this.#reheat(0.22);
    if (fresh || !this.fitted) {
      setTimeout(() => this.fit(), 450);
    }

    this.#renderSidePanel();
    return { nodes: this.nodes.length, links: this.links.length };
  }

  /**
   * Merge new entities/relationships into the master graph without removing existing data.
   */
  #mergeSubgraph(payload) {
    if (!payload?.nodes?.length) return;
    let added = false;
    for (const n of payload.nodes) {
      if (!n || n.id === undefined || n.id === null) continue;
      const idStr = String(n.id);
      if (!this.byId.has(idStr)) {
        const type = n.entity_type || n.type || "Unspecified";
        const name = n.name || idStr;
        const baseRadius = getNodeBaseRadius(name);
        const nodeObj = {
          ...n,
          id: idStr,
          type,
          name,
          baseRadius,
          r: baseRadius * this.nodeScale,
          x: null,
          y: null,
          vx: 0,
          vy: 0,
          degree: 0,
          clusterId: null,
          isCompany: type === "Company",
          slotX: null,
          slotY: null,
          parentId: null,
          parentAngle: null,
          parentRadius: null,
          _initialized: false,
        };
        this.allNodes.push(nodeObj);
        this.byId.set(idStr, nodeObj);
        added = true;
      }
    }

    const existing = new Set(this.allLinks.map(EDGE_KEY));
    for (const e of (payload.edges || [])) {
      const sId = String(e.source?.id || e.source);
      const tId = String(e.target?.id || e.target);
      if (!this.byId.has(sId) || !this.byId.has(tId)) continue;
      const key = `${sId}|${tId}|${e.relation || ""}`;
      if (existing.has(key)) continue;
      const sNode = this.byId.get(sId);
      const tNode = this.byId.get(tId);
      this.allLinks.push({
        ...e,
        source: sNode,
        target: tNode,
        relation: e.relation || "RELATED_TO",
        description: e.description || "",
        curve: 0,
      });
      existing.add(key);
      sNode.degree += 1;
      tNode.degree += 1;
      added = true;
    }

    if (added) {
      for (const n of this.allNodes) {
        n.r = nodeRadius(n, this.nodeScale);
      }
      this.#partitionCompanyClusters();
      this.#filterAndApply();
    }
  }

  /**
   * Narrow the rendered graph to the answer subgraph.
   *
   * The path is traced along real backend relationships only —
   * Company → Filing → Metric/Segment/Event → Document — so the highlighted
   * route is something the graph actually asserts. Every company reached on
   * that route is collected, which is what lets a comparison answer keep all
   * of its issuers on screen, each in its own colour.
   *
   * `allNodes` / `allLinks` are left untouched: this is a view, and clearing
   * the answer restores the whole graph.
   */
  highlightAnswer(result) {
    if (!result) return;

    if (this.allNodes.length === 0 && result.graph) {
      this.setData(result.graph);
    } else if (result.graph) {
      this.#mergeSubgraph(result.graph);
    }

    // 1. Cited entities: what the answer's own tags point at.
    const citedIds = new Set();
    const tagMap = result.tag_map || {};
    for (const tag of result.used_tags || []) {
      const id = tagMap[tag];
      if (id && this.byId.has(String(id))) citedIds.add(String(id));
    }
    if (Array.isArray(result.provenance)) {
      for (const p of result.provenance) {
        for (const tag of p.cites || []) {
          const id = tagMap[tag] || tag;
          if (id && this.byId.has(String(id))) citedIds.add(String(id));
        }
      }
    }
    for (const sid of result.graph?.seeds || []) {
      if (this.byId.has(String(sid))) citedIds.add(String(sid));
    }
    // Nothing was tagged: fall back to whatever subgraph the server returned.
    if (citedIds.size === 0 && result.graph?.nodes?.length) {
      for (const n of result.graph.nodes) {
        if (this.byId.has(String(n.id))) citedIds.add(String(n.id));
      }
    }

    const targetTicker = result.ticker || null;
    let targetCompanyNode = targetTicker ? this.byId.get(String(targetTicker)) : null;
    if (!targetCompanyNode && targetTicker) {
      targetCompanyNode = this.allNodes.find(
        (n) => n.isCompany && n.id.toUpperCase() === String(targetTicker).toUpperCase()
      );
    }

    // 2. Walk the path outward from every cited node.
    const pathNodes = new Set();
    const pathEdges = new Set();
    const companies = new Set();

    if (targetCompanyNode) {
      pathNodes.add(targetCompanyNode.id);
      companies.add(targetCompanyNode.id);
    }

    const incidentTo = (id) => this.allLinks.filter((l) => l.source.id === id || l.target.id === id);
    const addCompanyEdge = (filingId) => {
      for (const fl of incidentTo(filingId)) {
        const other = fl.source.id === filingId ? fl.target : fl.source;
        if (fl.relation === "SUBMITTED" || fl.relation === "FILED" || other.isCompany) {
          pathEdges.add(EDGE_KEY(fl));
          pathNodes.add(other.id);
          if (other.isCompany) companies.add(other.id);
        }
      }
    };

    for (const id of citedIds) {
      const node = this.byId.get(id);
      if (!node) continue;
      pathNodes.add(node.id);
      if (node.isCompany) {
        companies.add(node.id);
        continue;
      }

      if (node.type === "Segment") {
        // Segment ← metric, then metric → filing → company.
        for (const l of incidentTo(node.id)) {
          if (l.relation !== "DISAGGREGATED_BY") continue;
          const metric = l.source.id === node.id ? l.target : l.source;
          pathEdges.add(EDGE_KEY(l));
          pathNodes.add(metric.id);
          for (const ml of incidentTo(metric.id)) {
            const filing = ml.source.id === metric.id ? ml.target : ml.source;
            const leadsToFiling =
              ml.relation === "REPORTS_METRIC" || filing.type === "Filing" || filing.type === "Document";
            if (!leadsToFiling) continue;
            pathEdges.add(EDGE_KEY(ml));
            pathNodes.add(filing.id);
            addCompanyEdge(filing.id);
          }
        }
      }

      if (node.type === "FinancialMetric" || node.type === "DocumentChunk" || node.type === "DisclosureEvent") {
        for (const l of incidentTo(node.id)) {
          const other = l.source.id === node.id ? l.target : l.source;
          const leadsToFiling =
            l.relation === "REPORTS_METRIC" ||
            l.relation === "CONTAINS_CHUNK" ||
            l.relation === "DISCLOSES_EVENT" ||
            other.type === "Filing" ||
            other.type === "Document";
          if (!leadsToFiling) continue;
          pathEdges.add(EDGE_KEY(l));
          pathNodes.add(other.id);
          if (other.isCompany) companies.add(other.id);
          else addCompanyEdge(other.id);
        }
      }

      if (node.type === "Filing" || node.type === "Document") {
        addCompanyEdge(node.id);
      }
    }

    // 3. Keep any relationship the server sent that connects two path nodes.
    for (const re of result.graph?.edges || []) {
      const sId = String(re.source?.id || re.source);
      const tId = String(re.target?.id || re.target);
      if (!pathNodes.has(sId) || !pathNodes.has(tId)) continue;
      for (const l of this.allLinks) {
        if ((l.source.id === sId && l.target.id === tId) || (l.source.id === tId && l.target.id === sId)) {
          pathEdges.add(EDGE_KEY(l));
        }
      }
    }

    // 4. A targeted company should still be joined to the filings it rests on.
    if (targetCompanyNode) {
      for (const nId of pathNodes) {
        if (nId === targetCompanyNode.id) continue;
        const n = this.byId.get(nId);
        if (!n || (n.type !== "Filing" && n.type !== "Document")) continue;
        for (const l of this.allLinks) {
          if (l.source.id === targetCompanyNode.id && l.target.id === nId) pathEdges.add(EDGE_KEY(l));
          else if (l.target.id === targetCompanyNode.id && l.source.id === nId) pathEdges.add(EDGE_KEY(l));
        }
      }
    }

    // Every company that owns a node on the path stays on the path, no matter
    // how few direct connections it contributed. A company that was cited stays
    // on the answer whatever its degree, because dropping it is what makes an
    // answer silently lose one of the companies it is about.
    for (const nId of [...pathNodes]) {
      const n = this.byId.get(nId);
      if (n?.clusterId) companies.add(n.clusterId);
    }
    for (const companyId of companies) {
      if (this.byId.has(companyId)) pathNodes.add(companyId);
    }

    // A relationship between two companies that are both in the answer is part
    // of the answer, so keep it whenever the corpus has it. This runs after the
    // company set is final, otherwise a cross-company edge could be dropped by
    // a filter that did not yet know the other end was involved.
    for (const l of this.allLinks) {
      const s = l.source, t = l.target;
      if (!s?.isCompany || !t?.isCompany) continue;
      if (!companies.has(s.id) || !companies.has(t.id)) continue;
      pathEdges.add(EDGE_KEY(l));
      pathNodes.add(s.id);
      pathNodes.add(t.id);
    }

    // An involved company with no surviving edge still gets its bench, plus a
    // link to the nearest cited filing so it is not a floating label. Ordering
    // matters: a company that owns a filing on the path keeps its real
    // submission edge, and this only fills a genuine gap.
    for (const companyId of companies) {
      if ([...pathEdges].some((k: any) => k.includes(companyId))) continue;
      let best = null;
      for (const nId of pathNodes) {
        if (nId === companyId) continue;
        const n = this.byId.get(nId);
        if (!n || n.type !== "Filing") continue;
        if (!best || n.degree > best.degree) best = n;
      }
      if (best) {
        for (const l of this.allLinks) {
          if ((l.source.id === companyId && l.target.id === best.id) ||
              (l.target.id === companyId && l.source.id === best.id)) {
            pathEdges.add(EDGE_KEY(l));
            break;
          }
        }
      }
    }

    this.answerPathNodes = pathNodes;
    this.answerPathEdges = pathEdges;
    this.answerCompanyIds = companies;
    this.cited = citedIds;
    this.searchPathNodes = null;
    this.searchPathEdges = null;
    this.searchPathTargetId = null;

    // Re-run the filter against the smaller set. Deliberately no `reseed`: the
    // answer is a filtered view of the same layout, so every company keeps the
    // bench position it already had in the main graph. Re-seeding here was what
    // produced a fresh radial arrangement around the queried company instead of
    // the cluster layout on screen.
    this.#filterAndApply();
    this.#startFlow(this.links.filter((l) => this.answerPathEdges.has(EDGE_KEY(l))));

    setTimeout(() => this.#frameAnswerClusters(), 260);
  }

  /**
   * Frame every company bench the answer touches, as one group.
   *
   * Framing the answer as a set of benches rather than a set of nodes is what
   * keeps a multi-company answer from being magnified into a single knot: the
   * per-cluster padding is part of the bounds, and the zoom is capped so a small
   * answer is never blown up across the whole screen.
   */
  #frameAnswerClusters() {
    if (this.disposed || !this.answerPathNodes || this.answerPathNodes.size === 0) return;
    const { width, height } = this.#size();
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    let count = 0;

    const grow = (x, y, r) => {
      minX = Math.min(minX, x - r); maxX = Math.max(maxX, x + r);
      minY = Math.min(minY, y - r); maxY = Math.max(maxY, y + r);
    };

    // The benches first: an involved company stays on screen even when it
    // contributed only one node, and the ring is what the eye reads as the
    // company's footprint.
    for (const id of this.answerCompanyIds) {
      const cluster = this.companyClusters.get(id);
      if (!cluster || !Number.isFinite(cluster.cx)) continue;
      grow(cluster.cx, cluster.cy, (cluster.radius || 90) + 46);
      count++;
    }

    // Then any answer node that sits outside its bench (a shared entity).
    for (const id of this.answerPathNodes) {
      const n = this.byId.get(id);
      if (!n || !Number.isFinite(n.x)) continue;
      grow(n.x, n.y, (n.r || 8) + 44);
      count++;
    }

    if (count === 0) return;

    const spanX = Math.max(240, maxX - minX);
    const spanY = Math.max(240, maxY - minY);
    const k = Math.max(0.4, Math.min(1.1, 0.94 * Math.min(width / spanX, height / spanY)));
    const tx = width / 2 - ((minX + maxX) / 2) * k;
    const ty = height / 2 - ((minY + maxY) / 2) * k;

    this.#setViewSmooth(tx, ty, k);
  }

  /** Drop the answer filter and return to the full graph. */
  clearAnswerHighlight() {
    this.answerPathNodes = null;
    this.answerPathEdges = null;
    this.answerCompanyIds = new Set();
    this.cited = new Set();
    this.selected = null;
    this.searchPathNodes = null;
    this.searchPathEdges = null;
    this.searchPathTargetId = null;
    if (this.inspectorEl) this.inspectorEl.hidden = true;
    this.#stopFlow();
    // No reseed here either: clearing the answer returns the nodes to the
    // positions the exploration layout already settled on, so the graph comes
    // back exactly as the user left it instead of scattering again.
    this.#filterAndApply();
    this.fit();
  }

  /**
   * Assign every entity to exactly one company cluster and give that company
   * a single accent colour. Colour is keyed off the sorted ticker order, so a
   * company keeps the same colour across reloads instead of shifting when the
   * server returns rows in a different order.
   */
  #partitionCompanyClusters() {
    const companies = this.allNodes.filter((n) => n.isCompany);
    this.companyClusters.clear();

    for (const n of this.allNodes) {
      n.clusterId = null;
      n.companyId = null;
      n.companyName = null;
      n.companyColor = null;
      n.nodeColor = null;
    }

    const ordered = [...companies].sort((a, b) => a.id.localeCompare(b.id));
    ordered.forEach((c, i) => {
      c.clusterId = c.id;
      c.companyId = c.id;
      c.ticker = c.id;
      c.companyColor = ACCENT;
      this.companyClusters.set(c.id, {
        ticker: c.id,
        name: c.name,
        color: c.companyColor,
        nodes: new Set([c.id]),
        radius: 0,
        cx: null,
        cy: null,
      });
    });

    // Filings hang directly off the company that submitted them.
    for (const link of this.allLinks) {
      if (link.relation !== "SUBMITTED" && link.relation !== "FILED") continue;
      const company = link.source.isCompany ? link.source : (link.target.isCompany ? link.target : null);
      if (!company?.clusterId) continue;
      const filing = company === link.source ? link.target : link.source;
      filing.clusterId = company.clusterId;
      this.companyClusters.get(company.clusterId)?.nodes.add(filing.id);
    }

    // Metrics, segments and events hang off a filing, so they inherit it.
    for (const link of this.allLinks) {
      if (!["REPORTS_METRIC", "DISCLOSES_EVENT", "CONTAINS_CHUNK"].includes(link.relation)) continue;
      const filing = link.source.type === "Filing" || link.source.type === "Document"
        ? link.source
        : (link.target.type === "Filing" || link.target.type === "Document" ? link.target : null);
      if (!filing?.clusterId) continue;
      const leaf = filing === link.source ? link.target : link.source;
      if (leaf.clusterId) continue;
      leaf.clusterId = filing.clusterId;
      leaf.sourceFiling = filing.name;
      this.companyClusters.get(filing.clusterId)?.nodes.add(leaf.id);
    }

    // Segments are disaggregated from a metric, which already has a company.
    for (const link of this.allLinks) {
      if (link.relation !== "DISAGGREGATED_BY") continue;
      const metric = link.source.clusterId ? link.source : (link.target.clusterId ? link.target : null);
      if (!metric?.clusterId) continue;
      const segment = metric === link.source ? link.target : link.source;
      if (segment.clusterId) continue;
      segment.clusterId = metric.clusterId;
      this.companyClusters.get(metric.clusterId)?.nodes.add(segment.id);
    }

    // Colours last, now that ownership is settled.
    for (const n of this.allNodes) {
      const cluster = n.clusterId ? this.companyClusters.get(n.clusterId) : null;
      if (!cluster) continue;
      n.companyId = cluster.ticker;
      n.companyName = cluster.name;
      n.companyColor = cluster.color;
      // Colour follows the entity type, not the company.
      n.nodeColor = n.isCompany ? ACCENT : typeColor(n);
    }
  }

  /* ── Rendered Subset ───────────────────────────────────────────────────── */

  #filterAndApply({ reseed = false } = {}) {
    const answering = !!(this.answerPathNodes && this.answerPathNodes.size > 0);

    // In answer state the subgraph is the spec: unrelated nodes, hidden types
    // and the company filter all stand aside so the answer is never partially
    // filtered out by a control left over from exploration.
    this.nodes = this.allNodes.filter((n) => {
      if (answering) return this.answerPathNodes.has(n.id);
      if (this.hiddenTypes.has(String(n.type).toLowerCase())) return false;
      if (this.companyFilter !== "ALL") {
        if (n.clusterId && n.clusterId !== this.companyFilter) return false;
        if (n.isCompany && n.id !== this.companyFilter) return false;
      }
      return this.#passesDocFilters(n);
    });

    // "Connected only": keep the selected node and what touches it directly.
    if (!answering && this.connectedOnly && this.selected && this.byId.has(this.selected)) {
      const near = new Set([this.selected]);
      for (const l of this.allLinks) {
        if (l.source.id === this.selected) near.add(l.target.id);
        else if (l.target.id === this.selected) near.add(l.source.id);
      }
      this.nodes = this.nodes.filter((n) => near.has(n.id));
    }

    const active = new Set(this.nodes.map((n) => n.id));
    this.links = this.allLinks.filter((l) => {
      if (!active.has(l.source.id) || !active.has(l.target.id)) return false;
      if (answering) return this.answerPathEdges.has(EDGE_KEY(l));
      return !this.hiddenRelations.has(l.relation);
    });

    // Positions carry across filters: a node that was already placed keeps its
    // spot, which is what makes an answer read as the same layout with less in
    // it rather than as a newly drawn diagram. `reseed` stays available for
    // callers that genuinely want a fresh scatter.
    if (reseed) {
      for (const n of this.nodes) {
        n.x = null;
        n.y = null;
        n._initialized = false; // Allow re-initialization on reseed
      }
    }

    // Seed any node that does not have a position yet. Existing nodes keep
    // theirs, so filtering to an answer does not re-arrange the layout.
    this.#seedClusters();
    this.#buildSimulation();
    this.#draw();
    this.#run();
    this.emitStatus();
  }

  /* Document-type and reporting-period filters. A filing carries both in its
   * name/description ("10-Q FY2026 (Q1)"); a metric carries its own fiscal
   * year ("Apple Inc (FY2020)"), so the period filter reads it directly, and
   * the document-type filter hides a metric only when every filing that
   * reports it is hidden. Nodes with no such field are never hidden by them. */
  #passesDocFilters(n) {
    if (this.docTypeFilter === "ALL" && this.periodFilter === "ALL") return true;
    if (n.isCompany) return true;
    if (this.periodFilter !== "ALL") {
      const fy = fiscalYearOf(n);
      if (fy && fy !== this.periodFilter) return false;
    }
    if (this.docTypeFilter !== "ALL") {
      if (n.type === "Filing") return formOf(n) === this.docTypeFilter;
      const filings = this.allLinks
        .map((l) => (l.source.id === n.id ? l.target : l.target.id === n.id ? l.source : null))
        .filter((o) => o && o.type === "Filing");
      if (filings.length && !filings.some((f) => formOf(f) === this.docTypeFilter)) return false;
    }
    return true;
  }

  /** Counts and context for the status chip under the canvas. */
  emitStatus() {
    const filings = this.nodes.filter((n) => n.type === "Filing");
    const years = [...new Set(this.nodes.map(fiscalYearOf).filter(Boolean))].sort();
    const sel = this.selected ? this.byId.get(this.selected) : null;
    let company = "All companies";
    if (sel) company = sel.companyName || (sel.isCompany ? sel.name : sel.companyId) || company;
    else if (this.companyFilter !== "ALL") company = this.byId.get(this.companyFilter)?.name || this.companyFilter;
    else if (this.nodes.filter((n) => n.isCompany).length === 1) company = this.nodes.find((n) => n.isCompany).name;
    let period = null;
    if (this.periodFilter !== "ALL") period = `FY${this.periodFilter}`;
    else if (years.length) period = years.length > 1 ? `FY${years[0]}–FY${years[years.length - 1]}` : `FY${years[0]}`;
    this.handlers.onStatus?.({
      nodes: this.nodes.length,
      links: this.links.length,
      totalNodes: this.allNodes.length,
      totalLinks: this.allLinks.length,
      filings: filings.length,
      company,
      selectedName: sel?.name || null,
      period,
      filtered: this.nodes.length < this.allNodes.length,
      connectedOnly: this.connectedOnly,
    });
  }

  /* ── Angular Cluster Seeding ────────────────────────────────────────────── */

  /**
   * Give every company a slot on a grid, then place its members in rings around
   * the node they actually connect to.
   *
   * A child is not scattered randomly: siblings are spread at even angular
   * intervals around their parent, and each ring sits on the outward side of
   * the cluster. That gives the organic, hand-arranged look of Obsidian's graph
   * while keeping a company's membership unmistakably together.
   *
   * Existing positions are never overwritten. A re-fetch, a filter change or an
   * answer overlay therefore keeps the layout the reader is already looking at
   * and only seeds the nodes that are genuinely new.
   */
  #seedClusters() {
    const { width, height } = this.#size();
    const cx = width / 2;
    const cy = height / 2;

    const groups = new Map();
    for (const n of this.nodes) {
      const key = n.clusterId || "__shared__";
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(n);
    }

    const ordered = [...groups.keys()]
      .filter((k) => k !== "__shared__" && this.companyClusters.has(k))
      .sort((a, b) => a.localeCompare(b));

    // A roughly square arrangement: four companies read as two rows of two,
    // six as three rows of two, and so on.
    const cols = Math.max(1, Math.ceil(Math.sqrt(ordered.length)));
    const rows = Math.max(1, Math.ceil(ordered.length / cols));
    const stepX = cols === 1 ? 0 : (width / (cols + 0.4)) * 0.88;
    const stepY = rows === 1 ? 0 : (height / (rows + 0.4)) * 0.88;

    // A cluster may not be wider than the gap between slots, or two companies
    // would overlap before the collision force ever ran.
    const radiusCap = Math.max(46, 0.5 * Math.min(stepX || width, stepY || height) - 46);

    const slots = new Map();

    ordered.forEach((key, i) => {
      const cluster = this.companyClusters.get(key);
      const members = groups.get(key) || [];
      const hub = members.find((n) => n.isCompany) || this.byId.get(key);
      const col = i % cols;
      const row = Math.floor(i / cols);

      // A company that already has a position keeps it. Only a brand-new
      // company is given a fresh grid slot.
      const hasHubPosition = hub && Number.isFinite(hub.x) && Number.isFinite(hub.y);
      // Obsidian-style: companies sit evenly on a ring around the centre (one
      // company sits in the middle), so the whole graph reads as one shape.
      const ringR = ordered.length === 1 ? 0 : Math.max(130, 48 * ordered.length);
      const ang = (2 * Math.PI * i) / Math.max(1, ordered.length) - Math.PI / 2;
      const gx = hasHubPosition ? hub.x : cx + Math.cos(ang) * ringR;
      const gy = hasHubPosition ? hub.y : cy + Math.sin(ang) * ringR;

      // Cluster radius grows with membership, so a big company gets room and a
      // small one stays a tight knot — up to the cap above.
      const fanout = Math.max(members.length, cluster.nodes.size);
      cluster.radiusCap = radiusCap;
      cluster.radius = Math.min(radiusCap, 54 + 24 * Math.sqrt(fanout));
      cluster.benchRadius = cluster.radius;
      cluster.cx = gx;
      cluster.cy = gy;
      if (!Number.isFinite(cluster.ax)) { cluster.ax = gx; cluster.ay = gy; }

      slots.set(key, { x: gx, y: gy, radius: cluster.radius, members });

      if (hub) {
        hub.slotX = gx;
        hub.slotY = gy;
        if (!Number.isFinite(hub.x) || !Number.isFinite(hub.y)) {
          hub.x = gx;
          hub.y = gy;
          hub._initialized = true;
        }
      }
      for (const n of members) {
        n.slotX = gx;
        n.slotY = gy;
      }
    });

    // Place the members of each company, one depth at a time, so a child can
    // be positioned relative to a parent that has already been placed.
    for (const [key, slot] of slots) {
      const members = slot.members;
      if (!members.length) continue;

      const hub = members.find((n) => n.isCompany) || this.byId.get(key);
      const inCluster = new Map(members.map((n) => [n.id, n]));
      const adj: any = new Map(members.map((n) => [n.id, []]));
      for (const l of this.links) {
        const s = l.source.id;
        const t = l.target.id;
        if (!inCluster.has(s) || !inCluster.has(t)) continue;
        adj.get(s).push(t);
        adj.get(t).push(s);
      }

      // Breadth-first from the company: hub → filing → metric/event → segment.
      const depth = new Map();
      const parentOf = new Map();
      const queue = [];
      if (hub) {
        depth.set(hub.id, 0);
        queue.push(hub.id);
      }
      while (queue.length) {
        const id = queue.shift();
        const d = depth.get(id);
        for (const nb of adj.get(id) || []) {
          if (depth.has(nb)) continue;
          depth.set(nb, d + 1);
          parentOf.set(nb, id);
          queue.push(nb);
        }
      }

      // Anything the visible links did not reach still belongs to the company;
      // hang it directly off the hub rather than leaving it unanchored.
      for (const n of members) {
        if (n === hub || depth.has(n.id)) continue;
        depth.set(n.id, 1);
        if (hub) parentOf.set(n.id, hub.id);
      }

      const maxDepth = Math.max(1, ...depth.values());
      for (let d = 1; d <= maxDepth; d++) {
        const atDepth = members.filter((n) => depth.get(n.id) === d);
        if (!atDepth.length) continue;

        const byParent = new Map();
        for (const n of atDepth) {
          const pid = parentOf.get(n.id) || hub?.id || "__none__";
          if (!byParent.has(pid)) byParent.set(pid, []);
          byParent.get(pid).push(n);
        }

        for (const [pid, kids] of byParent) {
          const parent = inCluster.get(pid) || hub;
          const px = Number.isFinite(parent?.x) ? parent.x : slot.x;
          const py = Number.isFinite(parent?.y) ? parent.y : slot.y;

          // Children fan outward from the company, never back across it.
          const baseAngle = parent && parent !== hub
            ? Math.atan2(py - slot.y, px - slot.x)
            : -Math.PI / 2 + hashUnit(key) * 0.35;

          kids.sort((a, b) => a.id.localeCompare(b.id));
          const n = kids.length;
          const ring = d === 1
            ? Math.max(34, slot.radius * 0.52)
            : Math.min(104, 26 + 8 * Math.sqrt(n));

          // Small families get an arc on the outward side; large ones use the
          // full circle so no two labels are forced into the same wedge.
          const fullCircle = n > 5;
          const spread = fullCircle
            ? Math.PI * 2
            : Math.min(Math.PI * 1.5, Math.PI * 0.55 + n * 0.24);
          const start = fullCircle
            ? baseAngle + hashUnit(`${pid}:a`) * 0.3
            : baseAngle - spread / 2;

          kids.forEach((kid, j) => {
            const angle = n === 1 ? baseAngle : start + (j / (n - 1)) * spread;
            kid.parentId = pid;
            kid.parentAngle = angle;
            kid.parentRadius = ring;
            kid.slotX = px;
            kid.slotY = py;

            if (Number.isFinite(kid.x) && Number.isFinite(kid.y)) return;
            const jitter = (hashUnit(`${kid.id}:j`) - 0.5) * 3;
            kid.x = px + Math.cos(angle) * ring + jitter;
            kid.y = py + Math.sin(angle) * ring + jitter;
            kid._initialized = true;
          });
        }
      }
    }

    // Shared entities have no company to belong to. They get the middle of the
    // canvas with no anchor of their own, so collision keeps them out of the
    // way without inventing a company for them.
    for (const n of groups.get("__shared__") || []) {
      n.slotX = cx;
      n.slotY = cy;
      if (Number.isFinite(n.x) && Number.isFinite(n.y)) continue;
      const angle = hashUnit(n.id) * Math.PI * 2;
      const radius = 30 + hashUnit(`${n.id}:s`) * 90;
      n.x = cx + Math.cos(angle) * radius;
      n.y = cy + Math.sin(angle) * radius;
      n._initialized = true;
    }
  }

  /* ── 2D Force Simulation ───────────────────────────────────────────────── */

  #buildSimulation() {
    this.simulation?.stop();

    const { width, height } = this.#size();
    const cx = width / 2;
    const cy = height / 2;
    const p = this.physics;

    // Any node that still has no position (a brand-new shared entity, say)
    // gets a deterministic starting point. Nodes that were seeded keep it.
    this.nodes.forEach((d) => {
      if (!Number.isFinite(d.x) || !Number.isFinite(d.y)) {
        const angle = hashUnit(d.id) * Math.PI * 2;
        const radius = 24 + hashUnit(`${d.id}:r`) * Math.min(width, height) * 0.22;
        d.x = cx + Math.cos(angle) * radius;
        d.y = cy + Math.sin(angle) * radius;
      }
      d.vx = 0;
      d.vy = 0;
      d._initialized = true;
    });

    const answering = !!(this.answerPathNodes && this.answerPathNodes.size > 0);
    const pad = answering ? 18 : 4;

    const linkForce = d3.forceLink(this.links)
      .id((d) => d.id)
      .distance((l) => this.#linkLength(l))
      .strength((l) => this.#linkStrength(l));

    // Repulsion scales with importance: companies and filings push hard so
    // their neighbourhoods keep apart, figures push gently so they fan out
    // evenly around their filing instead of clumping.
    const chargeForce = d3.forceManyBody()
      .strength((d) => {
        const base = Math.abs(p.repulsion) / 150; // 1 at the default
        if (d.isCompany) return -300 * base;
        if (d.type === "Filing") return -150 * base;
        return -34 * base;
      })
      .distanceMax(p.repulsionRadius + 120)
      .theta(0.9);

    // Each node leans toward its company's anchor: a soft tether, so company
    // neighbourhoods stay distinct without being boxed in.
    const tether = (axis) => {
      const gravity = p.gravity;
      return d3[axis === "x" ? "forceX" : "forceY"]((d) => {
        const c = this.companyClusters.get(d.clusterId);
        const key = axis === "x" ? "ax" : "ay";
        return Number.isFinite(c?.[key]) ? c[key] : (axis === "x" ? cx : cy);
      }).strength((d) => (d.isCompany ? gravity * 2.4 : gravity * 0.35));
    };

    const collideForce = d3.forceCollide()
      .radius((d) => this.#collisionRadius(d, pad))
      .iterations(2)
      .strength(0.95);

    this.simulation = d3.forceSimulation(this.nodes)
      // Elastic links: connected nodes pull toward each other at linkDistance.
      .force("link", linkForce)
      // Repulsion: nodes push each other away (charge force).
      .force("charge", chargeForce)
      // Collision: nodes behave like circles that cannot overlap.
      .force("collide", collideForce)
      // Centre gravity: gentle pull toward the canvas centre so the graph does
      // not drift away.
      .force("x", tether("x"))
      .force("y", tether("y"))
      .alphaDecay(Math.max(0.005, Math.min(0.1, 1 - p.cooling)))
      .velocityDecay(p.velocityDecay)
      .stop();

    // Run the forces toward convergence before the first paint. Large graphs
    // get a smaller synchronous budget and finish settling in the animation
    // loop, so a filter change never blocks the main thread for long.
    const settleTicks = this.nodes.length > 220 ? 200 : SETTLE_TICKS;
    for (let i = 0; i < settleTicks; i++) {
      if (this.simulation.alpha() <= this.simulation.alphaMin()) break;
      this.simulation.tick();
    }

    if (this.simulation.alpha() <= this.simulation.alphaMin()) this.simulation.alpha(0);
    this.simulation.stop();
  }

  /** Ideal length of one relationship, honouring the live physics slider. */
  #linkLength(link) {
    const base = linkDistance(link.relation);
    const scale = Math.max(0.2, (this.physics.linkDistance || 70) / 70);
    return Math.max(18, base * scale * this.linkScale);
  }

  /** Elasticity of one relationship. Structural edges hold their cluster. */
  #linkStrength(link) {
    const base = this.physics.linkStrength;
    const structural = link.relation === "SUBMITTED" || link.relation === "FILED";
    return structural ? 0.55 : Math.max(base, 0.85);
  }

  /** Collision radius for one node, with a little extra breathing room. */
  #collisionRadius(node, pad) {
    const base = (node.r || 9) * this.physics.collision + pad;
    return node.isCompany ? base + 6 : base;
  }

  /* ── Render Loop ───────────────────────────────────────────────────────── */

  #run() {
    if (this.frame) cancelAnimationFrame(this.frame);
    if (!this.simulation) {
      this.frame = null;
      return;
    }

    const loop = () => {
      if (this.disposed || !this.simulation) {
        this.frame = null;
        return;
      }

      this.simulation.tick();
      this.#updatePositions();

      // Labels are the expensive part; a few times a second is plenty while
      // things are still moving.
      if ((this.tickCount = (this.tickCount || 0) + 1) % 8 === 0) {
        this.#computeLabelPlacements();
      }

      // Natural cooling: alpha decays every tick. Once it falls below the
      // threshold the graph is at rest and the render loop shuts itself down.
      if (this.simulation.alpha() <= this.simulation.alphaMin()) {
        this.simulation.alpha(0);
        this.#computeLabelPlacements();
        this.frame = null;
        if (this.autoFit && !this.selected) this.fit(); // settled: frame the finished layout
        return;
      }

      this.frame = requestAnimationFrame(loop);
    };

    this.frame = requestAnimationFrame(loop);
  }

  /** Warm the simulation back up and make sure the render loop is running. */
  #reheat(alpha = 0.5) {
    if (!this.simulation) return;
    this.simulation.alpha(Math.max(this.simulation.alpha(), alpha));
    if (!this.frame) this.#run();
  }

  /**
   * Angular/radial clustering force applied each tick.
   *
   * Companies are held near their grid slot, which keeps a neighbourhood
   * stable. Every other node is anchored to the node it actually connects to:
   * a radial spring holds the sibling ring at its seeded radius, and a small
   * tangential force keeps siblings evenly spaced as the parent moves. The
   * result is organic rather than a rigid starburst.
   */
  #applyClusterForces(alpha) {
    for (const d of this.nodes) {
      if (!Number.isFinite(d.x) || !Number.isFinite(d.y)) continue;

      if (d.isCompany) {
        const slotX = d.slotX;
        const slotY = d.slotY;
        if (!Number.isFinite(slotX) || !Number.isFinite(slotY)) continue;
        // Stronger hub spring: keeps company hubs stable on their grid slots
        // even as alpha decays, so clusters don't drift apart over long runs.
        // Dragged companies are exempt (d.fx/fy set during the gesture).
        if (d.fx == null && d.fy == null) {
          d.vx += (slotX - d.x) * 0.09 * alpha;
          d.vy += (slotY - d.y) * 0.09 * alpha;
        }
        continue;
      }

      // Obsidian layout: members float freely on link + charge forces. The
      // seeded rings are only a starting point, not a shape to hold.
      const parent = null;
      const hasParent = false;

      if (hasParent) {
        const dx = parent.x - d.x;
        const dy = parent.y - d.y;
        const dist = Math.hypot(dx, dy);
        if (dist < 0.001) continue;

        const rest = d.parentRadius || 48;
        const radial = ((dist - rest) / Math.max(rest, 1)) * 0.045 * alpha;
        d.vx += (dx / dist) * dist * radial;
        d.vy += (dy / dist) * dist * radial;

        // Tangential alignment: ease the node toward its seeded angle.
        if (Number.isFinite(d.parentAngle) && dist > 6) {
          const current = Math.atan2(d.y - parent.y, d.x - parent.x);
          let delta = d.parentAngle - current;
          while (delta > Math.PI) delta -= Math.PI * 2;
          while (delta < -Math.PI) delta += Math.PI * 2;
          const tx = -(d.y - parent.y) / dist;
          const ty = (d.x - parent.x) / dist;
          const angular = delta * dist * 0.02 * alpha;
          d.vx += tx * angular;
          d.vy += ty * angular;
        }
        continue;
      }

      // A shared entity has no parent: hold it near its own soft anchor.
      const slotX = d.slotX;
      const slotY = d.slotY;
      if (!Number.isFinite(slotX) || !Number.isFinite(slotY)) continue;
      d.vx += (slotX - d.x) * 0.02 * alpha;
      d.vy += (slotY - d.y) * 0.02 * alpha;
    }
  }

  /**
   * Keep company hubs apart.
   *
   * Collision handles the dots, but two large neighbourhoods can still drift
   * into each other. This pushes the hubs apart along the line between them
   * without moving any individual member, so clusters stay recognisably
   * separate while their shapes remain free to settle.
   */
  #separateCompanyHubs(alpha) {
    const companies = this.nodes.filter(
      (d) => d.isCompany && Number.isFinite(d.x) && Number.isFinite(d.y)
    );
    for (let i = 0; i < companies.length; i++) {
      const a = companies[i];
      for (let j = i + 1; j < companies.length; j++) {
        const b = companies[j];
        const dx = b.x - a.x;
        const dy = b.y - a.y;
        const dist = Math.hypot(dx, dy);
        if (dist < 0.001) continue;

        const minDist = (a.r || 9) * 2.6 + (b.r || 9) * 2.6 + 48;
        if (dist >= minDist) continue;

        const push = ((minDist - dist) / minDist) * 0.9 * alpha;
        const nx = dx / dist;
        const ny = dy / dist;
        a.vx -= nx * push * dist * 0.5;
        a.vy -= ny * push * dist * 0.5;
        b.vx += nx * push * dist * 0.5;
        b.vy += ny * push * dist * 0.5;
      }
    }
  }

  /**
   * Keep nodes from drifting out of their own company's neighbourhood.
   *
   * Members are clamped to a generous boundary around their cluster centre.
   * Company hubs are clamped back toward their slot if they drift too far --
   * strong enough to keep hubs stable, weak enough to let a drag override it.
   * The boundary is deliberately wider than the seeded bench so the cluster
   * keeps its organic shape while a stray node cannot end up in another
   * company's blob.
   */
  #constrainToBenches() {
    // Obsidian-style layout is free-form: links and the soft company tether
    // shape it, so nothing is clamped into a fixed radius any more.
    return;
    // eslint-disable-next-line no-unreachable
    for (const n of this.nodes) {
      if (n === this._draggedNode || n.fx != null || n.fy != null) continue;
      if (!Number.isFinite(n.x) || !Number.isFinite(n.y)) continue;

      const cluster = this.companyClusters.get(n.clusterId);
      const limit = cluster?.benchRadius;
      if (!limit || !Number.isFinite(cluster.cx) || !Number.isFinite(cluster.cy)) continue;

      // Company hubs: clamp back toward their slot if they drift too far.
      // Generous boundary so the hub can still move with the simulation, but
      // it never wanders far enough to decouple from its own cluster.
      if (n.isCompany) {
        const maxR = limit * 1.6;
        const dx = n.x - cluster.cx;
        const dy = n.y - cluster.cy;
        const d = Math.hypot(dx, dy);
        if (d > maxR && d !== 0) {
          const k = maxR / d;
          n.x = cluster.cx + dx * k;
          n.y = cluster.cy + dy * k;
          const nx = dx / d;
          const ny = dy / d;
          const outward = n.vx * nx + n.vy * ny;
          if (outward > 0) {
            n.vx -= outward * nx;
            n.vy -= outward * ny;
          }
        }
        continue;
      }

      // Members are only reined in if they wander far from their company, so
      // a cluster keeps an organic shape instead of a packed disc.
      const maxR = limit * 4;
      const dx = n.x - cluster.cx;
      const dy = n.y - cluster.cy;
      const d = Math.hypot(dx, dy);
      if (d <= maxR || d === 0) continue;

      const k = maxR / d;
      n.x = cluster.cx + dx * k;
      n.y = cluster.cy + dy * k;

      const nx = dx / d;
      const ny = dy / d;
      const outward = n.vx * nx + n.vy * ny;
      if (outward > 0) {
        n.vx -= outward * nx;
        n.vy -= outward * ny;
      }
    }
  }

  #updatePositions() {
    this.#constrainToBenches();

    this.layerEdges.selectAll("path.g-edge").attr("d", (l) => this.#edgePath(l));
    this.layerEdgeFlow.selectAll("path.g-edge-flow").attr("d", (l) => this.#edgePath(l));
    this.layerNodes.selectAll("g.g-node").attr("transform", (d) => `translate(${d.x || 0},${d.y || 0})`);

    // Each bench is centred on its company, so keep that centre current for
    // answer framing. There is no ring drawn around the company any more, but
    // the centre is still what the answer view aims the viewport at.
    for (const node of this.nodes) {
      if (!node.isCompany) continue;
      const cluster = this.companyClusters.get(node.clusterId);
      if (!cluster) continue;
      cluster.cx = node.x;
      cluster.cy = node.y;
    }
  }

  /* ── Hop Computation for Answering & RAG Citations ─────────────────────── */

  #computeHopDistances() {
    if (!this.seeds.size && !this.cited.size) {
      this.hopCache.clear();
      return;
    }

    const queue = [];
    const distances = new Map();

    for (const id of [...this.seeds, ...this.cited]) {
      if (!distances.has(id)) {
        distances.set(id, 0);
        queue.push({ id, dist: 0 });
      }
    }

    const adj = new Map();
    for (const node of this.allNodes) adj.set(node.id, []);
    for (const link of this.allLinks) {
      adj.get(link.source.id)?.push(link.target.id);
      adj.get(link.target.id)?.push(link.source.id);
    }

    while (queue.length) {
      const { id, dist } = queue.shift();
      if (dist >= this.maxHops) continue;
      for (const neighbor of adj.get(id) || []) {
        if (!distances.has(neighbor) || distances.get(neighbor) > dist + 1) {
          distances.set(neighbor, dist + 1);
          queue.push({ id: neighbor, dist: dist + 1 });
        }
      }
    }

    this.hopCache = distances;
  }

  /* ── Draw & Data Join ──────────────────────────────────────────────────── */

  #draw() {
    this.#applyView();
    this.#drawFlow();

    let highlightedNodes = null;
    let highlightedEdges = null;

    if (this.answerPathNodes && this.answerPathNodes.size > 0) {
      highlightedNodes = this.answerPathNodes;
      highlightedEdges = this.answerPathEdges;
    } else if (this.searchPathNodes) {
      highlightedNodes = this.searchPathNodes;
      highlightedEdges = this.searchPathEdges;
    } else if (this.selectedEdge && !this.hovered) {
      highlightedNodes = new Set([this.selectedEdge.source.id, this.selectedEdge.target.id]);
      highlightedEdges = new Set([EDGE_KEY(this.selectedEdge)]);
    } else {
      const activeId = this.hovered || this.selected;
      if (activeId) {
        highlightedNodes = new Set([activeId]);
        highlightedEdges = new Set();
        for (const l of this.links) {
          if (l.source.id === activeId || l.target.id === activeId) {
            highlightedEdges.add(EDGE_KEY(l));
            highlightedNodes.add(l.source.id);
            highlightedNodes.add(l.target.id);
          }
        }
      }
    }

    const hasFocus = !!highlightedNodes;
    const answering = !!this.answerPathNodes?.size;

    // Answer-path halo. Only these few edges get one — a blur filter across
    // every edge is the single most expensive thing this canvas could do.
    const glowLinks = this.answerPathEdges
      ? this.links.filter((l) => this.answerPathEdges.has(EDGE_KEY(l)))
      : [];

    this.layerEdgeGlow.selectAll("path.g-edge-glow")
      .data(glowLinks, EDGE_KEY)
      .join(
        (enter) => enter.append("path").attr("class", "g-edge-glow"),
        (update) => update,
        (exit) => exit.remove()
      )
      .attr("d", (l) => this.#edgePath(l))
      .attr("stroke", (l) => l.source.companyColor || "currentColor");

    // Edges.
    this.layerEdges.selectAll("path.g-edge")
      .data(this.links, EDGE_KEY)
      .join(
        (enter) => {
          const path = enter.append("path").attr("class", "g-edge");
          path.append("title");
          return path;
        },
        (update) => update,
        (exit) => exit.remove()
      )
      .attr("d", (l) => this.#edgePath(l))
      .attr("class", (l) => {
        const key = EDGE_KEY(l);
        const isCited = this.cited.has(l.source.id) && this.cited.has(l.target.id);
        return [
          "g-edge",
          `rel-${String(l.relation).toLowerCase()}`,
          this.answerPathEdges?.has(key) ? "is-answer-path" : "",
          this.selectedEdge && EDGE_KEY(this.selectedEdge) === key ? "is-selected" : "",
          isCited ? "is-cited flow" : "",
          hasFocus && highlightedEdges.has(key) ? "is-hot" : "",
          hasFocus && !highlightedEdges.has(key) ? "is-dim" : "",
          l.source.clusterId && l.source.clusterId === l.target.clusterId ? "is-company-edge" : "",
        ].filter(Boolean).join(" ");
      })
      .attr("marker-end", (l) => {
        if (!this.showArrows) return null;
        if (hasFocus && !highlightedEdges.has(EDGE_KEY(l))) return null;
        return answering ? "url(#arrow-hot)" : "url(#arrow)";
      })
      .style("stroke", (l) => {
        if (this.answerPathEdges?.has(EDGE_KEY(l))) return l.source.companyColor || "currentColor";
        if (this.cited.has(l.source.id) && this.cited.has(l.target.id)) return l.source.companyColor || "currentColor";
        const sameCompany = l.source.clusterId && l.source.clusterId === l.target.clusterId;
        return sameCompany ? (l.source.companyColor || "currentColor") : "currentColor";
      })
      .style("stroke-width", (l) => {
        const px = this.answerPathEdges?.has(EDGE_KEY(l)) ? 1.5
          : (l.relation === "SUBMITTED" || l.relation === "FILED") ? 0.8
            : 0.6;
        return `${px * this.linkScale}px`;
      })
      .style("opacity", (l) => {
        if (this.answerPathEdges?.has(EDGE_KEY(l))) return 0.9;
        if (hasFocus) return highlightedEdges.has(EDGE_KEY(l)) ? 0.85 : 0.22;
        if (this.cited.has(l.source.id) && this.cited.has(l.target.id)) return 0.6;
        return 0.38;
      });

    this.layerEdges.selectAll("path.g-edge > title").remove();

    // Wide invisible stroke over each edge: a hairline is unhittable, and the
    // hit target is what lets a relationship be hovered and clicked.
    this.layerEdgeHit.selectAll("path.g-edge-hit")
      .data(this.links, EDGE_KEY)
      .join(
        (enter) => enter.append("path").attr("class", "g-edge-hit")
          .on("pointerenter", (event, l) => this.#showEdgeTooltip(event, l))
          .on("pointermove", (event, l) => this.#showEdgeTooltip(event, l))
          .on("pointerleave", () => this.#hideTooltip())
          .on("click", (event, l) => {
            event.stopPropagation();
            this.selectEdge(l);
          }),
        (update) => update,
        (exit) => exit.remove()
      )
      .attr("d", (l) => this.#edgePath(l));

    // Edge labels only once the view is close enough for them to be readable,
    // or on the focused path.
    const showEdgeLabels = this.links.filter((l) => {
      if (!l.source || !l.target) return false;
      const dist = Math.hypot((l.target.x || 0) - (l.source.x || 0), (l.target.y || 0) - (l.source.y || 0));
      if (dist < (l.source.r || 8) + (l.target.r || 8) + 42) return false;
      // Obsidian shows no link captions; name the links of a focused node only.
      return hasFocus && highlightedEdges.has(EDGE_KEY(l));
    });

    this.layerEdgeLabels.selectAll("text.g-edge-label")
      .data(showEdgeLabels, EDGE_KEY)
      .join(
        (enter) => enter.append("text").attr("class", "g-edge-label").attr("text-anchor", "middle"),
        (update) => update,
        (exit) => exit.remove()
      )
      .attr("x", (l) => this.#edgePoint(l, 0.5).x)
      .attr("y", (l) => this.#edgePoint(l, 0.5).y - 4)
      .text((l) => l.relation.replace(/_/g, " ").toLowerCase());

    // Nodes: one solid circle each.
    const groups = this.layerNodes.selectAll("g.g-node")
      .data(this.nodes, (d) => d.id)
      .join(
        (enter) => {
          const g = enter.append("g").attr("class", "g-node");
          g.append((d) => d3Shape(d)).attr("class", "core");
          g.append("title");
          g.append("text").attr("class", "g-node-label").attr("text-anchor", "middle");
          g.call(this.drag);

          // Mark entering nodes so the CSS entrance animation plays once.
          enter.each(function (d) { d._entrance = true; });

          g.on("pointerenter", (event, d) => {
            this.hovered = d.id;
            this.#showTooltip(event, d);
            this.#draw();
          })
            .on("pointerleave", () => {
              this.hovered = null;
              this.#hideTooltip();
              this.#draw();
            })
            .on("click", (event, d) => {
              event.stopPropagation();
              if (!this.suppressClick) this.selectNode(d.id === this.selected ? null : d.id);
            });
          return g;
        },
        (update) => update,
        (exit) => exit.remove()
      )
      .attr("class", (d) => {
        const isAnswerNode = this.answerPathNodes?.has(d.id);
        const isDim = hasFocus && !highlightedNodes.has(d.id);
        return [
          "g-node",
          `type-${String(d.type).toLowerCase()}`,
          isAnswerNode ? "is-answer-path" : "",
          d.id === this.selected ? "is-selected" : "",
          d.id === this.searchPathTargetId && this.searchPathNodes ? "is-selected" : "",
          d.id === this.hovered ? "is-hovered" : "",
          this.seeds.has(d.id) ? "seed" : "",
          this.cited.has(d.id) ? "cited" : "",
          this.fresh.has(d.id) ? "is-fresh" : "",
          d._entrance ? "is-fresh" : "",
          isDim ? "dim" : "",
          d.isCompany ? "is-root" : "",
        ].filter(Boolean).join(" ");
      })
      .attr("transform", (d) => `translate(${d.x || 0},${d.y || 0})`);

    groups.select(".core")
      .attr("r", (d) => (d.type === "Filing" ? null : Math.max(3, d.r || 7)))
      .attr("x", (d) => (d.type === "Filing" ? -Math.max(3, d.r || 7) : null))
      .attr("y", (d) => (d.type === "Filing" ? -Math.max(3, d.r || 7) : null))
      .attr("width", (d) => (d.type === "Filing" ? 2 * Math.max(3, d.r || 7) : null))
      .attr("height", (d) => (d.type === "Filing" ? 2 * Math.max(3, d.r || 7) : null))
      .attr("rx", (d) => (d.type === "Filing" ? 2.5 : null))
      .attr("fill", (d) => d.nodeColor || typeColor(d.type))
      .attr("stroke", (d) => {
        // Base stroke is set via CSS (var(--bg)), only override for selected/hovered
        if (d.id === this.selected || d.id === this.hovered) {
          return "var(--text)";
        }
        return null; // Let CSS handle base stroke
      })
      .style("filter", "none"); // CSS handles cited glow via .cited class

    groups.select("text.g-node-label")
      .text((d) => (d.name.length > 26 ? `${d.name.slice(0, 25)}…` : d.name));

    groups.select("title")
      .text((d) => `${d.name} (${prettyType(d.type)})${d.description ? `: ${d.description}` : ""}`);

    this.#computeLabelPlacements();

    // Clear entrance animation flags after they've played, so nodes settle
    // into their normal styling. Scheduled once per batch of new nodes.
    if (this.nodes.some((d) => d._entrance) && !this._entranceTimer) {
      this._entranceTimer = setTimeout(() => {
        this._entranceTimer = null;
        let cleared = false;
        for (const d of this.nodes) {
          if (d._entrance) { delete d._entrance; cleared = true; }
        }
        if (cleared) this.#draw();
      }, 600);
    }
  }

  /* ── Label Placement ──────────────────────────────────────────────────── */

  /**
   * Place labels outside their node, searching a ring of candidate offsets and
   * scoring each against three things: other nodes, labels already placed, and
   * the edges leaving this node. Company and answer labels are placed first so
   * they get first refusal on the clearest spot.
   *
   * Node lookup goes through a coarse grid. Walking every node for every
   * candidate is quadratic, which is fine at 40 nodes and not fine at 800.
   */
  #computeLabelPlacements() {
    if (!this.nodes.length) return;

    const k = this.view.k;
    const mode = this.labelsMode;
    const activeId = this.hovered || this.selected;
    const answering = !!this.answerPathNodes?.size;

    // Spatial hash of node positions.
    const CELL = 96;
    const grid = new Map();
    for (const n of this.nodes) {
      const gx = Math.floor((n.x || 0) / CELL);
      const gy = Math.floor((n.y || 0) / CELL);
      const key = `${gx},${gy}`;
      if (!grid.has(key)) grid.set(key, []);
      grid.get(key).push(n);
    }
    const nearby = (x, y) => {
      const gx = Math.floor(x / CELL);
      const gy = Math.floor(y / CELL);
      const out = [];
      for (let i = -1; i <= 1; i++) {
        for (let j = -1; j <= 1; j++) {
          const bucket = grid.get(`${gx + i},${gy + j}`);
          if (bucket) out.push(...bucket);
        }
      }
      return out;
    };

    // Rank decides who gets a label. Rank 1 is the node under the cursor or in
    // the inspector, 2 is the search path, 3 is a company, 4 a filing, 5 a well
    // connected node, 6 the long tail of degree-1 leaves.
    //
    // The tail is capped rather than merely deprioritised. A filing can report
    // 250 metrics whose names differ only by a date, and labelling all of them
    // is the one thing guaranteed to turn a clean layout into noise. Hover or
    // select any node to name it regardless of the cap.
    const candidates = [];
    let tailBudget = answering ? ANSWER_LABEL_CAP : SMART_LABEL_CAP;

    for (const d of this.nodes) {
      let mustShow = false;
      let rank = 6;

      if (answering) {
        // Answer subgraph: label the spine of it. The company and anything
        // with more than one relationship is the shape of the argument; the
        // single-hop leaves compete for the tail budget like everything else,
        // because a broad answer should thin out rather than overlap.
        mustShow = d.isCompany || d.degree >= 2;
        rank = d.isCompany ? 1 : (d.degree >= 2 ? 2 : 3);
      } else if (d.id === activeId) {
        mustShow = true;
        rank = 1;
      } else if (this.searchPathNodes?.has(d.id)) {
        mustShow = true;
        rank = 2;
      } else if (d.isCompany) {
        mustShow = mode !== "none";
        rank = 3;
      } else if (d.type === "Filing") {
        rank = 4;
      } else if (d.degree >= 5 || this.cited.has(d.id)) {
        rank = 5;
      }

      if (!mustShow) {
        if (mode === "none") { d.labelVisible = false; continue; }

        // At low zoom a label nobody can read is just noise.
        // Show condition: showLabels && (zoom > 0.45)
        if (mode === "smart" && k < 0.45) { d.labelVisible = false; continue; }

        if (rank >= (answering ? 3 : 6)) {
          if (tailBudget <= 0) { d.labelVisible = false; continue; }
          tailBudget--;
        }
      }

      candidates.push({ node: d, rank, mustShow });
    }

    candidates.sort((a, b) => a.rank - b.rank);

    const placedBoxes = [];

    for (const { node, mustShow } of candidates) {
      const text = labelText(node.name);
      const charWidth = node.isCompany ? 7.2 : LABEL_CHAR_W;
      const labelHeight = node.isCompany ? 14 : 12;
      const labelWidth = text.length * charWidth + LABEL_PAD;
      const r = node.r || 7;
      const nx = node.x || 0;
      const ny = node.y || 0;
            // Obsidian puts the caption under the node; other spots are fallbacks.
      const baseAngle = Math.PI / 2;

      let best = null;
      let minPenalty = Infinity;

      // A label that has to be shown searches harder: it gets a wider ring to
      // look at, so it can step back out of a crowded neighbourhood rather than
      // accept an overlap. Without this the answer subgraph -- the one place
      // every label matters -- is exactly where labels collide.
      const rings = mustShow
        ? [r + 11, r + 22, r + 34, r + 48, r + 64]
        : [r + 11, r + 22, r + 34];

      for (const dist of rings) {
        for (let i = 0; i < 12; i++) {
          const offset = (i % 2 === 0 ? 1 : -1) * Math.ceil(i / 2) * (Math.PI / 6);
          const angle = baseAngle + offset;
          const cosA = Math.cos(angle);
          const sinA = Math.sin(angle);
          const dx = cosA * dist;
          const dy = sinA * dist;

          let anchor = "middle";
          let boxX1 = nx + dx - labelWidth / 2;
          let boxX2 = nx + dx + labelWidth / 2;
          if (cosA > 0.38) {
            anchor = "start";
            boxX1 = nx + dx;
            boxX2 = nx + dx + labelWidth;
          } else if (cosA < -0.38) {
            anchor = "end";
            boxX1 = nx + dx - labelWidth;
            boxX2 = nx + dx;
          }

          let textY = dy + 3.5;
          let boxY1 = ny + dy - labelHeight * 0.62;
          let boxY2 = ny + dy + labelHeight * 0.38;
          if (sinA < -0.38) {
            textY = dy - 1;
            boxY1 = ny + dy - labelHeight;
            boxY2 = ny + dy;
          } else if (sinA > 0.38) {
            textY = dy + labelHeight * 0.85;
            boxY1 = ny + dy;
            boxY2 = ny + dy + labelHeight;
          }

          const box = { x1: boxX1, y1: boxY1, x2: boxX2, y2: boxY2 };
          let penalty = 0;

          // Neighbouring node circles.
          for (const other of nearby((boxX1 + boxX2) / 2, (boxY1 + boxY2) / 2)) {
            if (other.id === node.id) continue;
            const ox = other.x || 0;
            const oy = other.y || 0;
            const cx = Math.max(box.x1, Math.min(ox, box.x2));
            const cy = Math.max(box.y1, Math.min(oy, box.y2));
            const cdx = ox - cx;
            const cdy = oy - cy;
            const minClear = (other.r || 8) + 8;
            if (cdx * cdx + cdy * cdy < minClear * minClear) penalty += 7000;
          }

          // Labels already committed to a spot. Labels that must be shown keep a
          // larger gap than the default, so two of them never end up touching.
          const gap = mustShow ? 14 : 8;
          for (const placed of placedBoxes) {
            const overlap = !(
              box.x2 + gap < placed.x1 || box.x1 - gap > placed.x2 ||
              box.y2 + gap < placed.y1 || box.y1 - gap > placed.y2
            );
            if (overlap) penalty += 9000;
          }

          // Prefer the side with no edges, and prefer to stay close.
          penalty += (dist - (r + 11)) * 2;

          if (penalty < minPenalty) {
            minPenalty = penalty;
            best = { dx, dy: textY, anchor };
          }
        }
        if (minPenalty <= 0) break;
      }

      if (best && (minPenalty < 4000 || mustShow)) {
        node.labelX = best.dx;
        node.labelY = best.dy;
        node.labelAnchor = best.anchor;
        node.labelVisible = true;
        const lx = nx + best.dx;
        const ly = ny + best.dy;
        const w = labelWidth;
        placedBoxes.push({
          x1: lx - (best.anchor === "start" ? 0 : best.anchor === "end" ? w : w / 2),
          y1: ly - labelHeight,
          x2: lx + (best.anchor === "start" ? w : best.anchor === "end" ? 0 : w / 2),
          y2: ly + 2,
        });
      } else {
        node.labelVisible = false;
      }
    }

    this.layerNodes.selectAll("text.g-node-label")
      .attr("x", (d) => d.labelX ?? 0)
      .attr("y", (d) => d.labelY ?? ((d.r || 7) + 14))
      .attr("text-anchor", (d) => d.labelAnchor ?? "middle")
      // Fade rather than snap. The label stays in the DOM so the CSS opacity
      // transition can run; pointer-events are already disabled.
      .style("display", null)
      .style("opacity", (d) => (d.labelVisible ? null : 0));

    // A relationship caption gives way to a node name it would print over; the
    // edge tooltip still names the relationship.
    const taken = this.layerNodes.selectAll("text.g-node-label").nodes()
      .filter((t: any) => t.style.opacity !== "0")
      .map((t: any) => t.getBoundingClientRect());
    this.layerEdgeLabels.selectAll("text.g-edge-label").style("opacity", function (this: any) {
      const a = this.getBoundingClientRect();
      const hit = taken.some((b) => a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top);
      return hit ? 0 : null;
    });
  }

  #applyView() {
    this.root.setAttribute("transform", `translate(${this.view.x},${this.view.y}) scale(${this.view.k})`);
  }

  /* ── Search & Path Highlighting ────────────────────────────────────────── */

  /** Focus a matched entity and the branch it belongs to, dimming the rest. */
  highlightSearchPath(nodeOrId) {
    const id = typeof nodeOrId === "object" ? nodeOrId?.id : nodeOrId;
    const node = this.byId.get(String(id));
    if (!node) return false;

    this.searchPathTargetId = node.id;
    const pathNodes = new Set([node.id]);
    const pathEdges = new Set();

    if (node.type === "FinancialMetric" || node.type === "Segment" || node.type === "DisclosureEvent") {
      const parentLinks = this.links.filter(
        (l) => (l.source.id === node.id || l.target.id === node.id) &&
               ["REPORTS_METRIC", "DISCLOSES_EVENT", "DISAGGREGATED_BY"].includes(l.relation)
      );
      for (const fl of parentLinks) {
        pathEdges.add(EDGE_KEY(fl));
        const filingNode = fl.source.id === node.id ? fl.target : fl.source;
        pathNodes.add(filingNode.id);

        const compLinks = this.links.filter(
          (l) => (l.source.id === filingNode.id || l.target.id === filingNode.id) &&
                 ["SUBMITTED", "FILED"].includes(l.relation)
        );
        for (const cl of compLinks) {
          pathEdges.add(EDGE_KEY(cl));
          pathNodes.add(cl.source.id === filingNode.id ? cl.target.id : cl.source.id);
        }
      }
    } else if (node.type === "Filing" || node.type === "Document") {
      const compLinks = this.links.filter(
        (l) => (l.source.id === node.id || l.target.id === node.id) &&
               ["SUBMITTED", "FILED"].includes(l.relation)
      );
      for (const cl of compLinks) {
        pathEdges.add(EDGE_KEY(cl));
        pathNodes.add(cl.source.id === node.id ? cl.target.id : cl.source.id);
      }
      const childLinks = this.links.filter(
        (l) => l.source.id === node.id && ["REPORTS_METRIC", "DISCLOSES_EVENT"].includes(l.relation)
      );
      for (const ml of childLinks.slice(0, 15)) {
        pathEdges.add(EDGE_KEY(ml));
        pathNodes.add(ml.target.id);
      }
    } else if (node.isCompany) {
      for (const l of this.links) {
        if (l.source.clusterId === node.id && l.target.clusterId === node.id) {
          pathEdges.add(EDGE_KEY(l));
          pathNodes.add(l.source.id);
          pathNodes.add(l.target.id);
        }
      }
    }

    this.searchPathNodes = pathNodes;
    this.searchPathEdges = pathEdges;
    this.selected = node.id;

    const { width, height } = this.#size();
    const targetK = Math.max(0.75, Math.min(1.4, this.view.k));
    this.autoFit = false;
    this.#setViewSmooth(width / 2 - node.x * targetK, height / 2 - node.y * targetK, targetK, 700);

    this.#showDetailPanel(node);
    if (this.connectedOnly) this.#filterAndApply();
    else { this.#draw(); this.emitStatus(); }
    return true;
  }

  clearSelection() {
    const hadFocus = this.connectedOnly && this.selected;
    this.selected = null;
    this.selectedEdge = null;
    this.searchPathNodes = null;
    this.searchPathEdges = null;
    this.searchPathTargetId = null;
    if (!this.answerPathNodes || this.answerPathNodes.size === 0) {
      this.cited = new Set();
      this.#stopFlow();
    }
    if (this.inspectorEl) this.inspectorEl.hidden = true;
    if (hadFocus) this.#filterAndApply();
    else { this.#draw(); this.emitStatus(); }
    this.handlers.onSelect?.(null);
  }

  /* ── Selection & Details Panel ─────────────────────────────────────────── */

  selectNode(nodeOrId) {
    if (!nodeOrId) {
      this.selected = null;
      if (this.inspectorEl) this.inspectorEl.hidden = true;
      this.#draw();
      this.handlers.onSelect?.(null);
      return;
    }

    const id = typeof nodeOrId === "object" ? nodeOrId?.id : nodeOrId;
    const node = this.byId.get(String(id));
    if (!node) return;
    this.selectedEdge = null;

    // While an answer is on screen, selecting a node inspects it without
    // disturbing the answer subgraph.
    if (this.answerPathNodes && this.answerPathNodes.size > 0) {
      this.selected = node.id;
      this.#showDetailPanel(node);
      this.#draw();
      this.handlers.onSelect?.(node);
      return;
    }

    this.highlightSearchPath(node);
    this.handlers.onSelect?.(node);
  }

  #showDetailPanel(node, note = "") {
    if (!this.inspectorEl) return;
    this.inspectorEl.hidden = false;

    const incident = this.allLinks.filter((l) => l.source.id === node.id || l.target.id === node.id);
    const company = node.companyName || node.companyId || (node.isCompany ? node.name : "n/a");

    let metricDetails = "";
    if (node.type === "FinancialMetric") {
      const metricEdge = incident.find((l) => l.relation === "REPORTS_METRIC");
      metricDetails = `
        <div class="inspector-prop"><span class="inspector-prop__key">Metric:</span> <span class="inspector-prop__val">${escapeHtml(node.name)}</span></div>
        ${fiscalYearOf(node) ? `<div class="inspector-prop"><span class="inspector-prop__key">Period:</span> <span class="inspector-prop__val">FY${fiscalYearOf(node)}</span></div>` : ""}
        ${metricEdge?.description ? `<div class="inspector-prop"><span class="inspector-prop__key">Reported:</span> <span class="inspector-prop__val">${escapeHtml(metricEdge.description)}</span></div>` : ""}
        ${node.sourceFiling ? `<div class="inspector-prop"><span class="inspector-prop__key">Document:</span> <span class="inspector-prop__val">${escapeHtml(node.sourceFiling)}</span></div>` : ""}
        ${(() => {
          const filing = incident.map((l) => (l.source.id === node.id ? l.target : l.source)).find((o) => o.type === "Filing");
          return filing ? `<div class="inspector-prop"><span class="inspector-prop__key">Source filing:</span> <span class="inspector-prop__val"><button class="inspector-link" data-id="${escapeHtml(filing.id)}" type="button">${escapeHtml(filing.name)}</button></span></div>` : "";
        })()}
      `;
    }

    let filingDetails = "";
    if (node.type === "Filing" || node.type === "Document") {
      filingDetails = `
        <div class="inspector-prop"><span class="inspector-prop__key">Document:</span> <span class="inspector-prop__val">${escapeHtml(node.name)}</span></div>
        ${formOf(node) ? `<div class="inspector-prop"><span class="inspector-prop__key">Form:</span> <span class="inspector-prop__val">${escapeHtml(formOf(node))}</span></div>` : ""}
        <div class="inspector-prop"><span class="inspector-prop__key">Details:</span> <span class="inspector-prop__val">${escapeHtml(node.description || "n/a")}</span></div>
      `;
    }

    const connectionItems = incident.slice(0, 15).map((l) => {
      const other = l.source.id === node.id ? l.target : l.source;
      const isOut = l.source.id === node.id;
      return `
        <li class="inspector-rel-item" data-id="${other.id}">
          <span class="inspector-rel-tag">${directionIcon(isOut)} ${escapeHtml(l.relation)}</span>
          <span class="inspector-rel-name">${escapeHtml(other.name)}</span>
        </li>
      `;
    }).join("");

    this.inspectorEl.innerHTML = `
      <div class="inspector-head">
        <div class="inspector-title-row">
          <span class="chip chip--dot" style="color: ${node.nodeColor || typeColor(node.type)}">${escapeHtml(prettyType(node.type))}</span>
          <h3 class="inspector-title">${escapeHtml(node.name)}</h3>
          <button class="btn btn--ghost btn--icon inspector-close" id="inspector-close" title="Close details (Esc)" aria-label="Close details">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M18 6L6 18M6 6l12 12"/></svg>
          </button>
        </div>
      </div>
      <div class="inspector-body">
        <div class="inspector-props">
          <div class="inspector-prop"><span class="inspector-prop__key">Entity ID:</span> <span class="inspector-prop__val font-mono">${escapeHtml(node.id)}</span></div>
          <div class="inspector-prop"><span class="inspector-prop__key">Company Anchor:</span> <span class="inspector-prop__val font-bold" style="color:${node.companyColor || "var(--primary)"}">${escapeHtml(company)}</span></div>
          ${metricDetails}
          ${filingDetails}
          <div class="inspector-prop"><span class="inspector-prop__key">Direct Relationships:</span> <span class="inspector-prop__val">${incident.length}</span></div>
        </div>

        <div class="inspector-section">
          <div class="inspector-section__head">Connected Path (${incident.length})</div>
          <ul class="inspector-rel-list">
            ${connectionItems || '<li class="empty-hint">No direct connections</li>'}
          </ul>
        </div>
      </div>
      ${note ? `<p class="inspector-note" role="status">${escapeHtml(note)}</p>` : ""}
      <div class="inspector-foot">
        <button class="btn btn--ghost btn--sm" id="inspector-focus-btn">Center</button>
        ${this.handlers.onExpand ? (this.expansions.has(node.id)
          ? `<button class="btn btn--ghost btn--sm" id="inspector-collapse-btn">Collapse</button>`
          : `<button class="btn btn--ghost btn--sm" id="inspector-expand-btn">Expand</button>`) : ""}
        ${node.companyId ? `<button class="btn btn--ghost btn--sm" id="inspector-filter-co-btn">Isolate ${escapeHtml(node.companyId)}</button>` : ""}
      </div>
    `;

    this.inspectorEl.querySelector("#inspector-close")?.addEventListener("click", () => this.clearSelection());
    this.inspectorEl.querySelector("#inspector-focus-btn")?.addEventListener("click", () => this.focus(node.id));
    this.inspectorEl.querySelector("#inspector-expand-btn")?.addEventListener("click", async (e) => {
      e.currentTarget.disabled = true;
      e.currentTarget.textContent = "Expanding…";
      try {
        const payload = await this.handlers.onExpand(node.id);
        const added = this.expandNode(node.id, payload);
        if (!added) this.#showDetailPanel(node, "No further relationships in the graph.");
      } catch (err) {
        this.#showDetailPanel(node, `Could not expand: ${err.message}`);
      }
    });
    this.inspectorEl.querySelector("#inspector-collapse-btn")?.addEventListener("click", () => this.collapseNode(node.id));
    this.inspectorEl.querySelectorAll(".inspector-link").forEach((el) => {
      el.addEventListener("click", () => this.selectNode(el.getAttribute("data-id")));
    });
    this.inspectorEl.querySelector("#inspector-filter-co-btn")?.addEventListener("click", () => {
      this.setCompanyFilter(node.companyId);
    });

    this.inspectorEl.querySelectorAll(".inspector-rel-item").forEach((el) => {
      el.addEventListener("click", () => {
        const targetId = el.getAttribute("data-id");
        if (targetId) this.selectNode(targetId);
      });
    });
  }

  /* ── Relationships, expansion and extra filters ───────────────────────── */

  /** Click on a relationship: say why the two entities are connected. */
  selectEdge(link) {
    if (!link || !this.inspectorEl) return;
    this.selectedEdge = link;
    this.selected = null;
    this.searchPathNodes = null;
    this.searchPathEdges = null;
    this.searchPathTargetId = null;
    const dir = (n) => `<li class="inspector-rel-item" data-id="${escapeHtml(n.id)}"><span class="inspector-rel-tag">${escapeHtml(prettyType(n.type))}</span><span class="inspector-rel-name">${escapeHtml(n.name)}</span></li>`;
    this.inspectorEl.hidden = false;
    this.inspectorEl.innerHTML = `
      <div class="inspector-head">
        <div class="inspector-title-row">
          <span class="chip chip--dot">${escapeHtml(l_rel(link))}</span>
          <h3 class="inspector-title">Relationship</h3>
          <button class="btn btn--ghost btn--icon inspector-close" id="inspector-close" title="Close details (Esc)" aria-label="Close details">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M18 6L6 18M6 6l12 12"/></svg>
          </button>
        </div>
      </div>
      <div class="inspector-body">
        <p class="inspector-explain">${escapeHtml(explainLink(link))}</p>
        <div class="inspector-section">
          <div class="inspector-section__head">From → To</div>
          <ul class="inspector-rel-list">${dir(link.source)}${dir(link.target)}</ul>
        </div>
      </div>`;
    this.inspectorEl.querySelector("#inspector-close")?.addEventListener("click", () => this.clearSelection());
    this.inspectorEl.querySelectorAll(".inspector-rel-item").forEach((el) => {
      el.addEventListener("click", () => this.selectNode(el.getAttribute("data-id")));
    });
    this.#hideTooltip();
    this.#draw();
  }

  #showEdgeTooltip(event, link) {
    const host = this.handlers.tooltipHost || this.canvas.parentElement;
    const tip = this.handlers.tooltip;
    if (!host || !tip) return;
    tip.innerHTML = `
      <div class="graph-tooltip__type">${escapeHtml(l_rel(link))}</div>
      <div class="graph-tooltip__name">${escapeHtml(link.source.name)} → ${escapeHtml(link.target.name)}</div>
      ${link.description ? `<div class="graph-tooltip__desc">${escapeHtml(link.description)}</div>` : ""}
      <div class="graph-tooltip__desc">Click for why they are connected</div>`;
    const bounds = host.getBoundingClientRect();
    tip.classList.add("is-visible");
    let x = event.clientX - bounds.left + 14;
    let y = event.clientY - bounds.top + 14;
    if (x + tip.offsetWidth > bounds.width) x = event.clientX - bounds.left - tip.offsetWidth - 14;
    if (y + tip.offsetHeight > bounds.height) y = bounds.height - tip.offsetHeight - 10;
    tip.style.left = `${Math.max(6, x)}px`;
    tip.style.top = `${Math.max(6, y)}px`;
  }

  /** Merge a node's extra neighbourhood and remember what it added, so the
   *  same click can take it back out. Returns how many nodes were added. */
  expandNode(id, payload) {
    const before = new Set(this.byId.keys());
    const beforeLinks = new Set(this.allLinks.map(EDGE_KEY));
    this.#mergeSubgraph(payload);
    const nodes = [...this.byId.keys()].filter((k) => !before.has(k));
    const links = this.allLinks.map(EDGE_KEY).filter((k) => !beforeLinks.has(k));
    if (!nodes.length && !links.length) return 0;
    this.expansions.set(id, { nodes, links });
    for (const k of nodes) this.fresh.add(k);
    setTimeout(() => { for (const k of nodes) this.fresh.delete(k); this.#draw(); }, FLASH_MS);
    const node = this.byId.get(id);
    if (node) this.#showDetailPanel(node, `Added ${nodes.length} node${nodes.length === 1 ? "" : "s"}.`);
    this.#renderSidePanel();
    return nodes.length;
  }

  collapseNode(id) {
    const ex = this.expansions.get(id);
    if (!ex) return;
    this.expansions.delete(id);
    const keepNodes = new Set();
    const keepLinks = new Set();
    for (const e of this.expansions.values()) {
      e.nodes.forEach((k) => keepNodes.add(k));
      e.links.forEach((k) => keepLinks.add(k));
    }
    const dropNodes = new Set(ex.nodes.filter((k) => !keepNodes.has(k)));
    const dropLinks = new Set(ex.links.filter((k) => !keepLinks.has(k)));
    this.allLinks = this.allLinks.filter((l) =>
      !dropLinks.has(EDGE_KEY(l)) && !dropNodes.has(l.source.id) && !dropNodes.has(l.target.id));
    this.allNodes = this.allNodes.filter((n) => !dropNodes.has(n.id));
    for (const k of dropNodes) this.byId.delete(k);
    for (const n of this.allNodes) n.degree = 0;
    for (const l of this.allLinks) { l.source.degree += 1; l.target.degree += 1; }
    for (const n of this.allNodes) n.r = nodeRadius(n, this.nodeScale);
    if (dropNodes.has(this.selected)) this.selected = null;
    this.#partitionCompanyClusters();
    this.#filterAndApply();
    const node = this.byId.get(id);
    if (node) this.#showDetailPanel(node, "Collapsed.");
    this.#renderSidePanel();
  }

  setConnectedOnly(on) {
    this.connectedOnly = !!on;
    const box = this.sidePanelEl?.querySelector("#side-connected-toggle");
    if (box) box.checked = this.connectedOnly;
    this.#filterAndApply();
    if (this.connectedOnly && this.selected) setTimeout(() => this.fit(), 350);
  }

  setDocTypeFilter(v) {
    this.docTypeFilter = v || "ALL";
    this.#filterAndApply();
    setTimeout(() => this.fit(), 350);
  }

  setPeriodFilter(v) {
    this.periodFilter = v || "ALL";
    this.#filterAndApply();
    setTimeout(() => this.fit(), 350);
  }

  /** Fill the document-type and period selects from what is in the data. */
  #renderExtraFilters() {
    const root = this.sidePanelEl;
    if (!root) return;
    const forms = [...new Set(this.allNodes.filter((n) => n.type === "Filing").map(formOf).filter(Boolean))].sort();
    const years = [...new Set(this.allNodes.map(fiscalYearOf).filter(Boolean))].sort().reverse();
    const fill = (sel, values, label, current, fmt = (v) => v) => {
      if (!sel) return;
      sel.innerHTML = [`<option value="ALL">${label}</option>`, ...values.map((v) => `<option value="${v}">${fmt(v)}</option>`)].join("");
      sel.value = values.includes(current) ? current : "ALL";
    };
    fill(root.querySelector("#side-doc-select"), forms, "All documents", this.docTypeFilter);
    fill(root.querySelector("#side-period-select"), years, "All periods", this.periodFilter, (v) => `FY${v}`);
    const co = root.querySelector("#side-connected-toggle");
    if (co) co.checked = this.connectedOnly;
  }

  #wireExtraFilters() {
    const root = this.sidePanelEl;
    if (!root) return;
    root.querySelector("#side-doc-select")?.addEventListener("change", (e) => this.setDocTypeFilter(e.target.value));
    root.querySelector("#side-period-select")?.addEventListener("change", (e) => this.setPeriodFilter(e.target.value));
    root.querySelector("#side-connected-toggle")?.addEventListener("change", (e) => this.setConnectedOnly(e.target.checked));
  }

  /* ── Right-Side Control & Filter Panel ─────────────────────────────────── */

  /** Push the current physics values into the side-panel sliders. */
  #syncPhysicsControls() {
    if (!this.sidePanelEl) return;
    for (const [key, ids] of Object.entries(PHYSICS_CONTROLS)) {
      const input = this.sidePanelEl.querySelector(`#${ids.input}`);
      const valEl = this.sidePanelEl.querySelector(`#${ids.value}`);
      const value = this.physics[key];
      if (input) input.value = String(value);
      if (valEl) valEl.textContent = formatPhysicsValue(key, value);
    }
  }

  #renderSidePanel() {
    if (!this.sidePanelEl) return;
    this.#renderExtraFilters();

    const companies = this.allNodes.filter((n) => n.isCompany);
    const companyOptions = [
      `<option value="ALL" ${this.companyFilter === "ALL" ? "selected" : ""}>All companies</option>`,
      ...companies.map((c) => `<option value="${c.id}" ${this.companyFilter === c.id ? "selected" : ""}>${c.name} (${c.id})</option>`),
    ].join("");

    const typeCounts = new Map();
    for (const n of this.allNodes) {
      typeCounts.set(n.type, (typeCounts.get(n.type) || 0) + 1);
    }
    const typeCheckboxes = [...typeCounts.entries()].map(([type, count]) => {
      const key = String(type).toLowerCase();
      const isChecked = !this.hiddenTypes.has(key);
      return `
        <label class="side-panel-check">
          <input type="checkbox" data-type="${key}" ${isChecked ? "checked" : ""}>
          <span class="side-panel-dot" style="background:${typeColor(type)}"></span>
          <span class="side-panel-label">${escapeHtml(prettyType(type))}</span>
          <span class="side-panel-count">${count}</span>
        </label>
      `;
    }).join("");

    const relCounts = new Map();
    for (const l of this.allLinks) {
      relCounts.set(l.relation, (relCounts.get(l.relation) || 0) + 1);
    }
    const relCheckboxes = [...relCounts.entries()].map(([rel, count]) => {
      const isChecked = !this.hiddenRelations.has(rel);
      return `
        <label class="side-panel-check">
          <input type="checkbox" data-rel="${rel}" ${isChecked ? "checked" : ""}>
          <span class="side-panel-label">${escapeHtml(rel)}</span>
          <span class="side-panel-count">${count}</span>
        </label>
      `;
    }).join("");

    const companySelect = this.sidePanelEl.querySelector("#side-company-select");
    if (companySelect) {
      companySelect.innerHTML = companyOptions;
      companySelect.value = this.companyFilter;
    }

    const typeChecksContainer = this.sidePanelEl.querySelector("#side-type-checks");
    if (typeChecksContainer) {
      typeChecksContainer.innerHTML = typeCheckboxes;
      typeChecksContainer.querySelectorAll("input[data-type]").forEach((cb) => {
        cb.addEventListener("change", (e) => {
          const type = e.target.getAttribute("data-type");
          if (e.target.checked) this.hiddenTypes.delete(type);
          else this.hiddenTypes.add(type);
          this.#filterAndApply();
        });
      });
    }

    const relChecksContainer = this.sidePanelEl.querySelector("#side-rel-checks");
    if (relChecksContainer) {
      relChecksContainer.innerHTML = relCheckboxes;
      relChecksContainer.querySelectorAll("input[data-rel]").forEach((cb) => {
        cb.addEventListener("change", (e) => {
          const rel = e.target.getAttribute("data-rel");
          if (e.target.checked) this.hiddenRelations.delete(rel);
          else this.hiddenRelations.add(rel);
          this.#filterAndApply();
        });
      });
    }

    const nodeSizeInput = this.sidePanelEl.querySelector("#side-node-size");
    if (nodeSizeInput) nodeSizeInput.value = this.nodeScale;
    const linkSizeInput = this.sidePanelEl.querySelector("#side-link-size");
    if (linkSizeInput) linkSizeInput.value = this.linkScale;
    const labelsModeSelect = this.sidePanelEl.querySelector("#side-labels-mode");
    if (labelsModeSelect) labelsModeSelect.value = this.labelsMode;
    const arrowsToggle = this.sidePanelEl.querySelector("#side-arrows-toggle");
    if (arrowsToggle) arrowsToggle.checked = this.showArrows;
    this.#syncPhysicsControls();

    if (!this._sidePanelStaticWired) {
      this._sidePanelStaticWired = true;

      this.sidePanelEl.querySelector("#side-panel-collapse-btn")?.addEventListener("click", () => {
        this.closeSidePanel();
      });

      this.sidePanelEl.querySelector("#entity-search")?.addEventListener("input", (e) => {
        const q = e.target.value.toLowerCase().trim();
        if (!q) {
          this.clearSelection();
          return;
        }
        const match = this.nodes.find((n) => n.name.toLowerCase().includes(q) || n.id.toLowerCase().includes(q));
        if (match) this.highlightSearchPath(match);
      });

      this.sidePanelEl.querySelector("#side-company-select")?.addEventListener("change", (e) => {
        this.setCompanyFilter(e.target.value);
      });
      this.sidePanelEl.querySelector("#side-node-size")?.addEventListener("input", (e) => {
        this.setNodeScale(parseFloat(e.target.value));
      });
      this.sidePanelEl.querySelector("#side-link-size")?.addEventListener("input", (e) => {
        this.setLinkScale(parseFloat(e.target.value));
      });
      this.sidePanelEl.querySelector("#side-labels-mode")?.addEventListener("change", (e) => {
        this.setLabelsMode(e.target.value);
      });
      this.sidePanelEl.querySelector("#side-arrows-toggle")?.addEventListener("change", (e) => {
        this.setShowArrows(e.target.checked);
      });

      // Physics controls
      for (const [key, ids] of Object.entries(PHYSICS_CONTROLS)) {
        const input = this.sidePanelEl.querySelector(`#${ids.input}`);
        const valEl = this.sidePanelEl.querySelector(`#${ids.value}`);
        if (!input) continue;
        input.value = String(this.physics[key]);
        if (valEl) valEl.textContent = formatPhysicsValue(key, this.physics[key]);
        input.addEventListener("input", (e) => {
          const v = Number(e.target.value);
          if (valEl) valEl.textContent = formatPhysicsValue(key, v);
          this.setPhysics({ [key]: v });
        });
      }
      this.sidePanelEl.querySelector("#side-phys-reset-btn")?.addEventListener("click", () => {
        this.setPhysics(PHYSICS_DEFAULTS);
      });

      this.sidePanelEl.querySelector("#side-fit-btn")?.addEventListener("click", () => this.fit());
      this.sidePanelEl.querySelector("#side-relayout-btn")?.addEventListener("click", () => this.relayout());
      this.sidePanelEl.querySelector("#side-reset-btn")?.addEventListener("click", () => this.reset());
    }
  }

  /* ── External API & Mutators ───────────────────────────────────────────── */

  setCompanyFilter(company) {
    this.companyFilter = company || "ALL";
    this.searchPathNodes = null;
    this.searchPathEdges = null;
    this.#filterAndApply();
    this.#renderSidePanel();
    setTimeout(() => this.fit(), 350);
  }

  setNodeScale(scale) {
    this.nodeScale = Math.max(0.4, Math.min(2.5, scale));
    for (const n of this.allNodes) {
      n.r = nodeRadius(n, this.nodeScale);
    }
    const collide = this.simulation?.force("collide");
    if (collide) {
      const pad = this.answerPathNodes?.size ? 26 : 12;
      collide.radius((d) => this.#collisionRadius(d, pad));
      this.#reheat(0.3);
    }
    this.#draw();
  }

  setLinkScale(scale) {
    this.linkScale = Math.max(0.3, Math.min(3, scale));
    const link = this.simulation?.force("link");
    if (link) {
      link.distance((l) => this.#linkLength(l));
      this.#reheat(0.4);
    }
    this.#draw();
  }

  setLabelsMode(mode) {
    this.labelsMode = mode;
    this.#computeLabelPlacements();
  }

  setShowArrows(show) {
    this.showArrows = !!show;
    this.#draw();
  }

  setHiddenTypes(types) {
    this.hiddenTypes = new Set(types || []);
    this.#filterAndApply();
    this.#renderSidePanel();
  }

  setMaxHops(hops) {
    this.maxHops = Number(hops) || 3;
    this.#computeHopDistances();
    this.#draw();
  }

  /**
   * Update live physics parameters.
   *
   * The force objects are re-tuned in place and the simulation is reheated,
   * rather than rebuilt: dragging a slider should feel like turning a dial, not
   * like re-running the layout from scratch.
   */
  setPhysics(updates) {
    if (!updates || typeof updates !== "object") return;

    const aliases = { "link distance": "linkDistance", link_distance: "linkDistance" };
    for (const [rawKey, value] of Object.entries(updates)) {
      const key = aliases[rawKey] || rawKey;
      const numeric = Number(value);
      if (key in this.physics && Number.isFinite(numeric)) {
        this.physics[key] = numeric;
      }
    }

    const sim = this.simulation;
    if (sim) {
      const p = this.physics;

      const charge = sim.force("charge");
      if (charge) {
        charge
          .strength((d) => (d.isCompany ? p.repulsion * 1.6 : p.repulsion))
          .distanceMax(p.repulsionRadius);
      }

      const link = sim.force("link");
      if (link) {
        link
          .distance((l) => this.#linkLength(l))
          .strength((l) => this.#linkStrength(l));
      }

      const collide = sim.force("collide");
      if (collide) {
        const pad = this.answerPathNodes?.size ? 26 : 12;
        collide.radius((d) => this.#collisionRadius(d, pad));
      }

      const center = sim.force("center");
      if (center && typeof center.strength === "function") center.strength(p.gravity);

      const fx = sim.force("x");
      if (fx) fx.strength(p.gravity * 0.55);
      const fy = sim.force("y");
      if (fy) fy.strength(p.gravity * 0.55);

      sim.velocityDecay(p.velocityDecay);
      sim.alphaDecay(Math.max(0.005, Math.min(0.1, 1 - p.cooling)));
      this.#reheat(0.65);
    }

    this.#syncPhysicsControls();
  }

  getPhysics() {
    return { ...this.physics };
  }

  setLabels(on) {
    this.setLabelsMode(on ? "smart" : "none");
  }

  setCited(ids) {
    const next = new Set((ids || []).map(String).filter((id) => this.byId.has(id)));
    this.#flash(next);
    this.cited = next;
    this.#computeHopDistances();
    this.#draw();

    this.#startFlow(this.links.filter((l) => this.cited.has(l.source.id) && this.cited.has(l.target.id)));
  }

  get citationSpread() {
    if (this.answerPathNodes && this.answerPathNodes.size > 0) {
      return { nodes: this.answerPathNodes.size, edges: this.answerPathEdges?.size || 0 };
    }
    let edges = 0;
    for (const link of this.links) {
      if (this.cited.has(link.source.id) && this.cited.has(link.target.id)) edges += 1;
    }
    return { nodes: this.cited.size, edges };
  }

  focus(id) {
    const node = this.byId.get(String(id));
    if (!node) return false;

    if (this.answerPathNodes && this.answerPathNodes.size > 0) {
      this.selected = node.id;
      const { width, height } = this.#size();
      const targetK = Math.max(0.75, Math.min(1.4, this.view.k));
      this.#setViewSmooth(width / 2 - (node.x || 0) * targetK, height / 2 - (node.y || 0) * targetK, targetK, 700);
      this.#showDetailPanel(node);
      this.#draw();
      this.handlers.onSelect?.(node);
      return true;
    }

    return this.highlightSearchPath(node);
  }

  fit() {
    this.fitted = true;
    const { width, height } = this.#size();
    if (!this.nodes.length) {
      this.#setView(width / 2, height / 2, 1);
      return;
    }

    this.autoFit = true;
    // Bounds include the labels, not just the circles: a company or filing
    // label runs ~100px sideways, which is what used to get cut at the edge.
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    for (const node of this.nodes) {
      if (!Number.isFinite(node.x) || !Number.isFinite(node.y)) continue;
      const r = (node.r || 8) + 6;
      const labelled = node.isCompany || node.type === "Filing";
      const lw = labelled ? Math.min(150, 6.1 * Math.min(26, (node.name || "").length)) : 0;
      minX = Math.min(minX, node.x - r - lw); maxX = Math.max(maxX, node.x + r + lw);
      minY = Math.min(minY, node.y - r - 14); maxY = Math.max(maxY, node.y + r + 14);
    }
    if (!Number.isFinite(minX)) {
      this.#setView(width / 2, height / 2, 1);
      return;
    }

    // Keep clear of the toolbar (top) and the status chip / legend (bottom).
    const inset = { top: 64, bottom: 48, side: 20 };
    const availW = Math.max(100, width - 2 * inset.side);
    const availH = Math.max(100, height - inset.top - inset.bottom);
    const spanX = Math.max(1, maxX - minX);
    const spanY = Math.max(1, maxY - minY);
    const k = Math.max(0.15, Math.min(2, Math.min(availW / spanX, availH / spanY)));

    this.#setViewSmooth(
      inset.side + availW / 2 - ((minX + maxX) / 2) * k,
      inset.top + availH / 2 - ((minY + maxY) / 2) * k,
      k,
      this.view.k === 1 && this.view.x === 0 ? 0 : 500,
    );
  }

  zoomBy(factor) {
    const { width, height } = this.#size();
    const k = Math.max(0.1, Math.min(3, this.view.k * factor));
    this.#setView(
      width / 2 - (width / 2 - this.view.x) * (k / this.view.k),
      height / 2 - (height / 2 - this.view.y) * (k / this.view.k),
      k,
    );
  }

  relayout() {
    for (const n of this.allNodes) {
      n.x = null;
      n.y = null;
      n.vx = 0;
      n.vy = 0;
      n._initialized = false;
      n.slotX = null;
      n.slotY = null;
      n.parentId = null;
      n.parentAngle = null;
      n.parentRadius = null;
    }
    this.#seedClusters();
    this.#buildSimulation();
    this.#draw();
    this.#run();
    this.#reheat(0.2);
    setTimeout(() => this.fit(), 500);
  }

  reset() {
    this.companyFilter = "ALL";
    this.hiddenTypes.clear();
    this.hiddenRelations.clear();
    this.nodeScale = 1.0;
    this.linkScale = 1.0;
    this.labelsMode = "smart";
    this.showArrows = true;
    this.connectedOnly = false;
    this.docTypeFilter = "ALL";
    this.periodFilter = "ALL";
    Object.assign(this.physics, PHYSICS_DEFAULTS);
    this.clearSelection();
    this.relayout();
    this.#renderSidePanel();
  }

  /* ── Geometry & Edge Math ──────────────────────────────────────────────── */

  #edgeGeometry(link) {
    const s = link.source;
    const t = link.target;
    const dx = t.x - s.x;
    const dy = t.y - s.y;
    const bow = BEND * (link.curve ?? 0.8);
    const cx = (s.x + t.x) / 2 - dy * bow;
    const cy = (s.y + t.y) / 2 + dx * bow;

    const out = 2 * Math.hypot(cx - s.x, cy - s.y) || 1;
    const into = 2 * Math.hypot(t.x - cx, t.y - cy) || 1;

    return {
      cx, cy,
      u0: Math.min(0.45, ((s.r || 8) + 4) / out),
      u1: 1 - Math.min(0.45, ((t.r || 8) + 5) / into),
    };
  }

  #edgePoint(link, u) {
    const s = link.source;
    const t = link.target;
    const { cx, cy } = this.#edgeGeometry(link);
    const m = 1 - u;
    return {
      x: m * m * s.x + 2 * m * u * cx + u * u * t.x,
      y: m * m * s.y + 2 * m * u * cy + u * u * t.y,
    };
  }

  #edgePath(link) {
    const s = link.source;
    const t = link.target;
    if (!s || !t) return "";
    const { cx, cy, u0, u1 } = this.#edgeGeometry(link);
    const at = (u) => {
      const m = 1 - u;
      return {
        x: m * m * s.x + 2 * m * u * cx + u * u * t.x,
        y: m * m * s.y + 2 * m * u * cy + u * u * t.y,
      };
    };
    const a = at(u0);
    const b = at(u1);
    const f = (n) => Math.round(n * 10) / 10;
    return `M${f(a.x)},${f(a.y)} Q${f(cx)},${f(cy)} ${f(b.x)},${f(b.y)}`;
  }

  /* ── Flow & Flash Animations ───────────────────────────────────────────── */

  #flash(next) {
    const fresh = new Set([...next].filter((id) => !this.cited.has(id)));
    this.fresh = fresh;
    clearTimeout(this.flashTimer);
    if (!fresh.size) return;
    this.flashTimer = setTimeout(() => {
      if (this.disposed) return;
      this.fresh = new Set();
      this.#draw();
    }, FLASH_MS);
  }

  #startFlow(links) {
    this.#stopFlow();
    if (!links.length) return;
    this.flowLinks = links;
    this.#drawFlow();
    // Bounded on purpose: a flourish for a couple of seconds, not a loop that
    // runs for the life of the page.
    this.flowTimer = setTimeout(() => {
      if (this.disposed) return;
      this.#stopFlow();
    }, FLOW_MS);
  }

  #drawFlow() {
    const links = this.flowLinks;
    if (!links || !links.length) return;
    this.layerEdgeFlow
      .selectAll("path.g-edge-flow")
      .data(links, EDGE_KEY)
      .join(
        (enter) => enter.append("path").attr("class", "g-edge-flow"),
        (update) => update,
        (exit) => exit.remove(),
      )
      .attr("d", (l) => this.#edgePath(l))
      .attr("stroke", (l) => l.source.companyColor || "currentColor")
      .style("--flow-delay", (_, i) => `${(i % 6) * 90}ms`);
  }

  #stopFlow() {
    clearTimeout(this.flowTimer);
    this.flowTimer = 0;
    this.flowLinks = null;
    if (!this.disposed) this.layerEdgeFlow.selectAll("path.g-edge-flow").remove();
  }

  /* ── Tooltip ───────────────────────────────────────────────────────────── */

  #showTooltip(event, node) {
    const host = this.handlers.tooltipHost || this.canvas.parentElement;
    const tip = this.handlers.tooltip;
    if (!host || !tip) return;

    const relations = this.allLinks
      .filter((l) => l.source.id === node.id || l.target.id === node.id)
      .slice(0, 5)
      .map((l) => {
        const other = l.source.id === node.id ? l.target : l.source;
        return `<div>${directionIcon(l.source.id === node.id)} ${escapeHtml(l.relation)}: ${escapeHtml(other.name)}</div>`;
      })
      .join("");

    tip.innerHTML = `
      <div class="graph-tooltip__name">${escapeHtml(node.name)}</div>
      <div class="graph-tooltip__type" style="color: ${node.nodeColor || typeColor(node.type)}">${escapeHtml(prettyType(node.type))}</div>
      ${node.companyName ? `<div class="graph-tooltip__desc">Company Anchor: ${escapeHtml(node.companyName)}</div>` : ""}
      ${node.description ? `<div class="graph-tooltip__desc">${escapeHtml(node.description)}</div>` : ""}
      ${relations ? `<div class="graph-tooltip__rel">${relations}</div>` : ""}
    `;

    const bounds = host.getBoundingClientRect();
    tip.classList.add("is-visible");
    const width = tip.offsetWidth;
    const height = tip.offsetHeight;
    let x = event.clientX - bounds.left + 16;
    let y = event.clientY - bounds.top + 16;
    if (x + width > bounds.width) x = event.clientX - bounds.left - width - 16;
    if (y + height > bounds.height) y = bounds.height - height - 10;
    tip.style.left = `${Math.max(6, x)}px`;
    tip.style.top = `${Math.max(6, y)}px`;
  }

  #hideTooltip() {
    this.handlers.tooltip?.classList.remove("is-visible");
  }

  #setView(x, y, k) {
    const clamped = Math.max(0.08, Math.min(4, k));
    this.view = { x, y, k: clamped };
    d3.select(this.canvas).call(
      this.zoom.transform,
      d3.zoomIdentity.translate(x, y).scale(clamped)
    );
  }

  /** Smoothly animate the camera to a new view using d3 transitions. */
  #setViewSmooth(x, y, k, duration = 700) {
    // A hidden canvas (the phone's Chat tab) has no size, and d3 interpolates that to NaN.
    if (!this.canvas.getBoundingClientRect().width) return this.#setView(x, y, k);
    const clamped = Math.max(0.08, Math.min(4, k));
    this.view = { x, y, k: clamped };
    d3.select(this.canvas)
      .transition()
      .duration(duration)
      .ease(d3.easeCubicOut)
      .call(this.zoom.transform, d3.zoomIdentity.translate(x, y).scale(clamped));
  }

  #size() {
    const rect = this.canvas.getBoundingClientRect();
    return {
      width: rect.width || 800,
      height: rect.height || 600,
    };
  }

  #onResize() {
    if (this.disposed) return;
    clearTimeout(this._resizeTimer);
    this._resizeTimer = setTimeout(() => {
      if (this.disposed) return;
      if (this.nodes.length && !this.answerPathNodes?.size) {
        this.fit();
      } else {
        this.#draw();
      }
    }, 80);
  }

  destroy() {
    this.disposed = true;
    this.simulation?.stop();
    if (this.frame) cancelAnimationFrame(this.frame);
    if (this.springFrame) cancelAnimationFrame(this.springFrame);
    clearTimeout(this.flashTimer);
    clearTimeout(this.flowTimer);
    clearTimeout(this._entranceTimer);
    clearTimeout(this._resizeTimer);
    this._neighbourCache?.clear();
    this.observer?.disconnect();
    this.root?.remove();
  }
}