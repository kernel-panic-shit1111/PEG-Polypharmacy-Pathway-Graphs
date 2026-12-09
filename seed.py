"""PEG: Neo4j AuraDB Seeding Script & Cypher Exporter (sourced directly from data/peg.db).

Seeds Drugs, DrugClasses, Enzymes, Genotypes, METABOLIZED_BY, INHIBITS, INDUCES,
AFFECTS, IN_CLASS, and PATIENT_01 straight from the ingested SQLite database.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from db import DEFAULT_DB_PATH, PEGStore

try:
    from neo4j import GraphDatabase
    HAS_NEO4J = True
except ImportError:
    HAS_NEO4J = False


def generate_cypher_statements(db_path: Path = DEFAULT_DB_PATH) -> list[str]:
    store = PEGStore(db_path=db_path)
    tables = store.load_all()
    statements: list[str] = []

    statements.append("// Constraints & Indexes")
    statements.append("CREATE CONSTRAINT drug_id_unique IF NOT EXISTS FOR (d:Drug) REQUIRE d.id IS UNIQUE;")
    statements.append("CREATE CONSTRAINT enzyme_id_unique IF NOT EXISTS FOR (e:Enzyme) REQUIRE e.id IS UNIQUE;")
    statements.append("CREATE CONSTRAINT drugclass_code_unique IF NOT EXISTS FOR (c:DrugClass) REQUIRE c.code IS UNIQUE;")
    statements.append("CREATE CONSTRAINT genotype_id_unique IF NOT EXISTS FOR (g:Genotype) REQUIRE g.id IS UNIQUE;")
    statements.append("CREATE CONSTRAINT patient_id_unique IF NOT EXISTS FOR (p:Patient) REQUIRE p.id IS UNIQUE;")

    enzyme_rows = tables["enzymes"].to_dict("records")
    statements.append(
        f"""// Seed Enzymes ({len(enzyme_rows)} rows from peg.db)
UNWIND {json.dumps(enzyme_rows)} AS row
MERGE (e:Enzyme {{id: row.enzyme_id}})
SET e.name = row.name,
    e.description = row.description,
    e.source = row.source,
    e.retrieval_date = row.retrieval_date;"""
    )

    drug_rows = []
    for _, r in tables["drugs"].iterrows():
        atc = str(r["atc_code"] or "UNMAPPED")
        drug_rows.append({
            "drug_id": str(r["drug_id"]).lower(),
            "name": str(r["name"]),
            "atc_code": atc,
            "atc_class_name": str(r["atc_class_name"]),
            "class_code": atc[:5] if len(atc) >= 5 else atc,
            "rxnorm_id": str(r["rxnorm_id"] or ""),
            "drugbank_id": str(r["drugbank_id"] or ""),
            "clinpgx_id": str(r["clinpgx_id"] or ""),
            "dailymed_setid": str(r["dailymed_setid"] or ""),
            "dailymed_url": str(r["dailymed_url"] or ""),
            "is_prodrug": bool(r["is_prodrug"]),
            "active_form": str(r["active_form"] or ""),
            "source": str(r["source"] or ""),
            "retrieval_date": str(r["retrieval_date"] or ""),
            "status": str(r["status"] or ""),
        })

    statements.append(
        f"""// Seed Drugs & Classes ({len(drug_rows)} rows from FDA + CPIC + DailyMed)
UNWIND {json.dumps(drug_rows)} AS row
MERGE (d:Drug {{id: row.drug_id}})
SET d.name = row.name,
    d.atc_code = row.atc_code,
    d.atc_class_name = row.atc_class_name,
    d.rxnorm_id = row.rxnorm_id,
    d.drugbank_id = row.drugbank_id,
    d.clinpgx_id = row.clinpgx_id,
    d.dailymed_setid = row.dailymed_setid,
    d.dailymed_url = row.dailymed_url,
    d.is_prodrug = row.is_prodrug,
    d.active_form = row.active_form,
    d.source = row.source,
    d.retrieval_date = row.retrieval_date,
    d.status = row.status
MERGE (c:DrugClass {{code: row.class_code}})
SET c.name = row.atc_class_name
MERGE (d)-[:IN_CLASS]->(c);"""
    )

    metab_rows = tables["metabolism"].to_dict("records")
    statements.append(
        f"""// Seed METABOLIZED_BY relationships ({len(metab_rows)} rows)
UNWIND {json.dumps(metab_rows)} AS row
MATCH (d:Drug {{id: row.drug_id}})
MATCH (e:Enzyme {{id: row.enzyme_id}})
MERGE (d)-[r:METABOLIZED_BY]->(e)
SET r.fm = row.fm,
    r.fda_substrate_class = row.fda_substrate_class,
    r.source = row.source,
    r.retrieval_date = row.retrieval_date,
    r.status = row.status;"""
    )

    inhib_rows = tables["inhibition"].to_dict("records")
    statements.append(
        f"""// Seed INHIBITS relationships ({len(inhib_rows)} rows from FDA Clinical CYP Table)
UNWIND {json.dumps(inhib_rows)} AS row
MATCH (d:Drug {{id: row.drug_id}})
MATCH (e:Enzyme {{id: row.enzyme_id}})
MERGE (d)-[r:INHIBITS]->(e)
SET r.strength = row.strength,
    r.source = row.source,
    r.retrieval_date = row.retrieval_date,
    r.status = row.status;"""
    )

    induc_rows = tables["induction"].to_dict("records")
    statements.append(
        f"""// Seed INDUCES relationships ({len(induc_rows)} rows from FDA Clinical CYP Table)
UNWIND {json.dumps(induc_rows)} AS row
MATCH (d:Drug {{id: row.drug_id}})
MATCH (e:Enzyme {{id: row.enzyme_id}})
MERGE (d)-[r:INDUCES]->(e)
SET r.strength = row.strength,
    r.source = row.source,
    r.retrieval_date = row.retrieval_date,
    r.status = row.status;"""
    )

    tr_rows = tables["transporters"].to_dict("records")
    statements.append(
        f"""// Seed Transporters ({len(tr_rows)} rows from FDA Clinical Table)
UNWIND {json.dumps(tr_rows)} AS row
MERGE (t:Transporter {{id: row.transporter_id}})
SET t.name = row.name,
    t.description = row.description,
    t.source = row.source,
    t.retrieval_date = row.retrieval_date;"""
    )

    tr_sub_rows = tables["transporter_interactions"][tables["transporter_interactions"]["role"] == "substrate"].to_dict("records")
    tr_inh_rows = tables["transporter_interactions"][tables["transporter_interactions"]["role"] == "inhibitor"].to_dict("records")
    statements.append(
        f"""// Seed TRANSPORTED_BY relationships ({len(tr_sub_rows)} rows)
UNWIND {json.dumps(tr_sub_rows)} AS row
MATCH (d:Drug {{id: row.drug_id}})
MATCH (t:Transporter {{id: row.transporter_id}})
MERGE (d)-[r:TRANSPORTED_BY]->(t)
SET r.source = row.source, r.retrieval_date = row.retrieval_date;"""
    )
    statements.append(
        f"""// Seed INHIBITS_TRANSPORTER relationships ({len(tr_inh_rows)} rows)
UNWIND {json.dumps(tr_inh_rows)} AS row
MATCH (d:Drug {{id: row.drug_id}})
MATCH (t:Transporter {{id: row.transporter_id}})
MERGE (d)-[r:INHIBITS_TRANSPORTER]->(t)
SET r.strength = 'FDA', r.source = row.source, r.retrieval_date = row.retrieval_date;"""
    )

    geno_rows = [
        {
            "id": f"{r['gene']}_{r['diplotype']}",
            "gene": str(r["gene"]),
            "diplotype": str(r["diplotype"]),
            "activity_score": float(r["activity_score"]),
            "cpic_raw_score": str(r["cpic_raw_score"] or ""),
            "phenotype": str(r["phenotype"] or ""),
            "function1": str(r["function1"] or ""),
            "function2": str(r["function2"] or ""),
            "source": str(r["source"] or ""),
            "retrieval_date": str(r["retrieval_date"] or ""),
            "status": str(r["status"] or ""),
        }
        for _, r in tables["genotypes"].iterrows()
    ]
    statements.append(
        f"""// Seed Genotypes ({len(geno_rows)} rows from live CPIC API)
UNWIND {json.dumps(geno_rows)} AS row
MERGE (g:Genotype {{id: row.id}})
SET g.gene = row.gene,
    g.diplotype = row.diplotype,
    g.activity_score = row.activity_score,
    g.cpic_raw_score = row.cpic_raw_score,
    g.phenotype = row.phenotype,
    g.function1 = row.function1,
    g.function2 = row.function2,
    g.source = row.source,
    g.retrieval_date = row.retrieval_date,
    g.status = row.status
WITH g, row
MATCH (e:Enzyme {{id: row.gene}})
MERGE (g)-[:AFFECTS {{activity: row.activity_score}}]->(e);"""
    )

    statements.append(
        """// Seed PATIENT_01 (Methadone + Fluoxetine + CYP2B6 *6/*6)
MERGE (p:Patient {id: 'PATIENT_01'})
SET p.name = 'Patient 01'
WITH p
MATCH (m:Drug {id: 'methadone'}), (f:Drug {id: 'fluoxetine'})
MERGE (p)-[:TAKES]->(m)
MERGE (p)-[:TAKES]->(f)
WITH p
MATCH (g:Genotype {id: 'CYP2B6_*6/*6'})
MERGE (p)-[:HAS_GENOTYPE]->(g);"""
    )

    return statements


def seed_database(uri: str, user: str, password: str) -> None:
    if not HAS_NEO4J:
        print("Error: neo4j Python driver is not installed.")
        sys.exit(1)

    driver = GraphDatabase.driver(uri, auth=(user, password))
    statements = generate_cypher_statements()
    with driver.session() as session:
        for idx, stmt in enumerate(statements, 1):
            cleaned = stmt.strip()
            if not cleaned or cleaned.startswith("//"):
                continue
            print(f"Executing block {idx}/{len(statements)}...")
            session.run(cleaned)
    driver.close()
    print("Neo4j seeding completed from peg.db.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed Neo4j AuraDB from data/peg.db")
    parser.add_argument("--export-cypher", action="store_true")
    parser.add_argument("--uri", default=os.getenv("NEO4J_URI", ""))
    parser.add_argument("--user", default=os.getenv("NEO4J_USER", "neo4j"))
    parser.add_argument("--password", default=os.getenv("NEO4J_PASSWORD", ""))
    args = parser.parse_args()

    statements = generate_cypher_statements()
    export_path = Path(__file__).resolve().parent / "seed.cypher"
    export_path.write_text("\n\n".join(statements) + "\n", encoding="utf-8")
    print(f"Exported {export_path} ({len(statements)} Cypher blocks from peg.db)")

    if args.uri and args.password:
        seed_database(args.uri, args.user, args.password)


if __name__ == "__main__":
    main()
