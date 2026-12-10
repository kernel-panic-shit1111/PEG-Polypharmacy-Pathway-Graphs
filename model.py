"""PEG: Graph-Based Clearance Bottleneck & Counterfactual Swap Engine.

Models:
  - Multi-drug, multi-gene hepatic CYP clearance (inhibition, induction, CPIC activity)
  - Gut-wall first-pass availability (Fg) for high-extraction oral substrates
  - FDA drug transporters (P-gp, OATP1B1, OATP1B3, BCRP, OCT2, OAT1/3, MATE)
  - Kidney function (eGFR) scaling on renal elimination fraction
  - Prodrug bioactivation directionality
  - Pharmacodynamic (PD) safety guardrails (QT, Bleeding, Serotonin, CNS depression)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import pandas as pd

from db import DEFAULT_DB_PATH, PEGStore

STRENGTH_MULTIPLIERS: Dict[str, float] = {
    "Strong": 10.0,
    "Moderate": 3.0,
    "Weak": 1.5,
    "None": 1.0,
}

INDUCTION_MULTIPLIERS: Dict[str, float] = {
    "Strong": 5.0,
    "Moderate": 2.5,
    "Weak": 1.5,
    "None": 1.0,
}

# Literature-grounded static fold multipliers per inhibited FDA clinical transporter
TRANSPORTER_FOLD_MULTIPLIERS: Dict[str, float] = {
    "P-gp": 1.7,
    "OATP1B1": 2.2,
    "OATP1B3": 1.5,
    "BCRP": 1.6,
    "OCT2": 1.6,
    "OAT1": 1.5,
    "OAT3": 1.5,
    "MATE1": 1.4,
    "MATE2-K": 1.4,
}

KIDNEY_FACTORS: Dict[str, float] = {
    "normal": 1.0,    # eGFR >= 90
    "mild": 0.75,     # eGFR 60-89
    "moderate": 0.50, # eGFR 30-59
    "severe": 0.25,   # eGFR < 30
}

PD_CLASS_LABELS: Dict[str, str] = {
    "QT_PROLONGATION": "QT Prolongation",
    "BLEEDING_RISK": "Bleeding Risk",
    "SEROTONIN_SYNDROME": "Serotonin Syndrome",
    "CNS_DEPRESSION": "CNS / Respiratory Depression",
}


class RiskLevel(str, Enum):
    NOT_EVALUATED = "not_evaluated"
    GREEN = "green"
    AMBER = "amber"
    RED = "red"


def classify_risk(exposure_fold: float, check_low: bool = False) -> RiskLevel:
    if check_low:
        if exposure_fold < 0.5:
            return RiskLevel.RED
        if exposure_fold < 0.7:
            return RiskLevel.AMBER
    if exposure_fold < 1.25:
        return RiskLevel.GREEN
    if exposure_fold < 2.0:
        return RiskLevel.AMBER
    return RiskLevel.RED


@dataclass
class EnzymeBreakdown:
    enzyme: str
    fm: float
    gene_activity: float
    blocking_factor: float
    contribution: float
    inhibitors_involved: List[Tuple[str, str]] = field(default_factory=list)
    induction_factor: float = 1.0
    inducers_involved: List[Tuple[str, str]] = field(default_factory=list)
    source: str = ""
    status: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "enzyme": self.enzyme,
            "fm": round(self.fm, 4),
            "gene_activity": round(self.gene_activity, 4),
            "blocking_factor": round(self.blocking_factor, 4),
            "induction_factor": round(self.induction_factor, 4),
            "contribution": round(self.contribution, 4),
            "inhibitors": [{"drug": d, "strength": s} for d, s in self.inhibitors_involved],
            "inducers": [{"drug": d, "strength": s} for d, s in self.inducers_involved],
            "source": self.source,
            "status": self.status,
        }


@dataclass
class TransporterEffect:
    transporter: str
    inhibitors: List[str]
    fold_multiplier: float

    def to_dict(self) -> Dict[str, Any]:
        return {
            "transporter": self.transporter,
            "inhibitors": self.inhibitors,
            "fold_multiplier": round(self.fold_multiplier, 2),
        }


@dataclass
class PDAlert:
    risk_class: str
    label: str
    severity: str
    drugs: List[str]
    mechanism: str
    source: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "risk_class": self.risk_class,
            "label": self.label,
            "severity": self.severity,
            "drugs": self.drugs,
            "mechanism": self.mechanism,
            "source": self.source,
        }


@dataclass
class DrugExposureResult:
    drug_id: str
    drug_name: str
    atc_code: str
    atc_class_name: str
    is_prodrug: bool
    active_form: Optional[str]
    residual_clearance: float
    exposure_fold: float
    risk_level: RiskLevel
    breakdowns: List[EnzymeBreakdown]
    bottleneck_enzymes: List[str]
    prodrug_warning: Optional[str] = None
    induction_warning: Optional[str] = None
    clinical_summary: str = ""
    ofat_exposure_fold: Optional[float] = None
    dailymed_url: str = ""
    source: str = ""
    gut_ratio: float = 1.0
    transporter_fold: float = 1.0
    transporter_effects: List[TransporterEffect] = field(default_factory=list)
    renal_fraction: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "drug_id": self.drug_id,
            "drug_name": self.drug_name,
            "atc_code": self.atc_code,
            "atc_class_name": self.atc_class_name,
            "is_prodrug": self.is_prodrug,
            "active_form": self.active_form,
            "residual_clearance": round(self.residual_clearance, 4),
            "exposure_fold": round(self.exposure_fold, 2),
            "gut_ratio": round(self.gut_ratio, 2),
            "transporter_fold": round(self.transporter_fold, 2),
            "transporter_effects": [t.to_dict() for t in self.transporter_effects],
            "renal_fraction": round(self.renal_fraction, 2),
            "ofat_exposure_fold": round(self.ofat_exposure_fold, 2) if self.ofat_exposure_fold is not None else None,
            "risk_level": self.risk_level.value,
            "bottleneck_enzymes": self.bottleneck_enzymes,
            "prodrug_warning": self.prodrug_warning,
            "induction_warning": self.induction_warning,
            "clinical_summary": self.clinical_summary,
            "dailymed_url": self.dailymed_url,
            "source": self.source,
            "breakdowns": [b.to_dict() for b in self.breakdowns],
        }


@dataclass
class RegimenAssessment:
    patient_id: str
    drugs: List[str]
    genotypes: Dict[str, float]
    results: List[DrugExposureResult]
    max_exposure_fold: Optional[float]
    min_exposure_fold: Optional[float]
    highest_risk: RiskLevel
    shared_bottlenecks: List[str]
    explanation_narrative: str
    kidney_function: str = "normal"
    pd_alerts: List[PDAlert] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "patient_id": self.patient_id,
            "drugs": self.drugs,
            "genotypes": self.genotypes,
            "kidney_function": self.kidney_function,
            "max_exposure_fold": round(self.max_exposure_fold, 2) if self.max_exposure_fold is not None else None,
            "min_exposure_fold": round(self.min_exposure_fold, 2) if self.min_exposure_fold is not None else None,
            "highest_risk": self.highest_risk.value,
            "shared_bottlenecks": self.shared_bottlenecks,
            "explanation_narrative": self.explanation_narrative,
            "pd_alerts": [p.to_dict() for p in self.pd_alerts],
            "results": [r.to_dict() for r in self.results],
        }


@dataclass
class SwapRecommendation:
    original_drug_id: str
    original_drug: str
    replacement_drug: str
    replacement_name: str
    atc_class: str
    prior_max_exposure: float
    new_max_exposure: float
    exposure_delta: float
    prior_worst_risk: RiskLevel
    new_worst_risk: RiskLevel
    rationale: str
    per_drug_diff: List[Dict[str, Any]] = field(default_factory=list)
    pd_warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "original_drug_id": self.original_drug_id,
            "original_drug": self.original_drug,
            "replacement_drug": self.replacement_drug,
            "replacement_name": self.replacement_name,
            "atc_class": self.atc_class,
            "prior_max_exposure": round(self.prior_max_exposure, 2),
            "new_max_exposure": round(self.new_max_exposure, 2),
            "exposure_delta": round(self.exposure_delta, 2),
            "prior_worst_risk": self.prior_worst_risk.value,
            "new_worst_risk": self.new_worst_risk.value,
            "rationale": self.rationale,
            "per_drug_diff": self.per_drug_diff,
            "pd_warnings": self.pd_warnings,
        }


class CYPherModel:
    """Core pharmacokinetic, transporter, and PD safety engine backed by peg.db / Neo4j."""

    def __init__(
        self,
        db_path: Optional[str | Path] = None,
        data_path: Optional[str | Path] = None,
        neo4j_driver: Optional[Any] = None,
    ):
        resolved_db = Path(db_path) if db_path else (Path(data_path) / "peg.db" if data_path else DEFAULT_DB_PATH)
        self.store = PEGStore(db_path=resolved_db)
        self.reload(neo4j_driver=neo4j_driver)

    def reload(self, neo4j_driver: Optional[Any] = None) -> None:
        tables = self.store.load_all(neo4j_driver=neo4j_driver)
        self.df_drugs = tables["drugs"]
        self.df_enzymes = tables["enzymes"]
        self.df_transporters = tables["transporters"]
        self.df_metabolism = tables["metabolism"]
        self.df_inhibition = tables["inhibition"]
        self.df_induction = tables["induction"]
        self.df_transporter_int = tables["transporter_interactions"]
        self.df_pd_risks = tables["pd_risks"]
        self.df_genotypes = tables["genotypes"]
        self.df_validation = tables["validation_cases"]
        self.df_presets = tables["presets"]
        self.df_ingestion_log = tables["ingestion_log"]
        self.data_source = "neo4j" if neo4j_driver is not None else "sqlite"

        self.drugs_dict = {
            str(row["drug_id"]).lower(): row.to_dict() for _, row in self.df_drugs.iterrows()
        }

        self._metab_map: Dict[str, List[Dict[str, Any]]] = {}
        for _, row in self.df_metabolism.iterrows():
            self._metab_map.setdefault(str(row["drug_id"]).lower(), []).append(row.to_dict())

        self._inhib_map: Dict[Tuple[str, str], str] = {
            (str(r["drug_id"]).lower(), str(r["enzyme_id"]).upper()): str(r["strength"])
            for _, r in self.df_inhibition.iterrows()
            if pd.notna(r["strength"])
        }

        self._induc_map: Dict[Tuple[str, str], str] = {
            (str(r["drug_id"]).lower(), str(r["enzyme_id"]).upper()): str(r["strength"])
            for _, r in self.df_induction.iterrows()
            if pd.notna(r["strength"])
        }

        self._tr_subs: Dict[str, Set[str]] = {}
        self._tr_inhs: Dict[str, Set[str]] = {}
        for _, r in self.df_transporter_int.iterrows():
            d_id = str(r["drug_id"]).lower()
            tr_id = str(r["transporter_id"])
            role = str(r["role"]).lower()
            if role == "substrate":
                self._tr_subs.setdefault(d_id, set()).add(tr_id)
            elif role == "inhibitor":
                self._tr_inhs.setdefault(d_id, set()).add(tr_id)

        self._pd_map: Dict[str, List[Dict[str, Any]]] = {}
        for _, r in self.df_pd_risks.iterrows():
            self._pd_map.setdefault(str(r["drug_id"]).lower(), []).append(r.to_dict())

        # O(1) lookup tables for hot per-request paths (avoids pandas overhead under concurrency)
        self._genes_list: List[str] = sorted(self.df_genotypes["gene"].unique().tolist())
        self._genotype_lookup: Dict[Tuple[str, str], float] = {
            (str(r["gene"]), str(r["diplotype"]).strip()): float(r["activity_score"])
            for _, r in self.df_genotypes.iterrows()
        }
        self._atc_class_map: Dict[str, List[Tuple[str, str]]] = {}
        for _, r in self.df_drugs.iterrows():
            atc = str(r.get("atc_code") or "")
            if len(atc) >= 5 and atc != "UNMAPPED":
                self._atc_class_map.setdefault(atc[:5], []).append(
                    (str(r["drug_id"]).lower(), str(r["name"]))
                )

    def get_genes(self) -> List[str]:
        return list(self._genes_list)

    def lookup_genotype_activity(self, gene: str, diplotype: str) -> Optional[float]:
        return self._genotype_lookup.get((gene, diplotype))

    def get_drug_info(self, drug_id: str) -> Optional[Dict[str, Any]]:
        return self.drugs_dict.get(drug_id.lower())

    def get_metabolism(self, drug_id: str) -> List[Dict[str, Any]]:
        return self._metab_map.get(drug_id.lower(), [])

    def get_inhibition(self, drug_id: str, enzyme: str) -> str:
        return self._inhib_map.get((drug_id.lower(), enzyme.upper()), "None")

    def get_induction(self, drug_id: str, enzyme: str) -> str:
        return self._induc_map.get((drug_id.lower(), enzyme.upper()), "None")

    def get_gene_activity(self, enzyme: str, patient_genotypes: Dict[str, float]) -> float:
        if enzyme.upper() == "OTHER":
            return 1.0
        return patient_genotypes.get(enzyme.upper(), 1.0)

    def calculate_blocking_factor(
        self, enzyme: str, victim_drug: str, other_drugs: List[str]
    ) -> Tuple[float, List[Tuple[str, str]]]:
        if enzyme.upper() == "OTHER":
            return 1.0, []
        factor_sum = 0.0
        inhibitors: List[Tuple[str, str]] = []
        for other in other_drugs:
            if other.lower() == victim_drug.lower():
                continue
            strength = self.get_inhibition(other, enzyme)
            multiplier = STRENGTH_MULTIPLIERS.get(strength, 1.0)
            if multiplier > 1.0:
                factor_sum += (multiplier - 1.0)
                other_name = self.drugs_dict.get(other.lower(), {}).get("name", other)
                inhibitors.append((other_name, strength))
        return 1.0 + factor_sum, inhibitors

    def calculate_induction_factor(
        self, enzyme: str, victim_drug: str, other_drugs: List[str]
    ) -> Tuple[float, List[Tuple[str, str]]]:
        if enzyme.upper() == "OTHER":
            return 1.0, []
        factor_sum = 0.0
        inducers: List[Tuple[str, str]] = []
        for other in other_drugs:
            if other.lower() == victim_drug.lower():
                continue
            strength = self.get_induction(other, enzyme)
            multiplier = INDUCTION_MULTIPLIERS.get(strength, 1.0)
            if multiplier > 1.0:
                factor_sum += (multiplier - 1.0)
                other_name = self.drugs_dict.get(other.lower(), {}).get("name", other)
                inducers.append((other_name, strength))
        return 1.0 + factor_sum, inducers

    def calculate_transporter_effects(
        self, victim_drug: str, all_regimen_drugs: List[str], fm_other: float = 1.0
    ) -> Tuple[float, List[TransporterEffect]]:
        v_id = victim_drug.lower()
        sub_transporters = self._tr_subs.get(v_id, set())
        if not sub_transporters:
            return 1.0, []

        total_fold = 1.0
        effects: List[TransporterEffect] = []
        seen_oatp_family = False

        for tr in sorted(sub_transporters):
            inhib_names = []
            for other in all_regimen_drugs:
                o_id = other.lower()
                if o_id == v_id:
                    continue
                if tr in self._tr_inhs.get(o_id, set()):
                    inhib_names.append(self.drugs_dict.get(o_id, {}).get("name", other))
            if not inhib_names:
                continue

            # OATP1B1 and OATP1B3 share the same hepatic sinusoidal uptake step; avoid double-counting
            if tr in ("OATP1B1", "OATP1B3"):
                if seen_oatp_family:
                    effects.append(TransporterEffect(transporter=tr, inhibitors=inhib_names, fold_multiplier=1.0))
                    continue
                seen_oatp_family = True
                base_mult = TRANSPORTER_FOLD_MULTIPLIERS["OATP1B1"]
                # Extended clearance scaling: uptake transporter dominates more when non-CYP fraction is high
                mult = 1.0 + (base_mult - 1.0) * (0.25 + 0.75 * max(0.0, min(1.0, fm_other)))
            else:
                mult = TRANSPORTER_FOLD_MULTIPLIERS.get(tr, 1.5)

            total_fold *= mult
            effects.append(TransporterEffect(transporter=tr, inhibitors=inhib_names, fold_multiplier=mult))

        return total_fold, effects

    def detect_pd_alerts(self, regimen_drugs: List[str]) -> List[PDAlert]:
        """Detects overlapping pharmacodynamic safety classes across >=2 drugs in the regimen."""
        by_class: Dict[str, List[Tuple[str, Dict[str, Any]]]] = {}
        for d in regimen_drugs:
            d_id = d.lower()
            d_name = self.drugs_dict.get(d_id, {}).get("name", d)
            for row in self._pd_map.get(d_id, []):
                by_class.setdefault(row["risk_class"], []).append((d_name, row))

        alerts: List[PDAlert] = []
        for risk_cls, entries in by_class.items():
            if len(entries) < 2:
                continue
            drug_names = [nm for nm, _ in entries]
            # Avoid false alarm for CNS_DEPRESSION if all drugs are opioids or all are benzos? No, additive CNS depression still matters,
            # but for SEROTONIN_SYNDROME two SSRIs or SSRI+Tramadol is genuinely high risk.
            severities = [r["severity"] for _, r in entries]
            sev = "major" if "major" in severities else "moderate"
            mech = entries[0][1]["mechanism"]
            src = entries[0][1]["source"]
            alerts.append(
                PDAlert(
                    risk_class=risk_cls,
                    label=PD_CLASS_LABELS.get(risk_cls, risk_cls),
                    severity=sev,
                    drugs=drug_names,
                    mechanism=mech,
                    source=src,
                )
            )
        return alerts

    def assess_single_drug(
        self,
        victim_drug: str,
        all_regimen_drugs: List[str],
        patient_genotypes: Dict[str, float],
        kidney_function: str = "normal",
    ) -> DrugExposureResult:
        drug_meta = self.get_drug_info(victim_drug)
        drug_name = drug_meta["name"] if drug_meta else victim_drug
        atc_code = str(drug_meta.get("atc_code", "UNMAPPED")) if drug_meta else "UNMAPPED"
        atc_class_name = str(drug_meta.get("atc_class_name", "Other")) if drug_meta else "Other"
        is_prodrug = bool(drug_meta.get("is_prodrug", False)) if drug_meta else False
        active_form = drug_meta.get("active_form", None) if drug_meta else None
        dailymed_url = str(drug_meta.get("dailymed_url") or "") if drug_meta else ""
        source = str(drug_meta.get("source") or "") if drug_meta else ""
        gut_fg = float(drug_meta.get("gut_fg", 1.0) or 1.0) if drug_meta else 1.0
        gut_enzyme = str(drug_meta.get("gut_enzyme") or "") if drug_meta else ""
        renal_fraction = float(drug_meta.get("renal_fraction", 0.0) or 0.0) if drug_meta else 0.0

        kf_key = kidney_function.lower()
        if kf_key not in KIDNEY_FACTORS:
            raise ValueError(f"Unsupported kidney_function: {kidney_function!r}")
        kidney_scale = KIDNEY_FACTORS[kf_key]

        metabolism_rows = self.get_metabolism(victim_drug)
        if not metabolism_rows:
            metabolism_rows = [{"enzyme_id": "Other", "fm": 1.0, "source": "Unclassified", "status": "unclassified-default"}]

        breakdowns: List[EnzymeBreakdown] = []
        residual_clearance = 0.0
        bottlenecks: List[str] = []

        gut_block = 1.0
        gut_ind = 1.0

        for row in metabolism_rows:
            enzyme = row["enzyme_id"]
            fm = float(row["fm"])

            if enzyme.upper() == "OTHER":
                # Split Other clearance into renal (scaled by eGFR) + non-renal hepatic/biliary
                renal_part = min(fm, renal_fraction)
                non_renal_part = max(0.0, fm - renal_part)
                effective_other_act = (non_renal_part + renal_part * kidney_scale) / fm if fm > 0 else 1.0
                contribution = non_renal_part + renal_part * kidney_scale
                residual_clearance += contribution

                if renal_part >= 0.30 and kidney_scale <= 0.50:
                    bottlenecks.append("Renal")

                breakdowns.append(
                    EnzymeBreakdown(
                        enzyme="Other",
                        fm=fm,
                        gene_activity=effective_other_act,
                        blocking_factor=1.0,
                        induction_factor=1.0,
                        contribution=contribution,
                        source=str(row.get("source", "")),
                        status=str(row.get("status", "")),
                    )
                )
                continue

            gene_act = self.get_gene_activity(enzyme, patient_genotypes)
            blocking_factor, inhibitors = self.calculate_blocking_factor(
                enzyme, victim_drug, all_regimen_drugs
            )
            induction_factor, inducers = self.calculate_induction_factor(
                enzyme, victim_drug, all_regimen_drugs
            )

            if gut_enzyme and enzyme.upper() == gut_enzyme.upper():
                gut_block = blocking_factor
                gut_ind = induction_factor

            contribution = (fm * gene_act * induction_factor) / blocking_factor
            residual_clearance += contribution

            if (
                (gene_act < 1.0 and blocking_factor > 1.0)
                or (blocking_factor >= 3.0 and fm >= 0.20)
                or (gene_act <= 0.5 and fm >= 0.30)
                or (induction_factor >= 2.5 and fm >= 0.25)
            ):
                bottlenecks.append(enzyme)

            breakdowns.append(
                EnzymeBreakdown(
                    enzyme=enzyme,
                    fm=fm,
                    gene_activity=gene_act,
                    blocking_factor=blocking_factor,
                    induction_factor=induction_factor,
                    contribution=contribution,
                    inhibitors_involved=inhibitors,
                    inducers_involved=inducers,
                    source=str(row.get("source", "")),
                    status=str(row.get("status", "")),
                )
            )

        # Gut-wall first-pass (Fg) adjustment for documented high-extraction oral substrates
        gut_ratio = 1.0
        if gut_fg < 1.0 and (gut_block != 1.0 or gut_ind != 1.0):
            fg_prime = 1.0 / (1.0 + ((1.0 / gut_fg) - 1.0) * (gut_ind / gut_block))
            gut_ratio = fg_prime / gut_fg

        # FDA drug transporter inhibition fold (extended clearance scaling via non-CYP fraction)
        fm_other = sum(b.fm for b in breakdowns if b.enzyme.upper() == "OTHER")
        transporter_fold, transporter_effects = self.calculate_transporter_effects(
            victim_drug, all_regimen_drugs, fm_other=fm_other
        )
        for te in transporter_effects:
            if te.transporter not in bottlenecks:
                bottlenecks.append(te.transporter)

        safe_clearance = max(residual_clearance, 0.001)
        hepatic_fold = 1.0 / safe_clearance
        exposure_fold = hepatic_fold * gut_ratio * transporter_fold

        has_inducer = any(b.induction_factor > 1.0 for b in breakdowns)
        risk = classify_risk(exposure_fold, check_low=has_inducer)

        prodrug_warning = None
        if is_prodrug:
            primary_bioactivating = [b for b in breakdowns if b.fm >= 0.20 and b.enzyme != "Other"]
            if primary_bioactivating:
                lead_enz = primary_bioactivating[0]
                prodrug_loss_pct = max(0.0, (1.0 - (lead_enz.contribution / lead_enz.fm)) * 100)
                if prodrug_loss_pct >= 30.0:
                    prodrug_warning = (
                        f"PRODRUG ALERT: {drug_name} requires {lead_enz.enzyme} activation to {active_form}. "
                        f"Active yield drops ~{prodrug_loss_pct:.0f}% (risk of reduced efficacy)."
                    )
                    if prodrug_loss_pct >= 60.0:
                        risk = RiskLevel.RED
                    elif risk == RiskLevel.GREEN:
                        risk = RiskLevel.AMBER

        induction_warning = None
        if has_inducer and exposure_fold < 0.7:
            induction_warning = (
                f"RAPID CLEARANCE: Enzyme induction drops {drug_name} exposure to {exposure_fold:.2f}x "
                f"(risk of sub-therapeutic levels)."
            )

        if induction_warning:
            summary = f"{drug_name} exposure drops to {exposure_fold:.2f}x via enzyme induction."
        elif bottlenecks:
            summary = f"{drug_name} exposure reaches {exposure_fold:.2f}x (bottlenecks: {', '.join(bottlenecks)})."
        else:
            summary = f"{drug_name} clearance is {residual_clearance*100:.1f}% ({exposure_fold:.2f}x)."

        return DrugExposureResult(
            drug_id=victim_drug.lower(),
            drug_name=drug_name,
            atc_code=atc_code,
            atc_class_name=atc_class_name,
            is_prodrug=is_prodrug,
            active_form=active_form,
            residual_clearance=residual_clearance,
            exposure_fold=exposure_fold,
            risk_level=risk,
            breakdowns=breakdowns,
            bottleneck_enzymes=bottlenecks,
            prodrug_warning=prodrug_warning,
            induction_warning=induction_warning,
            clinical_summary=summary,
            dailymed_url=dailymed_url,
            source=source,
            gut_ratio=gut_ratio,
            transporter_fold=transporter_fold,
            transporter_effects=transporter_effects,
            renal_fraction=renal_fraction,
        )

    def assess_regimen(
        self,
        patient_id: str,
        drugs: List[str],
        patient_genotypes: Dict[str, float],
        kidney_function: str = "normal",
    ) -> RegimenAssessment:
        kf_key = kidney_function.lower()
        if kf_key not in KIDNEY_FACTORS:
            raise ValueError(f"Unsupported kidney_function: {kidney_function!r}")

        if not drugs:
            return RegimenAssessment(
                patient_id=patient_id,
                drugs=[],
                genotypes=patient_genotypes,
                results=[],
                max_exposure_fold=None,
                min_exposure_fold=None,
                highest_risk=RiskLevel.NOT_EVALUATED,
                shared_bottlenecks=[],
                explanation_narrative="No medications evaluated.",
                kidney_function=kf_key,
                pd_alerts=[],
            )

        results: List[DrugExposureResult] = []
        all_bottlenecks: Set[str] = set()

        for drug in drugs:
            res = self.assess_single_drug(drug, drugs, patient_genotypes, kidney_function=kf_key)
            res.ofat_exposure_fold = self.calculate_ofat_baseline(
                drug, drugs, patient_genotypes, kidney_function=kf_key
            )
            results.append(res)
            all_bottlenecks.update(res.bottleneck_enzymes)

        max_exposure = max(r.exposure_fold for r in results)
        min_exposure = min(r.exposure_fold for r in results)

        risk_rank = {RiskLevel.NOT_EVALUATED: -1, RiskLevel.GREEN: 0, RiskLevel.AMBER: 1, RiskLevel.RED: 2}
        highest_risk = max((r.risk_level for r in results), key=lambda x: risk_rank[x])

        pd_alerts = self.detect_pd_alerts(drugs)

        high_risk_drugs = [r.drug_name for r in results if r.risk_level == RiskLevel.RED]
        amber_drugs = [r.drug_name for r in results if r.risk_level == RiskLevel.AMBER]

        narrative_parts = []
        if high_risk_drugs:
            narrative_parts.append(f"Critical: {', '.join(high_risk_drugs)}.")
        if amber_drugs:
            narrative_parts.append(f"Elevated: {', '.join(amber_drugs)}.")
        if all_bottlenecks:
            narrative_parts.append(f"Bottlenecks: {', '.join(sorted(all_bottlenecks))}.")
        if not narrative_parts:
            narrative_parts.append("No modeled pathway bottleneck detected (< 1.25x).")

        return RegimenAssessment(
            patient_id=patient_id,
            drugs=drugs,
            genotypes=patient_genotypes,
            results=results,
            max_exposure_fold=max_exposure,
            min_exposure_fold=min_exposure,
            highest_risk=highest_risk,
            shared_bottlenecks=sorted(list(all_bottlenecks)),
            explanation_narrative=" ".join(narrative_parts),
            kidney_function=kf_key,
            pd_alerts=pd_alerts,
        )

    def _drug_deviation(self, r: DrugExposureResult) -> float:
        exp_dev = max(r.exposure_fold, 1.0 / max(r.exposure_fold, 0.01))
        if r.is_prodrug and r.prodrug_warning:
            bio_b = [b for b in r.breakdowns if b.fm >= 0.20 and b.enzyme != "Other"]
            if bio_b:
                retained = max(bio_b[0].contribution / max(bio_b[0].fm, 0.01), 0.05)
                exp_dev = max(exp_dev, 1.0 / retained)
        return exp_dev

    def _headline_exposure(self, assessment: RegimenAssessment) -> float:
        if not assessment.results:
            return 1.0
        worst = max(assessment.results, key=self._drug_deviation)
        return worst.exposure_fold

    def _regimen_severity_score(self, assessment: RegimenAssessment) -> Tuple[int, float, float]:
        risk_rank = {RiskLevel.NOT_EVALUATED: -1, RiskLevel.GREEN: 0, RiskLevel.AMBER: 1, RiskLevel.RED: 2}
        devs = [self._drug_deviation(r) for r in assessment.results]
        worst_dev = max(devs, default=1.0)
        avg_dev = sum(devs) / max(len(devs), 1)
        return (risk_rank[assessment.highest_risk], worst_dev, avg_dev)

    def find_counterfactual_swaps(
        self,
        regimen_drugs: List[str],
        patient_genotypes: Dict[str, float],
        kidney_function: str = "normal",
    ) -> List[SwapRecommendation]:
        if not regimen_drugs:
            return []
        initial_assessment = self.assess_regimen(
            "TEMP", regimen_drugs, patient_genotypes, kidney_function=kidney_function
        )
        baseline_headline = self._headline_exposure(initial_assessment)
        baseline_worst_risk = initial_assessment.highest_risk
        baseline_severity = self._regimen_severity_score(initial_assessment)

        regimen_set = {d.lower() for d in regimen_drugs}
        scored_recs: List[Tuple[Tuple[int, int, float, float, int], SwapRecommendation]] = []

        for drug in regimen_drugs:
            drug_meta = self.get_drug_info(drug)
            if not drug_meta:
                continue

            atc_code = str(drug_meta.get("atc_code", ""))
            atc_class_name = str(drug_meta.get("atc_class_name", "Same Class"))
            if len(atc_code) < 5 or atc_code == "UNMAPPED":
                continue

            atc_prefix = atc_code[:5]
            candidates = [
                (cid, cname)
                for cid, cname in self._atc_class_map.get(atc_prefix, [])
                if cid != drug.lower() and cid not in regimen_set
            ]

            for cand_id, cand_name in candidates:

                trial_regimen = [cand_id if d.lower() == drug.lower() else d for d in regimen_drugs]
                trial_assessment = self.assess_regimen(
                    "TRIAL", trial_regimen, patient_genotypes, kidney_function=kidney_function
                )

                new_headline = self._headline_exposure(trial_assessment)
                trial_severity = self._regimen_severity_score(trial_assessment)

                improves = (
                    trial_severity[0] < baseline_severity[0]
                    or (trial_severity[0] == baseline_severity[0] and trial_severity[1] < baseline_severity[1] - 0.03)
                    or (
                        trial_severity[0] == baseline_severity[0]
                        and abs(trial_severity[1] - baseline_severity[1]) <= 0.03
                        and trial_severity[2] < baseline_severity[2] - 0.03
                    )
                )

                if improves:
                    delta = abs(baseline_headline - 1.0) - abs(new_headline - 1.0)
                    before_map = {r.drug_id: r for r in initial_assessment.results}
                    diff_list = []
                    for r in trial_assessment.results:
                        orig_key = drug.lower() if r.drug_id == cand_id else r.drug_id
                        prev = before_map.get(orig_key)
                        diff_list.append({
                            "drug_name": r.drug_name,
                            "before_fold": round(prev.exposure_fold, 2) if prev else 1.0,
                            "after_fold": round(r.exposure_fold, 2),
                            "replaced": r.drug_id == cand_id,
                        })

                    pd_warns = [f"{a.label}" for a in trial_assessment.pd_alerts]
                    major_pd_count = sum(1 for a in trial_assessment.pd_alerts if a.severity == "major")

                    rationale = (
                        f"Swap {drug_meta['name']} -> {cand_name} ({atc_class_name}): "
                        f"exposure {baseline_headline:.2f}x -> {new_headline:.2f}x ({trial_assessment.highest_risk.value.upper()})."
                    )

                    cand_inhib_count = sum(1 for (d_k, _) in self._inhib_map if d_k == cand_id)
                    # Prefer lower PK risk tier, lower deviation, then fewer PD warnings & fewer inhibitors
                    sort_key = (
                        trial_severity[0],
                        major_pd_count,
                        round(trial_severity[1], 3),
                        round(trial_severity[2], 3),
                        cand_inhib_count,
                    )

                    rec = SwapRecommendation(
                        original_drug_id=drug.lower(),
                        original_drug=drug_meta["name"],
                        replacement_drug=cand_id,
                        replacement_name=cand_name,
                        atc_class=atc_class_name,
                        prior_max_exposure=baseline_headline,
                        new_max_exposure=new_headline,
                        exposure_delta=delta,
                        prior_worst_risk=baseline_worst_risk,
                        new_worst_risk=trial_assessment.highest_risk,
                        rationale=rationale,
                        per_drug_diff=diff_list,
                        pd_warnings=pd_warns,
                    )
                    scored_recs.append((sort_key, rec))

        scored_recs.sort(key=lambda pair: pair[0])
        return [rec for _, rec in scored_recs]

    def calculate_ofat_baseline(
        self,
        victim_drug: str,
        all_regimen_drugs: List[str],
        patient_genotypes: Dict[str, float],
        kidney_function: str = "normal",
    ) -> float:
        pgx_only_res = self.assess_single_drug(
            victim_drug, [victim_drug], patient_genotypes, kidney_function=kidney_function
        )
        best_fold = pgx_only_res.exposure_fold
        best_dev = max(best_fold, 1.0 / max(best_fold, 0.01))

        wild_type_genotypes = {k: 1.0 for k in patient_genotypes.keys()}
        for other in all_regimen_drugs:
            if other.lower() == victim_drug.lower():
                continue
            pair_res = self.assess_single_drug(
                victim_drug, [victim_drug, other], wild_type_genotypes, kidney_function="normal"
            )
            dev = max(pair_res.exposure_fold, 1.0 / max(pair_res.exposure_fold, 0.01))
            if dev > best_dev:
                best_dev = dev
                best_fold = pair_res.exposure_fold

        return best_fold

    def run_data_audit(self) -> Dict[str, Any]:
        fm_sums = self.df_metabolism.groupby("drug_id")["fm"].sum()
        fm_failures = [
            {"drug_id": d, "fm_sum": round(float(s), 4)}
            for d, s in fm_sums.items()
            if abs(float(s) - 1.0) > 0.01
        ]
        act_scores = self.df_genotypes["activity_score"]
        act_valid = bool((act_scores >= 0.0).all() and (act_scores <= 2.5).all())

        known_enzymes = set(self.df_enzymes["enzyme_id"].tolist())
        bad_enzymes = (
            (set(self.df_metabolism["enzyme_id"]) - known_enzymes)
            | (set(self.df_inhibition["enzyme_id"]) - known_enzymes)
            | (set(self.df_induction["enzyme_id"]) - known_enzymes)
        )

        return {
            "database_backend": self.data_source,
            "fm_sum_ok": len(fm_failures) == 0,
            "fm_failures": fm_failures,
            "activity_bounds_ok": act_valid,
            "referential_integrity_ok": len(bad_enzymes) == 0,
            "status_counts": {
                "drugs_total": int(len(self.df_drugs)),
                "drugs_fda_cpic": int((self.df_drugs["status"] == "verified-fda-cpic").sum()),
                "inhibition_fda": int((self.df_inhibition["status"] == "verified-fda-table").sum()),
                "induction_fda": int((self.df_induction["status"] == "verified-fda-table").sum()),
                "transporter_edges_fda": int(len(self.df_transporter_int)),
                "pd_risks_total": int(len(self.df_pd_risks)),
                "genotypes_cpic": int(len(self.df_genotypes)),
                "metabolism_label_extracted": int((self.df_metabolism["status"] == "fda-label-extracted").sum()),
                "metabolism_fda_default": int((self.df_metabolism["status"] == "fda-substrate-default").sum()),
                "metabolism_total": int(len(self.df_metabolism)),
                "validation_pubmed": int((self.df_validation["status"] == "verified-pubmed").sum()),
            },
            "ingestion_log": self.store.get_ingestion_log(),
        }
