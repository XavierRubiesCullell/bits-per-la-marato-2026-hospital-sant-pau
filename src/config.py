from __future__ import annotations

import logging
from pathlib import Path
from typing import Dict, List

import yaml

from src.utils import resol_ruta

logger = logging.getLogger("neuro_ruta.config")

# Carpeta de configuració del model (relativa a l'arrel del projecte).
CONFIG_DIR = "config"

# ---------------------------------------------------------------------------
# Valors per defecte (reserva si el YAML no existeix o està incomplet)
# ---------------------------------------------------------------------------
_PERFILS_DEFECTE: Dict[str, Dict[str, int]] = {
    "treballador": {"dies": 10, "d0": 6, "edifici": 5, "espera": 9, "sala": 2, "respir": 0, "span_fase": 9},
    "jubilat": {"dies": 3, "d0": 5, "edifici": 9, "espera": 3, "sala": 8, "respir": 9, "span_fase": 3},
    "equilibrat": {"dies": 6, "d0": 5, "edifici": 5, "espera": 5, "sala": 4, "respir": 3, "span_fase": 5},
}

_ESCALES_DEFECTE: Dict[str, int] = {
    "dies": 1000, "d0": 150, "edifici": 80, "espera": 2, "sala": 50, "respir": 4, "span_fase": 40,
}

_MODEL_DEFECTE: Dict = {
    "ordre_fases": ["S", "B", "W4", "W8", "W12", "W16", "W20", "W24"],
    "minut_informe_disponible": 8 * 60,
    "grups_sala_fidelitat": ["CONS", "BOX", "SALA_NPS", "CADIRA"],
}


def _carregar_yaml(nom_fitxer: str) -> Dict:
    """Carrega un YAML de la carpeta de configuració; retorna {} si no existeix."""
    ruta = Path(resol_ruta(f"{CONFIG_DIR}/{nom_fitxer}"))
    if not ruta.exists():
        logger.warning("No s'ha trobat el fitxer de configuració %s; s'usen els valors per defecte.", ruta)
        return {}
    with open(ruta, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _carregar_perfils() -> tuple[Dict[str, Dict[str, int]], Dict[str, int], str, Dict[str, str]]:
    dades = _carregar_yaml("perfils.yaml")
    perfils = dades.get("perfils", _PERFILS_DEFECTE)
    escales = dades.get("escales_base", _ESCALES_DEFECTE)
    perfil_defecte = dades.get("perfil_defecte", "equilibrat")
    per_pacient = dades.get("per_pacient", {}) or {}
    return perfils, escales, perfil_defecte, per_pacient


def _carregar_model() -> Dict:
    dades = _carregar_yaml("model.yaml")
    return {**_MODEL_DEFECTE, **dades}


PERFILS_PACIENT, ESCALES_BASE, PERFIL_DEFECTE, PER_PACIENT = _carregar_perfils()
_MODEL = _carregar_model()

ORDRE_FASES: List[str] = _MODEL["ordre_fases"]
MINUT_INFORME_DISPONIBLE: int = int(_MODEL["minut_informe_disponible"])
GRUPS_SALA_FIDELITAT = set(_MODEL["grups_sala_fidelitat"])
