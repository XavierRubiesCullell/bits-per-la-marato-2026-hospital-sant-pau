from __future__ import annotations

import logging
import warnings
from collections import defaultdict
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

from ortools.sat.python import cp_model

from src.config import PLANIFICACIO
from src.constructor_model_cpsat import (
    _aplicar_hints,
    _construir_i_resoldre,
    _construir_model_base,
    _executar_solver,
    _extreure_assignacions,
    _extreure_cites_estudi,
)
from src.models import Cita, Estudi, Pacient, Protocol
from src.preparar_franges import generar_finestres_valides
from src.suport_planificacio import (
    IndexFranges,
    _es_factible,
    _obtenir_pacients_protocol,
    _obtenir_protocol,
)
from src.viabilitat_i_insercio_pacients import ordenar_pacients_per_index

logger = logging.getLogger("neuro_ruta.scheduler.planning")


class ModePlanificacio(Enum):
    GLOBAL = "global"
    SEQUENCIAL = "sequential"

def _normalitzar_mode(mode: ModePlanificacio | str) -> ModePlanificacio:
    if isinstance(mode, ModePlanificacio):
        return mode
    try:
        return ModePlanificacio(mode)
    except ValueError as exc:
        raise ValueError(
            f"Mode de planificació desconegut: {mode}. "
            f"Opcions: {[m.value for m in ModePlanificacio]}."
        ) from exc

def _log_ranking(estrategia_ordre: str, metriques: List[Dict[str, Any]]) -> None:
    logger.info("Rànquing d'ordenació (%s):", estrategia_ordre)
    for pos, m in enumerate(metriques, start=1):
        logger.info(
            "  #%2d %s | Índex Dificultat: %6.1f | Tau: %-5s | Finestra D0: %2d dies | Dies setmana: %d | Mín. inicis/tasca: %d",
            pos, m["id_pacient"], m["index_dificultat"], "sí" if m["tau"] else "no",
            m["finestra_d0_dies"], m["dies_setmana"], m["min_inicis_tasca"],
        )

def _planificar_global(
    ordenats: List[Pacient],
    protocol: Protocol,
    franges_index: IndexFranges,
    temps_limit_segons: float,
    perfil_defecte: Optional[str],
    perfils_per_pacient: Optional[Dict[str, str]],
    pesos_custom: Optional[Dict[str, int]],
) -> Optional[Tuple[cp_model.CpSolver, Dict[str, Any]]]:
    logger.info(
        "Mode GLOBAL simultani: resolent %d pacients alhora (límit %.1fs)...",
        len(ordenats), temps_limit_segons,
    )
    solver, variables, status = _construir_i_resoldre(
        ordenats,
        protocol,
        franges_index,
        temps_limit_segons,
        perfil_defecte=perfil_defecte,
        perfils_per_pacient=perfils_per_pacient,
        pesos_custom=pesos_custom,
    )
    if _es_factible(status):
        logger.info(
            "Mode GLOBAL: %s | score objectiu: %d | %.2fs",
            solver.StatusName(status), int(solver.ObjectiveValue()), solver.WallTime(),
        )
        return solver, variables

    temps_usat = solver.WallTime()
    temps_restant = max(
        PLANIFICACIO.temps_minim_etapa_segons,
        temps_limit_segons - temps_usat,
    )
    logger.warning(
        "Mode GLOBAL amb objectiu: %s (%.1fs). Reintent només factibilitat (%.1fs)...",
        solver.StatusName(status), temps_usat, temps_restant,
    )
    solver_f, variables_f, status_f = _construir_i_resoldre(
        ordenats,
        protocol,
        franges_index,
        temps_restant,
        perfil_defecte=perfil_defecte,
        perfils_per_pacient=perfils_per_pacient,
        pesos_custom=pesos_custom,
        incloure_objectiu=False,
    )
    if _es_factible(status_f):
        logger.info(
            "Mode GLOBAL (factibilitat): %s | %.2fs",
            solver_f.StatusName(status_f), solver_f.WallTime(),
        )
        return solver_f, variables_f
    logger.warning(
        "Mode GLOBAL: %s (%.1fs) — sense solució ni en factibilitat. "
        "Es cau a l'estratègia incremental.",
        solver_f.StatusName(status_f), solver_f.WallTime(),
    )
    return None

def _optimitzar_global(
    ordenats: List[Pacient],
    protocol: Protocol,
    franges_index: IndexFranges,
    temps_opt: float,
    perfil_defecte: Optional[str],
    perfils_per_pacient: Optional[Dict[str, str]],
    pesos_custom: Optional[Dict[str, int]],
    assignacions: Dict[Tuple[str, str, str], Tuple[int, int, int]],
) -> Optional[Tuple[cp_model.CpSolver, Dict[str, Any]]]:
    logger.info(
        "[Etapa 2] Optimitzant criteris SOFT globalment (Warm-Start) durant màx %.1fs...",
        temps_opt,
    )
    solver, variables, status = _construir_i_resoldre(
        ordenats,
        protocol,
        franges_index,
        temps_opt,
        perfil_defecte=perfil_defecte,
        perfils_per_pacient=perfils_per_pacient,
        pesos_custom=pesos_custom,
        hints=assignacions,
    )
    if _es_factible(status):
        logger.info(
            "[Etapa 2] %s | score objectiu: %d | %.2fs",
            solver.StatusName(status), int(solver.ObjectiveValue()), solver.WallTime(),
        )
        return solver, variables
    logger.warning(
        "Etapa 2 (%s, %.1fs); retornant solució factible de l'Etapa 1.",
        solver.StatusName(status), solver.WallTime(),
    )
    return None

def _resoldre_pas_incremental(
    acumulats: List[Pacient],
    protocol: Protocol,
    franges_index: IndexFranges,
    assignacions: Dict[Tuple[str, str, str], Tuple[int, int, int]],
    pacient: Pacient,
    temps_limit_segons: float,
    temps_acumulat: float,
) -> Tuple[cp_model.CpSolver, Dict[str, Any], int, float]:
    model, variables = _construir_model_base(
        acumulats, protocol, franges_index, incloure_objectiu=False,
        assignacions_fixades=assignacions,
    )
    solver, status = _executar_solver(
        model,
        max(PLANIFICACIO.temps_minim_etapa_segons, temps_limit_segons * 0.25),
    )
    temps_acumulat += solver.WallTime()

    if status == cp_model.INFEASIBLE and len(acumulats) > 1:
        logger.warning(
            "[Etapa 1] +%s xoca amb els anteriors fixats -> reajustant calendari global...",
            pacient.id_pacient,
        )
        model, variables = _construir_model_base(
            acumulats, protocol, franges_index, incloure_objectiu=False,
        )
        _aplicar_hints(assignacions, model, variables)
        solver, status = _executar_solver(
            model,
            max(
                PLANIFICACIO.temps_minim_etapa_segons,
                max(0.0, temps_limit_segons - temps_acumulat) * 0.7,
            ),
        )
        temps_acumulat += solver.WallTime()

    return solver, variables, status, temps_acumulat

def _planificar_sequencial(
    ordenats: List[Pacient],
    protocol: Protocol,
    franges_index: IndexFranges,
    temps_limit_segons: float,
    perfil_defecte: Optional[str],
    perfils_per_pacient: Optional[Dict[str, str]],
    pesos_custom: Optional[Dict[str, int]],
) -> Optional[Tuple[cp_model.CpSolver, Dict[str, Any]]]:
    acumulats: List[Pacient] = []
    assignacions: Dict[Tuple[str, str, str], Tuple[int, int, int]] = {}
    solver_feasible = vars_feasible = None
    temps_acumulat = 0.0

    for pacient in ordenats:
        acumulats.append(pacient)
        solver, variables, status, temps_acumulat = _resoldre_pas_incremental(
            acumulats,
            protocol,
            franges_index,
            assignacions,
            pacient,
            temps_limit_segons,
            temps_acumulat,
        )

        if not _es_factible(status):
            noms_ok = [x.id_pacient for x in acumulats[:-1]]
            logger.warning(
                "No s'ha pogut encaixar %s amb %s (%s, %.1fs; R07/R11).",
                pacient.id_pacient, noms_ok, solver.StatusName(status), solver.WallTime(),
            )
            return None

        logger.info(
            "[Etapa 1] +%s (%d/%d) -> %s (%.2fs)",
            pacient.id_pacient, len(acumulats), len(ordenats),
            solver.StatusName(status), solver.WallTime(),
        )
        solver_feasible, vars_feasible = solver, variables
        assignacions = _extreure_assignacions(solver, variables)

    temps_opt = max(
        PLANIFICACIO.temps_minim_etapa_segons,
        temps_limit_segons - temps_acumulat,
    )
    resultat = _optimitzar_global(
        ordenats, protocol, franges_index, temps_opt,
        perfil_defecte, perfils_per_pacient, pesos_custom, assignacions,
    )
    if resultat is not None:
        return resultat
    return solver_feasible, vars_feasible

def _planificar_pacients_estudi(
    pacients: List[Pacient],
    protocol: Protocol,
    franges_index: IndexFranges,
    temps_limit_segons: float,
    perfil_defecte: Optional[str],
    estrategia_ordre: str,
    mode: ModePlanificacio = ModePlanificacio.SEQUENCIAL,
    perfils_per_pacient: Optional[Dict[str, str]] = None,
    pesos_custom: Optional[Dict[str, int]] = None,
) -> Optional[Tuple[cp_model.CpSolver, Dict[str, Any]]]:
    if not pacients:
        logger.warning("No hi ha pacients per planificar.")
        return None

    ordenats, metriques = ordenar_pacients_per_index(
        pacients, protocol, franges_index, estrategia=estrategia_ordre
    )
    _log_ranking(estrategia_ordre, metriques)

    if mode is ModePlanificacio.GLOBAL:
        resultat = _planificar_global(
            ordenats, protocol, franges_index, temps_limit_segons,
            perfil_defecte, perfils_per_pacient, pesos_custom,
        )
        if resultat is not None:
            return resultat
        logger.warning("Mode GLOBAL sense solució: es passa a l'estratègia incremental.")
    return _planificar_sequencial(
        ordenats, protocol, franges_index, temps_limit_segons,
        perfil_defecte, perfils_per_pacient, pesos_custom,
    )

def planificar_protocol(
    estudi: Estudi,
    id_protocol: str,
    temps_limit_segons: float = 300.0,
    perfil_defecte: Optional[str] = None,
    estrategia_ordre: str = "facil_primer",
    mode: ModePlanificacio | str = ModePlanificacio.SEQUENCIAL,
    perfils_per_pacient: Optional[Dict[str, str]] = None,
    pesos_custom: Optional[Dict[str, int]] = None,
    ids_pacients: Optional[List[str]] = None,
) -> Optional[List[Cita]]:
    protocol = _obtenir_protocol(estudi, id_protocol)
    pacients = _obtenir_pacients_protocol(estudi, id_protocol)
    if ids_pacients is not None:
        pacients = [p for p in pacients if p.id_pacient in ids_pacients]
    if not pacients:
        return []

    mode = _normalitzar_mode(mode)
    logger.info(
        "Planificant protocol %s: %d pacients | perfil %s | ordre %s | mode %s.",
        id_protocol, len(pacients), perfil_defecte or "per pacient",
        estrategia_ordre, mode.value,
    )

    franges = generar_finestres_valides(estudi, id_protocol, guardar_json_sortida=None)
    logger.info("Franges candidates generades: %d.", len(franges))

    franges_index: IndexFranges = defaultdict(list)
    for f in franges:
        franges_index[(f.id_pacient, f.id_fase, f.id_activitat)].append(f)

    try:
        resultat = _planificar_pacients_estudi(
            pacients, protocol, franges_index, temps_limit_segons, perfil_defecte,
            estrategia_ordre, mode=mode, perfils_per_pacient=perfils_per_pacient, pesos_custom=pesos_custom,
        )
    except ValueError as err:
        warnings.warn(f"No s'ha pogut planificar el protocol {id_protocol}: {err}", RuntimeWarning, stacklevel=2)
        return None

    if resultat is None:
        warnings.warn(f"No s'ha trobat cap solució factible per al protocol {id_protocol}.", RuntimeWarning, stacklevel=2)
        return None

    return _extreure_cites_estudi(resultat[0], resultat[1], pacients)

