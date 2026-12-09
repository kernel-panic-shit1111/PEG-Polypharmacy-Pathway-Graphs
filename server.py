"""PEG: Production-Ready Web Server (Starlette + Uvicorn).

100% database-driven: reads drugs, enzymes, transporters, genotypes, presets,
PD safety rules, and PubMed validation studies directly from data/peg.db (or Neo4j).
Ready for Replit, Render, Railway, Fly.io, Docker, or local hosting.
"""

from __future__ import annotations

import os
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Any, Deque, Dict, List, Tuple

import uvicorn
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from benchmark import BenchmarkRunner
from graph import CYPherGraph
from model import CYPherModel
from seed import generate_cypher_statements

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "data" / "peg.db"
WEB_DIR = BASE_DIR / "web"

MAX_REGIMEN_DRUGS = 20
RATE_LIMIT_RPM = int(os.getenv("PEG_RATE_LIMIT_RPM", "180"))

# Core engines backed by peg.db (and live Neo4j if configured)
graph = CYPherGraph(db_path=DB_PATH)
model = CYPherModel(db_path=DB_PATH, neo4j_driver=graph.driver if graph.is_connected else None)
benchmark_runner = BenchmarkRunner(db_path=DB_PATH)


class SecurityAndRateLimitMiddleware(BaseHTTPMiddleware):
    """Adds standard web security headers and per-IP sliding-window rate limiting on /api/*."""

    def __init__(self, app: Any):
        super().__init__(app)
        self._hits: Dict[str, Deque[float]] = defaultdict(deque)

    async def dispatch(self, request: Request, call_next: Any):
        if request.url.path.startswith("/api/") and request.url.path != "/api/health":
            client_ip = (
                request.headers.get("x-forwarded-for", "").split(",")[0].strip()
                or (request.client.host if request.client else "local")
            )
            now = time.monotonic()
            bucket = self._hits[client_ip]
            while bucket and now - bucket[0] > 60.0:
                bucket.popleft()
            if len(bucket) >= RATE_LIMIT_RPM:
                return JSONResponse(
                    {"error": "Rate limit exceeded. Please wait a moment and retry."},
                    status_code=429,
                )
            bucket.append(now)

        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        return response


def _resolve_genotypes(geno_diplotypes: Dict[str, str]) -> Tuple[Dict[str, float], Dict[str, Tuple[str, float]]]:
    activity_map: Dict[str, float] = {}
    raw_map: Dict[str, Tuple[str, float]] = {}

    df_g = model.df_genotypes
    for gene in model.get_genes():
        diplo = geno_diplotypes.get(gene, "*1/*1")
        match = df_g[(df_g["gene"] == gene) & (df_g["diplotype"] == diplo)]
        if not match.empty:
            act = float(match.iloc[0]["activity_score"])
        else:
            diplo = "*1/*1"
            act = 1.0
        activity_map[gene] = act
        raw_map[gene] = (diplo, act)

    return activity_map, raw_map


PUBLIC_URL = os.getenv("PEG_PUBLIC_URL", "https://peg-2rua.onrender.com").rstrip("/")


async def index(request: Request) -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")


async def favicon(request: Request) -> FileResponse:
    return FileResponse(WEB_DIR / "favicon.svg", media_type="image/svg+xml")


async def robots_txt(request: Request) -> PlainTextResponse:
    body = f"User-agent: *\nAllow: /\nDisallow: /api/\nSitemap: {PUBLIC_URL}/sitemap.xml\n"
    return PlainTextResponse(body)


async def sitemap_xml(request: Request) -> Response:
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"  <url><loc>{PUBLIC_URL}/</loc><changefreq>weekly</changefreq><priority>1.0</priority></url>\n"
        "</urlset>\n"
    )
    return Response(content=xml, media_type="application/xml")


async def not_found_handler(request: Request, exc: Exception) -> Response:
    if request.url.path.startswith("/api/"):
        return JSONResponse({"error": "Endpoint not found", "path": request.url.path}, status_code=404)
    html_404 = (WEB_DIR / "404.html").read_text(encoding="utf-8")
    return HTMLResponse(content=html_404, status_code=404)


async def api_health(request: Request) -> JSONResponse:
    return JSONResponse({
        "status": "ok",
        "app": "PEG",
        "backend": "neo4j" if graph.is_connected else "sqlite",
        "drugs_count": int(len(model.df_drugs)),
        "validation_studies": int(len(model.df_validation)),
    })


async def api_metadata(request: Request) -> JSONResponse:
    drugs = []
    for _, r in model.df_drugs.sort_values("name").iterrows():
        drugs.append({
            "drug_id": str(r["drug_id"]).lower(),
            "name": str(r["name"]),
            "brand_names": str(r.get("brand_names") or ""),
            "atc_code": str(r["atc_code"]),
            "atc_class_name": str(r["atc_class_name"]),
            "rxnorm_id": str(r.get("rxnorm_id") or ""),
            "clinpgx_id": str(r.get("clinpgx_id") or ""),
            "dailymed_url": str(r.get("dailymed_url") or ""),
            "is_prodrug": bool(r["is_prodrug"]),
            "active_form": str(r["active_form"]) if r["active_form"] == r["active_form"] else "",
            "status": str(r["status"]),
            "source": str(r["source"]),
            "retrieval_date": str(r.get("retrieval_date") or ""),
        })

    genes = model.get_genes()
    genotypes_by_gene: Dict[str, List[Dict[str, Any]]] = {}
    for gene in genes:
        sub = model.df_genotypes[model.df_genotypes["gene"] == gene]
        genotypes_by_gene[gene] = [
            {
                "diplotype": str(r["diplotype"]),
                "activity_score": float(r["activity_score"]),
                "cpic_raw_score": str(r.get("cpic_raw_score") or ""),
                "phenotype": str(r["phenotype"]),
                "status": str(r.get("status") or ""),
            }
            for _, r in sub.iterrows()
        ]

    enzymes = [
        {"enzyme_id": str(r["enzyme_id"]), "name": str(r["name"]), "description": str(r["description"])}
        for _, r in model.df_enzymes.iterrows()
    ]

    return JSONResponse({
        "app_version": "1.2.0",
        "model_version": "hepatic-cyp-fg-transporter-renal-v1",
        "drugs": drugs,
        "enzymes": enzymes,
        "genes": genes,
        "genotypes": genotypes_by_gene,
        "kidney_options": [
            {"id": "normal", "label": "Normal (eGFR >= 90)", "factor": 1.0},
            {"id": "mild", "label": "Mild CKD (60-89)", "factor": 0.75},
            {"id": "moderate", "label": "Moderate CKD (30-59)", "factor": 0.50},
            {"id": "severe", "label": "Severe CKD (< 30)", "factor": 0.25},
        ],
        "presets": model.store.get_presets(),
        "audit": model.run_data_audit(),
        "neo4j": {
            "connected": graph.is_connected,
            "backend": "neo4j" if graph.is_connected else "sqlite (peg.db)",
            "uri": graph.uri if graph.is_connected else "",
        },
    })


async def api_analyze(request: Request) -> JSONResponse:
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON body"}, status_code=400)

    patient_id = str(payload.get("patient_id") or "PATIENT_01")[:48]
    raw_drugs = payload.get("drugs") or []
    if not isinstance(raw_drugs, list):
        return JSONResponse({"error": "'drugs' must be a list"}, status_code=400)
    if len(raw_drugs) > MAX_REGIMEN_DRUGS:
        return JSONResponse({"error": f"Maximum {MAX_REGIMEN_DRUGS} medications per regimen"}, status_code=400)

    drugs: List[str] = []
    unrecognized: List[str] = []
    seen = set()
    for d in raw_drugs:
        d_clean = str(d).strip().lower()
        if not d_clean or d_clean in seen:
            continue
        if model.get_drug_info(d_clean):
            seen.add(d_clean)
            drugs.append(d_clean)
        else:
            unrecognized.append(str(d).strip())

    geno_input = payload.get("genotypes") or {}
    kidney_function = str(payload.get("kidney_function") or "normal").lower()
    if kidney_function not in ("normal", "mild", "moderate", "severe"):
        kidney_function = "normal"
    include_other = bool(payload.get("include_other", False))
    include_swaps = bool(payload.get("include_swaps", False))

    activity_map, raw_geno_map = _resolve_genotypes(geno_input)

    assessment = model.assess_regimen(patient_id, drugs, activity_map, kidney_function=kidney_function)
    assessment_dict = assessment.to_dict()

    swaps = model.find_counterfactual_swaps(drugs, activity_map, kidney_function=kidney_function)
    swaps_list = [s.to_dict() for s in swaps]

    graph_payload = graph.build_subgraph_payload(
        patient_id=patient_id,
        drugs=drugs,
        genotypes=raw_geno_map,
        assessment_dict=assessment_dict,
        include_other=include_other,
        include_swaps=include_swaps,
        swaps=swaps_list,
    )

    return JSONResponse({
        "assessment": assessment_dict,
        "swaps": swaps_list,
        "graph": graph_payload,
        "unrecognized_drugs": unrecognized,
    })


async def api_benchmark(request: Request) -> JSONResponse:
    summary = benchmark_runner.run_all()
    return JSONResponse(summary.to_dict())


async def api_neo4j_connect(request: Request) -> JSONResponse:
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON body"}, status_code=400)

    action = payload.get("action", "connect")
    if action == "disconnect":
        graph.close()
        model.reload(neo4j_driver=None)
        return JSONResponse({"connected": False, "backend": "sqlite (peg.db)", "message": "Switched to local peg.db."})

    uri = str(payload.get("uri") or "").strip()
    user = str(payload.get("user") or "neo4j").strip()
    password = str(payload.get("password") or "").strip()

    if not uri or not password:
        return JSONResponse({"connected": False, "backend": "sqlite (peg.db)", "message": "URI and password required."}, status_code=400)

    ok, msg = graph.connect_neo4j(uri, user, password)
    if ok:
        model.reload(neo4j_driver=graph.driver)
    return JSONResponse(
        {"connected": ok, "backend": "neo4j" if ok else "sqlite (peg.db)", "message": msg},
        status_code=200 if ok else 400,
    )


async def api_cypher_seed(request: Request) -> PlainTextResponse:
    stmts = generate_cypher_statements(db_path=DB_PATH)
    return PlainTextResponse("\n\n".join(stmts) + "\n")


routes = [
    Route("/", index),
    Route("/favicon.ico", favicon),
    Route("/robots.txt", robots_txt),
    Route("/sitemap.xml", sitemap_xml),
    Route("/api/health", api_health, methods=["GET"]),
    Route("/api/metadata", api_metadata, methods=["GET"]),
    Route("/api/analyze", api_analyze, methods=["POST"]),
    Route("/api/benchmark", api_benchmark, methods=["GET"]),
    Route("/api/neo4j/connect", api_neo4j_connect, methods=["POST"]),
    Route("/api/cypher/seed", api_cypher_seed, methods=["GET"]),
]

WEB_DIR.mkdir(exist_ok=True)
routes.append(Mount("/static", app=StaticFiles(directory=str(WEB_DIR)), name="static"))

app = Starlette(debug=False, routes=routes, exception_handlers={404: not_found_handler})
app.add_middleware(SecurityAndRateLimitMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


if __name__ == "__main__":
    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", "8000"))
    uvicorn.run("server:app", host=host, port=port, reload=False)
