from __future__ import annotations
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import List, Tuple, Optional

import pandas as pd

ARREL_PROJECTE = Path(__file__).resolve().parent.parent

DATA_BASE = datetime(2027, 1, 1)


def resol_ruta(ruta: str) -> str:
    """Resol una ruta relativa.

    Si la ruta (o el seu directori, si és un fitxer) ja existeix respecte el
    directori de treball, es deixa tal qual; si no, es resol respecte l'arrel
    del projecte. Les rutes absolutes no es toquen.
    """
    p = Path(ruta)
    if p.is_absolute():
        return str(p)
    if p.exists() or p.parent.exists():
        return str(p.resolve())
    return str(ARREL_PROJECTE / p)


def iso_days_to_bool_list(iso_str: str) -> List[bool]:
    """Converteix '1;2;3;4' (1=Dilluns .. 7=Diumenge) en [True, True, True, True, False, False, False]."""
    dies = [False] * 7
    if pd.isna(iso_str) or not str(iso_str).strip():
        return dies
    for token in str(iso_str).split(";"):
        token = token.strip()
        if token.isdigit():
            idx = int(token) - 1
            if 0 <= idx < 7:
                dies[idx] = True
    return dies


def str_to_bool(val) -> bool:
    if isinstance(val, bool):
        return val
    return str(val).strip().upper() in {"YES", "TRUE", "1", "SI", "SÍ"}


def llegir_taula(base_dir: str, prefix_csv: str, nom_taula: str, excel_path: Optional[str] = None) -> pd.DataFrame:
    """Llegeix la taula des del CSV corresponent; si no existeix com a CSV, la busca dins el llibre Excel."""
    ruta_csv = os.path.join(resol_ruta(base_dir), f"{prefix_csv}{nom_taula}.csv")
    if os.path.exists(ruta_csv):
        return pd.read_csv(ruta_csv)
    if excel_path and os.path.exists(excel_path):
        return pd.read_excel(excel_path, sheet_name=nom_taula)
    raise FileNotFoundError(f"No s'ha trobat ni {ruta_csv} ni la pestanya '{nom_taula}' a {excel_path}")


def hhmm_to_min(hhmm: str) -> int:
    h, m = map(int, hhmm.split(":"))
    return h * 60 + m


def min_to_hhmm(mins: int) -> str:
    return f"{mins // 60:02d}:{mins % 60:02d}"


def restar_intervals(
    base: List[Tuple[int, int]], bloquejats: List[Tuple[int, int]]
) -> List[Tuple[int, int]]:
    """Donada una llista d'intervals lliures [ini, fi), hi resta els intervals ocupats."""
    lliures = list(base)
    for b_ini, b_fi in bloquejats:
        nous_lliures: List[Tuple[int, int]] = []
        for l_ini, l_fi in lliures:
            if b_fi <= l_ini or b_ini >= l_fi:
                nous_lliures.append((l_ini, l_fi))
            else:
                if b_ini > l_ini:
                    nous_lliures.append((l_ini, b_ini))
                if b_fi < l_fi:
                    nous_lliures.append((b_fi, l_fi))
        lliures = nous_lliures
    return [(a, b) for a, b in lliures if b > a]


def intersecar_intervals(
    llista_a: List[Tuple[int, int]], llista_b: List[Tuple[int, int]]
) -> List[Tuple[int, int]]:
    """Calcula la intersecció temporal entre dues llistes d'intervals [ini, fi)."""
    resultat: List[Tuple[int, int]] = []
    for a_ini, a_fi in llista_a:
        for b_ini, b_fi in llista_b:
            ini = max(a_ini, b_ini)
            fi = min(a_fi, b_fi)
            if fi > ini:
                resultat.append((ini, fi))
    return resultat


def data_a_int(dia_str: str) -> int:
    return (datetime.strptime(dia_str, "%Y-%m-%d") - DATA_BASE).days


def int_a_data(dia_int: int) -> str:
    return (DATA_BASE + timedelta(days=dia_int)).strftime("%Y-%m-%d")
