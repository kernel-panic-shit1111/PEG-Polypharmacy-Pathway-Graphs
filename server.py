"""PEG: Production-Ready Web Server (Starlette + Uvicorn).

100% database-driven: reads drugs, enzymes, transporters, genotypes, presets,
PD safety rules, and PubMed validation studies directly from data/peg.db (or Neo4j).
Ready for Replit, Render, Railway, Fly.io, Docker, or local hosting.
"""

from __future__ import annotations

import hmac
import ipaddress
import os
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import uvicorn
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.cors import CORSMiddleware
from starlette.middleware.gzip import GZipMiddleware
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
MAX_REQUEST_BODY_BYTES = 32_768  # 32 KB cap protects 512 MB containers from body-flood OOM
RATE_LIMIT_RPM = int(os.getenv("PEG_RATE_LIMIT_RPM", "600"))
TRUST_PROXY = os.getenv("PEG_TRUST_PROXY", "1" if os.getenv("RENDER") else "0") == "1"
ALLOWED_KIDNEY_FUNCTIONS = ("normal", "mild", "moderate", "severe")

# Core engines backed by peg.db (and live Neo4j if configured via env)
graph = CYPherGraph(db_path=DB_PATH)
model = CYPherModel(db_path=DB_PATH, neo4j_driver=graph.driver if graph.is_connected else None)
benchmark_runner = BenchmarkRunner(db_path=DB_PATH)
_benchmark_cache: Optional[Dict[str, Any]] = None
_metadata_cache: Optional[Dict[str, Any]] = None
_cypher_seed_cache: Optional[str] = None


def _invalidate_caches() -> None:
    global _benchmark_cache, _metadata_cache, _cypher_seed_cache
    _benchmark_cache = None
    _metadata_cache = None
    _cypher_seed_cache = None


def _get_client_ip(request: Request) -> str:
    """Resolve client IP without trusting spoofable leftmost X-Forwarded-For values."""
    if TRUST_PROXY:
        xff = request.headers.get("x-forwarded-for", "")
        parts = [p.strip() for p in xff.split(",") if p.strip()]
        if parts:
            # Behind a single reverse proxy (e.g., Render edge), the proxy appends the real client IP last.
            return parts[-1]
    return request.client.host if request.client else "local"


class SecurityAndRateLimitMiddleware(BaseHTTPMiddleware):
    """Adds standard web security headers and per-IP sliding-window rate limiting on /api/*."""

    def __init__(self, app: Any):
        super().__init__(app)
        self._hits: Dict[str, Deque[float]] = defaultdict(deque)

    async def dispatch(self, request: Request, call_next: Any):
        path = request.url.path
        if request.method == "POST" and path.startswith("/api/"):
            cl = request.headers.get("content-length")
            if cl and cl.isdigit() and int(cl) > MAX_REQUEST_BODY_BYTES:
                return JSONResponse({"error": "Request body too large."}, status_code=413)

        if path.startswith("/api/") and path not in ("/api/health", "/api/metadata"):
            client_ip = _get_client_ip(request)
            now = time.monotonic()

            # Bound in-memory key table against IP-rotation memory exhaustion
            if len(self._hits) > 2048:
                stale = [ip for ip, dq in self._hits.items() if not dq or now - dq[-1] > 60.0]
                for ip in stale:
                    del self._hits[ip]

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
        if path.startswith("/static/") and response.status_code == 200:
            response.headers.setdefault("Cache-Control", "public, max-age=300")
        return response


def _resolve_genotypes(
    geno_diplotypes: Dict[str, Any],
) -> Tuple[Dict[str, float], Dict[str, Tuple[str, float]], Dict[str, str]]:
    """Strictly validate supplied genotypes in O(1); never silently downgrade invalid inputs to *1/*1."""
    activity_map: Dict[str, float] = {}
    raw_map: Dict[str, Tuple[str, float]] = {}
    invalid: Dict[str, str] = {}

    genes = model.get_genes()
    valid_genes = set(genes)

    for supplied_gene in geno_diplotypes:
        if supplied_gene not in valid_genes:
            invalid[str(supplied_gene)] = f"Unknown gene (supported: {', '.join(genes)})"

    for gene in genes:
        if gene not in geno_diplotypes or geno_diplotypes[gene] in (None, ""):
            activity_map[gene] = 1.0
            raw_map[gene] = ("*1/*1", 1.0)
            continue

        diplo = str(geno_diplotypes[gene]).strip()
        act = model.lookup_genotype_activity(gene, diplo)
        if act is None:
            invalid[gene] = f"Unsupported diplotype '{diplo}'"
        else:
            activity_map[gene] = act
            raw_map[gene] = (diplo, act)

    return activity_map, raw_map, invalid


def _validate_neo4j_uri(uri: str) -> Optional[str]:
    """Allow only encrypted neo4j+s/bolt+s URIs pointing to non-private hosts."""
    parsed = urlparse(uri)
    if parsed.scheme not in ("neo4j+s", "bolt+s"):
        return "Only encrypted neo4j+s:// or bolt+s:// URIs are permitted."
    host = (parsed.hostname or "").strip().lower()
    if not host or host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
        return "Local or private network targets are not permitted."
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return "Private, loopback, or link-local IP addresses are not permitted."
    except ValueError:
        pass
    return None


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


def _build_metadata_payload() -> Dict[str, Any]:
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

    return {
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
    }


async def api_metadata(request: Request) -> JSONResponse:
    global _metadata_cache
    if _metadata_cache is None:
        _metadata_cache = await run_in_threadpool(_build_metadata_payload)
    payload = {
        **_metadata_cache,
        "neo4j": {
            "connected": graph.is_connected,
            "backend": "neo4j" if graph.is_connected else "sqlite (peg.db)",
            "runtime_config_enabled": bool(os.getenv("PEG_ADMIN_TOKEN", "").strip()),
        },
    }
    return JSONResponse(payload, headers={"Cache-Control": "public, max-age=60"})


def _compute_analysis(
    patient_id: str,
    drugs: List[str],
    activity_map: Dict[str, float],
    raw_geno_map: Dict[str, Tuple[str, float]],
    kidney_function: str,
    include_other: bool,
    include_swaps: bool,
    show_swaps_in_graph: bool,
    unrecognized: List[str],
) -> Dict[str, Any]:
    assessment = model.assess_regimen(patient_id, drugs, activity_map, kidney_function=kidney_function)
    assessment_dict = assessment.to_dict()

    if include_swaps:
        swaps = model.find_counterfactual_swaps(drugs, activity_map, kidney_function=kidney_function)
        swaps_list = [s.to_dict() for s in swaps]
    else:
        swaps_list = []

    graph_payload = graph.build_subgraph_payload(
        patient_id=patient_id,
        drugs=drugs,
        genotypes=raw_geno_map,
        assessment_dict=assessment_dict,
        include_other=include_other,
        include_swaps=include_swaps and show_swaps_in_graph,
        swaps=swaps_list,
    )

    return {
        "assessment": assessment_dict,
        "swaps": swaps_list,
        "graph": graph_payload,
        "unrecognized_drugs": unrecognized,
    }


async def api_analyze(request: Request) -> JSONResponse:
    raw_body = await request.body()
    if len(raw_body) > MAX_REQUEST_BODY_BYTES:
        return JSONResponse({"error": "Request body too large."}, status_code=413)
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON body"}, status_code=400)
    if not isinstance(payload, dict):
        return JSONResponse({"error": "JSON body must be an object"}, status_code=400)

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

    if not drugs:
        return JSONResponse(
            {
                "error": "At least one recognized medication is required for analysis.",
                "unrecognized_drugs": unrecognized,
            },
            status_code=400,
        )

    geno_input = payload.get("genotypes")
    if geno_input is None:
        geno_input = {}
    if not isinstance(geno_input, dict):
        return JSONResponse({"error": "'genotypes' must be an object mapping gene to diplotype."}, status_code=400)

    raw_kidney = payload.get("kidney_function", "normal")
    kidney_function = str(raw_kidney).strip().lower() if raw_kidney is not None else "normal"
    if kidney_function not in ALLOWED_KIDNEY_FUNCTIONS:
        return JSONResponse(
            {
                "error": f"Unsupported kidney_function '{raw_kidney}'. Allowed: {', '.join(ALLOWED_KIDNEY_FUNCTIONS)}.",
                "invalid_kidney_function": str(raw_kidney),
            },
            status_code=400,
        )

    activity_map, raw_geno_map, invalid_genos = _resolve_genotypes(geno_input)
    if invalid_genos:
        return JSONResponse(
            {
                "error": "Unsupported genotype input.",
                "invalid_genotypes": invalid_genos,
            },
            status_code=400,
        )

    include_other = bool(payload.get("include_other", False))
    include_swaps = bool(payload.get("include_swaps", True))
    show_swaps_in_graph = bool(payload.get("show_swaps_in_graph", include_swaps))

    result = await run_in_threadpool(
        _compute_analysis,
        patient_id,
        drugs,
        activity_map,
        raw_geno_map,
        kidney_function,
        include_other,
        include_swaps,
        show_swaps_in_graph,
        unrecognized,
    )
    return JSONResponse(result)


async def api_benchmark(request: Request) -> JSONResponse:
    global _benchmark_cache
    if _benchmark_cache is None:
        _benchmark_cache = await run_in_threadpool(lambda: benchmark_runner.run_all().to_dict())
    return JSONResponse(_benchmark_cache, headers={"Cache-Control": "public, max-age=300"})


async def api_neo4j_connect(request: Request) -> JSONResponse:
    admin_token = os.getenv("PEG_ADMIN_TOKEN", "").strip()
    if not admin_token:
        return JSONResponse(
            {
                "connected": graph.is_connected,
                "backend": "neo4j" if graph.is_connected else "sqlite (peg.db)",
                "error": "Runtime database reconfiguration is disabled on public deployments. Configure NEO4J_URI and NEO4J_PASSWORD via server environment variables.",
            },
            status_code=403,
        )

    auth_header = request.headers.get("authorization", "")
    supplied_token = auth_header[7:].strip() if auth_header.startswith("Bearer ") else ""
    if not supplied_token or not hmac.compare_digest(supplied_token, admin_token):
        return JSONResponse({"error": "Unauthorized"}, status_code=401)

    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON body"}, status_code=400)

    action = payload.get("action", "connect")
    if action == "disconnect":
        graph.close()
        model.reload(neo4j_driver=None)
        _invalidate_caches()
        return JSONResponse({"connected": False, "backend": "sqlite (peg.db)", "message": "Switched to local peg.db."})

    uri = str(payload.get("uri") or "").strip()
    user = str(payload.get("user") or "neo4j").strip()
    password = str(payload.get("password") or "").strip()

    if not uri or not password:
        return JSONResponse({"connected": False, "backend": "sqlite (peg.db)", "message": "URI and password required."}, status_code=400)

    uri_err = _validate_neo4j_uri(uri)
    if uri_err:
        return JSONResponse({"connected": False, "backend": "sqlite (peg.db)", "message": uri_err}, status_code=400)

    ok, msg = graph.connect_neo4j(uri, user, password)
    if ok:
        model.reload(neo4j_driver=graph.driver)
        _invalidate_caches()
    return JSONResponse(
        {"connected": ok, "backend": "neo4j" if ok else "sqlite (peg.db)", "message": msg},
        status_code=200 if ok else 400,
    )


async def api_cypher_seed(request: Request) -> PlainTextResponse:
    global _cypher_seed_cache
    if _cypher_seed_cache is None:
        stmts = await run_in_threadpool(generate_cypher_statements, DB_PATH)
        _cypher_seed_cache = "\n\n".join(stmts) + "\n"
    return PlainTextResponse(_cypher_seed_cache, headers={"Cache-Control": "public, max-age=300"})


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

_raw_cors = os.getenv("PEG_CORS_ORIGINS", "")
ALLOWED_ORIGINS = (
    [o.strip() for o in _raw_cors.split(",") if o.strip()]
    if _raw_cors.strip()
    else [PUBLIC_URL, "http://127.0.0.1:8000", "http://localhost:8000"]
)

app = Starlette(debug=False, routes=routes, exception_handlers={404: not_found_handler})
app.add_middleware(GZipMiddleware, minimum_size=500)
app.add_middleware(SecurityAndRateLimitMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization"],
)


if __name__ == "__main__":
    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", "8000"))
    uvicorn.run(
        "server:app",
        host=host,
        port=port,
        reload=False,
        limit_concurrency=200,
        timeout_keep_alive=15,
    )
