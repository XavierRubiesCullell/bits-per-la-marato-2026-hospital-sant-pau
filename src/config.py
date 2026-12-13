from __future__ import annotations

import logging
from dataclasses import dataclass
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


@dataclass(frozen=True)
class ConfigPlanificacio:
    slot_minuts: int
    buffer_post_activitat_min: int
    marge_mateix_edifici_min: int
    marge_canvi_edifici_min: int
    pes_estabilitat: int
    escala_estabilitat_dia: int
    escala_estabilitat_slot: int
    temps_minim_etapa_segons: float
    activitat_d0: str
    activitat_final_fase: str
    activitat_tau: str
    edifici_referencia: str


@dataclass(frozen=True)
class LlindarsViabilitat:
    critica_min_inicis: int
    alta_min_inicis: int
    moderada_min_inicis: int
    critica_index: float
    alta_index: float
    moderada_index: float
    tasca_critica_ratio: float


@dataclass(frozen=True)
class ConfigViabilitat:
    llindars: LlindarsViabilitat


def _carregar_planificacio(dades: Dict) -> ConfigPlanificacio:
    _requereix_claus(dades, ("planificacio",), "model.yaml")
    p = dades["planificacio"]
    if not isinstance(p, dict):
        raise ValueError("A model.yaml, 'planificacio' ha de ser un mapa.")

    claus = (
        "slot_minuts",
        "buffer_post_activitat_min",
        "marge_mateix_edifici_min",
        "marge_canvi_edifici_min",
        "pes_estabilitat",
        "escala_estabilitat_dia",
        "escala_estabilitat_slot",
        "temps_minim_etapa_segons",
        "activitat_d0",
        "activitat_final_fase",
        "activitat_tau",
        "edifici_referencia",
    )
    _requereix_claus(p, claus, "model.yaml (planificacio)")

    cfg = ConfigPlanificacio(
        slot_minuts=int(p["slot_minuts"]),
        buffer_post_activitat_min=int(p["buffer_post_activitat_min"]),
        marge_mateix_edifici_min=int(p["marge_mateix_edifici_min"]),
        marge_canvi_edifici_min=int(p["marge_canvi_edifici_min"]),
        pes_estabilitat=int(p["pes_estabilitat"]),
        escala_estabilitat_dia=int(p["escala_estabilitat_dia"]),
        escala_estabilitat_slot=int(p["escala_estabilitat_slot"]),
        temps_minim_etapa_segons=float(p["temps_minim_etapa_segons"]),
        activitat_d0=str(p["activitat_d0"]),
        activitat_final_fase=str(p["activitat_final_fase"]),
        activitat_tau=str(p["activitat_tau"]),
        edifici_referencia=str(p["edifici_referencia"]),
    )
    if cfg.slot_minuts <= 0:
        raise ValueError("A model.yaml, 'slot_minuts' ha de ser positiu.")
    if cfg.buffer_post_activitat_min < 0:
        raise ValueError("A model.yaml, 'buffer_post_activitat_min' no pot ser negatiu.")
    if cfg.marge_mateix_edifici_min < 0 or cfg.marge_canvi_edifici_min < 0:
        raise ValueError("Els marges de trasllat no poden ser negatius.")
    if cfg.temps_minim_etapa_segons < 0:
        raise ValueError("'temps_minim_etapa_segons' no pot ser negatiu.")
    return cfg


def _carregar_viabilitat(dades: Dict) -> ConfigViabilitat:
    _requereix_claus(dades, ("viabilitat",), "model.yaml")
    v = dades["viabilitat"]
    if not isinstance(v, dict):
        raise ValueError("A model.yaml, 'viabilitat' ha de ser un mapa.")

    _requereix_claus(v, ("llindars",), "model.yaml (viabilitat)")
    l = v["llindars"]
    if not isinstance(l, dict):
        raise ValueError("A model.yaml, 'viabilitat.llindars' ha de ser un mapa.")

    claus = (
        "critica_min_inicis",
        "alta_min_inicis",
        "moderada_min_inicis",
        "critica_index",
        "alta_index",
        "moderada_index",
        "tasca_critica_ratio",
    )
    _requereix_claus(l, claus, "model.yaml (viabilitat.llindars)")

    llindars = LlindarsViabilitat(
        critica_min_inicis=int(l["critica_min_inicis"]),
        alta_min_inicis=int(l["alta_min_inicis"]),
        moderada_min_inicis=int(l["moderada_min_inicis"]),
        critica_index=float(l["critica_index"]),
        alta_index=float(l["alta_index"]),
        moderada_index=float(l["moderada_index"]),
        tasca_critica_ratio=float(l["tasca_critica_ratio"]),
    )
    if not (
        llindars.critica_min_inicis
        <= llindars.alta_min_inicis
        <= llindars.moderada_min_inicis
    ):
        raise ValueError("Els llindars de min_inicis han d'estar ordenats.")
    if not (
        llindars.moderada_index
        <= llindars.alta_index
        <= llindars.critica_index
    ):
        raise ValueError("Els llindars d'index han d'estar ordenats.")
    if not 0 <= llindars.tasca_critica_ratio <= 1:
        raise ValueError("'tasca_critica_ratio' ha d'estar entre 0 i 1.")
    return ConfigViabilitat(llindars=llindars)


PERFILS_PACIENT, ESCALES_BASE, PERFIL_DEFECTE, PER_PACIENT = _carregar_perfils()
_MODEL = _carregar_model()

MINUT_INFORME_DISPONIBLE: int = int(_MODEL["minut_informe_disponible"])
GRUPS_SALA_FIDELITAT = set(_MODEL["grups_sala_fidelitat"])
PLANIFICACIO = _carregar_planificacio(_MODEL)
VIABILITAT = _carregar_viabilitat(_MODEL)
ORDRE_FASES: list[str] = list(_MODEL["ordre_fases"])
