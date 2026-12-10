"""Security, authorization, input-validation, and failure-state tests for PEG."""

import asyncio
import json
from pathlib import Path

import pytest

import server
from model import CYPherModel, RiskLevel

DATA_DIR = Path(__file__).resolve().parent / "data"


def _asgi_call(
    method: str,
    path: str,
    body: dict | None = None,
    extra_headers: list[tuple[bytes, bytes]] | None = None,
):
    payload = json.dumps(body).encode("utf-8") if body is not None else b""
    headers = [(b"host", b"testserver")]
    if body is not None:
        headers.append((b"content-type", b"application/json"))
    if extra_headers:
        headers.extend(extra_headers)

    async def _run():
        sent = False
        status_code = 500
        resp_headers: dict[str, str] = {}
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
                for k, v in msg.get("headers", []):
                    resp_headers[k.decode("latin1").lower()] = v.decode("latin1")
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
            "client": ("127.0.0.1", 12345),
        }
        await server.app(scope, receive, send)
        return status_code, resp_headers, b"".join(chunks)

    return asyncio.run(_run())


def test_empty_regimen_not_evaluated_in_model_and_api():
    eng = CYPherModel(data_path=DATA_DIR)
    res = eng.assess_regimen("P1", [], {})
    assert res.highest_risk == RiskLevel.NOT_EVALUATED
    assert res.max_exposure_fold is None
    assert res.min_exposure_fold is None
    assert "normal" not in res.explanation_narrative.lower()
    assert eng.find_counterfactual_swaps([], {}) == []

    # Empty medication list must be rejected with 400 (not 200 GREEN)
    status, _, body = _asgi_call("POST", "/api/analyze", {"drugs": []})
    assert status == 400
    assert "required" in json.loads(body)["error"].lower()

    # All-unrecognized medication list must also be rejected with 400
    status, _, body = _asgi_call("POST", "/api/analyze", {"drugs": ["totally_fake_drug"]})
    assert status == 400
    err = json.loads(body)
    assert err["unrecognized_drugs"] == ["totally_fake_drug"]


def test_invalid_kidney_and_genotypes_rejected_strictly():
    eng = CYPherModel(data_path=DATA_DIR)
    with pytest.raises(ValueError):
        eng.assess_regimen("P1", ["methadone"], {}, kidney_function="invalid_stage")

    # API must reject invalid kidney_function instead of silently falling back to normal
    status, _, body = _asgi_call(
        "POST",
        "/api/analyze",
        {"drugs": ["methadone"], "kidney_function": "stage99"},
    )
    assert status == 400
    assert json.loads(body)["invalid_kidney_function"] == "stage99"

    # API must reject unknown gene and unsupported diplotype instead of silently falling back to *1/*1
    status, _, body = _asgi_call(
        "POST",
        "/api/analyze",
        {"drugs": ["methadone"], "genotypes": {"CYP2B6": "*99/*99"}},
    )
    assert status == 400
    assert "CYP2B6" in json.loads(body)["invalid_genotypes"]

    status, _, body = _asgi_call(
        "POST",
        "/api/analyze",
        {"drugs": ["methadone"], "genotypes": {"FAKEGENE": "*1/*1"}},
    )
    assert status == 400
    assert "FAKEGENE" in json.loads(body)["invalid_genotypes"]


def test_include_swaps_opt_out_respected():
    status, _, body = _asgi_call(
        "POST",
        "/api/analyze",
        {
            "drugs": ["methadone", "fluoxetine"],
            "genotypes": {"CYP2B6": "*6/*6"},
            "include_swaps": False,
        },
    )
    assert status == 200
    data = json.loads(body)
    assert data["swaps"] == []
    assert not any(n["type"] == "swap" for n in data["graph"]["nodes"])


def test_neo4j_connect_locked_by_default(monkeypatch):
    monkeypatch.delenv("PEG_ADMIN_TOKEN", raising=False)
    status, _, body = _asgi_call(
        "POST",
        "/api/neo4j/connect",
        {"action": "connect", "uri": "neo4j+s://example.databases.neo4j.io", "user": "neo4j", "password": "secret"},
    )
    assert status == 403
    assert "disabled" in json.loads(body)["error"].lower()

    # Even disconnect must be blocked when unauthenticated
    status, _, _ = _asgi_call("POST", "/api/neo4j/connect", {"action": "disconnect"})
    assert status == 403


def test_neo4j_admin_token_and_ssrf_uri_validation(monkeypatch):
    monkeypatch.setenv("PEG_ADMIN_TOKEN", "test-secret-admin-token")

    # Missing or wrong token -> 401
    status, _, _ = _asgi_call("POST", "/api/neo4j/connect", {"action": "disconnect"})
    assert status == 401

    status, _, _ = _asgi_call(
        "POST",
        "/api/neo4j/connect",
        {"action": "disconnect"},
        extra_headers=[(b"authorization", b"Bearer wrong-token")],
    )
    assert status == 401

    # Valid token but plaintext / private SSRF URI -> 400
    for bad_uri in [
        "bolt://127.0.0.1:7687",
        "neo4j+s://169.254.169.254:7687",
        "neo4j+s://localhost:7687",
        "http://example.com",
    ]:
        status, _, body = _asgi_call(
            "POST",
            "/api/neo4j/connect",
            {"action": "connect", "uri": bad_uri, "user": "neo4j", "password": "pw"},
            extra_headers=[(b"authorization", b"Bearer test-secret-admin-token")],
        )
        assert status == 400, f"Expected 400 for {bad_uri}"
        assert "not permitted" in json.loads(body)["message"].lower() or "only encrypted" in json.loads(body)["message"].lower()


def test_cors_blocks_untrusted_origin_and_allows_local():
    status, headers, _ = _asgi_call(
        "GET",
        "/api/health",
        extra_headers=[(b"origin", b"https://untrusted-site.example")],
    )
    assert status == 200
    assert "access-control-allow-origin" not in headers

    status, headers, _ = _asgi_call(
        "GET",
        "/api/health",
        extra_headers=[(b"origin", b"http://127.0.0.1:8000")],
    )
    assert status == 200
    assert headers.get("access-control-allow-origin") == "http://127.0.0.1:8000"


def test_benchmark_endpoint_is_cached(monkeypatch):
    server._benchmark_cache = None
    calls = {"n": 0}
    real_run_all = server.benchmark_runner.run_all

    def counting_run_all():
        calls["n"] += 1
        return real_run_all()

    monkeypatch.setattr(server.benchmark_runner, "run_all", counting_run_all)

    s1, _, b1 = _asgi_call("GET", "/api/benchmark")
    s2, _, b2 = _asgi_call("GET", "/api/benchmark")
    assert s1 == 200 and s2 == 200
    assert b1 == b2
    assert calls["n"] == 1


def test_oversized_request_body_rejected_413():
    huge_payload = {"drugs": ["methadone"], "pad": "x" * 40_000}
    status, _, _ = _asgi_call("POST", "/api/analyze", huge_payload)
    assert status == 413


def test_100_concurrent_users_isolated_and_zero_graph_leak():
    nodes_before = server.graph.fallback_nx.number_of_nodes()
    edges_before = server.graph.fallback_nx.number_of_edges()

    scenarios = [
        ({"patient_id": "U_A", "drugs": ["methadone", "fluoxetine", "clarithromycin"], "genotypes": {"CYP2B6": "*6/*6"}}, "red", 2.72),
        ({"patient_id": "U_B", "drugs": ["atenolol"], "kidney_function": "severe"}, "red", 3.48),
        ({"patient_id": "U_C", "drugs": ["simvastatin", "rifampin"]}, "red", 0.10),
        ({"patient_id": "U_D", "drugs": ["metformin"]}, "green", 1.00),
    ]

    async def _one_req(idx: int):
        body, exp_risk, exp_fold = scenarios[idx % len(scenarios)]
        req_body = {**body, "patient_id": f"USER_{idx}"}
        payload = json.dumps(req_body).encode("utf-8")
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
            "method": "POST",
            "scheme": "http",
            "path": "/api/analyze",
            "raw_path": b"/api/analyze",
            "query_string": b"",
            "headers": [(b"host", b"testserver"), (b"content-type", b"application/json")],
            "client": (f"10.0.0.{idx % 200 + 1}", 10000 + idx),
        }
        await server.app(scope, receive, send)
        return status_code, json.loads(b"".join(chunks)), exp_risk, exp_fold

    async def _run_100():
        return await asyncio.gather(*(_one_req(i) for i in range(100)))

    results = asyncio.run(_run_100())
    assert len(results) == 100
    for status, data, exp_risk, exp_fold in results:
        assert status == 200
        assert data["assessment"]["highest_risk"] == exp_risk
        assert abs(data["assessment"]["results"][0]["exposure_fold"] - exp_fold) <= 0.05

    # Shared fallback_nx must remain strictly immutable (zero leaked Patient/Genotype nodes)
    assert server.graph.fallback_nx.number_of_nodes() == nodes_before
    assert server.graph.fallback_nx.number_of_edges() == edges_before
