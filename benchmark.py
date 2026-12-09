"""PEG: Clinical Validation & OFAT Baseline Benchmark Engine (backed by peg.db)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

from db import DEFAULT_DB_PATH
from model import CYPherModel


@dataclass
class BenchmarkCaseResult:
    case_id: str
    victim_drug: str
    perpetrators: List[str]
    genotype_str: str
    is_compound: bool
    observed_auc_ratio: float
    cypher_predicted: float
    ofat_predicted: float
    cypher_within_2fold: bool
    ofat_within_2fold: bool
    cypher_ratio_error: float
    ofat_ratio_error: float
    pmid: str
    pubmed_url: str
    pubmed_title: str
    study_ref: str
    notes: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "case_id": self.case_id,
            "victim_drug": self.victim_drug,
            "perpetrators": self.perpetrators,
            "regimen": ", ".join([self.victim_drug] + self.perpetrators),
            "genotype": self.genotype_str,
            "is_compound": self.is_compound,
            "observed_auc": round(self.observed_auc_ratio, 2),
            "cypher_predicted": round(self.cypher_predicted, 2),
            "ofat_predicted": round(self.ofat_predicted, 2),
            "cypher_within_2fold": self.cypher_within_2fold,
            "ofat_within_2fold": self.ofat_within_2fold,
            "cypher_error_pct": round(self.cypher_ratio_error * 100, 1),
            "ofat_error_pct": round(self.ofat_ratio_error * 100, 1),
            "pmid": self.pmid,
            "pubmed_url": self.pubmed_url,
            "pubmed_title": self.pubmed_title,
            "study_ref": self.study_ref,
            "notes": self.notes,
        }


@dataclass
class BenchmarkSummary:
    total_cases: int
    compound_cases: int
    cypher_2fold_count: int
    cypher_2fold_pct: float
    ofat_2fold_count: int
    ofat_2fold_pct: float
    cypher_mape: float
    ofat_mape: float
    compound_cypher_mape: float
    compound_ofat_mape: float
    accuracy_lift_pct: float
    case_results: List[BenchmarkCaseResult]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "total_cases": self.total_cases,
            "compound_cases": self.compound_cases,
            "cypher_2fold_count": self.cypher_2fold_count,
            "cypher_2fold_pct": round(self.cypher_2fold_pct, 1),
            "ofat_2fold_count": self.ofat_2fold_count,
            "ofat_2fold_pct": round(self.ofat_2fold_pct, 1),
            "cypher_mape": round(self.cypher_mape, 1),
            "ofat_mape": round(self.ofat_mape, 1),
            "compound_cypher_mape": round(self.compound_cypher_mape, 1),
            "compound_ofat_mape": round(self.compound_ofat_mape, 1),
            "accuracy_lift_pct": round(self.accuracy_lift_pct, 1),
            "cases": [c.to_dict() for c in self.case_results],
        }


class BenchmarkRunner:
    """Executes clinical validation benchmark directly from peg.db."""

    def __init__(self, db_path: Optional[str | Path] = None, data_path: Optional[str | Path] = None):
        resolved_db = Path(db_path) if db_path else (Path(data_path) / "peg.db" if data_path else DEFAULT_DB_PATH)
        self.engine = CYPherModel(db_path=resolved_db)

    def run_all(self) -> BenchmarkSummary:
        results: List[BenchmarkCaseResult] = []
        df_cases = self.engine.df_validation
        df_genotypes = self.engine.df_genotypes

        for _, row in df_cases.iterrows():
            case_id = str(row["case_id"])
            victim = str(row["victim_drug"]).strip().lower()

            perp_raw = str(row["perpetrators"]) if pd.notna(row["perpetrators"]) else ""
            perpetrators = [p.strip().lower() for p in perp_raw.split(",") if p.strip()]
            regimen = [victim] + perpetrators

            gene = str(row["genotype_gene"]).strip() if pd.notna(row["genotype_gene"]) else ""
            diplotype = str(row["genotype_diplotype"]).strip() if pd.notna(row["genotype_diplotype"]) else "*1/*1"
            observed_auc = float(row["observed_auc_ratio"])

            patient_genotypes: Dict[str, float] = {}
            altered_gene = False
            if gene:
                match_geno = df_genotypes[
                    (df_genotypes["gene"].str.upper() == gene.upper())
                    & (df_genotypes["diplotype"] == diplotype)
                ]
                if not match_geno.empty:
                    act = float(match_geno.iloc[0]["activity_score"])
                    patient_genotypes[gene.upper()] = act
                    altered_gene = act != 1.0
                else:
                    patient_genotypes[gene.upper()] = 1.0

            is_compound = (len(perpetrators) + (1 if altered_gene else 0)) >= 2

            cypher_res = self.engine.assess_single_drug(victim, regimen, patient_genotypes)
            cypher_pred = cypher_res.exposure_fold
            ofat_pred = self.engine.calculate_ofat_baseline(victim, regimen, patient_genotypes)

            cypher_ratio = cypher_pred / observed_auc
            ofat_ratio = ofat_pred / observed_auc

            cypher_2fold = 0.5 <= cypher_ratio <= 2.0
            ofat_2fold = 0.5 <= ofat_ratio <= 2.0

            cypher_err = abs(cypher_pred - observed_auc) / observed_auc
            ofat_err = abs(ofat_pred - observed_auc) / observed_auc

            geno_str = f"{gene} {diplotype}" if gene else "Normal"

            results.append(
                BenchmarkCaseResult(
                    case_id=case_id,
                    victim_drug=victim,
                    perpetrators=perpetrators,
                    genotype_str=geno_str,
                    is_compound=is_compound,
                    observed_auc_ratio=observed_auc,
                    cypher_predicted=cypher_pred,
                    ofat_predicted=ofat_pred,
                    cypher_within_2fold=cypher_2fold,
                    ofat_within_2fold=ofat_2fold,
                    cypher_ratio_error=cypher_err,
                    ofat_ratio_error=ofat_err,
                    pmid=str(row.get("pmid") or ""),
                    pubmed_url=str(row.get("pubmed_url") or ""),
                    pubmed_title=str(row.get("pubmed_title") or ""),
                    study_ref=str(row.get("study_ref") or ""),
                    notes=str(row.get("notes") or ""),
                )
            )

        total = len(results)
        compound_list = [r for r in results if r.is_compound]
        cypher_success = sum(1 for r in results if r.cypher_within_2fold)
        ofat_success = sum(1 for r in results if r.ofat_within_2fold)

        cypher_pct = (cypher_success / total) * 100 if total else 0.0
        ofat_pct = (ofat_success / total) * 100 if total else 0.0
        cypher_mape = (sum(r.cypher_ratio_error for r in results) / total) * 100 if total else 0.0
        ofat_mape = (sum(r.ofat_ratio_error for r in results) / total) * 100 if total else 0.0

        comp_cypher_mape = (
            (sum(r.cypher_ratio_error for r in compound_list) / len(compound_list)) * 100
            if compound_list
            else 0.0
        )
        comp_ofat_mape = (
            (sum(r.ofat_ratio_error for r in compound_list) / len(compound_list)) * 100
            if compound_list
            else 0.0
        )

        return BenchmarkSummary(
            total_cases=total,
            compound_cases=len(compound_list),
            cypher_2fold_count=cypher_success,
            cypher_2fold_pct=cypher_pct,
            ofat_2fold_count=ofat_success,
            ofat_2fold_pct=ofat_pct,
            cypher_mape=cypher_mape,
            ofat_mape=ofat_mape,
            compound_cypher_mape=comp_cypher_mape,
            compound_ofat_mape=comp_ofat_mape,
            accuracy_lift_pct=cypher_pct - ofat_pct,
            case_results=results,
        )


def main() -> None:
    summary = BenchmarkRunner().run_all()
    print(f"PEG Verified PubMed Benchmark ({summary.total_cases} studies)")
    print(f"  2-Fold Accuracy : {summary.cypher_2fold_pct:.1f}% ({summary.cypher_2fold_count}/{summary.total_cases}) | OFAT: {summary.ofat_2fold_pct:.1f}%")
    print(f"  Overall MAPE    : {summary.cypher_mape:.1f}% | OFAT: {summary.ofat_mape:.1f}%")
    print(f"  Compound MAPE   : {summary.compound_cypher_mape:.1f}% | OFAT: {summary.compound_ofat_mape:.1f}%")
    for r in summary.case_results:
        mark = "PASS" if r.cypher_within_2fold else "FAIL"
        print(f"  {r.case_id} [PMID {r.pmid}] {r.victim_drug:<13} obs={r.observed_auc_ratio:<5.2f} peg={r.cypher_predicted:<5.2f} ofat={r.ofat_predicted:<5.2f} [{mark}]")


if __name__ == "__main__":
    main()
