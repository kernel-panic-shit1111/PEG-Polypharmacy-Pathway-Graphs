"""Unit and integration tests for PEG / CYPher engine, graph, and REST API."""

import asyncio
import json
from pathlib import Path

import pytest

from benchmark import BenchmarkRunner
from graph import CYPherGraph
from model import CYPherModel, RiskLevel, classify_risk
from server import app as starlette_app

DATA_DIR = Path(__file__).resolve().parent / "data"


@pytest.fixture
def engine():
    return CYPherModel(data_path=DATA_DIR)


@pytest.fixture
def graph_engine():
    return CYPherGraph(data_path=DATA_DIR)


def _asgi_request(method: str, path: str, body: dict | None = None):
    """Minimal zero-dependency ASGI caller for testing Starlette routes."""
    payload = json.dumps(body).encode("utf-8") if body is not None else b""
    headers = [(b"host", b"testserver")]
    if body is not None:
        headers.append((b"content-type", b"application/json"))

    async def _run():
        sent = False
        status_code = 500
        chunks = []

        async def receive():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": payload, "more_body": False}
            await asyncio.Event().wait()
            return {"type": "http.disconnect"}

        async def send(msg):
            nonlocal status_code
            if msg["type"] == "http.response.start":
                status_code = msg["status"]
            elif msg["type"] == "http.response.body":
                chunks.append(msg.get("body", b""))

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode("utf-8"),
            "query_string": b"",
            "headers": headers,
        }
        await starlette_app(scope, receive, send)
        return status_code, b"".join(chunks)

    return asyncio.run(_run())


def test_risk_classification():
    assert classify_risk(1.0) == RiskLevel.GREEN
    assert classify_risk(1.24) == RiskLevel.GREEN
    assert classify_risk(1.25) == RiskLevel.AMBER
    assert classify_risk(1.99) == RiskLevel.AMBER
    assert classify_risk(2.0) == RiskLevel.RED
    assert classify_risk(5.2) == RiskLevel.RED
    assert classify_risk(0.25, check_low=True) == RiskLevel.RED


def test_methadone_baseline_alone(engine):
    res = engine.assess_single_drug("methadone", ["methadone"], {"CYP2B6": 1.0, "CYP3A4": 1.0, "CYP2C19": 1.0})
    assert pytest.approx(res.residual_clearance, rel=1e-2) == 1.00
    assert pytest.approx(res.exposure_fold, rel=1e-2) == 1.00
    assert res.risk_level == RiskLevel.GREEN


def test_methadone_with_fluoxetine(engine):
    res = engine.assess_single_drug("methadone", ["methadone", "fluoxetine"], {"CYP2B6": 1.0, "CYP3A4": 1.0, "CYP2C19": 1.0})
    assert 0.70 <= res.residual_clearance <= 0.76
    assert 1.30 <= res.exposure_fold <= 1.45
    assert res.risk_level == RiskLevel.AMBER


def test_methadone_fluoxetine_slow_cyp2b6(engine):
    res = engine.assess_single_drug("methadone", ["methadone", "fluoxetine"], {"CYP2B6": 0.5, "CYP3A4": 1.0, "CYP2C19": 1.0})
    assert 0.50 <= res.residual_clearance <= 0.56
    assert 1.80 <= res.exposure_fold <= 2.00
    assert res.risk_level in (RiskLevel.AMBER, RiskLevel.RED)


def test_methadone_sertraline_swap(engine):
    res = engine.assess_single_drug("methadone", ["methadone", "sertraline"], {"CYP2B6": 0.5, "CYP3A4": 1.0, "CYP2C19": 1.0})
    assert 0.75 <= res.residual_clearance <= 0.85
    assert 1.20 <= res.exposure_fold <= 1.35
    assert res.residual_clearance > 0.60


def test_counterfactual_swap_search(engine):
    regimen = ["methadone", "fluoxetine"]
    genotypes = {"CYP2B6": 0.5}
    swaps = engine.find_counterfactual_swaps(regimen, genotypes)
    assert len(swaps) > 0
    top_swap = swaps[0]
    assert top_swap.exposure_delta > 0
    assert top_swap.original_drug.lower() == "fluoxetine"
    assert top_swap.replacement_drug in ["sertraline", "escitalopram", "paroxetine"]


def test_prodrug_warning(engine):
    res = engine.assess_single_drug("codeine", ["codeine", "paroxetine"], {"CYP2D6": 1.0})
    assert res.is_prodrug is True
    assert res.prodrug_warning is not None
    assert "PRODRUG ALERT" in res.prodrug_warning
    assert "Morphine" in res.prodrug_warning
    # 90% loss of morphine bioactivation must escalate to RED (matches Drugs.com Major)
    assert res.risk_level == RiskLevel.RED

    clop = engine.assess_single_drug("clopidogrel", ["clopidogrel", "omeprazole"], {"CYP2C19": 1.0})
    assert clop.prodrug_warning is not None
    assert clop.risk_level in (RiskLevel.AMBER, RiskLevel.RED)


def test_enzyme_induction_rifampin(engine):
    res = engine.assess_single_drug("simvastatin", ["simvastatin", "rifampin"], {"CYP3A4": 1.0})
    assert res.exposure_fold < 0.35
    assert res.risk_level == RiskLevel.RED
    assert res.induction_warning is not None
    assert "RAPID CLEARANCE" in res.induction_warning

    # Swapping simvastatin under rifampin improves from RED (0.10x) by moving off CYP3A4
    swaps = engine.find_counterfactual_swaps(["simvastatin", "rifampin"], {})
    assert len(swaps) > 0
    assert swaps[0].replacement_drug in ("pravastatin", "rosuvastatin", "fluvastatin", "pitavastatin")
    assert swaps[0].new_worst_risk in (RiskLevel.GREEN, RiskLevel.AMBER)


def test_ofat_baseline_comparison(engine):
    victim = "methadone"
    regimen = ["methadone", "fluoxetine"]
    genotypes = {"CYP2B6": 0.5}
    graph_res = engine.assess_single_drug(victim, regimen, genotypes)
    ofat_fold = engine.calculate_ofat_baseline(victim, regimen, genotypes)
    assert graph_res.exposure_fold > ofat_fold


def test_metabolism_sum_to_one(engine):
    audit = engine.run_data_audit()
    assert audit["fm_sum_ok"] is True
    assert audit["activity_bounds_ok"] is True
    assert audit["referential_integrity_ok"] is True
    assert audit["status_counts"]["drugs_total"] >= 200


def test_graph_multiedge_and_payload(engine, graph_engine):
    # Omeprazole both is metabolized by AND inhibits CYP2C19 (FDA clinical table)
    edges = graph_engine.fallback_nx.get_edge_data("omeprazole", "CYP2C19")
    assert "METABOLIZED_BY" in edges
    assert "INHIBITS" in edges

    assessment = engine.assess_regimen("PATIENT_01", ["methadone", "fluoxetine", "omeprazole"], {"CYP2B6": 0.5})
    payload = graph_engine.build_subgraph_payload(
        "PATIENT_01",
        ["methadone", "fluoxetine", "omeprazole"],
        {"CYP2B6": ("*6/*6", 0.5)},
        assessment.to_dict(),
    )
    assert len(payload["nodes"]) > 0
    assert len(payload["edges"]) > 0
    assert any(b["enzyme"] == "CYP2C19" for b in payload["bottlenecks"])


def test_transporters_pgp_and_oatp(engine):
    # Digoxin + Clarithromycin (FDA P-gp inhibition, PMID 12848773: observed 1.7x)
    dig = engine.assess_single_drug("digoxin", ["digoxin", "clarithromycin"], {})
    assert pytest.approx(dig.exposure_fold, rel=0.1) == 1.70
    assert "P-gp" in dig.bottleneck_enzymes

    # Rosuvastatin + Cyclosporine (FDA OATP1B1 + BCRP inhibition)
    rosu = engine.assess_single_drug("rosuvastatin", ["rosuvastatin", "cyclosporine"], {})
    assert rosu.exposure_fold >= 2.5
    assert rosu.risk_level == RiskLevel.RED
    assert "OATP1B1" in rosu.bottleneck_enzymes


def test_kidney_impairment_prevents_renal_swap(engine):
    # Atenolol is 95% renally eliminated -> Severe CKD (0.25x) spikes exposure ~3.5x RED
    res = engine.assess_single_drug("atenolol", ["atenolol"], {}, kidney_function="severe")
    assert res.exposure_fold >= 3.0
    assert res.risk_level == RiskLevel.RED
    assert "Renal" in res.bottleneck_enzymes


def test_pd_safety_guardrails(engine):
    # Methadone + Escitalopram triggers QT Prolongation guardrail (CredibleMeds / FDA)
    assess = engine.assess_regimen("P1", ["methadone", "escitalopram"], {"CYP2B6": 0.5})
    assert any(a.risk_class == "QT_PROLONGATION" for a in assess.pd_alerts)

    # Methadone + Midazolam triggers CNS Depression FDA Boxed Warning
    assess_cns = engine.assess_regimen("P2", ["methadone", "midazolam"], {})
    assert any(a.risk_class == "CNS_DEPRESSION" for a in assess_cns.pd_alerts)


def test_gut_first_pass_fg(engine):
    # Oral Midazolam + Ketoconazole (PMID 8181191: 10-15x observed)
    res = engine.assess_single_drug("midazolam", ["midazolam", "ketoconazole"], {})
    assert res.gut_ratio > 1.5
    assert 8.0 <= res.exposure_fold <= 12.0

    # Oral Midazolam + Rifampin (PMID 8549036: 0.04x observed)
    res_ind = engine.assess_single_drug("midazolam", ["midazolam", "rifampin"], {})
    assert res_ind.gut_ratio < 0.5
    assert res_ind.exposure_fold <= 0.10


def test_benchmark_runner():
    summary = BenchmarkRunner(data_path=DATA_DIR).run_all()
    assert summary.total_cases >= 25
    assert summary.cypher_2fold_pct >= 80.0
    assert summary.compound_cypher_mape < summary.compound_ofat_mape
    for c in summary.case_results:
        assert c.pmid.isdigit()
        assert c.pubmed_url.startswith("https://pubmed.ncbi.nlm.nih.gov/")


def test_expanded_clinical_catalog(engine):
    # Clopidogrel + Esomeprazole (formerly missing cousin!) -> prodrug alert + swap to pantoprazole/rabeprazole
    clop = engine.assess_single_drug("clopidogrel", ["clopidogrel", "esomeprazole"], {"CYP2C19": 1.0})
    assert clop.prodrug_warning is not None
    assert clop.risk_level == RiskLevel.RED

    # Tamoxifen + Paroxetine -> 90% endoxifen loss (CPIC/FDA major prodrug failure)
    tam = engine.assess_single_drug("tamoxifen", ["tamoxifen", "paroxetine"], {"CYP2D6": 1.0})
    assert tam.is_prodrug is True
    assert tam.prodrug_warning is not None
    assert "Endoxifen" in tam.prodrug_warning
    assert tam.risk_level == RiskLevel.RED

    # Colchicine + Clarithromycin -> CYP3A4 + P-gp fatal toxicity (FDA Boxed Warning)
    col = engine.assess_single_drug("colchicine", ["colchicine", "clarithromycin"], {})
    assert col.exposure_fold >= 3.5
    assert col.risk_level == RiskLevel.RED
    assert "P-gp" in col.bottleneck_enzymes

    # Apixaban + Ketoconazole -> CYP3A4 + P-gp/BCRP elevation
    apix = engine.assess_single_drug("apixaban", ["apixaban", "ketoconazole"], {})
    assert apix.exposure_fold >= 2.5
    assert apix.risk_level == RiskLevel.RED


def test_api_endpoints():
    status, body = _asgi_request("GET", "/api/health")
    assert status == 200
    health = json.loads(body)
    assert health["status"] == "ok"
    assert health["drugs_count"] >= 270

    status, body = _asgi_request("GET", "/")
    assert status == 200
    assert b"PEG" in body

    status, body = _asgi_request("GET", "/api/metadata")
    assert status == 200
    meta = json.loads(body)
    assert len(meta["drugs"]) >= 270
    assert any("Lipitor" in d.get("brand_names", "") for d in meta["drugs"])
    assert len(meta["presets"]) >= 5
    assert len(meta["audit"]["ingestion_log"]) >= 5

    status, body = _asgi_request(
        "POST",
        "/api/analyze",
        {"drugs": ["methadone", "fluoxetine", "omeprazole", "not_a_real_drug"], "genotypes": {"CYP2B6": "*6/*6"}},
    )
    assert status == 200
    res = json.loads(body)
    assert res["assessment"]["highest_risk"] == "red"
    assert res["unrecognized_drugs"] == ["not_a_real_drug"]
    assert len(res["swaps"]) > 0
    assert len(res["graph"]["nodes"]) > 0

    status, body = _asgi_request("GET", "/api/benchmark")
    assert status == 200
    bench = json.loads(body)
    assert bench["total_cases"] >= 20

    status, body = _asgi_request("GET", "/api/cypher/seed")
    assert status == 200
    assert b"MERGE (p:Patient" in body


def test_seo_assets_and_error_pages():
    status, body = _asgi_request("GET", "/")
    assert status == 200
    assert b'rel="canonical"' in body
    assert b'property="og:image"' in body
    assert b'rel="icon"' in body
    assert b">SAFE<" not in body
    assert b"NOT EVALUATED" in body

    status, body = _asgi_request("GET", "/favicon.ico")
    assert status == 200
    assert b"<svg" in body

    status, body = _asgi_request("GET", "/robots.txt")
    assert status == 200
    assert b"Sitemap:" in body

    status, body = _asgi_request("GET", "/sitemap.xml")
    assert status == 200
    assert b"<urlset" in body

    status, body = _asgi_request("GET", "/nonexistent-route")
    assert status == 404
    assert b"Pathway not found" in body

    status, body = _asgi_request("GET", "/api/nonexistent")
    assert status == 404
    err = json.loads(body)
    assert "not found" in err["error"].lower()

    # Verify zero leftover console.log/console.error and small static bundle
    web_dir = Path(__file__).resolve().parent / "web"
    total_js_css = 0
    for path in list(web_dir.glob("*.js")) + list(web_dir.glob("*.css")):
        content = path.read_text(encoding="utf-8")
        total_js_css += len(content.encode("utf-8"))
        if path.suffix == ".js":
            assert "console.log(" not in content
            assert "console.error(" not in content
    assert total_js_css < 120_000
