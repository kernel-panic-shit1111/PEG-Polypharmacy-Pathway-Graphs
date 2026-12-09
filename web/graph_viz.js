/**
 * PEG — Interactive Black & White Pathway Graph Renderer (SVG)
 * Layered pharmacology layout with collision-free edge labels.
 */

const SVG_NS = "http://www.w3.org/2000/svg";

function el(tag, attrs = {}, text = null) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    node.setAttribute(k, String(v));
  }
  if (text !== null) node.textContent = text;
  return node;
}

function cubicPoint(sx, sy, cx1, cy1, cx2, cy2, tx, ty, t) {
  const mt = 1 - t;
  const x =
    mt * mt * mt * sx +
    3 * mt * mt * t * cx1 +
    3 * mt * t * t * cx2 +
    t * t * t * tx;
  const y =
    mt * mt * mt * sy +
    3 * mt * mt * t * cy1 +
    3 * mt * t * t * cy2 +
    t * t * t * ty;
  return { x, y };
}

function formatEdgeLabel(edge) {
  if (edge.type === "INHIBITS") {
    const shortMap = { Strong: "Strong", Moderate: "Mod", Weak: "Weak" };
    return `−${shortMap[edge.strength] || edge.strength || ""}`;
  }
  if (edge.type === "INDUCES") {
    const shortMap = { Strong: "Strong", Moderate: "Mod", Weak: "Weak" };
    return `+${shortMap[edge.strength] || edge.strength || ""}`;
  }
  return edge.label || "";
}

/**
 * Resolves overlapping label bounding boxes with a fast deterministic pass.
 */
function resolveLabelCollisions(labels, minY, maxY) {
  labels.sort((a, b) => a.y - b.y || a.x - b.x);
  const padX = 4;
  const padY = 3;

  for (let iter = 0; iter < 14; iter++) {
    let moved = false;
    for (let i = 0; i < labels.length; i++) {
      for (let j = i + 1; j < labels.length; j++) {
        const a = labels[i];
        const b = labels[j];
        const overlapX = (a.w + b.w) / 2 + padX - Math.abs(a.x - b.x);
        const overlapY = (a.h + b.h) / 2 + padY - Math.abs(a.y - b.y);
        if (overlapX > 0 && overlapY > 0) {
          const push = overlapY / 2 + 1;
          a.y = Math.max(minY, a.y - push);
          b.y = Math.min(maxY, b.y + push);
          moved = true;
        }
      }
    }
    if (!moved) break;
  }
}

export function renderPathwayGraph(container, graphData, options = {}) {
  container.innerHTML = "";
  if (!graphData || !graphData.nodes || graphData.nodes.length === 0) {
    return;
  }

  const {
    compact = false,
    onSelect = null,
    onSelectEdge = null,
    selectedId = null,
    selectedEdgeKey = null,
  } = options;

  const rawNodes = compact
    ? graphData.nodes.filter((n) => n.type !== "patient")
    : graphData.nodes;
  const nodeIds = new Set(rawNodes.map((n) => n.id));
  const rawEdges = graphData.edges.filter(
    (e) => nodeIds.has(e.source) && nodeIds.has(e.target)
  );

  const swapNodes = rawNodes.filter((n) => n.type === "swap");
  const patientNodes = rawNodes.filter((n) => n.type === "patient");
  const drugNodes = rawNodes.filter((n) => n.type === "drug");
  const enzymeNodes = rawNodes.filter((n) => n.type === "enzyme" || n.type === "transporter");
  const genoNodes = rawNodes.filter((n) => n.type === "genotype");
  const hasTransporter = enzymeNodes.some((n) => n.type === "transporter");

  const columns = [];
  if (swapNodes.length) columns.push({ key: "swap", title: "SWAPS", nodes: swapNodes });
  if (patientNodes.length) columns.push({ key: "patient", title: "PATIENT", nodes: patientNodes });
  if (drugNodes.length) columns.push({ key: "drug", title: "MEDICATIONS", nodes: drugNodes });
  if (enzymeNodes.length) columns.push({ key: "enzyme", title: hasTransporter ? "ENZYMES / TRANSPORTERS" : "ENZYMES", nodes: enzymeNodes });
  if (genoNodes.length) columns.push({ key: "genotype", title: "GENOTYPES", nodes: genoNodes });

  const width = Math.max(container.clientWidth || 780, 600);
  const maxRows = Math.max(...columns.map((c) => c.nodes.length), 1);
  const height = compact
    ? Math.max(300, maxRows * 74 + 64)
    : Math.max(container.clientHeight || 520, maxRows * 88 + 90);

  const svg = el("svg", {
    viewBox: `0 0 ${width} ${height}`,
    preserveAspectRatio: "xMidYMid meet",
    role: "img",
    "aria-label": `Polypharmacy pathway graph showing ${drugNodes.length} medication${drugNodes.length === 1 ? "" : "s"} and ${enzymeNodes.length} enzyme or transporter node${enzymeNodes.length === 1 ? "" : "s"}`,
  });

  const suffix = compact ? "c" : "f";
  const defs = el("defs");

  const arrow = el("marker", {
    id: `arrow-${suffix}`,
    viewBox: "0 0 10 10",
    refX: "8",
    refY: "5",
    markerWidth: "6",
    markerHeight: "6",
    orient: "auto-start-reverse",
  });
  arrow.appendChild(el("path", { d: "M 0 1 L 8 5 L 0 9 z", fill: "var(--ink)" }));
  defs.appendChild(arrow);

  const tbar = el("marker", {
    id: `tbar-${suffix}`,
    viewBox: "0 0 10 12",
    refX: "6",
    refY: "6",
    markerWidth: "7",
    markerHeight: "9",
    orient: "auto",
  });
  tbar.appendChild(
    el("line", {
      x1: "6",
      y1: "1",
      x2: "6",
      y2: "11",
      stroke: "var(--ink)",
      "stroke-width": "2.4",
    })
  );
  defs.appendChild(tbar);

  const pat = el("pattern", {
    id: `hatch-${suffix}`,
    width: "7",
    height: "7",
    patternUnits: "userSpaceOnUse",
    patternTransform: "rotate(45)",
  });
  pat.appendChild(el("rect", { width: "7", height: "7", fill: "var(--bg)" }));
  pat.appendChild(
    el("line", {
      x1: "0",
      y1: "0",
      x2: "0",
      y2: "7",
      stroke: "var(--border-2)",
      "stroke-width": "2.5",
    })
  );
  defs.appendChild(pat);
  svg.appendChild(defs);

  const padX = columns.length <= 2 ? 150 : 94;
  const usableW = Math.max(width - padX * 2, 240);
  const topPad = 42;
  const bottomPad = 24;
  const usableH = height - topPad - bottomPad;

  const enzymeR = compact ? 31 : 35;

  const pos = new Map();
  columns.forEach((col, ci) => {
    const x =
      columns.length === 1
        ? width / 2
        : padX + (usableW * ci) / (columns.length - 1);

    svg.appendChild(
      el(
        "text",
        {
          x,
          y: 20,
          "text-anchor": "middle",
          fill: "var(--ink-3)",
          "font-size": "10",
          "font-weight": "700",
          "letter-spacing": "0.1em",
          class: "mono",
        },
        col.title
      )
    );

    const n = col.nodes.length;
    col.nodes.forEach((node, ni) => {
      const y = topPad + ((ni + 0.5) * usableH) / n;
      pos.set(node.id, { x, y, index: ni, node });
    });
  });

  const edgeLayer = el("g", { class: "edges-layer" });
  const labelLayer = el("g", { class: "labels-layer" });
  const nodeLayer = el("g", { class: "nodes-layer" });
  svg.appendChild(edgeLayer);
  svg.appendChild(labelLayer);
  svg.appendChild(nodeLayer);

  const pairMap = new Map();
  rawEdges.forEach((e) => {
    const k = `${e.source}__${e.target}`;
    pairMap.set(k, (pairMap.get(k) || 0) + 1);
  });
  const pairSeen = new Map();

  const edgeElements = [];
  const labelItems = [];

  rawEdges.forEach((edge, edgeIdx) => {
    const p1 = pos.get(edge.source);
    const p2 = pos.get(edge.target);
    if (!p1 || !p2) return;

    const k = `${edge.source}__${edge.target}`;
    const total = pairMap.get(k) || 1;
    const idx = pairSeen.get(k) || 0;
    pairSeen.set(k, idx + 1);

    const dx = p2.x - p1.x;
    const dir = dx >= 0 ? 1 : -1;

    const startOffset = (p1.node.type === "enzyme" || p1.node.type === "transporter") ? enzymeR + 2 : 66;
    const endOffset = (p2.node.type === "enzyme" || p2.node.type === "transporter") ? enzymeR + 5 : 68;
    const sx = p1.x + dir * startOffset;
    const sy = p1.y;
    const tx = p2.x - dir * endOffset;
    const ty = p2.y;

    const curveOffset = total > 1 ? (idx === 0 ? -24 : 24) : 0;
    const cx1 = sx + (tx - sx) * 0.45;
    const cy1 = sy + curveOffset;
    const cx2 = sx + (tx - sx) * 0.55;
    const cy2 = ty + curveOffset;

    const pathD = `M ${sx} ${sy} C ${cx1} ${cy1}, ${cx2} ${cy2}, ${tx} ${ty}`;

    const edgeKey = `${edge.source}__${edge.type}__${edge.target}`;
    const isEdgeSelected = selectedEdgeKey === edgeKey;

    const g = el("g", {
      class: "graph-edge",
      "data-source": edge.source,
      "data-target": edge.target,
      style: onSelectEdge ? "cursor: pointer;" : "",
    });

    const strokeAttrs = {
      d: pathD,
      fill: "none",
      stroke: "var(--ink)",
      "stroke-width": isEdgeSelected ? "3.2" : "1.3",
    };

    if (edge.type === "METABOLIZED_BY" || edge.type === "TRANSPORTED_BY") {
      const fm = edge.fm || 0.35;
      strokeAttrs["stroke-width"] = isEdgeSelected
        ? "3.5"
        : String(Math.max(1.1, Math.min(3.2, 0.8 + fm * 3.2)));
      strokeAttrs["marker-end"] = `url(#arrow-${suffix})`;
      strokeAttrs.opacity = isEdgeSelected ? "1" : "0.72";
    } else if (edge.type === "INHIBITS") {
      strokeAttrs["stroke-dasharray"] = "5 4";
      strokeAttrs["stroke-width"] = isEdgeSelected
        ? "3.4"
        : edge.strength === "Strong"
        ? "2.5"
        : edge.strength === "Moderate"
        ? "1.9"
        : "1.3";
      strokeAttrs["marker-end"] = `url(#tbar-${suffix})`;
    } else if (edge.type === "INDUCES") {
      strokeAttrs["stroke-dasharray"] = "2 3";
      strokeAttrs["stroke-width"] = isEdgeSelected ? "3.2" : "2.1";
      strokeAttrs["marker-end"] = `url(#arrow-${suffix})`;
    } else if (edge.type === "AFFECTS") {
      strokeAttrs["stroke-width"] = isEdgeSelected ? "3.0" : "1.8";
      strokeAttrs["marker-end"] = `url(#arrow-${suffix})`;
    } else if (edge.type === "SWAP_FOR") {
      strokeAttrs["stroke-dasharray"] = "3 3";
      strokeAttrs.stroke = isEdgeSelected ? "var(--ink)" : "var(--ink-3)";
      strokeAttrs["marker-end"] = `url(#arrow-${suffix})`;
    } else if (edge.type === "TAKES") {
      strokeAttrs.stroke = "var(--border-2)";
      strokeAttrs["stroke-width"] = "1.1";
    }

    g.appendChild(el("path", strokeAttrs));
    if (onSelectEdge) {
      g.appendChild(
        el("path", {
          d: pathD,
          fill: "none",
          stroke: "transparent",
          "stroke-width": "14",
        })
      );
      g.addEventListener("click", (ev) => {
        ev.stopPropagation();
        onSelectEdge(edge, edgeKey);
      });
    }
    edgeLayer.appendChild(g);

    const textLabel = formatEdgeLabel(edge);
    if (textLabel) {
      // Stagger t horizontally by edge type and node row to avoid mid-column congestion
      let t = 0.5;
      if (edge.type === "INHIBITS" || edge.type === "INDUCES") {
        t = 0.66;
      } else if (edge.type === "METABOLIZED_BY") {
        const slots = [0.28, 0.42, 0.56];
        t = slots[(p1.index + edgeIdx) % slots.length];
      }
      const pt = cubicPoint(sx, sy, cx1, cy1, cx2, cy2, tx, ty, t);
      const labelW = Math.max(28, textLabel.length * 6.2 + 10);
      labelItems.push({
        x: pt.x,
        y: pt.y,
        w: labelW,
        h: 16,
        text: textLabel,
        edge,
        el: null,
      });
    }

    edgeElements.push({ el: g, edge });
  });

  // Resolve any label collisions cleanly before drawing
  resolveLabelCollisions(labelItems, topPad + 8, height - bottomPad - 8);

  labelItems.forEach((item) => {
    const edgeKey = `${item.edge.source}__${item.edge.type}__${item.edge.target}`;
    const isEdgeSelected = selectedEdgeKey === edgeKey;
    const lg = el("g", {
      class: "graph-edge-label",
      "data-source": item.edge.source,
      "data-target": item.edge.target,
      style: onSelectEdge ? "cursor: pointer;" : "pointer-events: none;",
    });
    const isInh = item.edge.type === "INHIBITS" || item.edge.type === "INDUCES";
    lg.appendChild(
      el("rect", {
        x: item.x - item.w / 2,
        y: item.y - item.h / 2,
        width: item.w,
        height: item.h,
        fill: isInh || isEdgeSelected ? "var(--inv-bg)" : "var(--bg)",
        stroke: "var(--ink)",
        "stroke-width": isInh || isEdgeSelected ? "1.5" : "0.75",
      })
    );
    lg.appendChild(
      el(
        "text",
        {
          x: item.x,
          y: item.y + 3.2,
          "text-anchor": "middle",
          fill: isInh || isEdgeSelected ? "var(--inv-ink)" : "var(--ink)",
          "font-size": "9.5",
          "font-weight": isInh || isEdgeSelected ? "700" : "500",
          class: "mono",
        },
        item.text
      )
    );
    if (onSelectEdge) {
      lg.addEventListener("click", (ev) => {
        ev.stopPropagation();
        onSelectEdge(item.edge, edgeKey);
      });
    }
    labelLayer.appendChild(lg);
    item.el = lg;
  });

  const nodeElements = [];

  pos.forEach(({ x, y, node }) => {
    const g = el("g", {
      class: "graph-node",
      "data-id": node.id,
      style: "cursor: pointer;",
    });

    const isSelected = selectedId === node.id;

    if (node.type === "transporter") {
      const r = enzymeR;
      const isBn = Boolean(node.bottleneck);
      // Hexagon geometry for transporters (distinct from circular CYP enzymes)
      const pts = [];
      for (let i = 0; i < 6; i++) {
        const ang = (Math.PI / 3) * i - Math.PI / 6;
        pts.push(`${(x + r * Math.cos(ang)).toFixed(1)},${(y + r * Math.sin(ang)).toFixed(1)}`);
      }
      if (isSelected) {
        const selPts = [];
        for (let i = 0; i < 6; i++) {
          const ang = (Math.PI / 3) * i - Math.PI / 6;
          selPts.push(`${(x + (r + 5) * Math.cos(ang)).toFixed(1)},${(y + (r + 5) * Math.sin(ang)).toFixed(1)}`);
        }
        g.appendChild(
          el("polygon", {
            points: selPts.join(" "),
            fill: "none",
            stroke: "var(--ink)",
            "stroke-width": "1.5",
            "stroke-dasharray": "3 2",
          })
        );
      }
      g.appendChild(
        el("polygon", {
          points: pts.join(" "),
          fill: isBn ? "var(--inv-bg)" : "var(--bg)",
          stroke: "var(--ink)",
          "stroke-width": isBn ? "2.4" : "1.5",
        })
      );
      g.appendChild(
        el(
          "text",
          {
            x,
            y: y - 1,
            "text-anchor": "middle",
            fill: isBn ? "var(--inv-ink)" : "var(--ink)",
            "font-size": node.label.length >= 7 ? "9" : "10",
            "font-weight": "700",
            class: "mono",
          },
          node.label
        )
      );
      g.appendChild(
        el(
          "text",
          {
            x,
            y: y + 11,
            "text-anchor": "middle",
            fill: isBn ? "var(--inv-ink)" : "var(--ink-3)",
            "font-size": "7",
            "letter-spacing": "0.06em",
            opacity: "0.85",
            class: "mono",
          },
          isBn ? "BLOCKED" : "TRANSP"
        )
      );
    } else if (node.type === "enzyme") {
      const r = enzymeR;
      const isBn = Boolean(node.bottleneck);

      if (isSelected) {
        g.appendChild(
          el("circle", {
            cx: x,
            cy: y,
            r: r + 5,
            fill: "none",
            stroke: "var(--ink)",
            "stroke-width": "1.5",
            "stroke-dasharray": "3 2",
          })
        );
      }

      g.appendChild(
        el("circle", {
          cx: x,
          cy: y,
          r,
          fill: isBn ? "var(--inv-bg)" : "var(--bg)",
          stroke: "var(--ink)",
          "stroke-width": isBn ? "2.4" : "1.5",
        })
      );

      g.appendChild(
        el(
          "text",
          {
            x,
            y: y + (isBn ? -2 : 3.5),
            "text-anchor": "middle",
            fill: isBn ? "var(--inv-ink)" : "var(--ink)",
            "font-size": node.label.length >= 7 ? "9.5" : "10.5",
            "font-weight": "700",
            class: "mono",
          },
          node.label
        )
      );

      if (isBn) {
        g.appendChild(
          el(
            "text",
            {
              x,
              y: y + 11,
              "text-anchor": "middle",
              fill: "var(--inv-ink)",
              "font-size": "7.5",
              "letter-spacing": "0.08em",
              opacity: "0.85",
              class: "mono",
            },
            "BLOCKED"
          )
        );
      }
    } else {
      const boxW = 128;
      const boxH = 42;
      const rx = x - boxW / 2;
      const ry = y - boxH / 2;

      let fill = "var(--bg)";
      let textFill = "var(--ink)";
      let subFill = "var(--ink-3)";
      let strokeW = "1.4";
      let dash = null;

      if (node.type === "drug") {
        if (node.risk_level === "red") {
          fill = "var(--inv-bg)";
          textFill = "var(--inv-ink)";
          subFill = "var(--inv-ink)";
          strokeW = "2";
        } else if (node.risk_level === "amber") {
          fill = `url(#hatch-${suffix})`;
          strokeW = "2";
        }
      } else if (node.type === "genotype") {
        fill = node.altered ? "var(--surface-2)" : "var(--bg)";
        strokeW = node.altered ? "2" : "1.2";
      } else if (node.type === "swap") {
        dash = "4 3";
        strokeW = "1.2";
      }

      if (isSelected) {
        g.appendChild(
          el("rect", {
            x: rx - 4,
            y: ry - 4,
            width: boxW + 8,
            height: boxH + 8,
            fill: "none",
            stroke: "var(--ink)",
            "stroke-width": "1.2",
            "stroke-dasharray": "3 2",
          })
        );
      }

      const rectAttrs = {
        x: rx,
        y: ry,
        width: boxW,
        height: boxH,
        fill,
        stroke: "var(--ink)",
        "stroke-width": strokeW,
      };
      if (dash) rectAttrs["stroke-dasharray"] = dash;
      g.appendChild(el("rect", rectAttrs));

      const displayLabel =
        node.label.length > 20 ? `${node.label.slice(0, 18)}…` : node.label;
      const labelFontSize =
        displayLabel.length > 15 ? "10" : displayLabel.length > 12 ? "11" : "12";

      g.appendChild(
        el(
          "text",
          {
            x,
            y: y - 3,
            "text-anchor": "middle",
            fill: textFill,
            "font-size": labelFontSize,
            "font-weight": "600",
          },
          displayLabel
        )
      );

      if (node.subtitle) {
        g.appendChild(
          el(
            "text",
            {
              x,
              y: y + 12,
              "text-anchor": "middle",
              fill: subFill,
              "font-size": "10",
              opacity: node.risk_level === "red" ? "0.85" : "1",
              class: "mono",
            },
            node.subtitle
          )
        );
      }
    }

    g.addEventListener("mouseenter", () => {
      const connected = new Set([node.id]);
      rawEdges.forEach((e) => {
        if (e.source === node.id || e.target === node.id) {
          connected.add(e.source);
          connected.add(e.target);
        }
      });

      nodeElements.forEach(({ el: ne, node: n }) => {
        ne.style.opacity = connected.has(n.id) ? "1" : "0.16";
      });
      edgeElements.forEach(({ el: ee, edge: e }) => {
        ee.style.opacity =
          e.source === node.id || e.target === node.id ? "1" : "0.06";
      });
      labelItems.forEach((item) => {
        if (item.el) {
          item.el.style.opacity =
            item.edge.source === node.id || item.edge.target === node.id ? "1" : "0.06";
        }
      });
    });

    g.addEventListener("mouseleave", () => {
      nodeElements.forEach(({ el: ne }) => (ne.style.opacity = "1"));
      edgeElements.forEach(({ el: ee }) => (ee.style.opacity = "1"));
      labelItems.forEach((item) => {
        if (item.el) item.el.style.opacity = "1";
      });
    });

    g.addEventListener("click", () => {
      if (onSelect) {
        const connectedEdges = rawEdges.filter(
          (e) => e.source === node.id || e.target === node.id
        );
        onSelect(node, connectedEdges);
      }
    });

    nodeLayer.appendChild(g);
    nodeElements.push({ el: g, node });
  });

  container.appendChild(svg);
}
