import { renderPathwayGraph } from "./graph_viz.js";
import { renderValidationScatter } from "./charts.js";

const state = {
  metadata: null,
  activeView: "analyze",
  activePresetId: "critical_compound",
  drugs: ["methadone", "fluoxetine"],
  genotypes: { CYP2B6: "*6/*6" },
  kidneyFunction: "normal",
  includeOther: false,
  includeSwaps: false,
  lastData: null,
  benchmarkData: null,
  valFilter: "all",
  graphMode: "graph",
  selectedNodeId: null,
  selectedEdgeKey: null,
  expandedDrugs: new Set(),
  undoStack: null,
  toastTimer: null,
  dropdownFocus: -1,
  unrecognizedUrlDrugs: [],
  retryAction: null,
};

const VIEW_TITLES = {
  analyze: "PEG — Polypharmacy Pathway Graph",
  graph: "Interaction Graph — PEG",
  validation: "Literature Benchmark — PEG",
};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

/* ---------- ERROR & CLIPBOARD HELPERS ---------- */
function showError(message, retryFn = null) {
  state.retryAction = retryFn;
  $("#errorText").textContent = message;
  $("#retryBtn").classList.toggle("hidden", !retryFn);
  $("#errorBanner").classList.remove("hidden");
}

function clearError() {
  state.retryAction = null;
  $("#errorBanner").classList.add("hidden");
}

async function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      /* fallback below */
    }
  }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.setAttribute("readonly", "");
  ta.className = "sr-only";
  document.body.appendChild(ta);
  ta.select();
  let ok = false;
  try {
    ok = document.execCommand("copy");
  } catch {
    ok = false;
  }
  document.body.removeChild(ta);
  return ok;
}

/* ---------- API ---------- */
async function fetchJSON(url, options = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  let data = {};
  try {
    data = await res.json();
  } catch {
    data = {};
  }
  if (!res.ok) throw new Error(data.message || data.error || `Request failed (HTTP ${res.status})`);
  return data;
}

/* ---------- THEME ---------- */
function syncThemeColor(theme) {
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", theme === "dark" ? "#000000" : "#ffffff");
}

function initTheme() {
  const saved = localStorage.getItem("peg_theme") || "light";
  document.documentElement.setAttribute("data-theme", saved);
  syncThemeColor(saved);
  $("#themeToggle").addEventListener("click", () => {
    const cur = document.documentElement.getAttribute("data-theme");
    const next = cur === "light" ? "dark" : "light";
    document.documentElement.setAttribute("data-theme", next);
    localStorage.setItem("peg_theme", next);
    syncThemeColor(next);
  });
}

/* ---------- NAVIGATION ---------- */
function switchView(viewName) {
  state.activeView = viewName;
  const title = VIEW_TITLES[viewName] || VIEW_TITLES.analyze;
  document.title = title;
  const heading = $("#viewHeading");
  if (heading) heading.textContent = title;
  $$(".tab").forEach((t) => {
    const isActive = t.dataset.view === viewName;
    t.classList.toggle("active", isActive);
    t.setAttribute("aria-selected", String(isActive));
  });
  $$(".view").forEach((v) => {
    v.classList.toggle("active", v.id === `view-${viewName}`);
  });

  if (viewName === "graph") {
    renderFullGraphView();
  } else if (viewName === "validation") {
    loadBenchmarkIfNeeded();
  } else if (viewName === "analyze" && state.lastData) {
    renderInlineGraph();
  }
}

/* ---------- PRESETS ---------- */
function renderPresets() {
  const container = $("#presetList");
  container.innerHTML = "";
  state.metadata.presets.forEach((p) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `preset-btn${state.activePresetId === p.id ? " active" : ""}`;
    btn.title = p.note;
    btn.innerHTML = `
      <span class="p-title">${p.label}</span>
      <span class="p-tag mono">${p.tag}</span>
    `;
    btn.addEventListener("click", () => {
      state.activePresetId = p.id;
      state.unrecognizedUrlDrugs = [];
      state.drugs = [...p.drugs];
      state.genotypes = {};
      state.metadata.genes.forEach((g) => {
        state.genotypes[g] = p.genotypes[g] || "*1/*1";
      });
      state.kidneyFunction = "normal";
      state.expandedDrugs.clear();
      renderPresets();
      renderSelectedDrugs();
      renderGenotypes();
      renderKidney();
      runAnalysis();
    });
    container.appendChild(btn);
  });
}

/* ---------- DRUGS INPUT ---------- */
function renderSelectedDrugs() {
  const wrap = $("#selectedDrugs");
  wrap.innerHTML = "";
  const drugMap = new Map(state.metadata.drugs.map((d) => [d.drug_id, d]));

  state.drugs.forEach((id) => {
    const info = drugMap.get(id);
    const chip = document.createElement("span");
    chip.className = "chip";
    chip.innerHTML = `
      <span>${info ? info.name : id}</span>
      <button type="button" aria-label="Remove ${info ? info.name : id}">×</button>
    `;
    chip.querySelector("button").addEventListener("click", () => {
      state.drugs = state.drugs.filter((d) => d !== id);
      state.activePresetId = null;
      renderPresets();
      renderSelectedDrugs();
      runAnalysis();
    });
    wrap.appendChild(chip);
  });
}

function initDrugSearch() {
  const input = $("#drugSearch");
  const dropdown = $("#drugDropdown");

  const getMatches = (q) => {
    const term = q.trim().toLowerCase();
    const chosen = new Set(state.drugs);
    const list = state.metadata.drugs.filter((d) => {
      if (chosen.has(d.drug_id)) return false;
      if (!term) return true;
      return (
        d.name.toLowerCase().includes(term) ||
        d.drug_id.includes(term) ||
        (d.brand_names && d.brand_names.toLowerCase().includes(term)) ||
        d.atc_code.toLowerCase().includes(term) ||
        d.atc_class_name.toLowerCase().includes(term)
      );
    });
    if (!term) return list;
    // Rank exact prefix matches on generic or brand name first
    return list.sort((a, b) => {
      const aScore = a.name.toLowerCase().startsWith(term) || (a.brand_names || "").toLowerCase().startsWith(term) ? 0 : 1;
      const bScore = b.name.toLowerCase().startsWith(term) || (b.brand_names || "").toLowerCase().startsWith(term) ? 0 : 1;
      return aScore - bScore || a.name.localeCompare(b.name);
    });
  };

  const addDrug = (drugId) => {
    if (!state.drugs.includes(drugId)) {
      state.drugs.push(drugId);
      state.activePresetId = null;
      state.unrecognizedUrlDrugs = [];
      renderPresets();
      renderSelectedDrugs();
      runAnalysis();
    }
    input.value = "";
    dropdown.classList.add("hidden");
    state.dropdownFocus = -1;
  };

  const showMatches = () => {
    const matches = getMatches(input.value).slice(0, 10);
    dropdown.innerHTML = "";
    state.dropdownFocus = -1;

    if (!matches.length) {
      dropdown.classList.add("hidden");
      return;
    }

    matches.forEach((d) => {
      const item = document.createElement("button");
      item.type = "button";
      item.className = "auto-item";
      const firstBrand = d.brand_names ? d.brand_names.split(",")[0].trim() : "";
      const rightMeta = [firstBrand, d.atc_code !== "UNMAPPED" ? d.atc_code : "", d.is_prodrug ? "PRODRUG" : ""]
        .filter(Boolean)
        .join(" · ");
      item.innerHTML = `
        <span class="a-name">${d.name}</span>
        <span class="a-meta mono">${rightMeta}</span>
      `;
      item.addEventListener("mousedown", (e) => {
        e.preventDefault();
        addDrug(d.drug_id);
      });
      dropdown.appendChild(item);
    });
    dropdown.classList.remove("hidden");
  };

  input.addEventListener("focus", showMatches);
  input.addEventListener("input", showMatches);
  input.addEventListener("blur", () => {
    setTimeout(() => dropdown.classList.add("hidden"), 120);
  });

  input.addEventListener("keydown", (e) => {
    const items = $$("#drugDropdown .auto-item");
    if (!items.length) return;
    if (e.key === "ArrowDown") {
      e.preventDefault();
      state.dropdownFocus = (state.dropdownFocus + 1) % items.length;
      items.forEach((el, i) => el.classList.toggle("focused", i === state.dropdownFocus));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      state.dropdownFocus = (state.dropdownFocus - 1 + items.length) % items.length;
      items.forEach((el, i) => el.classList.toggle("focused", i === state.dropdownFocus));
    } else if (e.key === "Enter") {
      e.preventDefault();
      const idx = state.dropdownFocus >= 0 ? state.dropdownFocus : 0;
      items[idx].dispatchEvent(new MouseEvent("mousedown"));
    } else if (e.key === "Escape") {
      dropdown.classList.add("hidden");
    }
  });

  $("#clearDrugsBtn").addEventListener("click", () => {
    state.drugs = [];
    state.activePresetId = null;
    state.unrecognizedUrlDrugs = [];
    renderPresets();
    renderSelectedDrugs();
    runAnalysis();
  });
}

/* ---------- GENOTYPES INPUT ---------- */
function renderGenotypes() {
  const list = $("#genotypeList");
  list.innerHTML = "";
  let anyAltered = false;

  state.metadata.genes.forEach((gene) => {
    const options = state.metadata.genotypes[gene] || [];
    const current = state.genotypes[gene] || "*1/*1";
    const isAltered = current !== "*1/*1";
    if (isAltered) anyAltered = true;

    const row = document.createElement("div");
    row.className = `geno-row${isAltered ? " altered" : ""}`;

    const label = document.createElement("label");
    label.className = "geno-label mono";
    label.setAttribute("for", `sel-${gene}`);
    label.innerHTML = `<span class="geno-dot"></span><span>${gene}</span>`;

    const sel = document.createElement("select");
    sel.className = "geno-select mono";
    sel.id = `sel-${gene}`;

    options.forEach((opt) => {
      const o = document.createElement("option");
      o.value = opt.diplotype;
      const shortPheno = opt.phenotype.replace(/\s*Metabolizer/i, "").trim();
      o.textContent = `${opt.diplotype} · ${opt.activity_score}× ${shortPheno}`;
      if (opt.diplotype === current) o.selected = true;
      sel.appendChild(o);
    });

    sel.addEventListener("change", () => {
      state.genotypes[gene] = sel.value;
      state.activePresetId = null;
      renderPresets();
      renderGenotypes();
      runAnalysis();
    });

    row.appendChild(label);
    row.appendChild(sel);
    list.appendChild(row);
  });

  $("#resetGenoBtn").classList.toggle("hidden", !anyAltered);
}

function renderKidney() {
  const sel = $("#kidneySelect");
  if (!sel || !state.metadata.kidney_options) return;
  sel.innerHTML = "";
  state.metadata.kidney_options.forEach((opt) => {
    const o = document.createElement("option");
    o.value = opt.id;
    o.textContent = opt.label;
    if (opt.id === state.kidneyFunction) o.selected = true;
    sel.appendChild(o);
  });
  $("#kidneyRow").classList.toggle("altered", state.kidneyFunction !== "normal");
}

function syncUrlState() {
  const params = new URLSearchParams();
  if (state.drugs.length) params.set("drugs", state.drugs.join(","));
  Object.entries(state.genotypes).forEach(([g, d]) => {
    if (d && d !== "*1/*1") params.set(g, d);
  });
  if (state.kidneyFunction !== "normal") params.set("kidney", state.kidneyFunction);
  const hash = params.toString();
  history.replaceState(null, "", hash ? `#${hash}` : window.location.pathname);
}

function loadUrlState() {
  const raw = window.location.hash.replace(/^#/, "");
  if (!raw) return false;
  const params = new URLSearchParams(raw);
  const dStr = params.get("drugs");
  if (!dStr) return false;
  const validIds = new Set(state.metadata.drugs.map((d) => d.drug_id));
  const rawTokens = dStr
    .split(",")
    .map((s) => s.trim().toLowerCase())
    .filter(Boolean);
  const parsedDrugs = [];
  const unknownDrugs = [];
  rawTokens.forEach((tok) => {
    if (validIds.has(tok)) {
      if (!parsedDrugs.includes(tok)) parsedDrugs.push(tok);
    } else {
      unknownDrugs.push(tok);
    }
  });
  state.unrecognizedUrlDrugs = unknownDrugs;
  if (!parsedDrugs.length) return false;

  state.activePresetId = null;
  state.drugs = parsedDrugs;
  state.metadata.genes.forEach((g) => {
    state.genotypes[g] = params.get(g) || "*1/*1";
  });
  const k = (params.get("kidney") || "normal").toLowerCase();
  state.kidneyFunction = ["normal", "mild", "moderate", "severe"].includes(k) ? k : "normal";
  return true;
}

function renderUnrecognizedNotice(list) {
  const banner = $("#unrecognizedBanner");
  if (!banner) return;
  if (!list || !list.length) {
    banner.classList.add("hidden");
    banner.textContent = "";
    return;
  }
  banner.textContent = `Skipped unrecognized medication${list.length > 1 ? "s" : ""} from URL: ${list.join(", ")}`;
  banner.classList.remove("hidden");
}

/* ---------- ANALYSIS RENDER ---------- */
async function runAnalysis() {
  syncUrlState();
  $("#loadingState").classList.add("hidden");
  renderUnrecognizedNotice(state.unrecognizedUrlDrugs);

  if (state.drugs.length === 0) {
    clearError();
    $("#emptyState").classList.remove("hidden");
    $("#resultsContainer").classList.add("hidden");
    state.lastData = null;
    state.selectedNodeId = null;
    if (state.activeView === "graph") renderFullGraphView();
    return;
  }

  $("#emptyState").classList.add("hidden");
  if (!state.lastData) {
    $("#loadingState").classList.remove("hidden");
  }

  try {
    const data = await fetchJSON("/api/analyze", {
      method: "POST",
      body: JSON.stringify({
        patient_id: "PATIENT_01",
        drugs: state.drugs,
        genotypes: state.genotypes,
        kidney_function: state.kidneyFunction,
        include_other: state.includeOther,
        include_swaps: true,
        show_swaps_in_graph: state.includeSwaps || state.activeView === "graph",
      }),
    });

    clearError();
    $("#loadingState").classList.add("hidden");
    $("#resultsContainer").classList.remove("hidden");
    state.lastData = data;
    const allUnknown = [...new Set([...state.unrecognizedUrlDrugs, ...(data.unrecognized_drugs || [])])];
    renderUnrecognizedNotice(allUnknown);
    renderAnalysisResults(data);

    if (state.activeView === "graph") {
      renderFullGraphView();
    }
  } catch (err) {
    $("#loadingState").classList.add("hidden");
    showError(`Analysis error: ${err.message}`, runAnalysis);
  }
}

function riskLabel(level) {
  if (level === "red") return "CRITICAL";
  if (level === "amber") return "ELEVATED";
  return "NO BOTTLENECK";
}

function evidenceTierLabel(status) {
  const map = {
    "fda-label-extracted": "FDA Label (Extracted fm)",
    "fda-substrate-default": "FDA Clinical Table (Substrate)",
    "fda-clinical-table": "FDA Clinical DDI Table",
    "fda-transporter-table": "FDA Transporter Table",
    "cpic-guideline": "CPIC Pharmacogenomic API",
    "modeled-counterfactual": "Modeled Swap",
    "unclassified-default": "Default (No CYP Substrate Data)",
    "user-input": "User Input",
  };
  return map[status] || status || "Reference DB";
}

function relationDescription(type) {
  const map = {
    METABOLIZED_BY: "Metabolic clearance fraction (fm%) through enzyme",
    INHIBITS: "Inhibits enzyme or transporter clearance pathway",
    INDUCES: "Induces enzyme expression, accelerating clearance",
    TRANSPORTED_BY: "Substrate transported across membrane by protein",
    AFFECTS: "Inherited diplotype modifies baseline enzyme activity",
    SWAP_FOR: "Same-ATC-class counterfactual replacement candidate",
    TAKES: "Active medication in patient regimen",
  };
  return map[type] || type;
}

function renderAnalysisResults(data) {
  const { assessment, swaps } = data;

  // Pick peak deviation for display (if severe induction < 0.7x and max <= 1.25x, show min)
  const isInductionDominant =
    assessment.min_exposure_fold < 0.7 && assessment.max_exposure_fold < 1.25;
  const headlineExposure = isInductionDominant
    ? assessment.min_exposure_fold
    : assessment.max_exposure_fold;

  $("#kpiExposure").textContent = `${headlineExposure.toFixed(2)}×`;

  // Compare worst drug against its OFAT baseline
  const worstDrug = assessment.results.reduce((a, b) =>
    Math.max(b.exposure_fold, 1 / Math.max(b.exposure_fold, 0.01)) >
    Math.max(a.exposure_fold, 1 / Math.max(a.exposure_fold, 0.01))
      ? b
      : a
  );
  if (
    worstDrug &&
    worstDrug.ofat_exposure_fold != null &&
    Math.abs(worstDrug.exposure_fold - worstDrug.ofat_exposure_fold) >= 0.05
  ) {
    $("#kpiOfat").textContent = `single-factor: ${worstDrug.ofat_exposure_fold.toFixed(2)}×`;
  } else {
    $("#kpiOfat").textContent = "";
  }

  const badge = $("#kpiBadge");
  badge.textContent = riskLabel(assessment.highest_risk);
  badge.className = `badge ${assessment.highest_risk}`;

  const bnWrap = $("#kpiBottlenecks");
  bnWrap.innerHTML = "";
  if (assessment.shared_bottlenecks.length) {
    assessment.shared_bottlenecks.forEach((enz) => {
      const span = document.createElement("span");
      span.className = "bn-tag mono";
      span.textContent = enz;
      bnWrap.appendChild(span);
    });
  } else {
    bnWrap.innerHTML = `<span class="muted mono">None</span>`;
  }

  renderPdAlerts(assessment.pd_alerts || []);
  renderInlineGraph();
  renderSwaps(swaps);
  renderDrugBreakdowns(assessment.results);
}

function renderPdAlerts(alerts) {
  const strip = $("#pdStrip");
  if (!alerts || alerts.length === 0) {
    strip.classList.add("hidden");
    strip.innerHTML = "";
    return;
  }
  strip.classList.remove("hidden");
  strip.innerHTML = alerts
    .map(
      (a) => `
      <div class="pd-item">
        <div class="pd-left">
          <span class="pd-tag mono ${a.severity}">${a.label}</span>
          <strong>${a.drugs.join(" + ")}</strong>
          <span class="muted">${a.mechanism}</span>
        </div>
        <span class="muted mono pd-source">${a.source}</span>
      </div>
    `
    )
    .join("");
}

function renderInlineGraph() {
  if (!state.lastData) return;
  const stage = $("#inlineGraphStage");
  renderPathwayGraph(stage, state.lastData.graph, {
    compact: true,
    onSelect: (node) => {
      if (node.type === "drug" && node.drug_id) {
        state.expandedDrugs.add(node.drug_id);
        renderDrugBreakdowns(state.lastData.assessment.results);
        const card = document.getElementById(`drug-card-${node.drug_id}`);
        if (card) card.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
    },
  });
}

function renderSwaps(swaps) {
  const panel = $("#swapsPanel");
  const list = $("#swapList");
  list.innerHTML = "";

  if (!swaps || swaps.length === 0) {
    panel.classList.add("hidden");
    return;
  }

  panel.classList.remove("hidden");
  const topSwaps = swaps.slice(0, 4);
  $("#swapsCount").textContent = `${topSwaps.length} option${topSwaps.length > 1 ? "s" : ""}`;

  topSwaps.forEach((s) => {
    const row = document.createElement("div");
    row.className = "swap-row";

    const deltaSign = s.exposure_delta >= 0 ? "−" : "+";
    const absDelta = Math.abs(s.exposure_delta).toFixed(2);

    const pdBadgeHtml =
      s.pd_warnings && s.pd_warnings.length
        ? `<span class="micro-tag mono" title="Pharmacodynamic warning on resulting regimen">PD: ${s.pd_warnings.join(", ")}</span>`
        : "";

    row.innerHTML = `
      <div class="swap-info">
        <div class="swap-title">${s.original_drug} → ${s.replacement_name} ${pdBadgeHtml}</div>
        <div class="swap-meta">${s.atc_class} · <span class="mono">${s.prior_max_exposure.toFixed(2)}× → ${s.new_max_exposure.toFixed(2)}×</span></div>
      </div>
      <div class="swap-actions">
        <span class="swap-delta mono">${deltaSign}${absDelta}×</span>
        <span class="badge ${s.new_worst_risk}">${riskLabel(s.new_worst_risk)}</span>
        <button class="solid-btn" type="button">Apply</button>
      </div>
    `;

    row.querySelector("button").addEventListener("click", () => {
      const prevDrugs = [...state.drugs];
      state.undoStack = {
        drugs: prevDrugs,
        presetId: state.activePresetId,
        label: `Swapped ${s.original_drug} → ${s.replacement_name}`,
      };
      state.drugs = state.drugs.map((d) =>
        d === s.original_drug_id ? s.replacement_drug : d
      );
      state.activePresetId = null;
      renderPresets();
      renderSelectedDrugs();
      runAnalysis();
      showUndoToast(state.undoStack.label);
    });

    list.appendChild(row);
  });
}

function renderDrugBreakdowns(results) {
  const wrap = $("#drugRows");
  wrap.innerHTML = "";
  $("#drugsSummaryNote").textContent = `${results.length} active`;

  // Auto-expand the highest risk drug on first load if nothing manually expanded
  if (state.expandedDrugs.size === 0) {
    const flagged = results.find((r) => r.risk_level !== "green");
    if (flagged) state.expandedDrugs.add(flagged.drug_id);
  }

  results.forEach((r) => {
    const isOpen = state.expandedDrugs.has(r.drug_id);
    const card = document.createElement("div");
    card.id = `drug-card-${r.drug_id}`;
    card.className = `drug-card risk-${r.risk_level}${isOpen ? " open" : ""}`;

    const pct = Math.round(r.residual_clearance * 100);
    const barPct = Math.max(2, Math.min(100, pct));
    const isInduced = pct > 105;

    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "drug-summary";
    btn.innerHTML = `
      <div class="drug-name-col">
        <div class="drug-title-line">
          <span class="drug-name">${r.drug_name}</span>
          ${r.is_prodrug ? `<span class="micro-tag mono">PRODRUG</span>` : ""}
        </div>
        <span class="drug-atc mono">${r.atc_code} · ${r.atc_class_name}</span>
      </div>
      <div class="bar-wrap">
        <div class="bar-track">
          <div class="bar-fill${isInduced ? " induced" : ""}" style="width:${barPct}%"></div>
        </div>
        <div class="bar-caption mono">
          <span>Clearance ${pct}%</span>
          <span>${r.bottleneck_enzymes.length ? r.bottleneck_enzymes.join(", ") : "Open"}</span>
        </div>
      </div>
      <div class="exposure-num mono">${r.exposure_fold.toFixed(2)}×</div>
      <div class="drug-badge-col"><span class="badge ${r.risk_level}">${riskLabel(r.risk_level)}</span></div>
      <div class="chevron">▸</div>
    `;

    btn.addEventListener("click", () => {
      if (state.expandedDrugs.has(r.drug_id)) {
        state.expandedDrugs.delete(r.drug_id);
        card.classList.remove("open");
      } else {
        state.expandedDrugs.add(r.drug_id);
        card.classList.add("open");
      }
    });
    card.appendChild(btn);

    if (r.prodrug_warning) {
      const alert = document.createElement("div");
      alert.className = "alert-line";
      alert.textContent = r.prodrug_warning;
      card.appendChild(alert);
    }

    if (r.induction_warning) {
      const alert = document.createElement("div");
      alert.className = "alert-line";
      alert.textContent = r.induction_warning;
      card.appendChild(alert);
    }

    const detail = document.createElement("div");
    detail.className = "drug-detail";

    const rowsHtml = r.breakdowns
      .map((b) => {
        const factors = [];
        if (b.inhibitors && b.inhibitors.length) {
          factors.push(...b.inhibitors.map((i) => `${i.drug} (${i.strength})`));
        }
        if (b.inducers && b.inducers.length) {
          factors.push(...b.inducers.map((i) => `${i.drug} (+${i.strength})`));
        }
        const isBn = r.bottleneck_enzymes.includes(b.enzyme);
        const confMap = {
          "fda-label-extracted": "Label",
          "fda-substrate-default": "FDA",
          "unclassified-default": "Default",
        };
        const confLabel = confMap[b.status] || "";
        const confHtml = confLabel ? `<span class="conf-tag mono" title="${b.source}">${confLabel}</span>` : "";
        return `
          <tr class="${isBn ? "row-highlight" : ""}">
            <td class="mono">${b.enzyme}${confHtml}</td>
            <td class="num mono">${Math.round(b.fm * 100)}%</td>
            <td class="num mono">${b.gene_activity.toFixed(2)}×</td>
            <td class="num mono">${b.blocking_factor > 1 ? `÷${b.blocking_factor.toFixed(1)}` : b.induction_factor > 1 ? `×${b.induction_factor.toFixed(1)}` : "1.0"}</td>
            <td>${factors.length ? factors.join(", ") : `<span class="muted">—</span>`}</td>
            <td class="num mono">${(b.contribution * 100).toFixed(1)}%</td>
          </tr>
        `;
      })
      .join("");

    const extraPills = [];
    if (r.gut_ratio && Math.abs(r.gut_ratio - 1.0) >= 0.05) {
      extraPills.push(`<span class="factor-pill mono">Gut First-Pass (Fg): ×${r.gut_ratio.toFixed(2)}</span>`);
    }
    if (r.transporter_effects && r.transporter_effects.length) {
      r.transporter_effects.forEach((te) => {
        const multTxt = te.fold_multiplier > 1 ? ` ×${te.fold_multiplier.toFixed(2)}` : " (shared OATP1B)";
        extraPills.push(`<span class="factor-pill mono">${te.transporter} blocked by ${te.inhibitors.join(", ")}${multTxt}</span>`);
      });
    }
    const extraHtml = extraPills.length ? `<div class="extra-factors">${extraPills.join("")}</div>` : "";

    const labelLink = r.dailymed_url
      ? `<a class="link-btn mono" href="${r.dailymed_url}" target="_blank" rel="noopener">DailyMed Label ↗</a>`
      : "";
    const metaLine = `<div class="drug-meta-line"><span class="mono">${r.source || "peg.db"}</span>${labelLink}</div>`;

    detail.innerHTML = `
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>Enzyme</th>
              <th class="num">Share</th>
              <th class="num">Gene</th>
              <th class="num">Modifier</th>
              <th>Acting Drugs</th>
              <th class="num">Net Clearance</th>
            </tr>
          </thead>
          <tbody>${rowsHtml}</tbody>
        </table>
      </div>
      ${extraHtml}
      ${metaLine}
    `;
    card.appendChild(detail);
    wrap.appendChild(card);
  });
}

/* ---------- FULL GRAPH VIEW ---------- */
function renderFullGraphView() {
  const emptyEl = $("#graphEmptyState");
  const stageEl = $("#fullGraphStage");
  const tableEl = $("#graphTableWrap");
  if (!state.lastData || state.drugs.length === 0) {
    emptyEl.classList.remove("hidden");
    stageEl.classList.add("hidden");
    tableEl.classList.add("hidden");
    stageEl.innerHTML = "";
    $("#graphTableBody").innerHTML = "";
    $("#nodeInspector").innerHTML = `<p class="muted">No active regimen selected.</p>`;
    $("#graphBottleneckList").innerHTML = `<p class="muted">No active bottlenecks.</p>`;
    $("#cypherPreview").textContent = "// Add medications to generate Cypher query.";
    return;
  }

  emptyEl.classList.add("hidden");
  const gData = state.lastData.graph;

  $("#graphBackendTag").textContent = gData.backend;
  $("#cypherPreview").textContent = gData.cypher_query;

  const bnList = $("#graphBottleneckList");
  bnList.innerHTML = "";
  if (gData.bottlenecks.length) {
    gData.bottlenecks.forEach((b) => {
      const p = document.createElement("div");
      p.className = "kv-row";
      p.innerHTML = `<strong class="mono">${b.enzyme}</strong><span>${b.explanation}</span>`;
      bnList.appendChild(p);
    });
  } else {
    bnList.innerHTML = `<p class="muted">No active bottlenecks.</p>`;
  }

  renderGraphTable(gData);

  if (state.graphMode === "table") {
    stageEl.classList.add("hidden");
    tableEl.classList.remove("hidden");
    return;
  }

  tableEl.classList.add("hidden");
  stageEl.classList.remove("hidden");
  renderPathwayGraph(stageEl, gData, {
    compact: false,
    selectedId: state.selectedNodeId,
    selectedEdgeKey: state.selectedEdgeKey,
    onSelect: (node, connectedEdges) => {
      state.selectedNodeId = node.id;
      state.selectedEdgeKey = null;
      renderNodeInspector(node, connectedEdges);
      renderFullGraphView();
    },
    onSelectEdge: (edge, edgeKey) => {
      state.selectedEdgeKey = edgeKey;
      state.selectedNodeId = null;
      renderEdgeInspector(edge, gData);
      renderFullGraphView();
    },
  });
}

function renderGraphTable(gData) {
  const tbody = $("#graphTableBody");
  if (!tbody) return;
  const nodeMap = new Map(gData.nodes.map((n) => [n.id, n.label]));
  const rows = gData.edges.filter((e) => e.type !== "TAKES");
  if (!rows.length) {
    tbody.innerHTML = `<tr><td colspan="6" class="empty-cell">No pathway relationships in current regimen.</td></tr>`;
    return;
  }
  tbody.innerHTML = rows
    .map((e) => {
      const fromLabel = nodeMap.get(e.source) || e.source;
      const toLabel = nodeMap.get(e.target) || e.target;
      const val = e.label || (e.fm != null ? `${Math.round(e.fm * 100)}%` : "—");
      const tier = evidenceTierLabel(e.status);
      const src = e.source_ref || "peg.db";
      const dt = e.retrieval_date ? ` (${e.retrieval_date})` : "";
      return `
        <tr>
          <td><strong>${fromLabel}</strong></td>
          <td class="mono">${e.type}</td>
          <td><strong>${toLabel}</strong></td>
          <td class="num mono">${val}</td>
          <td class="mono">${tier}</td>
          <td class="muted">${src}${dt}</td>
        </tr>
      `;
    })
    .join("");
}

function renderEdgeInspector(edge, gData) {
  const box = $("#nodeInspector");
  const nodeMap = new Map(gData.nodes.map((n) => [n.id, n.label]));
  const rows = [
    ["Relation", edge.type],
    ["From", nodeMap.get(edge.source) || edge.source],
    ["To", nodeMap.get(edge.target) || edge.target],
    ["Value", edge.label || "—"],
    ["Meaning", relationDescription(edge.type)],
    ["Evidence Tier", evidenceTierLabel(edge.status)],
    ["Source", edge.source_ref || "peg.db"],
  ];
  if (edge.retrieval_date) rows.push(["Retrieved", edge.retrieval_date]);

  box.innerHTML = rows
    .map(([k, v]) => `<div class="kv-row"><span class="muted">${k}</span><span class="mono">${v}</span></div>`)
    .join("");
}

function renderNodeInspector(node, connectedEdges) {
  const box = $("#nodeInspector");
  const rows = [
    ["Node", node.label],
    ["Type", node.type],
  ];
  if (node.exposure_fold != null) rows.push(["Exposure", `${node.exposure_fold.toFixed(2)}×`]);
  if (node.risk_level) rows.push(["Modeled Risk", riskLabel(node.risk_level)]);
  if (node.activity != null) rows.push(["Activity", `${node.activity}×`]);
  if (node.bottleneck != null) rows.push(["Bottleneck", node.bottleneck ? "Yes" : "No"]);
  if (node.source_ref) rows.push(["Source", node.source_ref]);
  if (node.retrieval_date) rows.push(["Retrieved", node.retrieval_date]);

  const kvHtml = rows
    .map(([k, v]) => `<div class="kv-row"><span class="muted">${k}</span><span class="mono">${v}</span></div>`)
    .join("");

  const labelHtml = node.dailymed_url
    ? `<div class="kv-row"><span class="muted">FDA Label</span><a class="link-btn mono" href="${node.dailymed_url}" target="_blank" rel="noopener">DailyMed ↗</a></div>`
    : "";

  const edgesHtml = connectedEdges.length
    ? connectedEdges
        .map(
          (e) =>
            `<div class="kv-row"><span class="mono">${e.type}</span><span class="mono">${e.label || "—"}</span></div>`
        )
        .join("")
    : `<p class="muted">No direct edges.</p>`;

  box.innerHTML = `${kvHtml}${labelHtml}<div class="inspector-subhead"><strong>Connections</strong>${edgesHtml}</div>`;
}

/* ---------- VALIDATION VIEW ---------- */
async function loadBenchmarkIfNeeded() {
  if (!state.benchmarkData) {
    $("#valLoading").classList.remove("hidden");
    $("#valContent").classList.add("hidden");
    try {
      state.benchmarkData = await fetchJSON("/api/benchmark");
      clearError();
    } catch (err) {
      $("#valLoading").classList.add("hidden");
      showError(`Unable to load clinical validation data: ${err.message}`, loadBenchmarkIfNeeded);
      return;
    }
    $("#valLoading").classList.add("hidden");
    $("#valContent").classList.remove("hidden");
  }
  renderValidation(state.benchmarkData);
}

function renderValidation(data) {
  $("#valAcc").textContent = `${data.cypher_2fold_pct.toFixed(1)}%`;
  $("#valAccCount").textContent = `${data.cypher_2fold_count}/${data.total_cases} (OFAT ${data.ofat_2fold_count}/${data.total_cases})`;

  $("#valCompMape").textContent = `${data.compound_cypher_mape.toFixed(1)}%`;
  $("#valCompOfat").textContent = `vs ${data.compound_ofat_mape.toFixed(1)}% OFAT`;

  $("#valMape").textContent = `${data.cypher_mape.toFixed(1)}%`;
  $("#valOfatMape").textContent = `vs ${data.ofat_mape.toFixed(1)}% OFAT`;

  const audit = state.metadata.audit;
  const auditBadge = $("#valAuditBadge");
  const auditOk = audit.fm_sum_ok && audit.activity_bounds_ok && audit.referential_integrity_ok;
  auditBadge.textContent = auditOk ? "CHECKS PASS" : "CHECK";
  auditBadge.className = `badge ${auditOk ? "green" : "red"}`;
  renderAuditDetails(audit);

  const filtered = data.cases.filter((c) => {
    if (state.valFilter === "compound") return c.is_compound;
    if (state.valFilter === "fail") return !c.cypher_within_2fold;
    return true;
  });

  renderValidationScatter($("#scatterChart"), filtered);

  const tbody = $("#valTableBody");
  if (!filtered.length) {
    tbody.innerHTML = `<tr><td colspan="7" class="empty-cell">No clinical cases match this filter.</td></tr>`;
    return;
  }
  tbody.innerHTML = filtered
    .map((c) => {
      const refHtml = c.pubmed_url
        ? `<a class="link-btn mono" href="${c.pubmed_url}" target="_blank" rel="noopener">${c.study_ref} ↗</a>`
        : c.study_ref;
      const errPct = c.observed_auc > 0
        ? Math.round((Math.abs(c.cypher_predicted - c.observed_auc) / c.observed_auc) * 100)
        : 0;
      return `
      <tr class="${!c.cypher_within_2fold ? "row-highlight" : ""}">
        <td class="mono nowrap">${c.case_id}${c.is_compound ? " *" : ""}</td>
        <td>
          <strong>${c.regimen}</strong> <span class="muted mono">(${c.genotype})</span>
          <span class="case-note">${refHtml}${!c.cypher_within_2fold ? ` — ${c.notes}` : ""}</span>
        </td>
        <td class="num mono">${c.observed_auc.toFixed(2)}×</td>
        <td class="num mono"><strong>${c.cypher_predicted.toFixed(2)}×</strong></td>
        <td class="num mono muted">${c.ofat_predicted.toFixed(2)}×</td>
        <td class="num mono muted">${errPct}%</td>
        <td><span class="badge ${c.cypher_within_2fold ? "green" : "red"}">${c.cypher_within_2fold ? "PASS" : "FAIL"}</span></td>
      </tr>
    `;
    })
    .join("");
}

function renderAuditDetails(audit) {
  const body = $("#auditDetailsBody");
  const ver = $("#auditVersionTag");
  if (!body || !audit) return;
  if (ver && state.metadata) {
    ver.textContent = `PEG v${state.metadata.app_version || "1.2.0"} · ${state.metadata.model_version || "v1"}`;
  }
  const counts = audit.status_counts || {};
  const logs = (audit.ingestion_log || [])
    .map((l) => `<div class="kv-row"><span>${l.source_name}</span><span class="mono">${l.record_count} (${l.retrieval_date})</span></div>`)
    .join("");

  body.innerHTML = `
    <div class="audit-block">
      <h4>Structural Checks</h4>
      <div class="kv-row"><span>Metabolism fm sums = 1.0</span><span class="mono">${audit.fm_sum_ok ? "PASS" : "FAIL"}</span></div>
      <div class="kv-row"><span>CPIC activity bounds</span><span class="mono">${audit.activity_bounds_ok ? "PASS" : "FAIL"}</span></div>
      <div class="kv-row"><span>Referential integrity</span><span class="mono">${audit.referential_integrity_ok ? "PASS" : "FAIL"}</span></div>
    </div>
    <div class="audit-block">
      <h4>Dataset Evidence Counts</h4>
      <div class="kv-row"><span>Total catalog drugs</span><span class="mono">${counts.drugs_total ?? "—"}</span></div>
      <div class="kv-row"><span>FDA-label extracted fm edges</span><span class="mono">${counts.metabolism_label_extracted ?? "—"} / ${counts.metabolism_total ?? "—"}</span></div>
      <div class="kv-row"><span>FDA substrate default edges</span><span class="mono">${counts.metabolism_fda_default ?? "—"}</span></div>
      <div class="kv-row"><span>FDA transporter edges</span><span class="mono">${counts.transporter_edges_fda ?? "—"}</span></div>
      <div class="kv-row"><span>PD safety guardrail rules</span><span class="mono">${counts.pd_risks_total ?? "—"}</span></div>
    </div>
    <div class="audit-block">
      <h4>API Ingestion Log</h4>
      ${logs || `<p class="muted">No ingestion records.</p>`}
    </div>
  `;
}

function renderMethodsProvenance() {
  const el = $("#methodsProvenance");
  if (!el || !state.metadata) return;
  const logs = (state.metadata.audit && state.metadata.audit.ingestion_log) || [];
  const latestDate = logs.length ? logs[0].retrieval_date : "unknown";
  el.textContent = `App v${state.metadata.app_version || "1.2.0"} · Model ${state.metadata.model_version || "v1"} · peg.db last retrieved ${latestDate}`;
}

function downloadReproducibilityReport() {
  if (!state.metadata) return;
  const report = {
    tool: "PEG — Polypharmacy Pathway Graph",
    app_version: state.metadata.app_version || "1.2.0",
    model_version: state.metadata.model_version || "hepatic-cyp-fg-transporter-renal-v1",
    generated_at_utc: new Date().toISOString(),
    intended_use: "Educational and pharmacology research estimate only. Not clinical advice or a medical device.",
    inputs: {
      drugs: state.drugs,
      genotypes: state.genotypes,
      kidney_function: state.kidneyFunction,
      include_non_cyp: state.includeOther,
    },
    assessment: state.lastData ? state.lastData.assessment : null,
    suggested_swaps: state.lastData ? state.lastData.swaps : [],
    data_integrity_audit: state.metadata.audit,
    limitations: [
      "Linear steady-state clearance approximation; does not adjust for dose, age, weight, or hepatic Child-Pugh score.",
      "NO BOTTLENECK means no modeled CYP/transporter/renal blockage detected, not clinical safety.",
      "DailyMed SPL labels are manufacturer-submitted and not independently re-reviewed by NLM.",
      "CPIC activity scores interpret existing genetic test results and do not advise whether to order testing.",
    ],
  };
  const blob = new Blob([JSON.stringify(report, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `peg-report-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, "-")}.json`;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

/* ---------- TOAST ---------- */
function showUndoToast(text) {
  $("#undoText").textContent = text;
  const toast = $("#undoToast");
  toast.classList.remove("hidden");
  clearTimeout(state.toastTimer);
  state.toastTimer = setTimeout(() => toast.classList.add("hidden"), 7000);
}

/* ---------- NEO4J MODAL ---------- */
function updateNeo4jBadge(connected, runtimeConfigEnabled = false) {
  $("#neo4jDot").classList.toggle("connected", connected);
  $("#neo4jLabel").textContent = connected ? "Neo4j Live" : "Graph DB";
  const form = $("#neo4jAdminForm");
  const locked = $("#neo4jLockedNotice");
  const discBtn = $("#disconnectNeo4jBtn");
  const connBtn = $("#connectNeo4jBtn");
  const desc = $("#neo4jStatusDesc");
  if (desc) {
    desc.textContent = connected
      ? "Connected to a server-configured Neo4j AuraDB instance."
      : "Running on the built-in local SQLite graph engine (data/peg.db).";
  }
  if (form && locked && discBtn && connBtn) {
    form.classList.toggle("hidden", !runtimeConfigEnabled);
    locked.classList.toggle("hidden", runtimeConfigEnabled);
    discBtn.classList.toggle("hidden", !runtimeConfigEnabled);
    connBtn.classList.toggle("hidden", !runtimeConfigEnabled);
  }
}

function initNeo4jModal() {
  const modal = $("#neo4jModal");
  const msg = $("#neo4jMsg");

  $("#neo4jStatusBtn").addEventListener("click", () => {
    msg.classList.add("hidden");
    modal.classList.remove("hidden");
  });

  $("#closeNeo4jModal").addEventListener("click", () => modal.classList.add("hidden"));
  $("#closeNeo4jFooterBtn").addEventListener("click", () => modal.classList.add("hidden"));
  modal.addEventListener("click", (e) => {
    if (e.target === modal) modal.classList.add("hidden");
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      ["#neo4jModal", "#shareModal", "#methodsModal"].forEach((id) => {
        const el = $(id);
        if (el && !el.classList.contains("hidden")) el.classList.add("hidden");
      });
    }
  });

  $("#connectNeo4jBtn").addEventListener("click", async () => {
    msg.classList.remove("hidden");
    msg.textContent = "Connecting...";
    const token = ($("#neo4jAdminToken")?.value || "").trim();
    try {
      const res = await fetchJSON("/api/neo4j/connect", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
        body: JSON.stringify({
          action: "connect",
          uri: $("#neo4jUri").value,
          user: $("#neo4jUser").value,
          password: $("#neo4jPassword").value,
        }),
      });
      updateNeo4jBadge(res.connected, true);
      msg.textContent = res.message;
      runAnalysis();
    } catch (err) {
      updateNeo4jBadge(false, true);
      msg.textContent = err.message;
    }
  });

  $("#disconnectNeo4jBtn").addEventListener("click", async () => {
    msg.classList.remove("hidden");
    msg.textContent = "Switching to local SQLite graph...";
    const token = ($("#neo4jAdminToken")?.value || "").trim();
    try {
      const res = await fetchJSON("/api/neo4j/connect", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
        body: JSON.stringify({ action: "disconnect" }),
      });
      updateNeo4jBadge(false, true);
      msg.textContent = res.message;
      runAnalysis();
    } catch (err) {
      msg.textContent = err.message;
    }
  });
}

/* ---------- BOOT ---------- */
async function init() {
  initTheme();
  initNeo4jModal();

  // Global error retry button
  $("#retryBtn").addEventListener("click", () => {
    if (typeof state.retryAction === "function") {
      state.retryAction();
    }
  });

  // Tabs
  $$(".tab").forEach((t) =>
    t.addEventListener("click", () => switchView(t.dataset.view))
  );
  $("#brandReset").addEventListener("click", () => switchView("analyze"));
  $("#expandGraphBtn").addEventListener("click", () => switchView("graph"));
  $("#graphBackToAnalyze").addEventListener("click", () => switchView("analyze"));

  // Graph layer toggles (synced between inline and full)
  const syncToggles = () => {
    $("#inlineShowOther").checked = state.includeOther;
    $("#fullShowOther").checked = state.includeOther;
    $("#inlineShowSwaps").checked = state.includeSwaps;
    $("#fullShowSwaps").checked = state.includeSwaps;
    runAnalysis();
  };

  $("#inlineShowOther").addEventListener("change", (e) => {
    state.includeOther = e.target.checked;
    syncToggles();
  });
  $("#fullShowOther").addEventListener("change", (e) => {
    state.includeOther = e.target.checked;
    syncToggles();
  });
  $("#inlineShowSwaps").addEventListener("change", (e) => {
    state.includeSwaps = e.target.checked;
    syncToggles();
  });
  $("#fullShowSwaps").addEventListener("change", (e) => {
    state.includeSwaps = e.target.checked;
    syncToggles();
  });

  // Copy Cypher
  $("#copyCypherBtn").addEventListener("click", async () => {
    const btn = $("#copyCypherBtn");
    if (!state.lastData) {
      btn.textContent = "Empty";
      setTimeout(() => (btn.textContent = "Copy Cypher"), 1200);
      return;
    }
    const ok = await copyText(state.lastData.graph.cypher_query);
    btn.textContent = ok ? "Copied" : "Failed";
    setTimeout(() => (btn.textContent = "Copy Cypher"), 1500);
  });

  // Reset genotypes
  $("#resetGenoBtn").addEventListener("click", () => {
    if (!state.metadata) return;
    state.metadata.genes.forEach((g) => (state.genotypes[g] = "*1/*1"));
    state.activePresetId = null;
    renderPresets();
    renderGenotypes();
    runAnalysis();
  });

  // Undo swap
  $("#undoBtn").addEventListener("click", () => {
    if (!state.undoStack) return;
    state.drugs = [...state.undoStack.drugs];
    state.activePresetId = state.undoStack.presetId ?? null;
    state.undoStack = null;
    $("#undoToast").classList.add("hidden");
    renderPresets();
    renderSelectedDrugs();
    runAnalysis();
  });

  // Validation filter pills
  $$("#valFilters .filter-pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      state.valFilter = pill.dataset.filter;
      $$("#valFilters .filter-pill").forEach((p) =>
        p.classList.toggle("active", p === pill)
      );
      if (state.benchmarkData) renderValidation(state.benchmarkData);
    });
  });

  // Responsive SVG redraw on window resize
  let resizeTimer = null;
  window.addEventListener("resize", () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      if (state.activeView === "analyze" && state.lastData) renderInlineGraph();
      if (state.activeView === "graph" && state.lastData) renderFullGraphView();
      if (state.activeView === "validation" && state.benchmarkData) {
        renderValidation(state.benchmarkData);
      }
    }, 120);
  });

  // Graph / Table mode toggle
  $$("#graphViewToggle .filter-pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      state.graphMode = pill.dataset.gmode;
      $$("#graphViewToggle .filter-pill").forEach((p) =>
        p.classList.toggle("active", p === pill)
      );
      renderFullGraphView();
    });
  });

  // Validation Audit details toggle
  const toggleAuditBtn = $("#toggleAuditBtn");
  if (toggleAuditBtn) {
    toggleAuditBtn.addEventListener("click", () => {
      const panel = $("#auditDetailsPanel");
      const nowHidden = panel.classList.toggle("hidden");
      toggleAuditBtn.textContent = nowHidden ? "Audit Details ▸" : "Hide Audit ▾";
    });
  }

  // Share Preview modal, Export JSON, Print, & Methods/Privacy modal
  const shareModal = $("#shareModal");
  $("#shareBtn").addEventListener("click", () => {
    syncUrlState();
    $("#sharePreviewUrl").textContent = window.location.href;
    shareModal.classList.remove("hidden");
  });
  $("#closeShareModal").addEventListener("click", () => shareModal.classList.add("hidden"));
  $("#cancelShareBtn").addEventListener("click", () => shareModal.classList.add("hidden"));
  shareModal.addEventListener("click", (e) => {
    if (e.target === shareModal) shareModal.classList.add("hidden");
  });
  $("#confirmShareCopyBtn").addEventListener("click", async () => {
    const ok = await copyText(window.location.href);
    shareModal.classList.add("hidden");
    const btn = $("#shareBtn");
    btn.textContent = ok ? "Copied" : "Failed";
    setTimeout(() => (btn.textContent = "Share"), 1500);
  });

  $("#exportReportBtn").addEventListener("click", downloadReproducibilityReport);
  $("#printBtn").addEventListener("click", () => window.print());

  const methodsModal = $("#methodsModal");
  const openMethods = () => {
    renderMethodsProvenance();
    methodsModal.classList.remove("hidden");
  };
  $("#openMethodsBtn").addEventListener("click", openMethods);
  $("#openMethodsInline").addEventListener("click", openMethods);
  $("#closeMethodsModal").addEventListener("click", () => methodsModal.classList.add("hidden"));
  $("#closeMethodsFooterBtn").addEventListener("click", () => methodsModal.classList.add("hidden"));
  methodsModal.addEventListener("click", (e) => {
    if (e.target === methodsModal) methodsModal.classList.add("hidden");
  });

  // Kidney selector
  $("#kidneySelect").addEventListener("change", (e) => {
    state.kidneyFunction = e.target.value;
    state.activePresetId = null;
    renderPresets();
    renderKidney();
    runAnalysis();
  });

  // Re-parse scenario when URL hash changes in-place
  window.addEventListener("hashchange", () => {
    if (!state.metadata) return;
    if (loadUrlState()) {
      renderPresets();
      renderSelectedDrugs();
      renderGenotypes();
      renderKidney();
      runAnalysis();
    }
  });

  // Load metadata & initialize scenario (URL hash takes priority over default preset)
  const bootMetadata = async () => {
    try {
      state.metadata = await fetchJSON("/api/metadata");
      clearError();
    } catch (err) {
      $("#loadingState").classList.add("hidden");
      showError(`Unable to connect to PEG server: ${err.message}`, bootMetadata);
      return;
    }

    updateNeo4jBadge(state.metadata.neo4j.connected, Boolean(state.metadata.neo4j.runtime_config_enabled));

    const counts = state.metadata.audit.status_counts;
    $("#footerAudit").textContent = `${counts.drugs_total} FDA/CPIC drugs · ${counts.genotypes_cpic} CPIC diplotypes · ${counts.transporter_edges_fda} transporter edges · ${counts.validation_pubmed} PubMed studies`;

    const restoredFromUrl = loadUrlState();
    if (!restoredFromUrl) {
      const defaultPreset = state.metadata.presets[0];
      state.activePresetId = defaultPreset.id;
      state.drugs = [...defaultPreset.drugs];
      state.metadata.genes.forEach((g) => {
        state.genotypes[g] = defaultPreset.genotypes[g] || "*1/*1";
      });
      state.kidneyFunction = "normal";
    }

    renderPresets();
    renderSelectedDrugs();
    initDrugSearch();
    renderGenotypes();
    renderKidney();
    await runAnalysis();
  };

  await bootMetadata();
}

init();
