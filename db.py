"""PEG — Unified Database Layer (SQLite data/peg.db + Live Neo4j AuraDB)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "data" / "peg.db"


class PEGStore:
    """Reads structured pharmacology data from SQLite (data/peg.db) or live Neo4j."""

    def __init__(self, db_path: Optional[str | Path] = None):
        self.db_path = Path(db_path) if db_path else DEFAULT_DB_PATH
        if not self.db_path.exists():
            raise FileNotFoundError(
                f"Database not found at {self.db_path}. Run `python3 ingest.py` to build peg.db."
            )

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def load_all(self, neo4j_driver: Optional[Any] = None) -> Dict[str, pd.DataFrame]:
        if neo4j_driver is not None:
            neo_tables = self._try_load_from_neo4j(neo4j_driver)
            if neo_tables is not None:
                return neo_tables

        with self._connect() as conn:
            tables = {
                "drugs": pd.read_sql_query("SELECT * FROM drugs", conn),
                "enzymes": pd.read_sql_query("SELECT * FROM enzymes", conn),
                "transporters": pd.read_sql_query("SELECT * FROM transporters", conn),
                "metabolism": pd.read_sql_query("SELECT * FROM metabolism", conn),
                "inhibition": pd.read_sql_query("SELECT * FROM inhibition", conn),
                "induction": pd.read_sql_query("SELECT * FROM induction", conn),
                "transporter_interactions": pd.read_sql_query("SELECT * FROM transporter_interactions", conn),
                "pd_risks": pd.read_sql_query("SELECT * FROM pd_risks", conn),
                "genotypes": pd.read_sql_query("SELECT * FROM genotypes", conn),
                "validation_cases": pd.read_sql_query("SELECT * FROM validation_cases", conn),
                "presets": pd.read_sql_query("SELECT * FROM presets", conn),
                "ingestion_log": pd.read_sql_query("SELECT * FROM ingestion_log", conn),
            }
        tables["drugs"]["is_prodrug"] = tables["drugs"]["is_prodrug"].astype(bool)
        return tables

    def _try_load_from_neo4j(self, driver: Any) -> Optional[Dict[str, pd.DataFrame]]:
        try:
            with driver.session() as session:
                drug_rows = session.run(
                    """
                    MATCH (d:Drug)
                    OPTIONAL MATCH (d)-[:IN_CLASS]->(c:DrugClass)
                    RETURN d.id AS drug_id, d.name AS name, coalesce(d.brand_names, '') AS brand_names, d.atc_code AS atc_code,
                           coalesce(c.name, d.atc_class_name, 'Other') AS atc_class_name,
                           coalesce(d.rxnorm_id, '') AS rxnorm_id,
                           coalesce(d.drugbank_id, '') AS drugbank_id,
                           coalesce(d.clinpgx_id, '') AS clinpgx_id,
                           coalesce(d.dailymed_setid, '') AS dailymed_setid,
                           coalesce(d.dailymed_url, '') AS dailymed_url,
                           coalesce(d.is_prodrug, false) AS is_prodrug,
                           coalesce(d.active_form, d.name) AS active_form,
                           coalesce(d.gut_fg, 1.0) AS gut_fg,
                           coalesce(d.gut_enzyme, '') AS gut_enzyme,
                           coalesce(d.renal_fraction, 0.0) AS renal_fraction,
                           coalesce(d.source, 'Neo4j') AS source,
                           coalesce(d.retrieval_date, '') AS retrieval_date,
                           coalesce(d.status, 'verified-fda-cpic') AS status
                    """
                ).data()
                if not drug_rows:
                    return None

                enzyme_rows = session.run(
                    "MATCH (e:Enzyme) RETURN e.id AS enzyme_id, e.name AS name, e.description AS description, e.source AS source, e.retrieval_date AS retrieval_date"
                ).data()
                metab_rows = session.run(
                    "MATCH (d:Drug)-[r:METABOLIZED_BY]->(e:Enzyme) RETURN d.id AS drug_id, e.id AS enzyme_id, r.fm AS fm, coalesce(r.fda_substrate_class, '') AS fda_substrate_class, r.source AS source, r.retrieval_date AS retrieval_date, r.status AS status"
                ).data()
                inhib_rows = session.run(
                    "MATCH (d:Drug)-[r:INHIBITS]->(e:Enzyme) RETURN d.id AS drug_id, e.id AS enzyme_id, r.strength AS strength, r.source AS source, r.retrieval_date AS retrieval_date, r.status AS status"
                ).data()
                induc_rows = session.run(
                    "MATCH (d:Drug)-[r:INDUCES]->(e:Enzyme) RETURN d.id AS drug_id, e.id AS enzyme_id, r.strength AS strength, r.source AS source, r.retrieval_date AS retrieval_date, r.status AS status"
                ).data()
                geno_rows = session.run(
                    "MATCH (g:Genotype)-[:AFFECTS]->(e:Enzyme) RETURN g.gene AS gene, g.diplotype AS diplotype, e.id AS enzyme_id, g.activity_score AS activity_score, coalesce(g.cpic_raw_score, '') AS cpic_raw_score, g.phenotype AS phenotype, coalesce(g.function1, '') AS function1, coalesce(g.function2, '') AS function2, g.source AS source, g.retrieval_date AS retrieval_date, g.status AS status"
                ).data()

            with self._connect() as conn:
                tr_df = pd.read_sql_query("SELECT * FROM transporters", conn)
                tr_int_df = pd.read_sql_query("SELECT * FROM transporter_interactions", conn)
                pd_df = pd.read_sql_query("SELECT * FROM pd_risks", conn)
                val_df = pd.read_sql_query("SELECT * FROM validation_cases", conn)
                presets_df = pd.read_sql_query("SELECT * FROM presets", conn)
                log_df = pd.read_sql_query("SELECT * FROM ingestion_log", conn)

            df_drugs = pd.DataFrame(drug_rows)
            df_drugs["is_prodrug"] = df_drugs["is_prodrug"].astype(bool)

            return {
                "drugs": df_drugs,
                "enzymes": pd.DataFrame(enzyme_rows),
                "transporters": tr_df,
                "metabolism": pd.DataFrame(metab_rows),
                "inhibition": pd.DataFrame(inhib_rows),
                "induction": pd.DataFrame(induc_rows) if induc_rows else pd.DataFrame(columns=["drug_id", "enzyme_id", "strength", "source", "retrieval_date", "status"]),
                "transporter_interactions": tr_int_df,
                "pd_risks": pd_df,
                "genotypes": pd.DataFrame(geno_rows),
                "validation_cases": val_df,
                "presets": presets_df,
                "ingestion_log": log_df,
            }
        except Exception:
            return None

    def get_presets(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM presets").fetchall()
        return [
            {
                "id": r["id"],
                "label": r["label"],
                "tag": r["tag"],
                "drugs": json.loads(r["drugs_json"]),
                "genotypes": json.loads(r["genotypes_json"]),
                "note": r["note"],
            }
            for r in rows
        ]

    def get_ingestion_log(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT source_name, source_url, retrieval_date, record_count, raw_file FROM ingestion_log").fetchall()
        return [dict(r) for r in rows]
