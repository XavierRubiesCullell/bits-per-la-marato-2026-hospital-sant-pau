from __future__ import annotations

import logging
from pathlib import Path
from typing import Dict

import yaml

from src.utils import resol_ruta

logger = logging.getLogger("neuro_ruta.config")

# Carpeta de configuració del model (relativa a l'arrel del projecte).
CONFIG_DIR = "config"

# Criteris que ha de definir cada perfil i cada escala de la funció objectiu.
_CRITERIS_OBJECTIU = ("dies", "d0", "edifici", "espera", "sala", "respir", "span_fase")


def _carregar_yaml(nom_fitxer: str) -> Dict:
    """Carrega un YAML de la carpeta de configuració.

    El YAML és la font única de veritat: si falta o no és un mapa, es falla
    amb un error clar en lloc d'usar valors per defecte duplicats al codi.
    """
    ruta = Path(resol_ruta(f"{CONFIG_DIR}/{nom_fitxer}"))
    if not ruta.exists():
        raise FileNotFoundError(f"No s'ha trobat el fitxer de configuració {ruta}.")
    with open(ruta, "r", encoding="utf-8") as f:
        dades = yaml.safe_load(f)
    if not isinstance(dades, dict):
        raise ValueError(f"El fitxer de configuració {ruta} ha de contenir un mapa YAML.")
    return dades


def _requereix_claus(dades: Dict, claus: tuple[str, ...], nom_fitxer: str) -> None:
    faltants = [c for c in claus if c not in dades]
    if faltants:
        raise ValueError(f"Falten claus obligatòries a {nom_fitxer}: {', '.join(faltants)}.")


def _validar_perfils(perfils: Dict, escales: Dict) -> None:
    if not isinstance(perfils, dict) or not perfils:
        raise ValueError("El fitxer perfils.yaml ha de definir almenys un perfil.")
    if not isinstance(escales, dict):
        raise ValueError("A perfils.yaml, 'escales_base' ha de ser un mapa de criteris.")

    for nom, pesos in perfils.items():
        if not isinstance(pesos, dict):
            raise ValueError(f"El perfil '{nom}' ha de ser un mapa de criteris.")
        faltants = [c for c in _CRITERIS_OBJECTIU if c not in pesos]
        if faltants:
            raise ValueError(f"Al perfil '{nom}' falten els criteris: {', '.join(faltants)}.")

    faltants = [c for c in _CRITERIS_OBJECTIU if c not in escales]
    if faltants:
        raise ValueError(f"A 'escales_base' falten els criteris: {', '.join(faltants)}.")


def _carregar_perfils() -> tuple[Dict[str, Dict[str, int]], Dict[str, int], str, Dict[str, str]]:
    dades = _carregar_yaml("perfils.yaml")
    _requereix_claus(
        dades, ("perfils", "escales_base", "perfil_defecte"), "perfils.yaml"
    )

    perfils = dades["perfils"]
    escales = dades["escales_base"]
    perfil_defecte = str(dades["perfil_defecte"])
    perfils_pacients = dades.get("perfils_pacients", {}) or {}

    if not isinstance(perfils_pacients, dict):
        raise ValueError("A perfils.yaml, 'perfils_pacients' ha de ser un mapa pacient -> perfil.")

    _validar_perfils(perfils, escales)

    if perfil_defecte not in perfils:
        raise ValueError(
            f"El perfil per defecte '{perfil_defecte}' no existeix a 'perfils'."
        )

    desconeguts = sorted({str(perfil) for perfil in perfils_pacients.values() if perfil not in perfils})
    if desconeguts:
        raise ValueError(
            "A 'perfils_pacients' hi ha perfils desconeguts: " + ", ".join(desconeguts) + "."
        )

    return perfils, escales, perfil_defecte, perfils_pacients


def _carregar_model() -> Dict:
    dades = _carregar_yaml("model.yaml")
    _requereix_claus(
        dades, ("ordre_fases", "minut_informe_disponible", "grups_sala_fidelitat"), "model.yaml"
    )
    if not isinstance(dades["grups_sala_fidelitat"], list):
        raise ValueError("A model.yaml, 'grups_sala_fidelitat' ha de ser una llista.")
    return dades


PERFILS_PACIENT, ESCALES_BASE, PERFIL_DEFECTE, PER_PACIENT = _carregar_perfils()
_MODEL = _carregar_model()

MINUT_INFORME_DISPONIBLE: int = int(_MODEL["minut_informe_disponible"])
GRUPS_SALA_FIDELITAT = set(_MODEL["grups_sala_fidelitat"])
ORDRE_FASES: list[str] = list(_MODEL["ordre_fases"])
