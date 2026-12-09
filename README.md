# PEG — Polypharmacy Pathway Graph

**Live Web App:** **https://peg-2rua.onrender.com** *(free tier — if sleeping, first load takes ~25s)*

**PEG** is an open-source, minimalist black-and-white web app that models **multi-drug, multi-gene, transporter, and kidney clearance bottlenecks** in a single graph — and automatically searches for safer same-class medication swaps.

> **Disclaimer:** Educational and research prototype only. Not for clinical diagnosis, prescribing, or medical advice.

---

## Key Capabilities

| Feature | What It Does |
| :--- | :--- |
| **Multi-Factor Clearance Engine** | Combines hepatic CYP inhibition, enzyme induction, CPIC genetic activity scores, gut-wall first-pass ($F_g$), and renal (`eGFR`) function simultaneously. |
| **FDA Drug Transporters** | Models `P-gp`, `OATP1B1`, `OATP1B3`, `BCRP`, `OCT2`, `OAT1/3`, and `MATE` bottlenecks directly from official FDA tables. |
| **Prodrug Directionality** | Flags reduced active-metabolite yield (e.g., Codeine → Morphine, Clopidogrel → active thiol, Tamoxifen → Endoxifen) instead of only parent-drug accumulation. |
| **Pharmacodynamic Guardrails** | Flags additive **QT Prolongation**, **Bleeding Risk**, **Serotonin Syndrome**, and **CNS / Respiratory Depression** across active regimens and swap candidates. |
| **Counterfactual Swap Search** | Tests same-ATC-class alternatives, re-simulates the entire regimen, blocks unsafe renal swaps in CKD, and applies changes in one click with Undo. |
| **Brand & Generic Search** | Search **271 drugs** by generic or **98 common brand names** (e.g., *Lipitor, Eliquis, Nexium, Prozac, Plavix*). |
| **Interactive Graph & Neo4j** | Pure black-and-white interactive pathway graph (`B / W` invert mode), shareable URL links, printable monochrome reports, and optional live **Neo4j AuraDB** sync. |

---

## Authoritative Data Sources (`data/peg.db`)

All reference records are reproducibly ingested via `python3 ingest.py` with raw API responses archived in `data/raw/`.

| Source | Official Endpoint / Origin | Records Ingested |
| :--- | :--- | :--- |
| **CPIC API** | `api.cpicpgx.org/v1` | **33 CYP diplotypes** (`CYP2B6`, `CYP2C19`, `CYP2C9`, `CYP2D6`, `CYP3A5`), official ATC, RxNorm & ClinPGx IDs |
| **U.S. FDA Clinical Tables** | `fda.gov` CYP & Transporter Examples | **271 drugs**, **114 CYP inhibitions**, **53 CYP inductions**, **125 transporter interactions** |
| **NIH DailyMed API** | `dailymed.nlm.nih.gov` | **96 official FDA SPL label links** (`DailyMed Label ↗`) |
| **NCBI PubMed E-utilities** | `eutils.ncbi.nlm.nih.gov` | **27 live-verified human PK validation studies** with clickable PMIDs |

---

## Clinical Validation Summary

Benchmarked against **27 published human PK studies** (live-verified PMIDs) vs. a standard One-Factor-At-A-Time (**OFAT**) pairwise baseline:

| Metric | PEG (Multi-Factor Graph) | OFAT Baseline (Single-Factor) |
| :--- | :---: | :---: |
| **Within 2-Fold Accuracy (`0.5× – 2.0×`)** | **85.2%** (23 / 27) | 85.2% (23 / 27) |
| **Compound Drug + Gene Error (MAPE)** | **35.5%** | 45.2% |
| **Overall Error (MAPE)** | **38.8%** | 39.8% |

---

## How to Run & Access on Your Device

### 1. Laptop / Desktop (macOS, Linux, Windows)

**Prerequisites:** Python 3.10+

```bash
# 1. Clone the repository
git clone https://github.com/kernel-panic-shit1111/PEG-Polypharmacy-Pathway-Graphs.git
cd PEG-Polypharmacy-Pathway-Graphs

# 2. Install dependencies
pip install -r requirements.txt

# 3. Start PEG
python3 server.py
```

Open **`http://127.0.0.1:8000`** in any web browser.

### 2. Access from Phone or Tablet (Same Wi-Fi)

PEG binds to `0.0.0.0:8000` by default. While `python3 server.py` is running on your computer:

1. Find your computer's local IP address:
   - **macOS:** `ipconfig getifaddr en0`
   - **Windows:** `ipconfig` (look for `IPv4 Address`)
   - **Linux:** `hostname -I`
2. Open **`http://<YOUR-LOCAL-IP>:8000`** in Safari or Chrome on your phone/tablet.

### 3. Deploy Free Online ($0, No Credit Card)

| Platform | Cost | Setup |
| :--- | :---: | :--- |
| **Render (Blueprint — Easiest)** | **$0** | Go to [dashboard.render.com](https://dashboard.render.com) → **New + → Blueprint** → connect `kernel-panic-shit1111/PEG-Polypharmacy-Pathway-Graphs` (`render.yaml` auto-configures the Free tier). |
| **Hugging Face Spaces (Stays awake 48h)** | **$0** | Go to [huggingface.co/new-space](https://huggingface.co/new-space) → **SDK: Docker (Blank)** → push/mirror this repo (`Dockerfile` uses port `7860` automatically). |
| **Docker (Self-Hosted)** | **$0** | `docker build -t peg . && docker run -p 7860:7860 peg` |

### 4. Optional: Connect Neo4j AuraDB & Rebuild Data

```bash
python3 ingest.py                 # Re-fetch live CPIC, FDA, DailyMed & PubMed -> data/peg.db
python3 seed.py --export-cypher   # Export seed.cypher for Neo4j AuraDB
python3 -m pytest -v              # Run all 18 automated unit & API tests
```

Set `NEO4J_URI`, `NEO4J_USER`, and `NEO4J_PASSWORD` (see `.env.example`), or connect live using the **Local Graph** button in the top-right corner of the UI.

---

## API Reference

| Method & Route | Description |
| :--- | :--- |
| `GET /` | Serves the PEG Black & White web application |
| `GET /api/health` | Service health check and database record counts |
| `GET /api/metadata` | Drugs (with brand names & DailyMed links), enzymes, CPIC genotypes, presets, and data audit |
| `POST /api/analyze` | Runs full clearance calculation, PD guardrails, counterfactual swaps, and graph payload |
| `GET /api/benchmark` | Runs the 27-study PubMed clinical validation benchmark |
| `POST /api/neo4j/connect` | Connects or disconnects a live Neo4j AuraDB instance |
| `GET /api/cypher/seed` | Downloads the full Neo4j `seed.cypher` script generated from `data/peg.db` |

---

## Project Structure

| File / Folder | Purpose |
| :--- | :--- |
| `server.py` | Production Starlette + Uvicorn API server (`0.0.0.0:$PORT`, rate limiting, security headers) |
| `web/` | Pure Black & White frontend (`index.html`, `styles.css`, `app.js`, `graph_viz.js`, `charts.js`) |
| `model.py` | Hepatic CYP, gut first-pass ($F_g$), transporter, renal (`eGFR`), prodrug, PD, and swap engine |
| `graph.py` | Hybrid Neo4j AuraDB + SQLite-backed `MultiDiGraph` bottleneck traversal |
| `db.py` | Unified database abstraction reading `data/peg.db` or live Neo4j |
| `ingest.py` | Reproducible ETL pipeline fetching CPIC, FDA, DailyMed, and PubMed into `data/peg.db` |
| `benchmark.py` | 27-study PubMed validation runner vs. OFAT baseline |
| `seed.py` / `seed.cypher` | Neo4j AuraDB schema & batch `UNWIND`/`MERGE` loader |
| `test_model.py` | Automated pytest suite (18 unit, clinical, and API tests) |
| `data/peg.db` & `data/raw/` | Built SQLite database, synced CSVs, and archived raw API responses |
