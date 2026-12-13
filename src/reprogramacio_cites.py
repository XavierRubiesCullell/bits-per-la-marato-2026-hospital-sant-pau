from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

from ortools.sat.python import cp_model

from src.config import PLANIFICACIO
from src.constructor_model_cpsat import (
    _extreure_cites_estudi,
    _resoldre_amb_fixacions,
)
from src.models import Cita, Estudi, Pacient, Protocol
from src.preparar_franges import generar_finestres_valides
from src.suport_planificacio import (
    IndexFranges,
    _calcular_referencies_i_fixacions,
    _detectar_cites_mogudes,
    _indexar_franges,
    _obtenir_dia_i_slot_cita,
    _obtenir_pacients_protocol,
    _obtenir_protocol,
)

logger = logging.getLogger("neuro_ruta.scheduler.reschedule")


def _construir_resultat_reprogramacio(
    solver: cp_model.CpSolver,
    variables: Dict[str, Any],
    pacients: List[Pacient],
    id_pacient: str,
    id_prova: str,
    cites_ref: Dict[Tuple[str, str, str], Tuple[int, int]],
    clau_objectiu: Tuple[str, str, str],
    status: int,
    mode_resolucio: str,
) -> Optional[Dict[str, Any]]:
    cites_actualitzades = _extreure_cites_estudi(solver, variables, pacients)
    cita_nova = next(
        (
            c
            for c in cites_actualitzades
            if c.id_pacient == id_pacient and c.id_prova == id_prova
        ),
        None,
    )
    if cita_nova is None:
        return None

    return {
        "estat": solver.StatusName(status),
        "mode_resolucio": mode_resolucio,
        "cita_nova": cita_nova,
        "cites_protocol_actualitzades": cites_actualitzades,
        "cites_mogudes": _detectar_cites_mogudes(
            cites_actualitzades, cites_ref, excloure={clau_objectiu}
        ),
    }

def _obtenir_context_reprogramacio(
    estudi: Estudi,
    id_protocol: str,
    id_pacient: str,
    id_prova: str,
) -> Tuple[
    Protocol,
    List[Pacient],
    IndexFranges,
    Tuple[str, str, str],
    Dict[Tuple[str, str, str], Tuple[int, int]],
    Dict[Tuple[str, str, str], Tuple[int, int, int]],
]:
    protocol = _obtenir_protocol(estudi, id_protocol)
    pacients = _obtenir_pacients_protocol(estudi, id_protocol)
    if not any(p.id_pacient == id_pacient for p in pacients):
        raise ValueError(f"El pacient {id_pacient} no pertany al protocol {id_protocol}.")

    franges = generar_finestres_valides(estudi, id_protocol, guardar_json_sortida=None)
    franges_index = _indexar_franges(franges)
    clau_objectiu = (id_pacient, *id_prova.split("-", 1))
    cites_ref, fixades_estrictes = _calcular_referencies_i_fixacions(
        estudi.llista_cites, franges_index, excloure={clau_objectiu}
    )
    return protocol, pacients, franges_index, clau_objectiu, cites_ref, fixades_estrictes

def reprogramar_cita_protocol(
    estudi: Estudi,
    id_protocol: str,
    id_pacient: str,
    id_prova: str,
    cita_cancelada: Optional[Cita] = None,
    permetre_moure_existents: bool = True,
    temps_limit_segons: float = 90.0,
    pes_estabilitat: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """Reprograma una cita cancel·lada dins del seu protocol.

    La cita ja no és a `estudi.llista_cites`: el mètode de domini l'ha eliminada
    abans de cridar aquesta funció. La resta de cites es mantenen fixes si és
    possible; si no, es reajusten amb una penalització d'estabilitat.
    """
    if pes_estabilitat is None:
        pes_estabilitat = PLANIFICACIO.pes_estabilitat
    protocol, pacients, franges_index, clau_objectiu, cites_ref, fixades_estrictes = (
        _obtenir_context_reprogramacio(estudi, id_protocol, id_pacient, id_prova)
    )
    prohibit_assignacio = None
    if cita_cancelada is not None:
        prohibit_assignacio = (clau_objectiu, _obtenir_dia_i_slot_cita(cita_cancelada))

    solver, variables, mode_resolucio, status = _resoldre_amb_fixacions(
        pacients,
        protocol,
        franges_index,
        fixades_estrictes,
        cites_ref,
        permetre_moure_existents,
        temps_limit_segons,
        pes_estabilitat,
        "REPROGRAMACIO_SENSE_CANVIS",
        "REPROGRAMACIO_AMB_ESTABILITAT",
        None,
        prohibit_assignacio,
    )
    if solver is None or variables is None or status is None:
        logger.warning("No s'ha pogut reprogramar %s del pacient %s.", id_prova, id_pacient)
        return None

    return _construir_resultat_reprogramacio(
        solver,
        variables,
        pacients,
        id_pacient,
        id_prova,
        cites_ref,
        clau_objectiu,
        status,
        mode_resolucio,
    )

