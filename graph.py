"""PEG: Graph database interface (Neo4j AuraDB & SQLite-backed MultiDiGraph).

Supports CYP Enzymes + FDA Drug Transporters (P-gp, OATP1B1, OATP1B3, BCRP, etc.)
in one unified property graph.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import networkx as nx
import pandas as pd

from db import DEFAULT_DB_PATH, PEGStore

try:
    from neo4j import GraphDatabase
    HAS_NEO4J_LIB = True
except ImportError:
    HAS_NEO4J_LIB = False


@dataclass
class GraphBottleneckResult:
    enzyme: str
    victim_drugs: List[str]
    inhibitor_drugs: List[Tuple[str, str]]
    inducer_drugs: List[Tuple[str, str]]
    patient_genotype: Optional[str]
    gene_activity: float
    factor_count: int
    explanation: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "enzyme": self.enzyme,
            "victim_drugs": self.victim_drugs,
            "inhibitor_drugs": [{"drug": d, "strength": s} for d, s in self.inhibitor_drugs],
            "inducer_drugs": [{"drug": d, "strength": s} for d, s in self.inducer_drugs],
            "patient_genotype": self.patient_genotype,
            "gene_activity": self.gene_activity,
            "factor_count": self.factor_count,
            "explanation": self.explanation,
        }


BOTTLENECK_CYPHER_QUERY = """MATCH (p:Patient {id: $patient_id})-[:TAKES]->(victim:Drug)-[mb:METABOLIZED_BY|TRANSPORTED_BY]->(node)
OPTIONAL MATCH (p)-[:TAKES]->(inhib:Drug)-[inh:INHIBITS|INHIBITS_TRANSPORTER]->(node)
  WHERE inhib <> victim AND coalesce(inh.strength, 'FDA') IN ['Strong', 'Moderate', 'Weak', 'FDA']
OPTIONAL MATCH (p)-[:TAKES]->(ind:Drug)-[indr:INDUCES]->(node)
  WHERE ind <> victim AND indr.strength IN ['Strong', 'Moderate', 'Weak']
OPTIONAL MATCH (p)-[:HAS_GENOTYPE]->(g:Genotype)-[:AFFECTS]->(node)
WITH node,
     collect(DISTINCT victim.id) AS victims,
     collect(DISTINCT CASE WHEN inhib IS NOT NULL THEN {drug: inhib.id, strength: coalesce(inh.strength, 'FDA')} END) AS inhibitors,
     collect(DISTINCT CASE WHEN ind IS NOT NULL THEN {drug: ind.id, strength: indr.strength} END) AS inducers,
     head(collect(DISTINCT g.diplotype)) AS genotype,
     coalesce(head(collect(DISTINCT g.activity)), 1.0) AS gene_act
WHERE size([x IN inhibitors WHERE x IS NOT NULL]) > 0
   OR size([x IN inducers WHERE x IS NOT NULL]) > 0
   OR gene_act < 1.0
RETURN node.id AS enzyme, victims, inhibitors, inducers, genotype, gene_act"""


class CYPherGraph:
    """Hybrid Graph Engine: Live Neo4j AuraDB with SQLite-backed MultiDiGraph fallback."""

    def __init__(
        self,
        uri: Optional[str] = None,
        user: Optional[str] = None,
        password: Optional[str] = None,
        db_path: Optional[str | Path] = None,
        data_path: Optional[str | Path] = None,
    ):
        resolved_db = Path(db_path) if db_path else (Path(data_path) / "peg.db" if data_path else DEFAULT_DB_PATH)
        self.store = PEGStore(db_path=resolved_db)

        self.uri = uri or os.getenv("NEO4J_URI", "")
        self.user = user or os.getenv("NEO4J_USER", "neo4j")
        self.password = password or os.getenv("NEO4J_PASSWORD", "")

        self.driver: Optional[Any] = None
        self.is_connected = False
        self.last_error: Optional[str] = None
        self.fallback_nx = nx.MultiDiGraph()
        self.cyp_enzymes: List[str] = []
        self.transporter_ids: List[str] = []

        if HAS_NEO4J_LIB and self.uri and self.password:
            self.connect_neo4j(self.uri, self.user, self.password)

        self._build_in_memory_graph()

    def connect_neo4j(self, uri: str, user: str, password: str) -> Tuple[bool, str]:
        if not HAS_NEO4J_LIB:
            self.is_connected = False
            self.last_error = "neo4j Python driver is not installed."
            return False, self.last_error

        self.close()
        self.uri = uri
        self.user = user
        self.password = ""

        try:
            self.driver = GraphDatabase.driver(uri, auth=(user, password))
            with self.driver.session() as session:
                session.run("RETURN 1 AS ok")
            self.is_connected = True
            self.last_error = None
            return True, "Connected to Neo4j"
        except Exception:
            self.is_connected = False
            self.driver = None
            self.last_error = "Unable to connect to Neo4j. Verify URI and credentials."
            return False, self.last_error

    def _build_in_memory_graph(self) -> None:
        self.fallback_nx.clear()
        tables = self.store.load_all()

        df_drugs = tables["drugs"]
        df_enzymes = tables["enzymes"]
        df_transporters = tables["transporters"]
        df_metabolism = tables["metabolism"]
        df_inhibition = tables["inhibition"]
        df_induction = tables["induction"]
        df_tr_int = tables["transporter_interactions"]

        self.drug_names: Dict[str, str] = {}
        self.drug_meta: Dict[str, Dict[str, Any]] = {}
        self.cyp_enzymes = [str(e) for e in df_enzymes["enzyme_id"].tolist() if str(e).upper() != "OTHER"]
        self.transporter_ids = [str(t) for t in df_transporters["transporter_id"].tolist()]

        for _, row in df_enzymes.iterrows():
            self.fallback_nx.add_node(
                row["enzyme_id"], label="Enzyme", name=row["name"], description=row["description"]
            )

        for _, row in df_transporters.iterrows():
            self.fallback_nx.add_node(
                row["transporter_id"], label="Transporter", name=row["name"], description=row["description"]
            )

        for _, row in df_drugs.iterrows():
            drug_id = str(row["drug_id"]).lower()
            atc_code = str(row["atc_code"] or "UNMAPPED")
            class_code = atc_code[:5] if len(atc_code) >= 5 else atc_code
            self.drug_names[drug_id] = str(row["name"])
            self.drug_meta[drug_id] = row.to_dict()

            self.fallback_nx.add_node(
                drug_id,
                label="Drug",
                name=str(row["name"]),
                atc_code=atc_code,
                atc_class_name=str(row["atc_class_name"]),
                is_prodrug=bool(row["is_prodrug"]),
                dailymed_url=str(row.get("dailymed_url") or ""),
                source=str(row.get("source") or ""),
            )
            self.fallback_nx.add_node(class_code, label="DrugClass", name=str(row["atc_class_name"]))
            self.fallback_nx.add_edge(drug_id, class_code, key="IN_CLASS", relationship="IN_CLASS")

        for _, row in df_metabolism.iterrows():
            drug_id = str(row["drug_id"]).lower()
            enzyme_id = str(row["enzyme_id"])
            if drug_id in self.fallback_nx and enzyme_id in self.fallback_nx:
                self.fallback_nx.add_edge(
                    drug_id, enzyme_id, key="METABOLIZED_BY", relationship="METABOLIZED_BY",
                    fm=float(row["fm"]), source=str(row["source"]), status=str(row["status"]),
                    retrieval_date=str(row.get("retrieval_date") or ""),
                )

        for _, row in df_inhibition.iterrows():
            drug_id = str(row["drug_id"]).lower()
            enzyme_id = str(row["enzyme_id"])
            strength = str(row["strength"]) if pd.notna(row["strength"]) else "None"
            if strength != "None" and drug_id in self.fallback_nx and enzyme_id in self.fallback_nx:
                self.fallback_nx.add_edge(
                    drug_id, enzyme_id, key="INHIBITS", relationship="INHIBITS",
                    strength=strength, source=str(row["source"]), status=str(row["status"]),
                    retrieval_date=str(row.get("retrieval_date") or ""),
                )

        for _, row in df_induction.iterrows():
            drug_id = str(row["drug_id"]).lower()
            enzyme_id = str(row["enzyme_id"])
            strength = str(row["strength"]) if pd.notna(row["strength"]) else "None"
            if strength != "None" and drug_id in self.fallback_nx and enzyme_id in self.fallback_nx:
                self.fallback_nx.add_edge(
                    drug_id, enzyme_id, key="INDUCES", relationship="INDUCES",
                    strength=strength, source=str(row["source"]), status=str(row["status"]),
                    retrieval_date=str(row.get("retrieval_date") or ""),
                )

        for _, row in df_tr_int.iterrows():
            drug_id = str(row["drug_id"]).lower()
            tr_id = str(row["transporter_id"])
            role = str(row["role"]).lower()
            if drug_id in self.fallback_nx and tr_id in self.fallback_nx:
                rel = "TRANSPORTED_BY" if role == "substrate" else "INHIBITS_TRANSPORTER"
                self.fallback_nx.add_edge(
                    drug_id, tr_id, key=rel, relationship=rel,
                    source=str(row["source"]), status=str(row["status"]),
                    retrieval_date=str(row.get("retrieval_date") or ""),
                )

    def write_patient(
        self, patient_id: str, drugs: List[str], genotypes: Dict[str, Tuple[str, float]]
    ) -> None:
        if self.is_connected and self.driver:
            query = """
            MERGE (p:Patient {id: $patient_id})
            WITH p
            OPTIONAL MATCH (p)-[r:TAKES]->() DELETE r
            WITH p
            OPTIONAL MATCH (p)-[r:HAS_GENOTYPE]->() DELETE r
            WITH p
            UNWIND $drugs AS d_id
            MERGE (d:Drug {id: d_id})
            MERGE (p)-[:TAKES]->(d)
            WITH p
            UNWIND $genotypes AS g
            MERGE (geno:Genotype {id: g.gene + '_' + g.diplotype})
            SET geno.diplotype = g.diplotype, geno.activity = g.activity, geno.gene = g.gene
            MERGE (p)-[:HAS_GENOTYPE]->(geno)
            MERGE (e:Enzyme {id: g.gene})
            MERGE (geno)-[:AFFECTS {activity: g.activity}]->(e)
            """
            geno_list = [
                {"gene": enz, "diplotype": diplo, "activity": act}
                for enz, (diplo, act) in genotypes.items()
            ]
            with self.driver.session() as session:
                session.run(query, patient_id=patient_id, drugs=[d.lower() for d in drugs], genotypes=geno_list)

        p_node = f"Patient:{patient_id}"
        if self.fallback_nx.has_node(p_node):
            self.fallback_nx.remove_node(p_node)

        self.fallback_nx.add_node(p_node, label="Patient", id=patient_id)
        for d in drugs:
            d_id = d.lower()
            if self.fallback_nx.has_node(d_id):
                self.fallback_nx.add_edge(p_node, d_id, key="TAKES", relationship="TAKES")

        for enz, (diplo, act) in genotypes.items():
            g_node = f"Genotype:{enz}_{diplo}"
            self.fallback_nx.add_node(g_node, label="Genotype", gene=enz, diplotype=diplo, activity=act)
            self.fallback_nx.add_edge(p_node, g_node, key="HAS_GENOTYPE", relationship="HAS_GENOTYPE")
            if self.fallback_nx.has_node(enz):
                self.fallback_nx.add_edge(g_node, enz, key="AFFECTS", relationship="AFFECTS", activity=act)

    def find_shared_bottlenecks(
        self, patient_id: str, drugs: List[str], genotypes: Dict[str, Tuple[str, float]]
    ) -> List[GraphBottleneckResult]:
        bottlenecks: List[GraphBottleneckResult] = []

        if self.is_connected and self.driver:
            self.write_patient(patient_id, drugs, genotypes)
            with self.driver.session() as session:
                records = session.run(BOTTLENECK_CYPHER_QUERY, patient_id=patient_id).data()
                for rec in records:
                    inh_list = [(i["drug"], i["strength"]) for i in rec["inhibitors"] if i and i.get("drug")]
                    ind_list = [(i["drug"], i["strength"]) for i in rec["inducers"] if i and i.get("drug")]
                    bottlenecks.append(
                        self._create_bottleneck_result(
                            enzyme=rec["enzyme"],
                            victims=rec["victims"],
                            inhibitors=inh_list,
                            inducers=ind_list,
                            genotype=rec.get("genotype"),
                            gene_activity=float(rec["gene_act"]),
                        )
                    )
                return bottlenecks

        # Local SQLite/NetworkX mode is strictly read-only on self.fallback_nx
        # so concurrent requests never mutate shared graph state or leak patient nodes.
        drug_ids = [d.lower() for d in drugs]
        # Traverse both CYP enzymes AND FDA transporters
        for target_id in self.cyp_enzymes + self.transporter_ids:
            victims: List[str] = []
            inhibitors_by_drug: List[Tuple[str, str]] = []
            inducers_by_drug: List[Tuple[str, str]] = []

            for d_id in drug_ids:
                if not self.fallback_nx.has_edge(d_id, target_id):
                    continue
                edge_bundle = self.fallback_nx.get_edge_data(d_id, target_id)
                if "METABOLIZED_BY" in edge_bundle or "TRANSPORTED_BY" in edge_bundle:
                    victims.append(d_id)
                if "INHIBITS" in edge_bundle:
                    strength = edge_bundle["INHIBITS"].get("strength", "None")
                    if strength in ("Strong", "Moderate", "Weak"):
                        inhibitors_by_drug.append((d_id, strength))
                if "INHIBITS_TRANSPORTER" in edge_bundle:
                    inhibitors_by_drug.append((d_id, "FDA"))
                if "INDUCES" in edge_bundle:
                    strength = edge_bundle["INDUCES"].get("strength", "None")
                    if strength in ("Strong", "Moderate", "Weak"):
                        inducers_by_drug.append((d_id, strength))

            if not victims:
                continue

            active_inhibitors = [
                (inh_d, s) for inh_d, s in inhibitors_by_drug if any(v != inh_d for v in victims)
            ]
            active_inducers = [
                (ind_d, s) for ind_d, s in inducers_by_drug if any(v != ind_d for v in victims)
            ]
            diplo, act = genotypes.get(target_id, ("*1/*1", 1.0))

            factor_count = len(active_inhibitors) + len(active_inducers) + (1 if act < 1.0 else 0)
            if factor_count >= 1:
                bottlenecks.append(
                    self._create_bottleneck_result(
                        enzyme=target_id,
                        victims=victims,
                        inhibitors=active_inhibitors,
                        inducers=active_inducers,
                        genotype=diplo,
                        gene_activity=act,
                    )
                )

        bottlenecks.sort(key=lambda b: (-b.factor_count, b.gene_activity))
        return bottlenecks

    def _create_bottleneck_result(
        self,
        enzyme: str,
        victims: List[str],
        inhibitors: List[Tuple[str, str]],
        inducers: List[Tuple[str, str]],
        genotype: Optional[str],
        gene_activity: float,
    ) -> GraphBottleneckResult:
        factors = []
        if genotype and gene_activity < 1.0:
            factors.append(f"{enzyme} {genotype} ({gene_activity:.2g}x)")
        for drug, strength in inhibitors:
            label = "transporter inhibitor" if strength == "FDA" else f"{strength} inhibitor"
            factors.append(f"{self.drug_names.get(drug, drug.capitalize())} ({label})")
        for drug, strength in inducers:
            factors.append(f"{self.drug_names.get(drug, drug.capitalize())} ({strength} inducer)")

        v_names = [self.drug_names.get(v, v.capitalize()) for v in victims]
        explanation = f"{enzyme} affects {', '.join(v_names)} via {', '.join(factors)}."

        return GraphBottleneckResult(
            enzyme=enzyme,
            victim_drugs=victims,
            inhibitor_drugs=inhibitors,
            inducer_drugs=inducers,
            patient_genotype=genotype,
            gene_activity=gene_activity,
            factor_count=len(factors),
            explanation=explanation,
        )

    def build_subgraph_payload(
        self,
        patient_id: str,
        drugs: List[str],
        genotypes: Dict[str, Tuple[str, float]],
        assessment_dict: Dict[str, Any],
        include_other: bool = False,
        include_swaps: bool = False,
        swaps: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        bottlenecks = self.find_shared_bottlenecks(patient_id, drugs, genotypes)
        bottleneck_nodes = {
            b.enzyme
            for b in bottlenecks
            if b.factor_count >= 2
            or b.gene_activity <= 0.5
            or any(s in ("Strong", "Moderate", "FDA") for _, s in b.inhibitor_drugs)
        }
        bottleneck_nodes.update(assessment_dict.get("shared_bottlenecks", []))

        drug_risk_map = {
            r["drug_id"]: {
                "exposure_fold": r["exposure_fold"],
                "risk_level": r["risk_level"],
                "residual_clearance": r["residual_clearance"],
                "is_prodrug": r["is_prodrug"],
            }
            for r in assessment_dict.get("results", [])
        }

        nodes: List[Dict[str, Any]] = []
        edges: List[Dict[str, Any]] = []
        seen_nodes: set[str] = set()

        def add_node(node_id: str, **attrs: Any) -> None:
            if node_id not in seen_nodes:
                seen_nodes.add(node_id)
                nodes.append({"id": node_id, **attrs})

        add_node("patient", type="patient", label=patient_id, subtitle=f"{len(drugs)} drugs", column=0)

        drug_ids = [d.lower() for d in drugs]
        active_enzymes: set[str] = set()
        active_transporters: set[str] = set()

        # Only show a transporter in the pathway graph if at least one drug in the regimen uses it AND another inhibits it,
        # OR if a drug has no CYP pathways (e.g., Digoxin -> P-gp) so the graph stays clean!
        tr_subs_in_regimen: Dict[str, List[str]] = {}
        tr_inhs_in_regimen: Dict[str, List[str]] = {}
        for d_id in drug_ids:
            if not self.fallback_nx.has_node(d_id):
                continue
            for _, target, ed in self.fallback_nx.out_edges(d_id, data=True):
                if ed.get("relationship") == "TRANSPORTED_BY":
                    tr_subs_in_regimen.setdefault(target, []).append(d_id)
                elif ed.get("relationship") == "INHIBITS_TRANSPORTER":
                    tr_inhs_in_regimen.setdefault(target, []).append(d_id)

        relevant_transporters = {
            tr for tr, subs in tr_subs_in_regimen.items()
            if any(inh != s for inh in tr_inhs_in_regimen.get(tr, []) for s in subs)
        }

        for d_id in drug_ids:
            d_name = self.drug_names.get(d_id, d_id.capitalize())
            d_meta = self.drug_meta.get(d_id, {})
            risk_info = drug_risk_map.get(d_id, {"exposure_fold": 1.0, "risk_level": "green"})
            add_node(
                f"drug:{d_id}",
                type="drug",
                drug_id=d_id,
                label=d_name,
                subtitle=f"{risk_info['exposure_fold']:.2f}×",
                risk_level=risk_info["risk_level"],
                exposure_fold=risk_info["exposure_fold"],
                is_prodrug=risk_info.get("is_prodrug", False),
                source_ref=str(d_meta.get("source") or ""),
                dailymed_url=str(d_meta.get("dailymed_url") or ""),
                retrieval_date=str(d_meta.get("retrieval_date") or ""),
                column=1,
            )
            edges.append({
                "source": "patient",
                "target": f"drug:{d_id}",
                "type": "TAKES",
                "label": "",
                "source_ref": "User-supplied regimen input",
                "status": "user-input",
                "retrieval_date": "",
            })

            if not self.fallback_nx.has_node(d_id):
                continue

            for _, target, edge_data in self.fallback_nx.out_edges(d_id, data=True):
                rel = edge_data.get("relationship")
                if rel == "METABOLIZED_BY":
                    if target == "Other" and not include_other:
                        continue
                    active_enzymes.add(target)
                    edges.append({
                        "source": f"drug:{d_id}",
                        "target": f"enzyme:{target}",
                        "type": "METABOLIZED_BY",
                        "fm": edge_data.get("fm", 0.0),
                        "label": f"{int(round(edge_data.get('fm', 0.0) * 100))}%",
                        "source_ref": edge_data.get("source", ""),
                        "status": edge_data.get("status", ""),
                        "retrieval_date": edge_data.get("retrieval_date", ""),
                    })
                elif rel == "INHIBITS":
                    active_enzymes.add(target)
                    edges.append({
                        "source": f"drug:{d_id}",
                        "target": f"enzyme:{target}",
                        "type": "INHIBITS",
                        "strength": edge_data.get("strength", "None"),
                        "label": f"blocks ({edge_data.get('strength', '')})",
                        "source_ref": edge_data.get("source", ""),
                        "status": edge_data.get("status", "fda-clinical-table"),
                        "retrieval_date": edge_data.get("retrieval_date", ""),
                    })
                elif rel == "INDUCES":
                    active_enzymes.add(target)
                    edges.append({
                        "source": f"drug:{d_id}",
                        "target": f"enzyme:{target}",
                        "type": "INDUCES",
                        "strength": edge_data.get("strength", "None"),
                        "label": f"induces ({edge_data.get('strength', '')})",
                        "source_ref": edge_data.get("source", ""),
                        "status": edge_data.get("status", "fda-clinical-table"),
                        "retrieval_date": edge_data.get("retrieval_date", ""),
                    })
                elif rel == "TRANSPORTED_BY" and target in relevant_transporters:
                    active_transporters.add(target)
                    edges.append({
                        "source": f"drug:{d_id}",
                        "target": f"transporter:{target}",
                        "type": "TRANSPORTED_BY",
                        "label": "sub",
                        "source_ref": edge_data.get("source", ""),
                        "status": edge_data.get("status", "fda-transporter-table"),
                        "retrieval_date": edge_data.get("retrieval_date", ""),
                    })
                elif rel == "INHIBITS_TRANSPORTER" and target in relevant_transporters:
                    active_transporters.add(target)
                    edges.append({
                        "source": f"drug:{d_id}",
                        "target": f"transporter:{target}",
                        "type": "INHIBITS",
                        "strength": "Transp",
                        "label": "blocks",
                        "source_ref": edge_data.get("source", ""),
                        "status": edge_data.get("status", "fda-transporter-table"),
                        "retrieval_date": edge_data.get("retrieval_date", ""),
                    })

        for gene, (diplo, act) in genotypes.items():
            if act != 1.0:
                active_enzymes.add(gene)
                add_node(
                    f"geno:{gene}",
                    type="genotype",
                    gene=gene,
                    label=f"{gene} {diplo}",
                    subtitle=f"{act:.2g}× activity",
                    activity=act,
                    altered=True,
                    source_ref="CPIC API diplotype activity table",
                    column=3,
                )
                edges.append({
                    "source": f"geno:{gene}",
                    "target": f"enzyme:{gene}",
                    "type": "AFFECTS",
                    "activity": act,
                    "label": f"{act:.2g}×",
                    "source_ref": "CPIC REST API (api.cpicpgx.org/v1)",
                    "status": "cpic-guideline",
                    "retrieval_date": "",
                })

        for enz in sorted(active_enzymes):
            diplo, act = genotypes.get(enz, ("*1/*1", 1.0))
            is_bn = enz in bottleneck_nodes
            add_node(
                f"enzyme:{enz}",
                type="enzyme",
                enzyme_id=enz,
                label=enz,
                subtitle="BOTTLENECK" if is_bn else ("Normal" if act == 1.0 else f"{diplo}"),
                bottleneck=is_bn,
                activity=act,
                column=2,
            )

        for tr in sorted(active_transporters):
            is_bn = tr in bottleneck_nodes
            add_node(
                f"transporter:{tr}",
                type="transporter",
                enzyme_id=tr,
                label=tr,
                subtitle="TRANSPORTER",
                bottleneck=is_bn,
                column=2,
            )

        if include_swaps and swaps:
            for s in swaps[:3]:
                cand_id = s["replacement_drug"]
                orig_id = s["original_drug_id"]
                add_node(
                    f"swap:{cand_id}",
                    type="swap",
                    drug_id=cand_id,
                    label=s["replacement_name"],
                    subtitle=f"swap → {s['new_max_exposure']:.2f}×",
                    source_ref="Counterfactual same-ATC-class simulation",
                    column=0,
                )
                edges.append({
                    "source": f"swap:{cand_id}",
                    "target": f"drug:{orig_id}",
                    "type": "SWAP_FOR",
                    "label": f"−{s['exposure_delta']:.2f}×",
                    "source_ref": f"Counterfactual ATC class ({s.get('atc_class', '')})",
                    "status": "modeled-counterfactual",
                    "retrieval_date": "",
                })

        return {
            "backend": "neo4j" if self.is_connected else "sqlite (peg.db)",
            "neo4j_connected": self.is_connected,
            "nodes": nodes,
            "edges": edges,
            "bottlenecks": [b.to_dict() for b in bottlenecks],
            "cypher_query": BOTTLENECK_CYPHER_QUERY,
        }

    def close(self) -> None:
        if self.driver:
            self.driver.close()
            self.driver = None
            self.is_connected = False
