from __future__ import annotations

import logging
from dataclasses import replace
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Tuple

from src.config import PLANIFICACIO, VIABILITAT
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
    _obtenir_pacients_protocol,
    _obtenir_protocol,
)
from src.utils import data_a_int, hhmm_to_min

logger = logging.getLogger("neuro_ruta.scheduler.viability")

LLINDAR_TASCA_CRITICA = VIABILITAT.llindars.tasca_critica_ratio


def calcular_index_dificultat(
    pacient: Pacient,
    protocol: Protocol,
    franges_index: IndexFranges,
) -> Dict[str, Any]:
    p_id = pacient.id_pacient
    te_tau = bool(pacient.accepta_tau and pacient.elegible_tau)
    finestra_d0 = max(1, data_a_int(pacient.d0_max) - data_a_int(pacient.d0_min) + 1)
    dies_setm = max(1, sum(bool(d) for d in pacient.dies_setmana_disponibles))
    hores_dia = (
        max(1.0, (hhmm_to_min(pacient.hora_final) - hhmm_to_min(pacient.hora_inicial)) / 60.0)
        if pacient.hora_inicial and pacient.hora_final
        else 6.0
    )

    # Comptem inicis factibles de 5 min, no franges: una cita pot partir una
    # franja en dues i inflar artificialment el nombre de franges.
    inicis_per_tasca = [
        _comptar_inicis_franja(franges_index.get((p_id, f.id_fase, a.id_activitat), []))
        for f in protocol.llista_fase
        for a in f.llista_activitats
        if not (a.opcional and not te_tau)
    ]
    min_inicis = min(inicis_per_tasca) if inicis_per_tasca else 0
    mitjana_inicis = (
        sum(inicis_per_tasca) / len(inicis_per_tasca) if inicis_per_tasca else 0.0
    )

    index_total = round(
        ((3 if te_tau else 1) * 35.0 + 40.0)
        + (120.0 / finestra_d0)
        + (250.0 / (dies_setm * hores_dia))
        + (500.0 / max(1.0, float(min_inicis)))
        + max(0.0, (240 - pacient.temps_max_estudi) * 0.5),
        2,
    )
    return {
        "id_pacient": p_id,
        "index_dificultat": index_total,
        "tau": te_tau,
        "finestra_d0_dies": finestra_d0,
        "dies_setmana": dies_setm,
        "hores_dia": round(hores_dia, 1),
        "min_inicis_tasca": min_inicis,
        "mitjana_inicis": round(mitjana_inicis, 1),
        "max_min_dia": pacient.temps_max_estudi,
    }

def ordenar_pacients_per_index(
    pacients: List[Pacient],
    protocol: Protocol,
    franges_index: IndexFranges,
    estrategia: str = "facil_primer",
) -> Tuple[List[Pacient], List[Dict[str, Any]]]:
    mapa = {p.id_pacient: calcular_index_dificultat(p, protocol, franges_index) for p in pacients}
    if estrategia in ("facil_primer", "dificil_primer"):
        ordenats = sorted(
            pacients,
            key=lambda p: mapa[p.id_pacient]["index_dificultat"],
            reverse=(estrategia == "dificil_primer"),
        )
    else:
        ordenats = list(pacients)
    return ordenats, [mapa[p.id_pacient] for p in ordenats]

def _comptar_inicis_franja(franges: List[FranjaHoraria]) -> int:
    return sum(
        max(
            0,
            (
                f.fi_min
                - f.inici_min
                - f.durada_activitat_min
            )
            // PLANIFICACIO.slot_minuts
            + 1,
        )
        for f in franges
    )

def _clonar_pacient_per_avaluacio(pacient: Pacient, id_protocol: str) -> Pacient:
    from dataclasses import replace

    return replace(pacient, id_protocol=id_protocol)

def _bloquejos_amb_restriccions(estudi: Estudi, pacient: Pacient) -> List[Any]:
    bloquejos = list(estudi.llista_bloquejos)
    for bloc in pacient.restriccions_calendari:
        if bloc not in bloquejos:
            bloquejos.append(bloc)
    return bloquejos

def _estudi_per_a_pacient(
    estudi: Estudi,
    protocol: Protocol,
    pacient: Pacient,
    cites: List[Cita],
) -> Estudi:
    return Estudi(
        llista_pacients=[pacient],
        llista_consultoris=estudi.llista_consultoris,
        llista_protocols=[protocol],
        llista_bloquejos=_bloquejos_amb_restriccions(estudi, pacient),
        llista_cites=cites,
    )

def _generar_index_teoric(
    estudi: Estudi, protocol: Protocol, pacient_eval: Pacient
) -> IndexFranges:
    estudi_buit = _estudi_per_a_pacient(estudi, protocol, pacient_eval, [])
    franges = generar_finestres_valides(
        estudi_buit, protocol.id_protocol, guardar_json_sortida=None
    )
    return _indexar_franges(franges)

def _generar_index_real(
    estudi: Estudi, protocol: Protocol, pacient_eval: Pacient
) -> IndexFranges:
    # Només el pacient nou és "target"; la resta de cites bloquegen recursos.
    cites_existents = [
        c for c in estudi.llista_cites if c.id_pacient != pacient_eval.id_pacient
    ]
    estudi_real = _estudi_per_a_pacient(
        estudi, protocol, pacient_eval, cites_existents
    )
    franges = generar_finestres_valides(
        estudi_real, protocol.id_protocol, guardar_json_sortida=None
    )
    return _indexar_franges(franges)

def _comparar_index_viabilitat(
    protocol: Protocol,
    pacient_eval: Pacient,
    index_teoric: IndexFranges,
    index_real: IndexFranges,
    te_tau: bool,
) -> Tuple[List[str], List[Dict[str, Any]], int, int]:
    tasques_sense_franja: List[str] = []
    tasques_critiques: List[Dict[str, Any]] = []
    total_teoric = 0
    total_real = 0

    for fase in protocol.llista_fase:
        for act in fase.llista_activitats:
            if act.opcional and not te_tau:
                continue
            clau = (pacient_eval.id_pacient, fase.id_fase, act.id_activitat)
            franges_teoriques = index_teoric.get(clau, [])
            franges_reals = index_real.get(clau, [])
            n_inicis_teorics = _comptar_inicis_franja(franges_teoriques)
            n_inicis_reals = _comptar_inicis_franja(franges_reals)
            total_teoric += n_inicis_teorics
            total_real += n_inicis_reals

            percentatge_disponible = n_inicis_reals / max(1, n_inicis_teorics)
            if n_inicis_reals == 0:
                tasques_sense_franja.append(f"{act.id_prova} ({act.nom_activitat})")
            elif percentatge_disponible < LLINDAR_TASCA_CRITICA:
                tasques_critiques.append({
                    "id_prova": act.id_prova,
                    "nom_activitat": act.nom_activitat,
                    "inicis_lliures": n_inicis_reals,
                    "inicis_teorics": n_inicis_teorics,
                    "percentatge_inicis_disponibles": round(
                        percentatge_disponible * 100.0, 1
                    ),
                })

    return tasques_sense_franja, tasques_critiques, total_teoric, total_real

def _classificar_viabilitat(
    metriques: Dict[str, Any],
    percentatge_ocupacio: float,
    tasques_sense_franja: List[str],
) -> Tuple[str, str]:
    if tasques_sense_franja:
        return "INVIABLE", (
            f"Impossible sense moure cites existents: {len(tasques_sense_franja)} prova/es "
            f"no tenen cap franja lliure ({', '.join(tasques_sense_franja[:3])})."
        )
    # Llindars calibrats amb el nombre d'inicis factibles de 5 min.
    llindars = VIABILITAT.llindars
    if (
        metriques["min_inicis_tasca"] <= llindars.critica_min_inicis
        or metriques["index_dificultat"] >= llindars.critica_index
    ):
        return "CRÍTICA", (
            f"Marge mínim (només {metriques['min_inicis_tasca']} inicis de 5 min a la prova més crítica; "
            f"{percentatge_ocupacio}% ocupat). Probablement caldrà reajustar cites existents."
        )
    if (
        metriques["min_inicis_tasca"] <= llindars.alta_min_inicis
        or metriques["index_dificultat"] >= llindars.alta_index
    ):
        return "ALTA", (
            f"Dificultat alta ({percentatge_ocupacio}% ocupat, "
            f"mín. {metriques['min_inicis_tasca']} inicis/tasca), però factible."
        )
    if (
        metriques["min_inicis_tasca"] <= llindars.moderada_min_inicis
        or metriques["index_dificultat"] >= llindars.moderada_index
    ):
        return "MODERADA", (
            f"Encaix factible amb marge raonable ({percentatge_ocupacio}% ocupat)."
        )
    return "BAIXA", (
        f"Encaix directe molt favorable ({percentatge_ocupacio}% ocupat)."
    )

def _calcular_ocupacio_per_fase(
    pacient: Pacient,
    protocol: Protocol,
    index_teoric: IndexFranges,
    index_real: IndexFranges,
    te_tau: bool,
) -> List[Dict[str, Any]]:
    """% ocupat a la finestra de cada fase.

    La finestra de cada fase és [D0min+dia_min, D0max+dia_max]. Les opcions són
    posicions d'inici de 5 min que compleixen les regles i la disponibilitat del
    pacient; les cites existents en bloquegen una part.
    """
    d0_min = date.fromisoformat(pacient.d0_min)
    d0_max = date.fromisoformat(pacient.d0_max)
    files: List[Dict[str, Any]] = []
    for fase in protocol.llista_fase:
        inicis_teorics = 0
        inicis_lliures = 0
        for act in fase.llista_activitats:
            if act.opcional and not te_tau:
                continue
            clau = (pacient.id_pacient, fase.id_fase, act.id_activitat)
            inicis_teorics += _comptar_inicis_franja(index_teoric.get(clau, []))
            inicis_lliures += _comptar_inicis_franja(index_real.get(clau, []))
        inici = d0_min + timedelta(days=fase.dia_min)
        fi = d0_max + timedelta(days=fase.dia_max)
        percentatge = (
            round(
                max(0.0, min(100.0, (1.0 - inicis_lliures / inicis_teorics) * 100.0)),
                1,
            )
            if inicis_teorics > 0
            else 0.0
        )
        files.append({
            "id_fase": fase.id_fase,
            "nom_fase": fase.nom_fase,
            "inici": inici.isoformat(),
            "fi": fi.isoformat(),
            "inicis_teorics": inicis_teorics,
            "inicis_lliures": inicis_lliures,
            "percentatge_ocupacio": percentatge,
        })
    return files


def avaluar_viabilitat_pacient(
    estudi: Estudi,
    id_protocol: str,
    pacient: Pacient,
) -> Dict[str, Any]:
    """Calcula la dificultat i viabilitat d'inserir `pacient` sobre l'agenda actual de `estudi`."""
    protocol = _obtenir_protocol(estudi, id_protocol)
    te_tau = bool(pacient.accepta_tau and pacient.elegible_tau)
    pacient_eval = _clonar_pacient_per_avaluacio(pacient, id_protocol)

    index_teoric = _generar_index_teoric(estudi, protocol, pacient_eval)
    index_real = _generar_index_real(estudi, protocol, pacient_eval)

    (
        tasques_sense_franja, tasques_critiques, total_teoric, total_real
    ) = _comparar_index_viabilitat(
        protocol, pacient_eval, index_teoric, index_real, te_tau
    )

    metriques = calcular_index_dificultat(pacient_eval, protocol, index_real)
    percentatge_ocupacio = round(
        max(0.0, min(100.0, (1.0 - total_real / max(1, total_teoric)) * 100.0)),
        1,
    )
    ocupacio_per_fase = _calcular_ocupacio_per_fase(
        pacient_eval, protocol, index_teoric, index_real, te_tau
    )
    nivell, resum = _classificar_viabilitat(
        metriques, percentatge_ocupacio, tasques_sense_franja
    )

    return {
        "id_pacient": pacient_eval.id_pacient,
        "id_protocol": id_protocol,
        "nivell_dificultat": nivell,
        "viabilitat_directa": len(tasques_sense_franja) == 0,
        "index_dificultat": metriques["index_dificultat"],
        "percentatge_franges_ocupades": percentatge_ocupacio,
        "ocupacio_per_fase": ocupacio_per_fase,
        "min_inicis_tasca": metriques["min_inicis_tasca"],
        "mitjana_inicis_tasca": metriques["mitjana_inicis"],
        "tasques_sense_franja": tasques_sense_franja,
        "tasques_critiques": sorted(
            tasques_critiques, key=lambda x: x["inicis_lliures"]
        ),
        "resum": resum,
    }

def _construir_resultat_insercio(
    solver: cp_model.CpSolver,
    variables: Dict[str, Any],
    pacients: List[Pacient],
    nou_pacient: Pacient,
    cites_ref: Dict[Tuple[str, str, str], Tuple[int, int]],
    status: int,
    mode_resolucio: str,
) -> Dict[str, Any]:
    cites_actualitzades = _extreure_cites_estudi(solver, variables, pacients)
    cites_noves = [
        c for c in cites_actualitzades if c.id_pacient == nou_pacient.id_pacient
    ]
    return {
        "estat": solver.StatusName(status),
        "mode_resolucio": mode_resolucio,
        "cites_protocol_actualitzades": cites_actualitzades,
        "cites_noves_pacient": cites_noves,
        "cites_mogudes": _detectar_cites_mogudes(cites_actualitzades, cites_ref),
    }

def inserir_pacient_protocol(
    estudi: Estudi,
    id_protocol: str,
    nou_pacient: Pacient,
    permetre_moure_existents: bool = True,
    temps_limit_segons: float = 90.0,
    perfil_defecte: Optional[str] = None,
    pes_estabilitat: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """Encaixa `nou_pacient` dins `id_protocol` aprofitant les `Cita` existents a `estudi`."""
    if pes_estabilitat is None:
        pes_estabilitat = PLANIFICACIO.pes_estabilitat

    protocol = _obtenir_protocol(estudi, id_protocol)
    pacients = _obtenir_pacients_protocol(estudi, id_protocol)
    franges = generar_finestres_valides(estudi, id_protocol, guardar_json_sortida=None)
    franges_index = _indexar_franges(franges)

    ids_antics = {
        p.id_pacient for p in pacients if p.id_pacient != nou_pacient.id_pacient
    }
    cites_existents = [c for c in estudi.llista_cites if c.id_pacient in ids_antics]
    cites_ref, fixades_estrictes = _calcular_referencies_i_fixacions(cites_existents, franges_index)

    solver, variables, mode_resolucio, status = _resoldre_amb_fixacions(
        pacients,
        protocol,
        franges_index,
        fixades_estrictes,
        cites_ref,
        permetre_moure_existents,
        temps_limit_segons,
        pes_estabilitat,
        "INSERCIO_DIRECTA_SENSE_CANVIS",
        "REAJUSTAMENT_MINIM_AMB_ESTABILITAT",
        perfil_defecte,
    )
    if solver is None or variables is None or status is None:
        logger.warning("No s'ha pogut inserir %s al protocol %s.", nou_pacient.id_pacient, id_protocol)
        return None

    return _construir_resultat_insercio(
        solver, variables, pacients, nou_pacient, cites_ref, status, mode_resolucio
    )

