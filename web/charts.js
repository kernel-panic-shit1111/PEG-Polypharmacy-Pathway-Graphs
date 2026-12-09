/**
 * PEG — Black & White Log-Log Predicted vs Observed AUC Scatter Plot (SVG)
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

export function renderValidationScatter(container, cases) {
  container.innerHTML = "";
  if (!cases || !cases.length) {
    container.innerHTML = `<div class="empty-state"><p class="empty-title">No matching studies</p><p class="empty-sub">Switch filters to inspect all published clinical PK cases.</p></div>`;
    return;
  }

  const width = Math.max(container.clientWidth || 540, 380);
  const height = Math.max(container.clientHeight || 380, 320);

  const margin = { top: 20, right: 24, bottom: 44, left: 52 };
  const plotW = width - margin.left - margin.right;
  const plotH = height - margin.top - margin.bottom;

  // Log10 bounds: 0.15x to 10x
  const minVal = 0.15;
  const maxVal = 10.0;
  const logMin = Math.log10(minVal);
  const logMax = Math.log10(maxVal);

  const xScale = (v) => {
    const clamped = Math.max(minVal, Math.min(maxVal, v));
    return margin.left + ((Math.log10(clamped) - logMin) / (logMax - logMin)) * plotW;
  };

  const yScale = (v) => {
    const clamped = Math.max(minVal, Math.min(maxVal, v));
    return margin.top + plotH - ((Math.log10(clamped) - logMin) / (logMax - logMin)) * plotH;
  };

  const svg = el("svg", {
    viewBox: `0 0 ${width} ${height}`,
    preserveAspectRatio: "xMidYMid meet",
    role: "img",
    "aria-label": `Log-log scatter plot of predicted versus observed AUC exposure ratios across ${cases.length} clinical studies`,
  });

  // Clip path for plot area
  const defs = el("defs");
  const clip = el("clipPath", { id: "scatterClip" });
  clip.appendChild(
    el("rect", { x: margin.left, y: margin.top, width: plotW, height: plotH })
  );
  defs.appendChild(clip);
  svg.appendChild(defs);

  // Outer plot frame
  svg.appendChild(
    el("rect", {
      x: margin.left,
      y: margin.top,
      width: plotW,
      height: plotH,
      fill: "var(--bg)",
      stroke: "var(--border-2)",
      "stroke-width": "1",
    })
  );

  // Grid & ticks
  const ticks = [0.2, 0.5, 1, 2, 5, 10];
  ticks.forEach((t) => {
    const gx = xScale(t);
    const gy = yScale(t);

    svg.appendChild(
      el("line", {
        x1: gx,
        y1: margin.top,
        x2: gx,
        y2: margin.top + plotH,
        stroke: "var(--border)",
        "stroke-width": "0.8",
      })
    );
    svg.appendChild(
      el("line", {
        x1: margin.left,
        y1: gy,
        x2: margin.left + plotW,
        y2: gy,
        stroke: "var(--border)",
        "stroke-width": "0.8",
      })
    );

    svg.appendChild(
      el(
        "text",
        {
          x: gx,
          y: margin.top + plotH + 16,
          "text-anchor": "middle",
          fill: "var(--ink-3)",
          "font-size": "10",
          class: "mono",
        },
        `${t}×`
      )
    );

    svg.appendChild(
      el(
        "text",
        {
          x: margin.left - 8,
          y: gy + 3,
          "text-anchor": "end",
          fill: "var(--ink-3)",
          "font-size": "10",
          class: "mono",
        },
        `${t}×`
      )
    );
  });

  // Axis labels
  svg.appendChild(
    el(
      "text",
      {
        x: margin.left + plotW / 2,
        y: height - 6,
        "text-anchor": "middle",
        fill: "var(--ink-2)",
        "font-size": "11",
        "font-weight": "600",
      },
      "Observed AUC Ratio (Published Clinical Studies)"
    )
  );
  svg.appendChild(
    el(
      "text",
      {
        x: 14,
        y: margin.top + plotH / 2,
        "text-anchor": "middle",
        fill: "var(--ink-2)",
        "font-size": "11",
        "font-weight": "600",
        transform: `rotate(-90 14 ${margin.top + plotH / 2})`,
      },
      "Predicted AUC Ratio"
    )
  );

  // Clipped data layer
  const plot = el("g", { "clip-path": "url(#scatterClip)" });
  svg.appendChild(plot);

  // 2-fold corridor polygon (y = 2x and y = 0.5x)
  const polyPts = [
    [xScale(minVal), yScale(minVal * 2)],
    [xScale(maxVal / 2), yScale(maxVal)],
    [xScale(maxVal), yScale(maxVal)],
    [xScale(maxVal), yScale(maxVal * 0.5)],
    [xScale(minVal * 2), yScale(minVal)],
    [xScale(minVal), yScale(minVal)],
  ]
    .map((p) => p.join(","))
    .join(" ");

  plot.appendChild(
    el("polygon", {
      points: polyPts,
      fill: "var(--surface-2)",
      opacity: "0.75",
    })
  );

  // Dashed 2-fold boundary lines
  plot.appendChild(
    el("line", {
      x1: xScale(minVal),
      y1: yScale(minVal * 2),
      x2: xScale(maxVal / 2),
      y2: yScale(maxVal),
      stroke: "var(--ink-3)",
      "stroke-width": "1",
      "stroke-dasharray": "4 4",
    })
  );
  plot.appendChild(
    el("line", {
      x1: xScale(minVal * 2),
      y1: yScale(minVal),
      x2: xScale(maxVal),
      y2: yScale(maxVal * 0.5),
      stroke: "var(--ink-3)",
      "stroke-width": "1",
      "stroke-dasharray": "4 4",
    })
  );

  // Unity line (y = x)
  plot.appendChild(
    el("line", {
      x1: xScale(minVal),
      y1: yScale(minVal),
      x2: xScale(maxVal),
      y2: yScale(maxVal),
      stroke: "var(--ink)",
      "stroke-width": "1.2",
    })
  );

  // Tooltip group (top layer)
  const tipGroup = el("g", { style: "pointer-events: none; display: none;" });
  const tipBg = el("rect", {
    x: 0,
    y: 0,
    width: 170,
    height: 46,
    fill: "var(--inv-bg)",
    stroke: "var(--ink)",
    "stroke-width": "1",
  });
  const tipLine1 = el("text", {
    x: 8,
    y: 17,
    fill: "var(--inv-ink)",
    "font-size": "11",
    "font-weight": "700",
    class: "mono",
  });
  const tipLine2 = el("text", {
    x: 8,
    y: 34,
    fill: "var(--inv-ink)",
    "font-size": "10",
    opacity: "0.85",
    class: "mono",
  });
  tipGroup.appendChild(tipBg);
  tipGroup.appendChild(tipLine1);
  tipGroup.appendChild(tipLine2);

  // Plot points
  cases.forEach((c) => {
    const cx = xScale(c.observed_auc);
    const cyPeg = yScale(c.cypher_predicted);
    const cyOfat = yScale(c.ofat_predicted);

    // Connector line where PEG differs from OFAT
    if (Math.abs(c.cypher_predicted - c.ofat_predicted) > 0.02) {
      plot.appendChild(
        el("line", {
          x1: cx,
          y1: cyOfat,
          x2: cx,
          y2: cyPeg,
          stroke: "var(--ink)",
          "stroke-width": "1.1",
          "stroke-dasharray": "2 2",
        })
      );

      // OFAT hollow circle
      plot.appendChild(
        el("circle", {
          cx,
          cy: cyOfat,
          r: "4.2",
          fill: "var(--bg)",
          stroke: "var(--ink-3)",
          "stroke-width": "1.4",
        })
      );
    }

    // PEG point (solid circle, or square with X if outlier)
    const pt = c.cypher_within_2fold
      ? el("circle", {
          cx,
          cy: cyPeg,
          r: c.is_compound ? "5.2" : "4.2",
          fill: "var(--ink)",
          stroke: "var(--bg)",
          "stroke-width": "1.2",
          style: "cursor: pointer;",
        })
      : el("rect", {
          x: cx - 4.5,
          y: cyPeg - 4.5,
          width: 9,
          height: 9,
          fill: "var(--bg)",
          stroke: "var(--ink)",
          "stroke-width": "2",
          style: "cursor: pointer;",
        });

    pt.addEventListener("mouseenter", () => {
      tipLine1.textContent = `${c.case_id} · ${c.victim_drug}`;
      tipLine2.textContent = `obs ${c.observed_auc}× | PEG ${c.cypher_predicted}× | OFAT ${c.ofat_predicted}×`;
      const tipW = 200;
      const rawTx = cx + 12 + tipW > width ? cx - tipW - 8 : cx + 12;
      const tx = Math.max(margin.left + 4, Math.min(width - tipW - 4, rawTx));
      const ty = cyPeg - 24 < margin.top ? cyPeg + 10 : cyPeg - 24;
      tipBg.setAttribute("width", String(tipW));
      tipGroup.setAttribute("transform", `translate(${tx}, ${ty})`);
      tipGroup.style.display = "block";
    });

    pt.addEventListener("mouseleave", () => {
      tipGroup.style.display = "none";
    });

    plot.appendChild(pt);
  });

  svg.appendChild(tipGroup);
  container.appendChild(svg);
}
