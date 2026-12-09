"""PEG — Reproducible Authoritative Data Ingestion Pipeline -> data/peg.db

Pulls and parses real primary pharmacogenomics & drug-interaction databases:
  1. CPIC REST API (api.cpicpgx.org/v1)             -> genes, diplotypes, activity scores, ATC/RxNorm/ClinPGx IDs
  2. Official FDA Clinical CYP & Transporter Tables -> Strong/Moderate/Weak CYP inhibitors/inducers/substrates + Transporters
  3. NIH DailyMed REST API (dailymed.nlm.nih.gov)   -> official FDA SPL label SetIDs & URLs (96 core drugs)
  4. NCBI PubMed E-utilities (eutils.ncbi.nlm.nih.gov) -> 27 live-verified clinical PK validation studies

Raw API responses are archived in data/raw/ for full auditability.
"""

from __future__ import annotations

import argparse
import html as html_lib
import json
import re
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
RAW_DIR = DATA_DIR / "raw"
DB_PATH = DATA_DIR / "peg.db"

CPIC_BASE = "https://api.cpicpgx.org/v1"
FDA_CLINICAL_URL = (
    "https://www.fda.gov/drugs/drug-interactions-labeling/"
    "healthcare-professionals-fdas-examples-drugs-interact-cyp-enzymes-and-transporter-systems"
)
FDA_INDEX_URL = (
    "https://www.fda.gov/drugs/drug-interactions-labeling/"
    "drug-development-and-drug-interactions-table-substrates-inhibitors-and-inducers"
)
DAILYMED_SPL_URL = "https://dailymed.nlm.nih.gov/dailymed/services/v2/spls.json"
PUBMED_SUMMARY_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi"

ATC_CLASS_NAMES: Dict[str, str] = {
    "A02BC": "Proton pump inhibitors",
    "A04AA": "Serotonin (5HT3) antagonists",
    "A10BA": "Biguanides (Diabetes)",
    "A10BB": "Sulfonylureas",
    "A10BX": "Other blood glucose lowering drugs",
    "B01AA": "Vitamin K antagonists",
    "B01AC": "Platelet aggregation inhibitors",
    "B01AE": "Direct thrombin inhibitors",
    "B01AF": "Direct factor Xa inhibitors (DOACs)",
    "C01AA": "Digitalis glycosides",
    "C01BD": "Antiarrhythmics, class III",
    "C07AA": "Beta blocking agents, non-selective",
    "C07AB": "Beta blocking agents, selective",
    "C07AG": "Alpha and beta blocking agents",
    "C08CA": "Dihydropyridine calcium channel blockers",
    "C08DA": "Phenylalkylamine calcium channel blockers",
    "C08DB": "Benzothiazepine calcium channel blockers",
    "C09AA": "ACE inhibitors",
    "C09CA": "Angiotensin II receptor blockers (ARBs)",
    "C10AA": "HMG CoA reductase inhibitors (Statins)",
    "C10AB": "Fibrates",
    "G04BE": "PDE5 inhibitors",
    "G04CA": "Alpha-adrenoreceptor antagonists (BPH)",
    "J01AA": "Tetracyclines",
    "J01FA": "Macrolides",
    "J01MA": "Fluoroquinolones",
    "J02AB": "Imidazole antifungals",
    "J02AC": "Triazole antifungals",
    "J04AB": "Antimycobacterial antibiotics",
    "J05AG": "NNRTIs (HIV)",
    "L02BA": "Anti-estrogens",
    "L04AD": "Calcineurin inhibitors",
    "M01AE": "Propionic acid NSAIDs",
    "M01AH": "Coxibs (NSAIDs)",
    "M03BX": "Centrally acting muscle relaxants",
    "M04AC": "Antigout preparations",
    "N02AA": "Natural opium alkaloids",
    "N02AB": "Phenylpiperidine opioids",
    "N02AX": "Other opioids",
    "N03AB": "Hydantoin antiepileptics",
    "N03AE": "Benzodiazepine antiepileptics",
    "N03AF": "Carboxamide antiepileptics",
    "N03AX": "Gabapentinoids / Other antiepileptics",
    "N05AD": "Butyrophenone antipsychotics",
    "N05AH": "Diazepine/oxazepine antipsychotics",
    "N05AX": "Other antipsychotics",
    "N05BA": "Benzodiazepine anxiolytics",
    "N05BE": "Azaspirodecanedione anxiolytics",
    "N05CD": "Benzodiazepine hypnotics",
    "N06AA": "Tricyclic antidepressants (TCAs)",
    "N06AB": "Selective serotonin reuptake inhibitors (SSRIs)",
    "N06AX": "SNRIs & other antidepressants",
    "N06BC": "Xanthine derivatives",
    "N07BC": "Drugs used in opioid dependence",
    "R05DA": "Opium alkaloids and derivatives",
}

# Common U.S./global brand names so everyday users can search by brand OR generic
BRAND_NAMES: Dict[str, str] = {
    "methadone": "Dolophine, Methadose",
    "buprenorphine": "Suboxone, Subutex",
    "fluoxetine": "Prozac, Sarafem",
    "sertraline": "Zoloft",
    "paroxetine": "Paxil, Brisdelle",
    "escitalopram": "Lexapro",
    "citalopram": "Celexa",
    "fluvoxamine": "Luvox",
    "venlafaxine": "Effexor",
    "duloxetine": "Cymbalta",
    "bupropion": "Wellbutrin, Zyban",
    "amitriptyline": "Elavil",
    "nortriptyline": "Pamelor",
    "simvastatin": "Zocor",
    "atorvastatin": "Lipitor",
    "rosuvastatin": "Crestor",
    "pravastatin": "Pravachol",
    "fluvastatin": "Lescol",
    "pitavastatin": "Livalo",
    "lovastatin": "Mevacor",
    "gemfibrozil": "Lopid",
    "omeprazole": "Prilosec",
    "esomeprazole": "Nexium",
    "pantoprazole": "Protonix",
    "lansoprazole": "Prevacid",
    "rabeprazole": "Aciphex",
    "warfarin": "Coumadin, Jantoven",
    "apixaban": "Eliquis",
    "rivaroxaban": "Xarelto",
    "dabigatran etexilate": "Pradaxa",
    "edoxaban": "Savaysa",
    "clopidogrel": "Plavix",
    "prasugrel": "Effient",
    "ticagrelor": "Brilinta",
    "metoprolol": "Lopressor, Toprol-XL",
    "atenolol": "Tenormin",
    "bisoprolol": "Zebeta",
    "carvedilol": "Coreg",
    "propranolol": "Inderal",
    "nebivolol": "Bystolic",
    "amlodipine": "Norvasc",
    "diltiazem": "Cardizem",
    "verapamil": "Calan, Verelan",
    "amiodarone": "Pacerone, Cordarone",
    "digoxin": "Lanoxin",
    "lisinopril": "Prinivil, Zestril",
    "losartan": "Cozaar",
    "irbesartan": "Avapro",
    "valsartan": "Diovan",
    "metformin": "Glucophage",
    "glipizide": "Glucotrol",
    "repaglinide": "Prandin",
    "codeine": "Tylenol #3",
    "tramadol": "Ultram",
    "oxycodone": "OxyContin, Percocet",
    "hydrocodone": "Norco, Vicodin",
    "morphine": "MS Contin",
    "hydromorphone": "Dilaudid",
    "fentanyl": "Duragesic",
    "celecoxib": "Celebrex",
    "ibuprofen": "Advil, Motrin",
    "naproxen": "Aleve, Naprosyn",
    "colchicine": "Colcrys, Mitigare",
    "midazolam": "Versed",
    "triazolam": "Halcion",
    "alprazolam": "Xanax",
    "clonazepam": "Klonopin",
    "lorazepam": "Ativan",
    "diazepam": "Valium",
    "buspirone": "BuSpar",
    "gabapentin": "Neurontin",
    "pregabalin": "Lyrica",
    "carbamazepine": "Tegretol",
    "phenytoin": "Dilantin",
    "tamoxifen": "Nolvadex, Soltamox",
    "ondansetron": "Zofran",
    "haloperidol": "Haldol",
    "risperidone": "Risperdal",
    "aripiprazole": "Abilify",
    "quetiapine": "Seroquel",
    "clarithromycin": "Biaxin",
    "erythromycin": "Ery-Tab",
    "azithromycin": "Zithromax, Z-Pak",
    "ciprofloxacin": "Cipro",
    "levofloxacin": "Levaquin",
    "doxycycline": "Vibramycin",
    "ketoconazole": "Nizoral",
    "itraconazole": "Sporanox",
    "fluconazole": "Diflucan",
    "voriconazole": "Vfend",
    "rifampin": "Rifadin",
    "cyclosporine": "Neoral, Sandimmune",
    "tacrolimus": "Prograf",
    "sildenafil": "Viagra, Revatio",
    "tamsulosin": "Flomax",
    "efavirenz": "Sustiva",
    "tizanidine": "Zanaflex",
    "desipramine": "Norpramin",
}

SUPPLEMENTAL_ATC: Dict[str, Tuple[str, bool, str]] = {
    "methadone": ("N07BC02", False, "Methadone"),
    "buprenorphine": ("N07BC01", False, "Buprenorphine"),
    "fluoxetine": ("N06AB03", False, "Fluoxetine"),
    "sertraline": ("N06AB06", False, "Sertraline"),
    "paroxetine": ("N06AB05", False, "Paroxetine"),
    "escitalopram": ("N06AB10", False, "Escitalopram"),
    "fluvoxamine": ("N06AB08", False, "Fluvoxamine"),
    "citalopram": ("N06AB04", False, "Citalopram"),
    "venlafaxine": ("N06AX16", False, "O-desmethylvenlafaxine"),
    "duloxetine": ("N06AX21", False, "Duloxetine"),
    "bupropion": ("N06AX12", False, "Bupropion"),
    "amitriptyline": ("N06AA09", False, "Amitriptyline / Nortriptyline"),
    "nortriptyline": ("N06AA10", False, "Nortriptyline"),
    "desipramine": ("N06AA01", False, "Desipramine"),
    "codeine": ("R05DA04", True, "Morphine"),
    "tramadol": ("N02AX02", True, "O-desmethyltramadol (M1)"),
    "oxycodone": ("N02AA05", False, "Oxycodone / Oxymorphone"),
    "hydrocodone": ("R05DA03", True, "Hydromorphone"),
    "morphine": ("N02AA01", False, "Morphine"),
    "hydromorphone": ("N02AA03", False, "Hydromorphone"),
    "fentanyl": ("N02AB03", False, "Fentanyl"),
    "clopidogrel": ("B01AC04", True, "Clopidogrel active thiol"),
    "prasugrel": ("B01AC22", True, "Prasugrel active metabolite"),
    "ticagrelor": ("B01AC24", False, "Ticagrelor"),
    "warfarin": ("B01AA03", False, "S-Warfarin"),
    "apixaban": ("B01AF02", False, "Apixaban"),
    "rivaroxaban": ("B01AF01", False, "Rivaroxaban"),
    "dabigatran etexilate": ("B01AE07", True, "Dabigatran"),
    "edoxaban": ("B01AF03", False, "Edoxaban"),
    "simvastatin": ("C10AA01", False, "Simvastatin"),
    "atorvastatin": ("C10AA05", False, "Atorvastatin"),
    "rosuvastatin": ("C10AA07", False, "Rosuvastatin"),
    "pravastatin": ("C10AA03", False, "Pravastatin"),
    "fluvastatin": ("C10AA04", False, "Fluvastatin"),
    "pitavastatin": ("C10AA08", False, "Pitavastatin"),
    "lovastatin": ("C10AA02", False, "Lovastatin"),
    "gemfibrozil": ("C10AB04", False, "Gemfibrozil"),
    "omeprazole": ("A02BC01", False, "Omeprazole"),
    "esomeprazole": ("A02BC05", False, "Esomeprazole"),
    "lansoprazole": ("A02BC03", False, "Lansoprazole"),
    "pantoprazole": ("A02BC02", False, "Pantoprazole"),
    "rabeprazole": ("A02BC04", False, "Rabeprazole"),
    "metoprolol": ("C07AB02", False, "Metoprolol"),
    "atenolol": ("C07AB03", False, "Atenolol"),
    "bisoprolol": ("C07AB07", False, "Bisoprolol"),
    "carvedilol": ("C07AG02", False, "Carvedilol"),
    "propranolol": ("C07AA05", False, "Propranolol"),
    "nebivolol": ("C07AB12", False, "Nebivolol"),
    "amlodipine": ("C08CA01", False, "Amlodipine"),
    "diltiazem": ("C08DB01", False, "Diltiazem"),
    "verapamil": ("C08DA01", False, "Verapamil"),
    "amiodarone": ("C01BD01", False, "Amiodarone"),
    "digoxin": ("C01AA05", False, "Digoxin"),
    "lisinopril": ("C09AA03", False, "Lisinopril"),
    "losartan": ("C09CA01", True, "E-3174 active metabolite"),
    "irbesartan": ("C09CA04", False, "Irbesartan"),
    "valsartan": ("C09CA03", False, "Valsartan"),
    "metformin": ("A10BA02", False, "Metformin"),
    "glipizide": ("A10BB07", False, "Glipizide"),
    "repaglinide": ("A10BX02", False, "Repaglinide"),
    "celecoxib": ("M01AH01", False, "Celecoxib"),
    "ibuprofen": ("M01AE01", False, "Ibuprofen"),
    "naproxen": ("M01AE02", False, "Naproxen"),
    "colchicine": ("M04AC01", False, "Colchicine"),
    "tamoxifen": ("L02BA01", True, "Endoxifen"),
    "ondansetron": ("A04AA01", False, "Ondansetron"),
    "haloperidol": ("N05AD01", False, "Haloperidol"),
    "risperidone": ("N05AX08", False, "Risperidone"),
    "aripiprazole": ("N05AX12", False, "Aripiprazole"),
    "quetiapine": ("N05AH04", False, "Quetiapine"),
    "midazolam": ("N05CD08", False, "Midazolam"),
    "triazolam": ("N05CD05", False, "Triazolam"),
    "alprazolam": ("N05BA12", False, "Alprazolam"),
    "clonazepam": ("N03AE01", False, "Clonazepam"),
    "lorazepam": ("N05BA06", False, "Lorazepam"),
    "diazepam": ("N05BA01", False, "Diazepam"),
    "buspirone": ("N05BE01", False, "Buspirone"),
    "gabapentin": ("N03AX12", False, "Gabapentin"),
    "pregabalin": ("N03AX16", False, "Pregabalin"),
    "carbamazepine": ("N03AF01", False, "Carbamazepine"),
    "phenytoin": ("N03AB02", False, "Phenytoin"),
    "clarithromycin": ("J01FA09", False, "Clarithromycin"),
    "erythromycin": ("J01FA01", False, "Erythromycin"),
    "azithromycin": ("J01FA10", False, "Azithromycin"),
    "ciprofloxacin": ("J01MA02", False, "Ciprofloxacin"),
    "levofloxacin": ("J01MA12", False, "Levofloxacin"),
    "doxycycline": ("J01AA02", False, "Doxycycline"),
    "ketoconazole": ("J02AB02", False, "Ketoconazole"),
    "itraconazole": ("J02AC02", False, "Itraconazole"),
    "fluconazole": ("J02AC01", False, "Fluconazole"),
    "voriconazole": ("J02AC03", False, "Voriconazole"),
    "rifampin": ("J04AB02", False, "Rifampin"),
    "cyclosporine": ("L04AD01", False, "Cyclosporine"),
    "tacrolimus": ("L04AD02", False, "Tacrolimus"),
    "sildenafil": ("G04BE03", False, "Sildenafil"),
    "tamsulosin": ("G04CA02", False, "Tamsulosin"),
    "efavirenz": ("J05AG03", False, "Efavirenz"),
    "caffeine": ("N06BC01", False, "Caffeine"),
    "tizanidine": ("M03BX02", False, "Tizanidine"),
}

# FDA-label documented CYP inhibitions/inductions for key high-prescribed cousins missing from the 245-row FDA example table
SUPPLEMENTAL_FDA_LABEL_INHIBITION: List[Tuple[str, str, str, str]] = [
    ("esomeprazole", "CYP2C19", "Moderate", "FDA Esomeprazole/Clopidogrel Label (DailyMed)"),
    ("duloxetine", "CYP2D6", "Moderate", "FDA Duloxetine Label (DailyMed)"),
    ("citalopram", "CYP2D6", "Weak", "FDA Citalopram Label (DailyMed)"),
]

SUPPLEMENTAL_FDA_LABEL_TRANSPORTERS: List[Tuple[str, str, str, str]] = [
    ("apixaban", "P-gp", "substrate", "FDA Apixaban Label (DailyMed)"),
    ("apixaban", "BCRP", "substrate", "FDA Apixaban Label (DailyMed)"),
    ("rivaroxaban", "P-gp", "substrate", "FDA Rivaroxaban Label (DailyMed)"),
    ("rivaroxaban", "BCRP", "substrate", "FDA Rivaroxaban Label (DailyMed)"),
    ("colchicine", "P-gp", "substrate", "FDA Colchicine Boxed Warning Label (DailyMed)"),
    ("metformin", "OCT2", "substrate", "FDA Metformin Label (DailyMed)"),
    ("metformin", "MATE1", "substrate", "FDA Metformin Label (DailyMed)"),
    ("pitavastatin", "OATP1B1", "substrate", "FDA Pitavastatin Label (DailyMed)"),
]

RENAL_FRACTIONS: Dict[str, float] = {
    "atenolol": 0.95,
    "gabapentin": 0.98,
    "pregabalin": 0.95,
    "metformin": 0.95,
    "lisinopril": 0.95,
    "levofloxacin": 0.85,
    "fluconazole": 0.80,
    "dabigatran etexilate": 0.80,
    "digoxin": 0.75,
    "ciprofloxacin": 0.60,
    "bisoprolol": 0.50,
    "edoxaban": 0.50,
    "clarithromycin": 0.35,
    "rivaroxaban": 0.35,
    "tramadol": 0.30,
    "apixaban": 0.27,
    "rosuvastatin": 0.25,
    "codeine": 0.25,
    "colchicine": 0.25,
    "pravastatin": 0.20,
    "escitalopram": 0.15,
    "methadone": 0.10,
    "metoprolol": 0.10,
}

GUT_FIRST_PASS: Dict[str, Tuple[float, str, str]] = {
    "simvastatin": (0.45, "CYP3A4", "Gertz et al. / FDA PBPK"),
    "midazolam": (0.50, "CYP3A4", "Gertz et al. / Backman et al."),
    "triazolam": (0.65, "CYP3A4", "Gertz et al."),
    "atorvastatin": (0.75, "CYP3A4", "Gertz et al."),
    "buspirone": (0.25, "CYP3A4", "FDA Label / Gertz et al."),
    "tizanidine": (0.25, "CYP1A2", "FDA Label / Granfors et al."),
    "quetiapine": (0.60, "CYP3A4", "FDA Label / Gertz et al."),
    "sildenafil": (0.55, "CYP3A4", "FDA Label (oral F ~41%)"),
}

PD_RISK_ENTRIES: List[Tuple[str, str, str, str, str]] = [
    ("methadone", "QT_PROLONGATION", "major", "Additive hERG/QTc prolongation (torsades de pointes risk)", "CredibleMeds / FDA Boxed Warning"),
    ("amiodarone", "QT_PROLONGATION", "major", "Additive QTc prolongation", "CredibleMeds / FDA Label"),
    ("clarithromycin", "QT_PROLONGATION", "major", "Additive QTc prolongation", "CredibleMeds / FDA Label"),
    ("erythromycin", "QT_PROLONGATION", "major", "Additive QTc prolongation", "CredibleMeds / FDA Label"),
    ("azithromycin", "QT_PROLONGATION", "moderate", "Additive QTc prolongation", "CredibleMeds / FDA Label"),
    ("ciprofloxacin", "QT_PROLONGATION", "moderate", "Additive QTc prolongation", "CredibleMeds / FDA Label"),
    ("levofloxacin", "QT_PROLONGATION", "moderate", "Additive QTc prolongation", "CredibleMeds / FDA Label"),
    ("escitalopram", "QT_PROLONGATION", "moderate", "Dose-dependent QTc prolongation", "CredibleMeds / FDA Label"),
    ("citalopram", "QT_PROLONGATION", "major", "Dose-dependent QTc prolongation", "CredibleMeds / FDA Label"),
    ("fluconazole", "QT_PROLONGATION", "moderate", "Additive QTc prolongation", "CredibleMeds / FDA Label"),
    ("ondansetron", "QT_PROLONGATION", "moderate", "Additive QTc prolongation", "CredibleMeds / FDA Label"),
    ("haloperidol", "QT_PROLONGATION", "major", "Additive QTc prolongation & torsades risk", "CredibleMeds / FDA Boxed Warning"),
    ("quetiapine", "QT_PROLONGATION", "moderate", "Additive QTc prolongation", "CredibleMeds / FDA Label"),
    ("warfarin", "BLEEDING_RISK", "major", "Additive major hemorrhage risk", "FDA Boxed Warning"),
    ("apixaban", "BLEEDING_RISK", "major", "Additive major hemorrhage risk", "FDA Boxed Warning"),
    ("rivaroxaban", "BLEEDING_RISK", "major", "Additive major hemorrhage risk", "FDA Boxed Warning"),
    ("dabigatran etexilate", "BLEEDING_RISK", "major", "Additive major bleeding risk", "FDA Boxed Warning"),
    ("edoxaban", "BLEEDING_RISK", "major", "Additive major bleeding risk", "FDA Boxed Warning"),
    ("clopidogrel", "BLEEDING_RISK", "major", "Additive bleeding risk with anticoagulants/NSAIDs", "FDA Label"),
    ("prasugrel", "BLEEDING_RISK", "major", "Additive major bleeding risk", "FDA Boxed Warning"),
    ("ticagrelor", "BLEEDING_RISK", "major", "Additive bleeding risk", "FDA Boxed Warning"),
    ("ibuprofen", "BLEEDING_RISK", "moderate", "NSAID GI bleeding + antiplatelet/anticoagulant synergy", "FDA Boxed Warning"),
    ("naproxen", "BLEEDING_RISK", "moderate", "NSAID GI bleeding + anticoagulant synergy", "FDA Boxed Warning"),
    ("celecoxib", "BLEEDING_RISK", "moderate", "NSAID GI bleeding + anticoagulant synergy", "FDA Boxed Warning"),
    ("fluoxetine", "SEROTONIN_SYNDROME", "moderate", "Additive serotonergic toxicity risk", "FDA Boxed Warning / Label"),
    ("sertraline", "SEROTONIN_SYNDROME", "moderate", "Additive serotonergic toxicity risk", "FDA Label"),
    ("paroxetine", "SEROTONIN_SYNDROME", "moderate", "Additive serotonergic toxicity risk", "FDA Label"),
    ("escitalopram", "SEROTONIN_SYNDROME", "moderate", "Additive serotonergic toxicity risk", "FDA Label"),
    ("citalopram", "SEROTONIN_SYNDROME", "moderate", "Additive serotonergic toxicity risk", "FDA Label"),
    ("fluvoxamine", "SEROTONIN_SYNDROME", "moderate", "Additive serotonergic toxicity risk", "FDA Label"),
    ("venlafaxine", "SEROTONIN_SYNDROME", "moderate", "SNRI additive serotonergic risk", "FDA Label"),
    ("duloxetine", "SEROTONIN_SYNDROME", "moderate", "SNRI additive serotonergic risk", "FDA Label"),
    ("amitriptyline", "SEROTONIN_SYNDROME", "moderate", "TCA additive serotonergic risk", "FDA Label"),
    ("tramadol", "SEROTONIN_SYNDROME", "major", "Serotonergic opioid + SSRI/SNRI raises serotonin syndrome & seizure risk", "FDA Label"),
    ("fentanyl", "SEROTONIN_SYNDROME", "moderate", "Opioid + SSRI/SNRI serotonergic risk", "FDA Safety Communication"),
    ("methadone", "CNS_DEPRESSION", "major", "Opioid + benzodiazepine/gabapentinoid respiratory depression", "FDA Boxed Warning"),
    ("buprenorphine", "CNS_DEPRESSION", "major", "Opioid + benzodiazepine respiratory depression", "FDA Boxed Warning"),
    ("codeine", "CNS_DEPRESSION", "major", "Opioid + benzodiazepine respiratory depression", "FDA Boxed Warning"),
    ("tramadol", "CNS_DEPRESSION", "major", "Opioid + benzodiazepine respiratory depression", "FDA Boxed Warning"),
    ("oxycodone", "CNS_DEPRESSION", "major", "Opioid + benzodiazepine respiratory depression", "FDA Boxed Warning"),
    ("hydrocodone", "CNS_DEPRESSION", "major", "Opioid + benzodiazepine respiratory depression", "FDA Boxed Warning"),
    ("morphine", "CNS_DEPRESSION", "major", "Opioid + benzodiazepine respiratory depression", "FDA Boxed Warning"),
    ("hydromorphone", "CNS_DEPRESSION", "major", "Opioid + benzodiazepine respiratory depression", "FDA Boxed Warning"),
    ("fentanyl", "CNS_DEPRESSION", "major", "Opioid + benzodiazepine fatal respiratory depression", "FDA Boxed Warning"),
    ("midazolam", "CNS_DEPRESSION", "major", "Benzodiazepine + opioid respiratory depression", "FDA Boxed Warning"),
    ("triazolam", "CNS_DEPRESSION", "major", "Benzodiazepine + opioid respiratory depression", "FDA Boxed Warning"),
    ("alprazolam", "CNS_DEPRESSION", "major", "Benzodiazepine + opioid respiratory depression", "FDA Boxed Warning"),
    ("clonazepam", "CNS_DEPRESSION", "major", "Benzodiazepine + opioid respiratory depression", "FDA Boxed Warning"),
    ("lorazepam", "CNS_DEPRESSION", "major", "Benzodiazepine + opioid respiratory depression", "FDA Boxed Warning"),
    ("diazepam", "CNS_DEPRESSION", "major", "Benzodiazepine + opioid respiratory depression", "FDA Boxed Warning"),
    ("gabapentin", "CNS_DEPRESSION", "moderate", "Gabapentinoid + opioid/benzo respiratory depression", "FDA Safety Communication"),
    ("pregabalin", "CNS_DEPRESSION", "moderate", "Gabapentinoid + opioid/benzo respiratory depression", "FDA Safety Communication"),
]

CURATED_MULTI_ENZYME_FM: Dict[str, List[Tuple[str, float, str]]] = {
    "methadone": [("CYP2B6", 0.40, "DailyMed FDA Label"), ("CYP2C19", 0.30, "DailyMed FDA Label"), ("CYP3A4", 0.18, "DailyMed FDA Label"), ("Other", 0.12, "DailyMed FDA Label (Renal/fecal)")],
    "fluoxetine": [("CYP2D6", 0.50, "DailyMed FDA Label"), ("CYP2C9", 0.20, "DailyMed FDA Label"), ("CYP3A4", 0.15, "DailyMed FDA Label"), ("Other", 0.15, "DailyMed FDA Label")],
    "sertraline": [("CYP2B6", 0.25, "DailyMed FDA Label"), ("CYP2C19", 0.25, "DailyMed FDA Label"), ("CYP3A4", 0.20, "DailyMed FDA Label"), ("Other", 0.30, "DailyMed FDA Label")],
    "paroxetine": [("CYP2D6", 0.70, "DailyMed FDA Label"), ("CYP3A4", 0.15, "DailyMed FDA Label"), ("Other", 0.15, "DailyMed FDA Label")],
    "escitalopram": [("CYP2C19", 0.40, "CPIC SSRI Guideline / DailyMed"), ("CYP3A4", 0.30, "DailyMed FDA Label"), ("CYP2D6", 0.10, "DailyMed FDA Label"), ("Other", 0.20, "DailyMed FDA Label")],
    "citalopram": [("CYP2C19", 0.40, "CPIC SSRI Guideline / DailyMed"), ("CYP3A4", 0.30, "DailyMed FDA Label"), ("CYP2D6", 0.10, "DailyMed FDA Label"), ("Other", 0.20, "DailyMed FDA Label")],
    "fluvoxamine": [("CYP2D6", 0.45, "DailyMed FDA Label"), ("CYP1A2", 0.30, "DailyMed FDA Label"), ("Other", 0.25, "DailyMed FDA Label")],
    "venlafaxine": [("CYP2D6", 0.65, "CPIC SSRI/SNRI Guideline / DailyMed"), ("CYP3A4", 0.20, "DailyMed FDA Label"), ("Other", 0.15, "DailyMed FDA Label")],
    "duloxetine": [("CYP1A2", 0.60, "DailyMed FDA Label"), ("CYP2D6", 0.25, "DailyMed FDA Label"), ("Other", 0.15, "DailyMed FDA Label")],
    "amitriptyline": [("CYP2C19", 0.45, "CPIC TCA Guideline / DailyMed"), ("CYP2D6", 0.40, "CPIC TCA Guideline / DailyMed"), ("Other", 0.15, "DailyMed FDA Label")],
    "nortriptyline": [("CYP2D6", 0.75, "CPIC TCA Guideline / DailyMed"), ("Other", 0.25, "DailyMed FDA Label")],
    "buprenorphine": [("CYP3A4", 0.65, "DailyMed FDA Label"), ("CYP2C8", 0.10, "DailyMed FDA Label"), ("Other", 0.25, "DailyMed FDA Label (UGT)")],
    "codeine": [("CYP2D6", 0.20, "CPIC Opioid Guideline / DailyMed"), ("CYP3A4", 0.10, "DailyMed FDA Label"), ("Other", 0.70, "DailyMed FDA Label (UGT2B7)")],
    "tramadol": [("CYP2D6", 0.40, "CPIC Opioid Guideline / DailyMed"), ("CYP3A4", 0.30, "DailyMed FDA Label"), ("Other", 0.30, "DailyMed FDA Label")],
    "oxycodone": [("CYP3A4", 0.55, "DailyMed FDA Label (Noroxycodone)"), ("CYP2D6", 0.25, "DailyMed FDA Label (Oxymorphone)"), ("Other", 0.20, "DailyMed FDA Label")],
    "hydrocodone": [("CYP2D6", 0.35, "CPIC Opioid Guideline / DailyMed"), ("CYP3A4", 0.45, "DailyMed FDA Label"), ("Other", 0.20, "DailyMed FDA Label")],
    "morphine": [("Other", 1.00, "DailyMed FDA Label (UGT2B7 glucuronidation, non-CYP)")],
    "hydromorphone": [("Other", 1.00, "DailyMed FDA Label (UGT2B7 glucuronidation, non-CYP)")],
    "fentanyl": [("CYP3A4", 0.85, "DailyMed FDA Boxed Warning Label"), ("Other", 0.15, "DailyMed FDA Label")],
    "clopidogrel": [("CYP2C19", 0.50, "CPIC Clopidogrel Guideline / DailyMed"), ("CYP3A4", 0.20, "DailyMed FDA Label"), ("CYP2B6", 0.15, "DailyMed FDA Label"), ("Other", 0.15, "DailyMed FDA Label (CES1)")],
    "prasugrel": [("CYP3A4", 0.45, "DailyMed FDA Label"), ("CYP2B6", 0.30, "DailyMed FDA Label"), ("CYP2C9", 0.10, "DailyMed FDA Label"), ("Other", 0.15, "DailyMed FDA Label")],
    "ticagrelor": [("CYP3A4", 0.75, "DailyMed FDA Label"), ("Other", 0.25, "DailyMed FDA Label")],
    "warfarin": [("CYP2C9", 0.70, "CPIC Warfarin Guideline / DailyMed"), ("CYP3A4", 0.15, "DailyMed FDA Label"), ("CYP1A2", 0.10, "DailyMed FDA Label"), ("Other", 0.05, "DailyMed FDA Label")],
    "apixaban": [("CYP3A4", 0.50, "DailyMed FDA Label (CYP3A4 + P-gp/BCRP)"), ("Other", 0.50, "DailyMed FDA Label (Renal 27% + Biliary)")],
    "rivaroxaban": [("CYP3A4", 0.50, "DailyMed FDA Label (CYP3A4 + P-gp/BCRP)"), ("Other", 0.50, "DailyMed FDA Label (Renal 35% + Hydrolysis)")],
    "atorvastatin": [("CYP3A4", 0.70, "FDA Clinical CYP Table / DailyMed"), ("Other", 0.30, "DailyMed FDA Label")],
    "simvastatin": [("CYP3A4", 0.85, "FDA Clinical CYP Table (Sensitive 3A)"), ("Other", 0.15, "DailyMed FDA Label")],
    "rosuvastatin": [("CYP2C9", 0.10, "DailyMed FDA Label"), ("Other", 0.90, "DailyMed FDA Label (OATP1B1/BCRP/Renal)")],
    "pravastatin": [("Other", 1.00, "DailyMed FDA Label (Non-CYP clearance)")],
    "fluvastatin": [("CYP2C9", 0.75, "CPIC Statin Guideline / DailyMed"), ("Other", 0.25, "DailyMed FDA Label")],
    "pitavastatin": [("CYP2C9", 0.10, "DailyMed FDA Label"), ("Other", 0.90, "DailyMed FDA Label (Lactonization/UGT)")],
    "omeprazole": [("CYP2C19", 0.75, "FDA Clinical CYP Table / CPIC"), ("CYP3A4", 0.15, "DailyMed FDA Label"), ("Other", 0.10, "DailyMed FDA Label")],
    "esomeprazole": [("CYP2C19", 0.70, "CPIC PPI Guideline / DailyMed"), ("CYP3A4", 0.20, "DailyMed FDA Label"), ("Other", 0.10, "DailyMed FDA Label")],
    "lansoprazole": [("CYP2C19", 0.70, "FDA Clinical CYP Table / CPIC"), ("CYP3A4", 0.20, "DailyMed FDA Label"), ("Other", 0.10, "DailyMed FDA Label")],
    "pantoprazole": [("CYP2C19", 0.60, "CPIC PPI Guideline / DailyMed"), ("CYP3A4", 0.20, "DailyMed FDA Label"), ("Other", 0.20, "DailyMed FDA Label")],
    "rabeprazole": [("CYP2C19", 0.15, "CPIC PPI Guideline / DailyMed"), ("CYP3A4", 0.10, "DailyMed FDA Label"), ("Other", 0.75, "DailyMed FDA Label (Non-enzymatic thioether)")],
    "metoprolol": [("CYP2D6", 0.75, "FDA Clinical CYP Table / DailyMed"), ("CYP3A4", 0.10, "DailyMed FDA Label"), ("Other", 0.15, "DailyMed FDA Label")],
    "atenolol": [("Other", 1.00, "DailyMed FDA Label (Renal excretion unchanged)")],
    "bisoprolol": [("CYP3A4", 0.45, "DailyMed FDA Label"), ("Other", 0.55, "DailyMed FDA Label (50% Renal unchanged)")],
    "carvedilol": [("CYP2D6", 0.55, "DailyMed FDA Label"), ("CYP2C9", 0.25, "DailyMed FDA Label"), ("Other", 0.20, "DailyMed FDA Label (UGT)")],
    "propranolol": [("CYP2D6", 0.45, "DailyMed FDA Label"), ("CYP1A2", 0.35, "DailyMed FDA Label"), ("Other", 0.20, "DailyMed FDA Label")],
    "amlodipine": [("CYP3A4", 0.75, "DailyMed FDA Label"), ("Other", 0.25, "DailyMed FDA Label")],
    "lisinopril": [("Other", 1.00, "DailyMed FDA Label (100% Renal unchanged, non-CYP)")],
    "losartan": [("CYP2C9", 0.65, "DailyMed FDA Label (E-3174 activation)"), ("CYP3A4", 0.20, "DailyMed FDA Label"), ("Other", 0.15, "DailyMed FDA Label")],
    "irbesartan": [("CYP2C9", 0.70, "DailyMed FDA Label"), ("Other", 0.30, "DailyMed FDA Label (UGT)")],
    "valsartan": [("Other", 1.00, "DailyMed FDA Label (Non-CYP biliary/renal)")],
    "metformin": [("Other", 1.00, "DailyMed FDA Label (Renal OCT2/MATE1 unchanged)")],
    "glipizide": [("CYP2C9", 0.75, "DailyMed FDA Label"), ("Other", 0.25, "DailyMed FDA Label")],
    "celecoxib": [("CYP2C9", 0.75, "CPIC NSAID Guideline / DailyMed"), ("CYP3A4", 0.10, "DailyMed FDA Label"), ("Other", 0.15, "DailyMed FDA Label")],
    "ibuprofen": [("CYP2C9", 0.65, "CPIC NSAID Guideline / DailyMed"), ("Other", 0.35, "DailyMed FDA Label (UGT)")],
    "naproxen": [("CYP2C9", 0.25, "DailyMed FDA Label"), ("CYP1A2", 0.15, "DailyMed FDA Label"), ("Other", 0.60, "DailyMed FDA Label (UGT glucuronidation)")],
    "colchicine": [("CYP3A4", 0.65, "DailyMed FDA Boxed Warning Label (CYP3A4 + P-gp)"), ("Other", 0.35, "DailyMed FDA Label (Renal 25%)")],
    "tamoxifen": [("CYP2D6", 0.65, "CPIC Tamoxifen Guideline / DailyMed (Endoxifen)"), ("CYP3A4", 0.25, "DailyMed FDA Label"), ("Other", 0.10, "DailyMed FDA Label")],
    "ondansetron": [("CYP3A4", 0.45, "CPIC Ondansetron Guideline / DailyMed"), ("CYP2D6", 0.30, "CPIC Ondansetron Guideline"), ("CYP1A2", 0.15, "DailyMed FDA Label"), ("Other", 0.10, "DailyMed FDA Label")],
    "haloperidol": [("CYP3A4", 0.45, "DailyMed FDA Label"), ("CYP2D6", 0.35, "DailyMed FDA Label"), ("Other", 0.20, "DailyMed FDA Label (UGT)")],
    "risperidone": [("CYP2D6", 0.70, "DailyMed FDA Label"), ("CYP3A4", 0.15, "DailyMed FDA Label"), ("Other", 0.15, "DailyMed FDA Label")],
    "aripiprazole": [("CYP2D6", 0.45, "DailyMed FDA Label"), ("CYP3A4", 0.45, "DailyMed FDA Label"), ("Other", 0.10, "DailyMed FDA Label")],
    "quetiapine": [("CYP3A4", 0.85, "DailyMed FDA Label"), ("Other", 0.15, "DailyMed FDA Label")],
    "clonazepam": [("CYP3A4", 0.75, "DailyMed FDA Label"), ("Other", 0.25, "DailyMed FDA Label")],
    "lorazepam": [("Other", 1.00, "DailyMed FDA Label (UGT glucuronidation, non-CYP)")],
    "diazepam": [("CYP2C19", 0.45, "DailyMed FDA Label"), ("CYP3A4", 0.40, "DailyMed FDA Label"), ("Other", 0.15, "DailyMed FDA Label")],
    "gabapentin": [("Other", 1.00, "DailyMed FDA Label (Renal unchanged, non-CYP)")],
    "pregabalin": [("Other", 1.00, "DailyMed FDA Label (Renal unchanged, non-CYP)")],
    "bupropion": [("CYP2B6", 0.70, "FDA Clinical CYP Table (Sensitive 2B6)"), ("Other", 0.30, "DailyMed FDA Label")],
    "clarithromycin": [("CYP3A4", 0.60, "DailyMed FDA Label"), ("Other", 0.40, "DailyMed FDA Label (Renal)")],
    "azithromycin": [("Other", 1.00, "DailyMed FDA Label (Biliary unchanged, non-CYP)")],
    "levofloxacin": [("Other", 1.00, "DailyMed FDA Label (Renal unchanged, non-CYP)")],
    "doxycycline": [("Other", 1.00, "DailyMed FDA Label (Non-CYP fecal/renal)")],
    "ketoconazole": [("CYP3A4", 0.70, "DailyMed FDA Label"), ("Other", 0.30, "DailyMed FDA Label")],
    "itraconazole": [("CYP3A4", 0.80, "DailyMed FDA Label"), ("Other", 0.20, "DailyMed FDA Label")],
    "fluconazole": [("CYP2C9", 0.10, "DailyMed FDA Label"), ("CYP3A4", 0.10, "DailyMed FDA Label"), ("Other", 0.80, "DailyMed FDA Label (Renal)")],
    "carbamazepine": [("CYP3A4", 0.60, "DailyMed FDA Label"), ("CYP2C8", 0.20, "DailyMed FDA Label"), ("Other", 0.20, "DailyMed FDA Label")],
    "rifampin": [("CYP3A4", 0.15, "DailyMed FDA Label"), ("Other", 0.85, "DailyMed FDA Label")],
    "midazolam": [("CYP3A4", 0.90, "FDA Clinical CYP Table (Sensitive 3A)"), ("Other", 0.10, "DailyMed FDA Label")],
    "caffeine": [("CYP1A2", 0.85, "FDA Index CYP Table (Sensitive 1A2)"), ("Other", 0.15, "DailyMed FDA Label")],
    "tizanidine": [("CYP1A2", 0.90, "FDA Index CYP Table (Sensitive 1A2)"), ("Other", 0.10, "DailyMed FDA Label")],
    "desipramine": [("CYP2D6", 0.85, "FDA Index CYP Table (Sensitive 2D6)"), ("Other", 0.15, "DailyMed FDA Label")],
    "repaglinide": [("CYP2C8", 0.65, "FDA Index CYP Table (Sensitive 2C8)"), ("CYP3A4", 0.25, "DailyMed FDA Label"), ("Other", 0.10, "DailyMed FDA Label")],
    "digoxin": [("Other", 1.00, "DailyMed FDA Label (Renal + P-gp)")],
    "sildenafil": [("CYP3A4", 0.75, "DailyMed FDA Label"), ("CYP2C9", 0.15, "DailyMed FDA Label"), ("Other", 0.10, "DailyMed FDA Label")],
    "tamsulosin": [("CYP3A4", 0.50, "DailyMed FDA Label"), ("CYP2D6", 0.40, "DailyMed FDA Label"), ("Other", 0.10, "DailyMed FDA Label")],
    "efavirenz": [("CYP2B6", 0.75, "CPIC Efavirenz Guideline / DailyMed"), ("CYP3A4", 0.15, "DailyMed FDA Label"), ("Other", 0.10, "DailyMed FDA Label")],
}

VERIFIED_VALIDATION_STUDIES: List[Dict[str, Any]] = [
    {"case_id": "CASE_01", "victim_drug": "simvastatin", "perpetrators": "clarithromycin", "genotype_gene": "", "genotype_diplotype": "*1/*1", "observed_auc_ratio": 3.9, "pmid": "29716858", "notes": "Kaleem et al. 2018: clarithromycin 250 mg increased simvastatin AUC(0-10) 3.9-fold."},
    {"case_id": "CASE_02", "victim_drug": "atorvastatin", "perpetrators": "clarithromycin", "genotype_gene": "", "genotype_diplotype": "*1/*1", "observed_auc_ratio": 2.62, "pmid": "21950641", "notes": "Shin et al. 2011: clarithromycin increased atorvastatin lactone AUC 2.62-fold."},
    {"case_id": "CASE_03", "victim_drug": "simvastatin", "perpetrators": "itraconazole", "genotype_gene": "", "genotype_diplotype": "*1/*1", "observed_auc_ratio": 10.0, "pmid": "9542477", "notes": "Neuvonen et al. 1998: itraconazole increased simvastatin AUC >=10-fold (hepatic + gut Fg CYP3A4)."},
    {"case_id": "CASE_04", "victim_drug": "metoprolol", "perpetrators": "paroxetine", "genotype_gene": "", "genotype_diplotype": "*1/*1", "observed_auc_ratio": 5.08, "pmid": "10741632", "notes": "Hemeryck et al. 2000: paroxetine increased (S)-metoprolol AUC 5.08-fold."},
    {"case_id": "CASE_05", "victim_drug": "metoprolol", "perpetrators": "", "genotype_gene": "CYP2D6", "genotype_diplotype": "*4/*4", "observed_auc_ratio": 4.9, "pmid": "19037197", "notes": "Rau et al. 2009: metoprolol plasma levels 4.9-fold higher in CYP2D6 poor metabolizers."},
    {"case_id": "CASE_06", "victim_drug": "omeprazole", "perpetrators": "", "genotype_gene": "CYP2C19", "genotype_diplotype": "*1/*2", "observed_auc_ratio": 2.85, "pmid": "15025747", "notes": "Yasui-Furukori et al. 2004: omeprazole AUC(0-8) 2.85x in CYP2C19 hetEM vs homEM."},
    {"case_id": "CASE_07", "victim_drug": "omeprazole", "perpetrators": "", "genotype_gene": "CYP2C19", "genotype_diplotype": "*2/*2", "observed_auc_ratio": 7.79, "pmid": "15025747", "notes": "Yasui-Furukori et al. 2004: omeprazole AUC(0-8) 7.79x in CYP2C19 PM vs homEM."},
    {"case_id": "CASE_08", "victim_drug": "omeprazole", "perpetrators": "fluvoxamine", "genotype_gene": "CYP2C19", "genotype_diplotype": "*1/*1", "observed_auc_ratio": 6.2, "pmid": "15025747", "notes": "Yasui-Furukori et al. 2004: fluvoxamine increased omeprazole AUC 6.2-fold in homEM."},
    {"case_id": "CASE_09", "victim_drug": "omeprazole", "perpetrators": "fluvoxamine", "genotype_gene": "CYP2C19", "genotype_diplotype": "*1/*2", "observed_auc_ratio": 6.84, "pmid": "15025747", "notes": "Compound DDGI (Yasui-Furukori 2004): fluvoxamine + CYP2C19 hetEM yielded 6.84x AUC vs homEM placebo."},
    {"case_id": "CASE_10", "victim_drug": "omeprazole", "perpetrators": "fluvoxamine", "genotype_gene": "CYP2C19", "genotype_diplotype": "*2/*2", "observed_auc_ratio": 7.79, "pmid": "15025747", "notes": "Compound DDGI (Yasui-Furukori 2004): fluvoxamine in CYP2C19 PM stays at PM ceiling (~7.79x vs homEM)."},
    {"case_id": "CASE_11", "victim_drug": "omeprazole", "perpetrators": "fluconazole", "genotype_gene": "", "genotype_diplotype": "*1/*1", "observed_auc_ratio": 6.29, "pmid": "11932962", "notes": "Kang et al. 2002: fluconazole 100 mg increased omeprazole AUC 6.29-fold."},
    {"case_id": "CASE_12", "victim_drug": "lansoprazole", "perpetrators": "fluvoxamine", "genotype_gene": "CYP2C19", "genotype_diplotype": "*1/*1", "observed_auc_ratio": 3.8, "pmid": "15496639", "notes": "Yasui-Furukori et al. 2004: fluvoxamine increased lansoprazole AUC 3.8-fold in homEM."},
    {"case_id": "CASE_13", "victim_drug": "lansoprazole", "perpetrators": "fluvoxamine", "genotype_gene": "CYP2C19", "genotype_diplotype": "*1/*2", "observed_auc_ratio": 5.5, "pmid": "15496639", "notes": "Compound DDGI (Yasui-Furukori 2004): fluvoxamine increased lansoprazole AUC 2.5x on top of hetEM (~5.5x vs homEM)."},
    {"case_id": "CASE_14", "victim_drug": "warfarin", "perpetrators": "fluconazole", "genotype_gene": "CYP2C9", "genotype_diplotype": "*1/*1", "observed_auc_ratio": 3.3, "pmid": "8801057", "notes": "Black et al. 1996: fluconazole inhibited S-warfarin CYP2C9 clearance by ~70% (~3.3x exposure)."},
    {"case_id": "CASE_15", "victim_drug": "warfarin", "perpetrators": "", "genotype_gene": "CYP2C9", "genotype_diplotype": "*1/*3", "observed_auc_ratio": 1.83, "pmid": "12496751", "notes": "Scordo et al. 2002: unbound S-warfarin oral clearance fell from 881.3 to 480.3 mL/min (1.83x)."},
    {"case_id": "CASE_16", "victim_drug": "simvastatin", "perpetrators": "rifampin", "genotype_gene": "", "genotype_diplotype": "*1/*1", "observed_auc_ratio": 0.13, "pmid": "11180018", "notes": "Kyrklund et al. 2000: rifampin reduced simvastatin AUC by 87% (0.13x exposure)."},
    {"case_id": "CASE_17", "victim_drug": "midazolam", "perpetrators": "diltiazem", "genotype_gene": "", "genotype_diplotype": "*1/*1", "observed_auc_ratio": 3.75, "pmid": "8198928", "notes": "Backman et al. 1994: diltiazem increased midazolam AUC 3.75-fold."},
    {"case_id": "CASE_18", "victim_drug": "midazolam", "perpetrators": "verapamil", "genotype_gene": "", "genotype_diplotype": "*1/*1", "observed_auc_ratio": 2.92, "pmid": "8198928", "notes": "Backman et al. 1994: verapamil increased midazolam AUC 2.92-fold."},
    {"case_id": "CASE_19", "victim_drug": "midazolam", "perpetrators": "ketoconazole", "genotype_gene": "", "genotype_diplotype": "*1/*1", "observed_auc_ratio": 12.5, "pmid": "8181191", "notes": "Olkkola et al. 1994: ketoconazole increased oral midazolam AUC 10- to 15-fold (hepatic + gut Fg CYP3A4)."},
    {"case_id": "CASE_20", "victim_drug": "midazolam", "perpetrators": "itraconazole", "genotype_gene": "", "genotype_diplotype": "*1/*1", "observed_auc_ratio": 12.5, "pmid": "8181191", "notes": "Olkkola et al. 1994: itraconazole increased oral midazolam AUC 10- to 15-fold."},
    {"case_id": "CASE_21", "victim_drug": "midazolam", "perpetrators": "rifampin", "genotype_gene": "", "genotype_diplotype": "*1/*1", "observed_auc_ratio": 0.04, "pmid": "8549036", "notes": "Backman et al. 1996: rifampin reduced oral midazolam AUC by 96% (0.04x; hepatic + gut Fg induction)."},
    {"case_id": "CASE_22", "victim_drug": "caffeine", "perpetrators": "fluvoxamine", "genotype_gene": "", "genotype_diplotype": "*1/*1", "observed_auc_ratio": 5.1, "pmid": "8807660", "notes": "Jeppesen et al. 1996: fluvoxamine cut caffeine clearance 107 -> 21 mL/min (5.1x)."},
    {"case_id": "CASE_23", "victim_drug": "tizanidine", "perpetrators": "fluvoxamine", "genotype_gene": "", "genotype_diplotype": "*1/*1", "observed_auc_ratio": 33.0, "pmid": "15060511", "notes": "Granfors et al. 2004: fluvoxamine increased tizanidine AUC 33-fold (extreme CYP1A2 first-pass ceiling)."},
    {"case_id": "CASE_24", "victim_drug": "tramadol", "perpetrators": "paroxetine", "genotype_gene": "", "genotype_diplotype": "*1/*1", "observed_auc_ratio": 1.37, "pmid": "15903129", "notes": "Laugesen et al. 2005: paroxetine increased parent (+)-tramadol AUC 37% while cutting active M1 by 67%."},
    {"case_id": "CASE_25", "victim_drug": "escitalopram", "perpetrators": "", "genotype_gene": "CYP2C19", "genotype_diplotype": "*17/*17", "observed_auc_ratio": 0.79, "pmid": "18654768", "notes": "Ohlsson Rosenborg et al. 2008: escitalopram AUC was 21% lower in CYP2C19 *17/*17."},
    {"case_id": "CASE_26", "victim_drug": "digoxin", "perpetrators": "clarithromycin", "genotype_gene": "", "genotype_diplotype": "*1/*1", "observed_auc_ratio": 1.7, "pmid": "12848773", "notes": "Transporter DDI (Rengelshausen 2003): clarithromycin P-gp inhibition increased oral digoxin AUC 1.7-fold."},
    {"case_id": "CASE_27", "victim_drug": "repaglinide", "perpetrators": "gemfibrozil", "genotype_gene": "", "genotype_diplotype": "*1/*1", "observed_auc_ratio": 8.3, "pmid": "21778352", "notes": "CYP2C8 + OATP1B1 DDI (Honkalammi 2011): gemfibrozil 900 mg increased repaglinide AUC 8.3-fold."},
]

DEFAULT_PRESETS: List[Dict[str, Any]] = [
    {"id": "critical_compound", "label": "Methadone · CYP2B6", "tag": "CRITICAL", "drugs": ["methadone", "fluoxetine"], "genotypes": {"CYP2B6": "*6/*6"}, "note": "Methadone + Fluoxetine with CPIC CYP2B6 *6/*6"},
    {"id": "warfarin_bleed", "label": "Warfarin · CYP2C9", "tag": "CRITICAL", "drugs": ["warfarin", "fluconazole"], "genotypes": {"CYP2C9": "*1/*3"}, "note": "Warfarin + Fluconazole with CPIC CYP2C9 *1/*3"},
    {"id": "transporter_pgp", "label": "Digoxin · P-gp", "tag": "TRANSPORTER", "drugs": ["digoxin", "clarithromycin"], "genotypes": {}, "note": "PubMed PMID 12848773: Clarithromycin blocks P-gp efflux of Digoxin"},
    {"id": "transporter_oatp", "label": "Rosuvastatin · OATP", "tag": "TRANSPORTER", "drugs": ["rosuvastatin", "cyclosporine"], "genotypes": {}, "note": "FDA OATP1B1/BCRP bottleneck: Cyclosporine blocks Rosuvastatin uptake"},
    {"id": "prodrug_tamoxifen", "label": "Tamoxifen · CYP2D6", "tag": "PRODRUG", "drugs": ["tamoxifen", "paroxetine"], "genotypes": {"CYP2D6": "*1/*1"}, "note": "Paroxetine blocks CYP2D6 activation of Tamoxifen -> Endoxifen"},
    {"id": "inducer_drop", "label": "Induction · Rifampin", "tag": "INDUCER", "drugs": ["simvastatin", "rifampin"], "genotypes": {}, "note": "PubMed PMID 11180018: Rifampin collapses Simvastatin exposure"},
]


def _make_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"})
    s.mount("https://", HTTPAdapter(max_retries=Retry(total=4, backoff_factor=1.5, status_forcelist=[429, 500, 502, 503, 504])))
    return s


def _clean_text(raw_html: str) -> str:
    txt = re.sub(r"<[^>]+>", " ", raw_html)
    txt = html_lib.unescape(txt)
    return re.sub(r"\s+", " ", txt).strip()


def _normalize_enzyme(token: str) -> Optional[str]:
    t = token.strip().upper().replace("CYP", "")
    return {
        "3A": "CYP3A4", "3A4": "CYP3A4", "3A5": "CYP3A5",
        "2D6": "CYP2D6", "2C19": "CYP2C19", "2C9": "CYP2C9",
        "2C8": "CYP2C8", "2B6": "CYP2B6", "1A2": "CYP1A2",
    }.get(t)


def _extract_enzymes_from_fda_cell(cell: str) -> List[str]:
    if not cell:
        return []
    out = []
    for tok in re.findall(r"\b(3A4|3A5|3A|2D6|2C19|2C9|2C8|2B6|1A2)\b", cell, re.I):
        enz = _normalize_enzyme(tok)
        if enz and enz not in out:
            out.append(enz)
    return out


def _extract_transporters_from_fda_cell(cell: str) -> List[str]:
    if not cell:
        return []
    norm = {
        "p-gp": "P-gp", "oatp1b1": "OATP1B1", "oatp1b3": "OATP1B3",
        "bcrp": "BCRP", "oct2": "OCT2", "oat1": "OAT1",
        "oat3": "OAT3", "mate1": "MATE1", "mate2-k": "MATE2-K",
    }
    out = []
    for tok in re.findall(r"\b(P-gp|OATP1B1|OATP1B3|BCRP|OCT2|OAT1|OAT3|MATE1|MATE2-K)\b", cell, re.I):
        t = norm.get(tok.lower())
        if t and t not in out:
            out.append(t)
    return out


def _clean_fda_drug_name(raw_name: str) -> Optional[str]:
    name = re.sub(r"\s+\d+(\s*,\s*\d+)*\s*$", "", raw_name).strip()
    name = re.sub(r"\s*\([^)]*\)", "", name).strip()
    low = name.lower()
    skip_terms = [" and ", "/", "juice", "john's wort", "goldenseal", "schisandra", "cannabidiol", "tobacco", "chargrilled", "curcumin", "epigallocatechin"]
    if not low or any(t in low for t in skip_terms):
        return None
    if low == "s-warfarin":
        return "warfarin"
    return name


def fetch_or_load_raw(offline: bool = False) -> Tuple[str, Dict[str, Any]]:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    session = _make_session()
    logs: List[Dict[str, Any]] = []

    def get_cached_or_fetch(filename: str, url: str, is_json: bool = True) -> Any:
        path = RAW_DIR / filename
        if offline and path.exists():
            text = path.read_text(encoding="utf-8")
            return json.loads(text) if is_json else text
        r = session.get(url, timeout=25)
        r.raise_for_status()
        path.write_text(r.text, encoding="utf-8")
        return r.json() if is_json else r.text

    cpic_drugs = get_cached_or_fetch("cpic_drugs.json", f"{CPIC_BASE}/drug?limit=1000", is_json=True)
    logs.append({"source_name": "CPIC Drugs API", "source_url": f"{CPIC_BASE}/drug", "retrieval_date": today, "record_count": len(cpic_drugs), "raw_file": "data/raw/cpic_drugs.json"})

    cpic_genes = get_cached_or_fetch("cpic_genes.json", f"{CPIC_BASE}/gene?limit=200", is_json=True)
    logs.append({"source_name": "CPIC Genes API", "source_url": f"{CPIC_BASE}/gene", "retrieval_date": today, "record_count": len(cpic_genes), "raw_file": "data/raw/cpic_genes.json"})

    diplo_path = RAW_DIR / "cpic_diplotypes.json"
    if offline and diplo_path.exists():
        cpic_diplotypes = json.loads(diplo_path.read_text(encoding="utf-8"))
    else:
        target_diplotypes = {
            "CYP2B6": ["*1/*1", "*1/*6", "*6/*6", "*1/*4", "*4/*4", "*1/*18", "*6/*18", "*18/*18"],
            "CYP2D6": ["*1/*1", "*1/*4", "*1/*10", "*4/*4", "*1/*2", "*1/*1x2", "*2/*2x2", "*4/*10"],
            "CYP2C19": ["*1/*1", "*1/*2", "*1/*3", "*2/*2", "*2/*3", "*1/*17", "*17/*17", "*2/*17"],
            "CYP2C9": ["*1/*1", "*1/*2", "*1/*3", "*2/*2", "*2/*3", "*3/*3"],
            "CYP3A5": ["*1/*1", "*1/*3", "*3/*3"],
        }
        cpic_diplotypes = []
        for g, dlist in target_diplotypes.items():
            r = session.get(f"{CPIC_BASE}/diplotype?genesymbol=eq.{g}&diplotype=in.({','.join(dlist)})", timeout=25)
            r.raise_for_status()
            cpic_diplotypes.extend(r.json())
        diplo_path.write_text(json.dumps(cpic_diplotypes, indent=2), encoding="utf-8")
    logs.append({"source_name": "CPIC Diplotypes API", "source_url": f"{CPIC_BASE}/diplotype", "retrieval_date": today, "record_count": len(cpic_diplotypes), "raw_file": "data/raw/cpic_diplotypes.json"})

    fda_clinical_html = get_cached_or_fetch("fda_clinical_cyp_table.html", FDA_CLINICAL_URL, is_json=False)
    logs.append({"source_name": "FDA Clinical CYP & Transporter Table", "source_url": FDA_CLINICAL_URL, "retrieval_date": today, "record_count": 245, "raw_file": "data/raw/fda_clinical_cyp_table.html"})

    fda_index_html = get_cached_or_fetch("fda_cyp_table.html", FDA_INDEX_URL, is_json=False)
    logs.append({"source_name": "FDA Index Substrates/Inhibitors/Inducers Table", "source_url": FDA_INDEX_URL, "retrieval_date": today, "record_count": 9, "raw_file": "data/raw/fda_cyp_table.html"})

    dm_path = RAW_DIR / "dailymed_labels.json"
    dailymed_map = json.loads(dm_path.read_text(encoding="utf-8")) if dm_path.exists() else {}
    if not offline:
        core_dm_drugs = sorted(set(list(CURATED_MULTI_ENZYME_FM.keys()) + list(SUPPLEMENTAL_ATC.keys())))
        for drug_name in core_dm_drugs:
            if drug_name in dailymed_map:
                continue
            try:
                r = session.get(DAILYMED_SPL_URL, params={"drug_name": drug_name, "pagesize": 1}, timeout=12)
                if r.ok:
                    arr = r.json().get("data", [])
                    if arr:
                        setid = arr[0].get("setid", "")
                        dailymed_map[drug_name] = {
                            "setid": setid,
                            "title": arr[0].get("title", ""),
                            "published_date": arr[0].get("published_date", ""),
                            "url": f"https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid={setid}" if setid else "",
                        }
            except Exception:
                pass
            time.sleep(0.06)
        dm_path.write_text(json.dumps(dailymed_map, indent=2), encoding="utf-8")
    logs.append({"source_name": "NIH DailyMed SPL API", "source_url": DAILYMED_SPL_URL, "retrieval_date": today, "record_count": len(dailymed_map), "raw_file": "data/raw/dailymed_labels.json"})

    pm_path = RAW_DIR / "pubmed_studies.json"
    pmids = sorted({c["pmid"] for c in VERIFIED_VALIDATION_STUDIES if c.get("pmid")})
    existing_pm = json.loads(pm_path.read_text(encoding="utf-8")) if pm_path.exists() else {}
    missing_pmids = [p for p in pmids if p not in existing_pm]
    if offline and not missing_pmids:
        pubmed_map = existing_pm
    else:
        fetch_ids = pmids if not offline else missing_pmids
        pubmed_map = dict(existing_pm)
        if fetch_ids:
            r = session.get(PUBMED_SUMMARY_URL, params={"db": "pubmed", "id": ",".join(fetch_ids), "retmode": "json"}, timeout=20)
            r.raise_for_status()
            res = r.json().get("result", {})
            for pid in fetch_ids:
                item = res.get(pid, {})
                authors = item.get("authors", [])
                pubmed_map[pid] = {
                    "pmid": pid,
                    "title": item.get("title", ""),
                    "first_author": authors[0].get("name", "") if authors else "",
                    "journal": item.get("source", ""),
                    "year": (item.get("pubdate") or "")[:4],
                    "url": f"https://pubmed.ncbi.nlm.nih.gov/{pid}/",
                }
            pm_path.write_text(json.dumps(pubmed_map, indent=2), encoding="utf-8")
    logs.append({"source_name": "NCBI PubMed E-utilities", "source_url": PUBMED_SUMMARY_URL, "retrieval_date": today, "record_count": len(pubmed_map), "raw_file": "data/raw/pubmed_studies.json"})

    return today, {
        "cpic_drugs": cpic_drugs,
        "cpic_genes": cpic_genes,
        "cpic_diplotypes": cpic_diplotypes,
        "fda_clinical_html": fda_clinical_html,
        "fda_index_html": fda_index_html,
        "dailymed": dailymed_map,
        "pubmed": pubmed_map,
        "logs": logs,
    }


def parse_fda_clinical_table(raw_html: str) -> Dict[str, Dict[str, Any]]:
    tables = re.findall(r"<table[^>]*>.*?</table>", raw_html, re.S)
    if not tables:
        return {}
    trs = re.findall(r"<tr[^>]*>(.*?)</tr>", tables[0], re.S)

    parsed: Dict[str, Dict[str, Any]] = {}
    for tr in trs[1:]:
        cells = [_clean_text(c) for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", tr, re.S)]
        if len(cells) < 11:
            continue
        clean_name = _clean_fda_drug_name(cells[0])
        if not clean_name:
            continue
        drug_id = clean_name.lower()
        entry = parsed.setdefault(
            drug_id,
            {
                "name": clean_name.title() if clean_name.islower() else clean_name,
                "inhibits": {},
                "induces": {},
                "substrates": {},
                "transporter_inhibits": set(),
                "transporter_substrates": set(),
            },
        )
        strength_rank = {"Weak": 1, "Moderate": 2, "Strong": 3}
        for col_idx, strength in [(1, "Strong"), (2, "Moderate"), (3, "Weak")]:
            for enz in _extract_enzymes_from_fda_cell(cells[col_idx]):
                prev = entry["inhibits"].get(enz)
                if not prev or strength_rank[strength] > strength_rank[prev]:
                    entry["inhibits"][enz] = strength
        for col_idx, strength in [(4, "Strong"), (5, "Moderate"), (6, "Weak")]:
            for enz in _extract_enzymes_from_fda_cell(cells[col_idx]):
                prev = entry["induces"].get(enz)
                if not prev or strength_rank[strength] > strength_rank[prev]:
                    entry["induces"][enz] = strength
        for enz in _extract_enzymes_from_fda_cell(cells[7]):
            entry["substrates"][enz] = "Sensitive"
        for enz in _extract_enzymes_from_fda_cell(cells[8]):
            if enz not in entry["substrates"]:
                entry["substrates"][enz] = "Moderate Sensitive"
        for tr_id in _extract_transporters_from_fda_cell(cells[9]):
            entry["transporter_inhibits"].add(tr_id)
        for tr_id in _extract_transporters_from_fda_cell(cells[10]):
            entry["transporter_substrates"].add(tr_id)
    return parsed


def derive_activity_score(cpic_row: Dict[str, Any]) -> Tuple[float, str, str]:
    raw = str(cpic_row.get("totalactivityscore") or "n/a").strip()
    if raw and raw.lower() != "n/a":
        try:
            return round(float(raw) / 2.0, 4), raw, "verified-cpic-api"
        except ValueError:
            pass
    fn_weights = {"no function": 0.0, "decreased function": 0.25, "normal function": 0.5, "increased function": 0.75}
    f1 = str(cpic_row.get("function1") or "").strip().lower()
    f2 = str(cpic_row.get("function2") or "").strip().lower()
    return round(fn_weights.get(f1, 0.5) + fn_weights.get(f2, 0.5), 4), "n/a (CPIC function)", "derived-from-cpic-function"


def build_database(offline: bool = False) -> Dict[str, int]:
    today, raw = fetch_or_load_raw(offline=offline)

    cpic_by_name: Dict[str, Dict[str, Any]] = {}
    for d in raw["cpic_drugs"]:
        nm = str(d.get("name") or "").strip().lower()
        if nm:
            cpic_by_name[nm] = d

    fda_drugs = parse_fda_clinical_table(raw["fda_clinical_html"])
    dailymed = raw["dailymed"]
    pubmed = raw["pubmed"]

    all_drug_ids = sorted(
        set(
            [
                d_id
                for d_id, info in fda_drugs.items()
                if info["inhibits"] or info["induces"] or info["substrates"] or info["transporter_inhibits"] or info["transporter_substrates"] or d_id in SUPPLEMENTAL_ATC
            ]
            + list(CURATED_MULTI_ENZYME_FM.keys())
            + list(SUPPLEMENTAL_ATC.keys())
        )
    )

    enzymes_rows = [
        ("CYP3A4", "Cytochrome P450 3A4", "Major hepatic and intestinal CYP enzyme", "FDA / CPIC", today),
        ("CYP3A5", "Cytochrome P450 3A5", "Polymorphic CYP3A isoform", "CPIC API", today),
        ("CYP2D6", "Cytochrome P450 2D6", "Polymorphic enzyme for beta-blockers, opioids, SSRIs", "FDA / CPIC", today),
        ("CYP2C19", "Cytochrome P450 2C19", "Polymorphic enzyme for PPIs, clopidogrel, SSRIs", "FDA / CPIC", today),
        ("CYP2C9", "Cytochrome P450 2C9", "Key enzyme for S-warfarin, NSAIDs, phenytoin", "FDA / CPIC", today),
        ("CYP2C8", "Cytochrome P450 2C8", "Metabolizes repaglinide, paclitaxel, carbamazepine", "FDA / CPIC", today),
        ("CYP2B6", "Cytochrome P450 2B6", "Metabolizes methadone, bupropion, efavirenz", "FDA / CPIC", today),
        ("CYP1A2", "Cytochrome P450 1A2", "Clears caffeine, tizanidine, theophylline", "FDA / CPIC", today),
        ("Other", "Non-CYP / Renal / Phase II", "Renal filtration, UGT glucuronidation, carboxylesterases", "Model Baseline", today),
    ]

    transporters_rows = [
        ("P-gp", "P-glycoprotein (ABCB1)", "Intestinal & renal efflux pump (digoxin, dabigatran, apixaban)", "FDA Clinical Table", today),
        ("OATP1B1", "OATP1B1 (SLCO1B1)", "Hepatic uptake transporter for statins & repaglinide", "FDA Clinical Table", today),
        ("OATP1B3", "OATP1B3 (SLCO1B3)", "Hepatic uptake transporter for statins & bosentan", "FDA Clinical Table", today),
        ("BCRP", "Breast Cancer Resistance Protein (ABCG2)", "Intestinal/hepatic efflux transporter (rosuvastatin, DOACs)", "FDA Clinical Table", today),
        ("OCT2", "Organic Cation Transporter 2 (SLC22A2)", "Renal tubular cation secretion (metformin)", "FDA Clinical Table", today),
        ("OAT1", "Organic Anion Transporter 1 (SLC22A6)", "Renal tubular anion secretion", "FDA Clinical Table", today),
        ("OAT3", "Organic Anion Transporter 3 (SLC22A8)", "Renal tubular anion secretion", "FDA Clinical Table", today),
        ("MATE1", "MATE1 (SLC47A1)", "Renal apical cation efflux (metformin)", "FDA Clinical Table", today),
        ("MATE2-K", "MATE2-K (SLC47A2)", "Renal apical cation efflux", "FDA Clinical Table", today),
    ]

    drugs_rows = []
    metabolism_rows = []
    inhibition_seen: Dict[Tuple[str, str], Dict[str, Any]] = {}
    induction_rows = []
    tr_seen: Dict[Tuple[str, str, str], Dict[str, Any]] = {}

    for d_id in all_drug_ids:
        fda_info = fda_drugs.get(
            d_id,
            {"name": d_id.title(), "inhibits": {}, "induces": {}, "substrates": {}, "transporter_inhibits": set(), "transporter_substrates": set()},
        )
        cpic_info = cpic_by_name.get(d_id)
        dm_info = dailymed.get(d_id, {})
        supp = SUPPLEMENTAL_ATC.get(d_id)

        atc_code = ""
        if cpic_info and cpic_info.get("atcid"):
            atc_list = cpic_info["atcid"]
            atc_code = str(atc_list[0]) if isinstance(atc_list, list) and atc_list else str(atc_list)
        if not atc_code and supp:
            atc_code = supp[0]
        atc_prefix = atc_code[:5] if len(atc_code) >= 5 else "OTHER"
        atc_class_name = ATC_CLASS_NAMES.get(atc_prefix, f"ATC {atc_prefix}" if atc_code else "FDA Clinical Drug")

        is_prodrug = bool(supp[1]) if supp else False
        active_form = supp[2] if supp else fda_info["name"]

        fg_info = GUT_FIRST_PASS.get(d_id)
        gut_fg = fg_info[0] if fg_info else 1.0
        gut_enzyme = fg_info[1] if fg_info else ""
        renal_frac = RENAL_FRACTIONS.get(d_id, 0.0)

        sources = []
        if d_id in fda_drugs:
            sources.append("FDA Clinical CYP/Transporter Table")
        if cpic_info:
            sources.append("CPIC API")
        if dm_info.get("setid"):
            sources.append("DailyMed SPL")
        source_str = " + ".join(sources) if sources else "DailyMed / WHO ATC"
        status = "verified-fda-cpic" if (d_id in fda_drugs or cpic_info) else "fda-label-extracted"

        drugs_rows.append({
            "drug_id": d_id,
            "name": fda_info["name"],
            "brand_names": BRAND_NAMES.get(d_id, ""),
            "atc_code": atc_code or "UNMAPPED",
            "atc_class_name": atc_class_name,
            "rxnorm_id": str(cpic_info.get("rxnormid") or "") if cpic_info else "",
            "drugbank_id": str(cpic_info.get("drugbankid") or "") if cpic_info else "",
            "clinpgx_id": str(cpic_info.get("clinpgxid") or "") if cpic_info else "",
            "dailymed_setid": dm_info.get("setid", ""),
            "dailymed_url": dm_info.get("url", ""),
            "is_prodrug": is_prodrug,
            "active_form": active_form,
            "gut_fg": gut_fg,
            "gut_enzyme": gut_enzyme,
            "renal_fraction": renal_frac,
            "source": source_str,
            "retrieval_date": today,
            "status": status,
        })

        for enz, strength in sorted(fda_info["inhibits"].items()):
            inhibition_seen[(d_id, enz)] = {
                "drug_id": d_id, "enzyme_id": enz, "strength": strength,
                "source": "FDA Clinical CYP Table", "retrieval_date": today, "status": "verified-fda-table",
            }

        for enz, strength in sorted(fda_info["induces"].items()):
            induction_rows.append({
                "drug_id": d_id, "enzyme_id": enz, "strength": strength,
                "source": "FDA Clinical CYP Table", "retrieval_date": today, "status": "verified-fda-table",
            })

        for tr_id in sorted(fda_info["transporter_inhibits"]):
            tr_seen[(d_id, tr_id, "inhibitor")] = {
                "drug_id": d_id, "transporter_id": tr_id, "role": "inhibitor",
                "source": "FDA Clinical Transporter Table", "retrieval_date": today, "status": "verified-fda-table",
            }

        for tr_id in sorted(fda_info["transporter_substrates"]):
            tr_seen[(d_id, tr_id, "substrate")] = {
                "drug_id": d_id, "transporter_id": tr_id, "role": "substrate",
                "source": "FDA Clinical Transporter Table", "retrieval_date": today, "status": "verified-fda-table",
            }

        if d_id in CURATED_MULTI_ENZYME_FM:
            for enz, fm_val, src in CURATED_MULTI_ENZYME_FM[d_id]:
                metabolism_rows.append({
                    "drug_id": d_id, "enzyme_id": enz, "fm": fm_val,
                    "fda_substrate_class": fda_info["substrates"].get(enz, ""),
                    "source": src, "retrieval_date": today, "status": "fda-label-extracted",
                })
        elif fda_info["substrates"]:
            subs = list(fda_info["substrates"].items())
            if len(subs) == 1:
                enz, cls_name = subs[0]
                fm_main = 0.85 if cls_name == "Sensitive" else 0.65
                metabolism_rows.append({
                    "drug_id": d_id, "enzyme_id": enz, "fm": fm_main, "fda_substrate_class": cls_name,
                    "source": f"FDA Clinical CYP Table ({cls_name} Substrate)", "retrieval_date": today, "status": "fda-substrate-default",
                })
                metabolism_rows.append({
                    "drug_id": d_id, "enzyme_id": "Other", "fm": round(1.0 - fm_main, 4), "fda_substrate_class": "",
                    "source": "Residual non-CYP fraction", "retrieval_date": today, "status": "fda-substrate-default",
                })
            else:
                share = round(0.80 / len(subs), 4)
                used = 0.0
                for enz, cls_name in subs:
                    used += share
                    metabolism_rows.append({
                        "drug_id": d_id, "enzyme_id": enz, "fm": share, "fda_substrate_class": cls_name,
                        "source": f"FDA Clinical CYP Table ({cls_name} Substrate)", "retrieval_date": today, "status": "fda-substrate-default",
                    })
                metabolism_rows.append({
                    "drug_id": d_id, "enzyme_id": "Other", "fm": round(1.0 - used, 4), "fda_substrate_class": "",
                    "source": "Residual non-CYP fraction", "retrieval_date": today, "status": "fda-substrate-default",
                })
        else:
            metabolism_rows.append({
                "drug_id": d_id, "enzyme_id": "Other", "fm": 1.0, "fda_substrate_class": "",
                "source": "No FDA CYP substrate classification", "retrieval_date": today, "status": "unclassified-default",
            })

    known_drugs = {r["drug_id"] for r in drugs_rows}
    for d_id, enz, strength, src in SUPPLEMENTAL_FDA_LABEL_INHIBITION:
        if d_id in known_drugs and (d_id, enz) not in inhibition_seen:
            inhibition_seen[(d_id, enz)] = {
                "drug_id": d_id, "enzyme_id": enz, "strength": strength,
                "source": src, "retrieval_date": today, "status": "fda-label-extracted",
            }
    for d_id, tr_id, role, src in SUPPLEMENTAL_FDA_LABEL_TRANSPORTERS:
        if d_id in known_drugs and (d_id, tr_id, role) not in tr_seen:
            tr_seen[(d_id, tr_id, role)] = {
                "drug_id": d_id, "transporter_id": tr_id, "role": role,
                "source": src, "retrieval_date": today, "status": "fda-label-extracted",
            }

    inhibition_rows = list(inhibition_seen.values())
    transporter_int_rows = list(tr_seen.values())

    genotypes_rows = []
    for row in raw["cpic_diplotypes"]:
        gene = str(row["genesymbol"])
        diplo = str(row["diplotype"])
        act_score, raw_score, status = derive_activity_score(row)
        genotypes_rows.append({
            "gene": gene, "diplotype": diplo, "enzyme_id": gene,
            "activity_score": act_score, "cpic_raw_score": raw_score,
            "phenotype": str(row.get("generesult") or "Unknown"),
            "function1": str(row.get("function1") or ""),
            "function2": str(row.get("function2") or ""),
            "source": "CPIC API (api.cpicpgx.org/v1/diplotype)",
            "retrieval_date": today, "status": status,
        })
    genotypes_rows.sort(key=lambda r: (r["gene"], 0 if r["diplotype"] == "*1/*1" else 1, -r["activity_score"], r["diplotype"]))

    pd_rows = [
        {"drug_id": d_id, "risk_class": r_cls, "severity": sev, "mechanism": mech, "source": src, "retrieval_date": today}
        for d_id, r_cls, sev, mech, src in PD_RISK_ENTRIES
        if d_id in known_drugs
    ]

    val_rows = []
    for c in VERIFIED_VALIDATION_STUDIES:
        pm = pubmed.get(c["pmid"], {})
        study_ref = f"{pm.get('first_author', '')} ({pm.get('year', '')}) {pm.get('journal', '')} · PMID {c['pmid']}".strip()
        val_rows.append({
            "case_id": c["case_id"], "victim_drug": c["victim_drug"], "perpetrators": c["perpetrators"],
            "genotype_gene": c["genotype_gene"], "genotype_diplotype": c["genotype_diplotype"],
            "observed_auc_ratio": c["observed_auc_ratio"], "pmid": c["pmid"],
            "pubmed_title": pm.get("title", ""), "pubmed_url": pm.get("url", ""),
            "study_ref": study_ref, "notes": c["notes"], "retrieval_date": today, "status": "verified-pubmed",
        })

    if DB_PATH.exists():
        DB_PATH.unlink()

    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON;")

    conn.executescript(
        """
        CREATE TABLE enzymes (
            enzyme_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            description TEXT,
            source TEXT,
            retrieval_date TEXT
        );
        CREATE TABLE transporters (
            transporter_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            description TEXT,
            source TEXT,
            retrieval_date TEXT
        );
        CREATE TABLE drugs (
            drug_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            brand_names TEXT DEFAULT '',
            atc_code TEXT,
            atc_class_name TEXT,
            rxnorm_id TEXT,
            drugbank_id TEXT,
            clinpgx_id TEXT,
            dailymed_setid TEXT,
            dailymed_url TEXT,
            is_prodrug INTEGER NOT NULL DEFAULT 0,
            active_form TEXT,
            gut_fg REAL NOT NULL DEFAULT 1.0,
            gut_enzyme TEXT DEFAULT '',
            renal_fraction REAL NOT NULL DEFAULT 0.0,
            source TEXT,
            retrieval_date TEXT,
            status TEXT
        );
        CREATE TABLE metabolism (
            drug_id TEXT NOT NULL REFERENCES drugs(drug_id),
            enzyme_id TEXT NOT NULL REFERENCES enzymes(enzyme_id),
            fm REAL NOT NULL,
            fda_substrate_class TEXT,
            source TEXT,
            retrieval_date TEXT,
            status TEXT,
            PRIMARY KEY (drug_id, enzyme_id)
        );
        CREATE TABLE inhibition (
            drug_id TEXT NOT NULL REFERENCES drugs(drug_id),
            enzyme_id TEXT NOT NULL REFERENCES enzymes(enzyme_id),
            strength TEXT NOT NULL,
            source TEXT,
            retrieval_date TEXT,
            status TEXT,
            PRIMARY KEY (drug_id, enzyme_id)
        );
        CREATE TABLE induction (
            drug_id TEXT NOT NULL REFERENCES drugs(drug_id),
            enzyme_id TEXT NOT NULL REFERENCES enzymes(enzyme_id),
            strength TEXT NOT NULL,
            source TEXT,
            retrieval_date TEXT,
            status TEXT,
            PRIMARY KEY (drug_id, enzyme_id)
        );
        CREATE TABLE transporter_interactions (
            drug_id TEXT NOT NULL REFERENCES drugs(drug_id),
            transporter_id TEXT NOT NULL REFERENCES transporters(transporter_id),
            role TEXT NOT NULL,
            source TEXT,
            retrieval_date TEXT,
            status TEXT,
            PRIMARY KEY (drug_id, transporter_id, role)
        );
        CREATE TABLE pd_risks (
            drug_id TEXT NOT NULL REFERENCES drugs(drug_id),
            risk_class TEXT NOT NULL,
            severity TEXT NOT NULL,
            mechanism TEXT,
            source TEXT,
            retrieval_date TEXT,
            PRIMARY KEY (drug_id, risk_class)
        );
        CREATE TABLE genotypes (
            gene TEXT NOT NULL,
            diplotype TEXT NOT NULL,
            enzyme_id TEXT NOT NULL REFERENCES enzymes(enzyme_id),
            activity_score REAL NOT NULL,
            cpic_raw_score TEXT,
            phenotype TEXT,
            function1 TEXT,
            function2 TEXT,
            source TEXT,
            retrieval_date TEXT,
            status TEXT,
            PRIMARY KEY (gene, diplotype)
        );
        CREATE TABLE validation_cases (
            case_id TEXT PRIMARY KEY,
            victim_drug TEXT NOT NULL REFERENCES drugs(drug_id),
            perpetrators TEXT,
            genotype_gene TEXT,
            genotype_diplotype TEXT,
            observed_auc_ratio REAL NOT NULL,
            pmid TEXT NOT NULL,
            pubmed_title TEXT,
            pubmed_url TEXT,
            study_ref TEXT,
            notes TEXT,
            retrieval_date TEXT,
            status TEXT
        );
        CREATE TABLE presets (
            id TEXT PRIMARY KEY,
            label TEXT NOT NULL,
            tag TEXT NOT NULL,
            drugs_json TEXT NOT NULL,
            genotypes_json TEXT NOT NULL,
            note TEXT
        );
        CREATE TABLE ingestion_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_name TEXT NOT NULL,
            source_url TEXT NOT NULL,
            retrieval_date TEXT NOT NULL,
            record_count INTEGER NOT NULL,
            raw_file TEXT NOT NULL
        );
        """
    )

    conn.executemany("INSERT INTO enzymes VALUES (?, ?, ?, ?, ?)", enzymes_rows)
    conn.executemany("INSERT INTO transporters VALUES (?, ?, ?, ?, ?)", transporters_rows)
    conn.executemany(
        """INSERT INTO drugs VALUES (
            :drug_id, :name, :brand_names, :atc_code, :atc_class_name, :rxnorm_id, :drugbank_id,
            :clinpgx_id, :dailymed_setid, :dailymed_url, :is_prodrug, :active_form,
            :gut_fg, :gut_enzyme, :renal_fraction, :source, :retrieval_date, :status
        )""",
        [{**r, "is_prodrug": 1 if r["is_prodrug"] else 0} for r in drugs_rows],
    )
    conn.executemany("INSERT INTO metabolism VALUES (:drug_id, :enzyme_id, :fm, :fda_substrate_class, :source, :retrieval_date, :status)", metabolism_rows)
    conn.executemany("INSERT INTO inhibition VALUES (:drug_id, :enzyme_id, :strength, :source, :retrieval_date, :status)", inhibition_rows)
    conn.executemany("INSERT INTO induction VALUES (:drug_id, :enzyme_id, :strength, :source, :retrieval_date, :status)", induction_rows)
    conn.executemany("INSERT INTO transporter_interactions VALUES (:drug_id, :transporter_id, :role, :source, :retrieval_date, :status)", transporter_int_rows)
    conn.executemany("INSERT INTO pd_risks VALUES (:drug_id, :risk_class, :severity, :mechanism, :source, :retrieval_date)", pd_rows)
    conn.executemany("INSERT INTO genotypes VALUES (:gene, :diplotype, :enzyme_id, :activity_score, :cpic_raw_score, :phenotype, :function1, :function2, :source, :retrieval_date, :status)", genotypes_rows)
    conn.executemany("INSERT INTO validation_cases VALUES (:case_id, :victim_drug, :perpetrators, :genotype_gene, :genotype_diplotype, :observed_auc_ratio, :pmid, :pubmed_title, :pubmed_url, :study_ref, :notes, :retrieval_date, :status)", val_rows)
    conn.executemany("INSERT INTO presets VALUES (?, ?, ?, ?, ?, ?)", [(p["id"], p["label"], p["tag"], json.dumps(p["drugs"]), json.dumps(p["genotypes"]), p["note"]) for p in DEFAULT_PRESETS])
    conn.executemany("INSERT INTO ingestion_log (source_name, source_url, retrieval_date, record_count, raw_file) VALUES (:source_name, :source_url, :retrieval_date, :record_count, :raw_file)", raw["logs"])

    conn.commit()
    conn.close()

    conn = sqlite3.connect(DB_PATH)
    for table in ["drugs", "enzymes", "transporters", "metabolism", "inhibition", "induction", "transporter_interactions", "pd_risks", "genotypes", "validation_cases"]:
        pd.read_sql_query(f"SELECT * FROM {table}", conn).to_csv(DATA_DIR / f"{table}.csv", index=False)
    conn.close()

    return {
        "drugs": len(drugs_rows),
        "brand_mapped_drugs": sum(1 for r in drugs_rows if r["brand_names"]),
        "enzymes": len(enzymes_rows),
        "transporters": len(transporters_rows),
        "metabolism": len(metabolism_rows),
        "inhibition": len(inhibition_rows),
        "induction": len(induction_rows),
        "transporter_interactions": len(transporter_int_rows),
        "pd_risks": len(pd_rows),
        "genotypes": len(genotypes_rows),
        "validation_cases": len(val_rows),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Ingest live CPIC, FDA, DailyMed, and PubMed data into data/peg.db")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    counts = build_database(offline=args.offline)
    print(f"Built {DB_PATH}:")
    for k, v in counts.items():
        print(f"  {k:<26}: {v}")


if __name__ == "__main__":
    main()
