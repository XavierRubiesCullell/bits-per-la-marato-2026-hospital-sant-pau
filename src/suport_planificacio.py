from __future__ import annotations

from collections import defaultdict
from typing import Dict, List, Optional, Tuple

from ortools.sat.python import cp_model

from src.config import PLANIFICACIO
from src.models import Cita, Estudi, Pacient, Protocol
from src.preparar_franges import FranjaHoraria
from src.utils import data_a_int, hhmm_to_min, int_a_data, min_to_hhmm

IndexFranges = Dict[Tuple[str, str, str], List[FranjaHoraria]]


def _obtenir_protocol(estudi: Estudi, id_protocol: str) -> Protocol:
    protocol = next(
        (p for p in estudi.llista_protocols if p.id_protocol == id_protocol), None
    )
    if protocol is None:
        raise ValueError(f"No s'ha trobat el protocol {id_protocol} a l'estudi.")
    return protocol

def _obtenir_pacients_protocol(estudi: Estudi, id_protocol: str) -> List[Pacient]:
    return [p for p in estudi.llista_pacients if p.id_protocol == id_protocol]

def _es_factible(status: int) -> bool:
    return status in (cp_model.OPTIMAL, cp_model.FEASIBLE)

def _indexar_franges(
    franges: List[FranjaHoraria],
) -> IndexFranges:
    index: IndexFranges = defaultdict(list)
    for f in franges:
        index[(f.id_pacient, f.id_fase, f.id_activitat)].append(f)
    return index

def _obtenir_clau_cita(cita: Cita) -> Tuple[str, str, str]:
    id_fase, id_activitat = cita.id_prova.split("-", 1)
    return (cita.id_pacient, id_fase, id_activitat)

def _obtenir_dia_i_slot_cita(cita: Cita) -> Tuple[int, int]:
    return (
        data_a_int(cita.dia),
        hhmm_to_min(cita.hora_inici) // PLANIFICACIO.slot_minuts,
    )

def _calcular_referencies_i_fixacions(
    cites: List[Cita],
    franges_index: IndexFranges,
    excloure: Optional[set] = None,
) -> Tuple[
    Dict[Tuple[str, str, str], Tuple[int, int]],
    Dict[Tuple[str, str, str], Tuple[int, int, int]],
]:
    cites_ref: Dict[Tuple[str, str, str], Tuple[int, int]] = {}
    fixades: Dict[Tuple[str, str, str], Tuple[int, int, int]] = {}

    for c in cites:
        clau = _obtenir_clau_cita(c)
        if excloure is not None and clau in excloure:
            continue

        d_int, s_int = _obtenir_dia_i_slot_cita(c)
        cites_ref[clau] = (d_int, s_int)

        candidats = franges_index.get(clau, [])
        per_dia_i_rec = sorted(
            {(data_a_int(x.dia), tuple(x.recursos_assignats)) for x in candidats}
        )
        tupla_rec = tuple(r.strip() for r in c.id_consultori.split(";") if r.strip())
        if (d_int, tupla_rec) in per_dia_i_rec:
            fixades[clau] = (d_int, s_int, per_dia_i_rec.index((d_int, tupla_rec)))

    return cites_ref, fixades

def _detectar_cites_mogudes(
    cites: List[Cita],
    cites_ref: Dict[Tuple[str, str, str], Tuple[int, int]],
    excloure: Optional[set] = None,
) -> List[Dict[str, Any]]:
    mogudes: List[Dict[str, Any]] = []
    for c in cites:
        clau = _obtenir_clau_cita(c)
        if (excloure is not None and clau in excloure) or clau not in cites_ref:
            continue

        d_ant, s_ant = cites_ref[clau]
        d_act, s_act = _obtenir_dia_i_slot_cita(c)
        if d_act != d_ant or s_act != s_ant:
            mogudes.append({
                "id_pacient": c.id_pacient,
                "id_prova": c.id_prova,
                "anterior": (
                    f"{int_a_data(d_ant)} "
                    f"{min_to_hhmm(s_ant * PLANIFICACIO.slot_minuts)}"
                ),
                "nova": f"{c.dia} {c.hora_inici}",
                "id_consultori": c.id_consultori,
            })
    return mogudes

