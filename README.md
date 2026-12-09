# PEG — Polypharmacy Pathway Graph

<p align="center">
  <a href="https://peg-2rua.onrender.com">
    <img src="web/og-image.png" alt="PEG Polypharmacy Pathway Graph preview" width="100%" />
  </a>
</p>

<p align="center">
  <strong><a href="https://peg-2rua.onrender.com">Launch Live App ↗</a></strong>
  &nbsp;·&nbsp;
  <a href="https://peg-2rua.onrender.com/api/health">API Health</a>
  &nbsp;·&nbsp;
  <a href="#try-a-live-scenario">Interactive Scenarios</a>
  &nbsp;·&nbsp;
  <a href="#hit-the-live-api-from-your-terminal">Live API</a>
</p>

Most drug-interaction checkers test pairs (`Drug A + Drug B`) in isolation. Real patients stack multiple drugs, slow metabolizer genes, transporter inhibitors, and reduced kidney function at the same time — collapsing clearance pathways that look fine one factor at a time.

**PEG** models hepatic CYPs, gut first-pass ($F_g$), FDA drug transporters, CPIC genotypes, and renal clearance (`eGFR`) on one black-and-white graph, then searches same-class medication swaps that actually open the bottleneck.

> **Not medical advice.** Research & educational tool built from public FDA, CPIC, DailyMed, and PubMed datasets.

---

## Try a Live Scenario

Click any row to open that exact patient regimen preloaded in the live app *(Render free tier sleeps when idle — first cold load takes ~25s)*:

| Regimen & Patient State | What Breaks | PEG Output | Open |
| :--- | :--- | :---: | :---: |
| **Methadone + Fluoxetine + Clarithromycin** (`CYP2B6 *6/*6`) | 3-way drug + gene clearance collapse + additive QT risk | **`2.72×` CRITICAL** | [Run Live ↗](https://peg-2rua.onrender.com/#drugs=methadone,fluoxetine,clarithromycin&CYP2B6=*6/*6) |
| **Colchicine + Clarithromycin** | Dual `CYP3A4` + `P-gp` transporter blockade | **`4.10×` CRITICAL** | [Run Live ↗](https://peg-2rua.onrender.com/#drugs=colchicine,clarithromycin) |
| **Tamoxifen + Paroxetine** | `CYP2D6` blocked → active **Endoxifen** fails to form | **CRITICAL Prodrug** | [Run Live ↗](https://peg-2rua.onrender.com/#drugs=tamoxifen,paroxetine) |
| **Simvastatin + Rifampin** | Strong `CYP3A4` induction wipes out parent exposure | **`0.10×` CRITICAL** | [Run Live ↗](https://peg-2rua.onrender.com/#drugs=simvastatin,rifampin) |
| **Atenolol** (`Severe CKD · eGFR < 30`) | 95% renal clearance blocked — flags non-renal beta-blocker swap | **`3.48×` CRITICAL** | [Run Live ↗](https://peg-2rua.onrender.com/#drugs=atenolol&kidney=severe) |

---

## How the Graph Works

```mermaid
flowchart LR
    classDef drug fill:#ffffff,stroke:#000000,stroke-width:1.5px,color:#000000
    classDef crit fill:#000000,stroke:#000000,stroke-width:2px,color:#ffffff
    classDef enz fill:#f5f5f5,stroke:#000000,stroke-width:1.5px,color:#000000
    classDef swap fill:#ffffff,stroke:#000000,stroke-dasharray:4 3,color:#000000

    M["Methadone\n2.72× CRITICAL"]:::crit
    F["Fluoxetine"]:::drug
    C["Clarithromycin"]:::drug
    G["CYP2B6 *6/*6\n0.5× activity"]:::enz

    E1(("CYP2B6\nBLOCKED")):::crit
    E2(("CYP2C19\nBLOCKED")):::crit
    E3(("CYP3A4\nBLOCKED")):::crit

    S["Swap Candidate\nSame ATC class"]:::swap

    M -->|"40% fm"| E1
    M -->|"20% fm"| E2
    M -->|"25% fm"| E3
    G -.->|"genetic drop"| E1
    F -.->|"Strong block"| E2
    C -.->|"Strong block"| E3
    S -.->|"re-simulate full graph"| M
```

Every analysis evaluates the **whole regimen simultaneously** (`hepatic CYP` + `gut Fg` + `P-gp / OATP1B1 / OATP1B3 / BCRP / OCT2 / OAT1-3 / MATE` + `eGFR` + `prodrug activation` + `QT / bleeding / serotonin / CNS guardrails`) and scores counterfactual same-ATC-class replacements against the same patient state.

---

## Hit the Live API from Your Terminal

No setup needed — paste this directly into your shell to query the deployed engine:

```bash
curl -s -X POST https://peg-2rua.onrender.com/api/analyze \
  -H "Content-Type: application/json" \
  -d '{
    "drugs": ["methadone", "fluoxetine", "clarithromycin"],
    "genotypes": {"CYP2B6": "*6/*6"},
    "kidney_function": "normal"
  }' | python3 -m json.tool | head -n 40
```

---

## Data & Retrospective Literature Benchmark

Nothing is hardcoded in the UI. `data/peg.db` is built reproducibly by `ingest.py` from 4 official public APIs, with raw snapshots stored in `data/raw/`:

| Dataset | Official Origin | What's Inside |
| :--- | :--- | :--- |
| **Drugs & Interactions** | U.S. FDA Clinical CYP & Transporter Tables | **271 drugs** (82 FDA-label `fm`, 82 FDA substrates, 107 perpetrators/transporters), **114** inhibitions, **53** inductions, **125** transporter edges, **98** brand names |
| **Pharmacogenomics** | CPIC REST API (`api.cpicpgx.org/v1`) | **33** CYP diplotypes (`CYP2B6`, `CYP2C19`, `CYP2C9`, `CYP2D6`, `CYP3A5`) + ATC/RxNorm/ClinPGx IDs |
| **FDA Prescribing Labels** | NIH DailyMed SPL API | **96** live `DailyMed Label ↗` links *(manufacturer-submitted SPL)* |
| **Literature Benchmark** | NCBI PubMed E-utilities | **27** curated retrospective published human PK studies with verified PMIDs |

**Retrospective benchmark vs. One-Factor-At-A-Time (OFAT) baseline (27 curated PubMed studies):**
> *Measures agreement with the included retrospective literature cases only; does not establish prospective clinical performance or real-world clinical validation.*
- **Within 2-fold (`0.5× – 2.0×`):** `85.2%` (`23/27`)
- **Compound Drug + Gene error (MAPE):** **`35.5%`** vs. `45.2%` OFAT
- **Overall error (MAPE):** **`38.8%`** vs. `39.8%` OFAT

---

## Expand for Setup, API & Internals

<details>
<summary><strong>Run locally (Mac / Linux / Windows / Phone on Wi-Fi)</strong></summary>

Requires **Python 3.10+**.

```bash
git clone https://github.com/kernel-panic-shit1111/PEG-Polypharmacy-Pathway-Graphs.git
cd PEG-Polypharmacy-Pathway-Graphs
pip install -r requirements.txt
python3 server.py
```

Open `http://127.0.0.1:8000`.

**Open on your phone (same Wi-Fi):** `server.py` binds to `0.0.0.0:8000`. Grab your computer's LAN IP (`ipconfig getifaddr en0` on macOS, `hostname -I` on Linux, `ipconfig` on Windows) and open `http://<LAN-IP>:8000`.

**Docker:**
```bash
docker build -t peg . && docker run -p 7860:7860 peg
```

</details>

<details>
<summary><strong>REST API routes</strong></summary>

| Route | Purpose |
| :--- | :--- |
| `GET /` | Monochrome Black & White web app |
| `GET /api/health` | Health status + live SQLite row counts |
| `GET /api/metadata` | Drug catalog, brand names, DailyMed links, CPIC genotypes, presets |
| `POST /api/analyze` | Multi-factor clearance, PD guardrails, swaps, and graph JSON |
| `GET /api/benchmark` | Runs the 27-study PubMed benchmark live |
| `POST /api/neo4j/connect` | Attach/detach a live Neo4j AuraDB instance at runtime |
| `GET /api/cypher/seed` | Download full `seed.cypher` export generated from `peg.db` |

</details>

<details>
<summary><strong>Rebuild peg.db from live APIs, run tests, or sync Neo4j AuraDB</strong></summary>

```bash
python3 ingest.py                 # Re-fetch CPIC, FDA, DailyMed & PubMed -> data/peg.db
python3 seed.py --export-cypher   # Regenerate seed.cypher
python3 -m pytest -v              # Run all 26 unit, clinical, security, SEO, and API tests
```

For live Neo4j AuraDB traversal, set `NEO4J_URI`, `NEO4J_USER`, and `NEO4J_PASSWORD` (see `.env.example`) or connect directly via the **Graph DB** link in the footer.

</details>

<details>
<summary><strong>Architecture & files</strong></summary>

- `model.py` — Clearance math (`CYP`, `Fg`, transporters, `eGFR`, prodrug activation, PD guardrails, swap search)
- `graph.py` — Hybrid Neo4j / SQLite `MultiDiGraph` builder + Cypher generator
- `db.py` — Data access layer over `data/peg.db`
- `ingest.py` — Reproducible ETL pipeline from CPIC, FDA, DailyMed, and PubMed
- `benchmark.py` — 27-study clinical PK validation runner vs. OFAT
- `server.py` — Starlette + Uvicorn server (rate limiting, security headers, SEO, custom 404)
- `web/` — Zero-framework vanilla frontend (~90 KB total JS + CSS, 0 third-party bundles)
- `test_model.py` & `test_security.py` — 26 automated pharmacology, security, auth, SSRF, and input-validation tests

</details>
