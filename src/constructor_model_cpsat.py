from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from ortools.sat.python import cp_model

from src.config import (
    ESCALES_BASE,
    GRUPS_SALA_FIDELITAT,
    MINUT_INFORME_DISPONIBLE,
    PERFIL_DEFECTE,
    PERFILS_PACIENT,
    PLANIFICACIO,
)
from src.models import Cita, Pacient, Protocol
from src.suport_planificacio import IndexFranges, _es_factible
from src.utils import data_a_int, hhmm_to_min, int_a_data, min_to_hhmm

logger = logging.getLogger("neuro_ruta.scheduler.model")

SLOT_MINUTS = PLANIFICACIO.slot_minuts
MARGE_MATEIX_EDIFICI = PLANIFICACIO.marge_mateix_edifici_min
MARGE_CANVI_EDIFICI = PLANIFICACIO.marge_canvi_edifici_min
ESCALA_ESTABILITAT_DIA = PLANIFICACIO.escala_estabilitat_dia
ESCALA_ESTABILITAT_SLOT = PLANIFICACIO.escala_estabilitat_slot
ACTIVITAT_D0 = tuple(PLANIFICACIO.activitat_d0.split("-", 1))
ACTIVITAT_FINAL_FASE = PLANIFICACIO.activitat_final_fase
EDIFICI_REFERENCIA = PLANIFICACIO.edifici_referencia
TEMPS_MINIM_ETAPA = PLANIFICACIO.temps_minim_etapa_segons


def _obtenir_d0_preferit_int(pacient: Pacient) -> int:
    d0_pref = getattr(pacient, "d0_preferit", None)
    if d0_pref:
        return data_a_int(d0_pref)
    d_min, d_max = data_a_int(pacient.d0_min), data_a_int(pacient.d0_max)
    return d_min + (d_max - d_min) // 2

def _crear_variables_i_franges(
    model: cp_model.CpModel,
    pacients: List[Pacient],
    protocol: Protocol,
    franges_index: IndexFranges,
    fixades: Dict[Tuple[str, str, str], Tuple[int, int, int]],
) -> Dict[str, Any]:
    dia_var: Dict[Tuple[str, str, str], cp_model.IntVar] = {}
    slot_var: Dict[Tuple[str, str, str], cp_model.IntVar] = {}
    inici_var: Dict[Tuple[str, str, str], cp_model.IntVar] = {}
    fi_var: Dict[Tuple[str, str, str], cp_model.IntVar] = {}
    edifici_b_var: Dict[Tuple[str, str, str], cp_model.BoolVar] = {}
    intervals_per_recurs_dia: Dict[Tuple[str, int], List[cp_model.IntervalVar]] = defaultdict(list)
    seleccio_franges: Dict[Tuple[str, str, str], List[Tuple[cp_model.BoolVar, FranjaHoraria]]] = {}
    dies_candidats_tasca: Dict[Tuple[str, str, str], set] = {}
    tasques_per_pacient: Dict[str, List[Tuple[str, str, Any]]] = {}

    for p in pacients:
        p_id = p.id_pacient
        tasques_p = [
            (fase.id_fase, act.id_activitat, act)
            for fase in protocol.llista_fase
            for act in fase.llista_activitats
            if not (act.opcional and not (p.accepta_tau and p.elegible_tau))
        ]
        tasques_per_pacient[p_id] = tasques_p

        for id_fase, id_act, act in tasques_p:
            clau = (p_id, id_fase, id_act)
            candidats = franges_index.get(clau, [])
            if not candidats:
                raise ValueError(
                    f"El pacient {p_id} no té cap franja disponible per a {id_fase}-{id_act}."
                )

            durada = act.minuts_durada
            durada_slots_rec = (
                candidats[0].durada_reserva_recurs_min + SLOT_MINUTS - 1
            ) // SLOT_MINUTS
            dies_set = {data_a_int(c.dia) for c in candidats}
            dies_candidats_tasca[clau] = dies_set

            min_slot = (min(c.inici_min for c in candidats) + SLOT_MINUTS - 1) // SLOT_MINUTS
            max_slot = (max(c.fi_min for c in candidats) - durada) // SLOT_MINUTS

            d_v = model.NewIntVar(min(dies_set), max(dies_set), f"dia_{p_id}_{id_fase}_{id_act}")
            s_v = model.NewIntVar(min_slot, max_slot, f"slot_{p_id}_{id_fase}_{id_act}")
            i_v = model.NewIntVar(
                min_slot * SLOT_MINUTS,
                max_slot * SLOT_MINUTS,
                f"ini_{p_id}_{id_fase}_{id_act}",
            )
            f_v = model.NewIntVar(
                min_slot * SLOT_MINUTS + durada,
                max_slot * SLOT_MINUTS + durada,
                f"fi_{p_id}_{id_fase}_{id_act}",
            )
            ed_v = model.NewBoolVar(f"edifB_{p_id}_{id_fase}_{id_act}")

            model.Add(i_v == s_v * SLOT_MINUTS)
            model.Add(f_v == i_v + durada)

            dia_var[clau], slot_var[clau], inici_var[clau], fi_var[clau], edifici_b_var[clau] = d_v, s_v, i_v, f_v, ed_v

            per_dia_i_rec: Dict[Tuple[int, Tuple[str, ...]], List[FranjaHoraria]] = defaultdict(list)
            for cand in candidats:
                per_dia_i_rec[(data_a_int(cand.dia), tuple(cand.recursos_assignats))].append(cand)

            bools_tasca: List[cp_model.BoolVar] = []
            seleccio_franges[clau] = []

            for idx, ((d_cand, tupla_r), franges_cands) in enumerate(sorted(per_dia_i_rec.items())):
                b = model.NewBoolVar(f"sel_{p_id}_{id_fase}_{id_act}_{idx}")
                bools_tasca.append(b)
                seleccio_franges[clau].append((b, franges_cands[0]))

                model.Add(d_v == d_cand).OnlyEnforceIf(b)
                model.Add(
                    ed_v == int(EDIFICI_REFERENCIA in franges_cands[0].edificis)
                ).OnlyEnforceIf(b)

                if len(franges_cands) == 1:
                    model.Add(i_v >= franges_cands[0].inici_min).OnlyEnforceIf(b)
                    model.Add(f_v <= franges_cands[0].fi_min).OnlyEnforceIf(b)
                else:
                    sub_bools = []
                    for s_idx, c_sub in enumerate(franges_cands):
                        bs = model.NewBoolVar(f"sub_{p_id}_{id_fase}_{id_act}_{idx}_{s_idx}")
                        sub_bools.append(bs)
                        model.Add(i_v >= c_sub.inici_min).OnlyEnforceIf(bs)
                        model.Add(f_v <= c_sub.fi_min).OnlyEnforceIf(bs)
                    model.Add(sum(sub_bools) == b)

                for rec_id in tupla_r:
                    intervals_per_recurs_dia[(rec_id, d_cand)].append(
                        model.NewOptionalFixedSizeIntervalVar(
                            s_v, durada_slots_rec, b, f"int_{rec_id}_d{d_cand}_{p_id}_{id_fase}_{id_act}_{idx}"
                        )
                    )

            model.AddExactlyOne(bools_tasca)
            if clau in fixades:
                d_fix, s_fix, idx_fix = fixades[clau]
                model.Add(d_v == d_fix)
                model.Add(s_v == s_fix)
                model.Add(bools_tasca[idx_fix] == 1)

    return {
        "dia_var": dia_var,
        "slot_var": slot_var,
        "inici_var": inici_var,
        "fi_var": fi_var,
        "edifici_b_var": edifici_b_var,
        "intervals_per_recurs_dia": intervals_per_recurs_dia,
        "seleccio_franges": seleccio_franges,
        "dies_candidats_tasca": dies_candidats_tasca,
        "tasques_per_pacient": tasques_per_pacient,
    }

def _afegir_no_solapament_recursos(
    model: cp_model.CpModel,
    intervals_per_recurs_dia: Dict[Tuple[str, int], List[cp_model.IntervalVar]],
) -> None:
    for llista_ints in intervals_per_recurs_dia.values():
        if len(llista_ints) >= 2:
            model.AddNoOverlap(llista_ints)

def _afegir_finestres_d0_i_fases(
    model: cp_model.CpModel,
    p: Pacient,
    info_fases: Dict[str, Any],
    variables: Dict[str, Any],
) -> None:
    p_id = p.id_pacient
    dia_var = variables["dia_var"]
    tasques_p = variables["tasques_per_pacient"][p_id]

    d0_var = dia_var[(p_id, ACTIVITAT_D0[0], ACTIVITAT_D0[1])]
    model.AddLinearConstraint(d0_var, data_a_int(p.d0_min), data_a_int(p.d0_max))

    for id_fase, id_act, _ in tasques_p:
        fase_obj = info_fases[id_fase]
        model.Add(dia_var[(p_id, id_fase, id_act)] >= d0_var + fase_obj.dia_min)
        model.Add(dia_var[(p_id, id_fase, id_act)] <= d0_var + fase_obj.dia_max)

def _afegir_incompatibilitats_i_precedencies(
    model: cp_model.CpModel,
    p: Pacient,
    protocol: Protocol,
    variables: Dict[str, Any],
) -> None:
    p_id = p.id_pacient
    dia_var = variables["dia_var"]
    inici_var = variables["inici_var"]
    fi_var = variables["fi_var"]
    dies_candidats_tasca = variables["dies_candidats_tasca"]
    tasques_p = variables["tasques_per_pacient"][p_id]

    for f_id, a_id, act in tasques_p:
        c_dest = (p_id, f_id, a_id)
        for ref in act.incompatible_dia_amb:
            rf, ra = ref.split("-", 1)
            if (p_id, rf, ra) in dia_var:
                model.Add(dia_var[c_dest] != dia_var[(p_id, rf, ra)])

        for req in act.requereix:
            id_ref = req["id_prova"]
            rf, ra = id_ref.split("-", 1)
            c_orig = (p_id, rf, ra)
            if c_orig not in dia_var:
                continue

            prova_orig = protocol.obtenir_prova(id_ref)
            retard = prova_orig.dies_generacio_informe if (req.get("informe") and prova_orig) else 0
            dia_disponible = dia_var[c_orig] + retard
            hora_minima = MINUT_INFORME_DISPONIBLE if retard > 0 else fi_var[c_orig]

            model.Add(dia_var[c_dest] >= dia_disponible)
            if retard > 0 or dies_candidats_tasca[c_orig].intersection(dies_candidats_tasca[c_dest]):
                md = model.NewBoolVar(f"prec_{p_id}_{rf}_{ra}_{f_id}_{a_id}")
                model.Add(dia_var[c_dest] == dia_disponible).OnlyEnforceIf(md)
                model.Add(dia_var[c_dest] != dia_disponible).OnlyEnforceIf(md.Not())
                model.Add(inici_var[c_dest] >= hora_minima).OnlyEnforceIf(md)

def _afegir_ordre_diari_i_trasllats(
    model: cp_model.CpModel,
    p: Pacient,
    variables: Dict[str, Any],
) -> None:
    p_id = p.id_pacient
    dia_var = variables["dia_var"]
    inici_var = variables["inici_var"]
    fi_var = variables["fi_var"]
    edifici_b_var = variables["edifici_b_var"]
    dies_candidats_tasca = variables["dies_candidats_tasca"]
    tasques_p = variables["tasques_per_pacient"][p_id]

    for i in range(len(tasques_p)):
        f1, a1, act1 = tasques_p[i]
        c1 = (p_id, f1, a1)
        for j in range(i + 1, len(tasques_p)):
            f2, a2, act2 = tasques_p[j]
            c2 = (p_id, f2, a2)
            if not dies_candidats_tasca[c1].intersection(dies_candidats_tasca[c2]):
                continue

            mateix_dia = model.NewBoolVar(f"pmd_{p_id}_{f1}_{a1}_{f2}_{a2}")
            model.Add(dia_var[c1] == dia_var[c2]).OnlyEnforceIf(mateix_dia)
            model.Add(dia_var[c1] != dia_var[c2]).OnlyEnforceIf(mateix_dia.Not())

            t1_abans_t2 = model.NewBoolVar(f"ord_{p_id}_{f1}_{a1}_{f2}_{a2}")
            canvi_edif = model.NewBoolVar(f"ced_{p_id}_{f1}_{a1}_{f2}_{a2}")
            model.Add(edifici_b_var[c1] != edifici_b_var[c2]).OnlyEnforceIf(canvi_edif)
            model.Add(edifici_b_var[c1] == edifici_b_var[c2]).OnlyEnforceIf(canvi_edif.Not())

            for cond, c_a, c_b, desc in (
                (t1_abans_t2, c1, c2, act1.descans_posterior_min),
                (t1_abans_t2.Not(), c2, c1, act2.descans_posterior_min),
            ):
                if desc > 0:
                    model.Add(
                        inici_var[c_b] >= fi_var[c_a] + max(MARGE_CANVI_EDIFICI, desc)
                    ).OnlyEnforceIf([mateix_dia, cond])
                else:
                    model.Add(
                        inici_var[c_b] >= fi_var[c_a] + MARGE_CANVI_EDIFICI
                    ).OnlyEnforceIf([mateix_dia, cond, canvi_edif])
                    model.Add(
                        inici_var[c_b] >= fi_var[c_a] + MARGE_MATEIX_EDIFICI
                    ).OnlyEnforceIf([mateix_dia, cond, canvi_edif.Not()])

def _afegir_limit_minuts_dia(
    model: cp_model.CpModel,
    p: Pacient,
    variables: Dict[str, Any],
) -> None:
    p_id = p.id_pacient
    dia_var = variables["dia_var"]
    dies_candidats_tasca = variables["dies_candidats_tasca"]
    tasques_p = variables["tasques_per_pacient"][p_id]

    tasques_per_dia_cand: Dict[int, List[Tuple[str, str, int]]] = defaultdict(list)
    for f_id, a_id, act in tasques_p:
        for d_c in dies_candidats_tasca[(p_id, f_id, a_id)]:
            tasques_per_dia_cand[d_c].append((f_id, a_id, act.minuts_durada))

    for d, llista_td in tasques_per_dia_cand.items():
        if sum(x[2] for x in llista_td) <= p.temps_max_estudi:
            continue
        terms_actius = []
        for f_id, a_id, dur in llista_td:
            b_d = model.NewBoolVar(f"act_{p_id}_d{d}_{f_id}_{a_id}")
            model.Add(dia_var[(p_id, f_id, a_id)] == d).OnlyEnforceIf(b_d)
            model.Add(dia_var[(p_id, f_id, a_id)] != d).OnlyEnforceIf(b_d.Not())
            terms_actius.append(b_d * dur)
        model.Add(sum(terms_actius) <= p.temps_max_estudi)

def _afegir_restriccions_pacient(
    model: cp_model.CpModel,
    p: Pacient,
    protocol: Protocol,
    info_fases: Dict[str, Any],
    variables: Dict[str, Any],
) -> None:
    _afegir_finestres_d0_i_fases(model, p, info_fases, variables)
    _afegir_incompatibilitats_i_precedencies(model, p, protocol, variables)
    _afegir_ordre_diari_i_trasllats(model, p, variables)
    _afegir_limit_minuts_dia(model, p, variables)

@dataclass
class ContextDia:
    p_id: str
    dia: int
    tasques_dia: List[Tuple[str, str, int]]
    bools_dia: List[cp_model.BoolVar]
    actius_dia: List[Any]
    dia_presencial: cp_model.BoolVar
    inicis_dia: List[cp_model.IntVar]
    fins_dia: List[cp_model.IntVar]
    edifs_dia: List[cp_model.IntVar]

def _preparar_context_dies(
    model: cp_model.CpModel,
    p: Pacient,
    w: Dict[str, int],
    variables: Dict[str, Any],
) -> List[ContextDia]:
    p_id = p.id_pacient
    dia_var = variables["dia_var"]
    inici_var = variables["inici_var"]
    fi_var = variables["fi_var"]
    edifici_b_var = variables["edifici_b_var"]
    dies_candidats_tasca = variables["dies_candidats_tasca"]
    tasques_p = variables["tasques_per_pacient"][p_id]

    dies_amb_tasques: Dict[int, List[Tuple[str, str, int]]] = defaultdict(list)
    for f_id, a_id, act in tasques_p:
        for d_c in dies_candidats_tasca[(p_id, f_id, a_id)]:
            dies_amb_tasques[d_c].append((f_id, a_id, act.minuts_durada))

    contexts: List[ContextDia] = []
    for d, tasques_dia in dies_amb_tasques.items():
        bools_dia, actius_dia, inicis_dia, fins_dia, edifs_dia = [], [], [], [], []
        for f_id, a_id, dur in tasques_dia:
            c = (p_id, f_id, a_id)
            b_d = model.NewBoolVar(f"obj_{p_id}_d{d}_{f_id}_{a_id}")
            model.Add(dia_var[c] == d).OnlyEnforceIf(b_d)
            model.Add(dia_var[c] != d).OnlyEnforceIf(b_d.Not())
            bools_dia.append(b_d)
            actius_dia.append(b_d * dur)

            if len(tasques_dia) >= 2 and w["espera"] > 0:
                ini_d = model.NewIntVar(0, 1440, f"inid_{p_id}_d{d}_{f_id}_{a_id}")
                fi_d = model.NewIntVar(0, 1440, f"fid_{p_id}_d{d}_{f_id}_{a_id}")
                model.Add(ini_d == inici_var[c]).OnlyEnforceIf(b_d)
                model.Add(ini_d == 1440).OnlyEnforceIf(b_d.Not())
                model.Add(fi_d == fi_var[c]).OnlyEnforceIf(b_d)
                model.Add(fi_d == 0).OnlyEnforceIf(b_d.Not())
                inicis_dia.append(ini_d)
                fins_dia.append(fi_d)

            if len(tasques_dia) >= 2 and w["edifici"] > 0:
                ed_d = model.NewIntVar(0, 2, f"edd_{p_id}_d{d}_{f_id}_{a_id}")
                model.Add(ed_d == edifici_b_var[c] + 1).OnlyEnforceIf(b_d)
                model.Add(ed_d == 0).OnlyEnforceIf(b_d.Not())
                edifs_dia.append(ed_d)

        dia_presencial = model.NewBoolVar(f"pres_{p_id}_d{d}")
        model.Add(sum(bools_dia) >= 1).OnlyEnforceIf(dia_presencial)
        model.Add(sum(bools_dia) == 0).OnlyEnforceIf(dia_presencial.Not())

        contexts.append(
            ContextDia(
                p_id=p_id,
                dia=d,
                tasques_dia=tasques_dia,
                bools_dia=bools_dia,
                actius_dia=actius_dia,
                dia_presencial=dia_presencial,
                inicis_dia=inicis_dia,
                fins_dia=fins_dia,
                edifs_dia=edifs_dia,
            )
        )

    return contexts

def _objectiu_dies_presencials(
    w: Dict[str, int],
    contexts: List[ContextDia],
) -> List[Any]:
    if w["dies"] <= 0:
        return []
    return [
        ESCALES_BASE["dies"] * w["dies"] * ctx.dia_presencial
        for ctx in contexts
    ]

def _objectiu_canvi_edifici(
    model: cp_model.CpModel,
    w: Dict[str, int],
    contexts: List[ContextDia],
) -> List[Any]:
    if w["edifici"] <= 0:
        return []

    terms: List[Any] = []
    for ctx in contexts:
        if len(ctx.tasques_dia) < 2:
            continue
        te_b = model.NewBoolVar(f"teb_{ctx.p_id}_d{ctx.dia}")
        canvi_dia = model.NewBoolVar(f"ced_dia_{ctx.p_id}_d{ctx.dia}")
        max_ed = model.NewIntVar(0, 2, f"maxed_{ctx.p_id}_d{ctx.dia}")
        model.AddMaxEquality(max_ed, ctx.edifs_dia)
        model.Add(max_ed == 2).OnlyEnforceIf(te_b)
        model.Add(max_ed < 2).OnlyEnforceIf(te_b.Not())
        model.Add(sum(ctx.edifs_dia) < 2 * sum(ctx.bools_dia)).OnlyEnforceIf([te_b, canvi_dia])
        model.Add(sum(ctx.edifs_dia) == 2 * sum(ctx.bools_dia)).OnlyEnforceIf([te_b, canvi_dia.Not()])
        model.Add(canvi_dia == 0).OnlyEnforceIf(te_b.Not())
        terms.append(ESCALES_BASE["edifici"] * w["edifici"] * canvi_dia)

    return terms

def _objectiu_espera(
    model: cp_model.CpModel,
    w: Dict[str, int],
    contexts: List[ContextDia],
) -> List[Any]:
    if w["espera"] <= 0:
        return []

    terms: List[Any] = []
    for ctx in contexts:
        if len(ctx.tasques_dia) < 2:
            continue
        min_ini_dia = model.NewIntVar(0, 1440, f"minini_{ctx.p_id}_d{ctx.dia}")
        max_fi_dia = model.NewIntVar(0, 1440, f"maxfi_{ctx.p_id}_d{ctx.dia}")
        model.AddMinEquality(min_ini_dia, ctx.inicis_dia)
        model.AddMaxEquality(max_fi_dia, ctx.fins_dia)
        espera_dia = model.NewIntVar(0, 1440, f"esp_{ctx.p_id}_d{ctx.dia}")
        model.Add(espera_dia == (max_fi_dia - min_ini_dia) - sum(ctx.actius_dia)).OnlyEnforceIf(ctx.dia_presencial)
        model.Add(espera_dia == 0).OnlyEnforceIf(ctx.dia_presencial.Not())
        terms.append(ESCALES_BASE["espera"] * w["espera"] * espera_dia)

    return terms

def _objectiu_d0(
    model: cp_model.CpModel,
    p: Pacient,
    w: Dict[str, int],
    dia_var: Dict[Tuple[str, str, str], cp_model.IntVar],
) -> List[Any]:
    if w["d0"] <= 0:
        return []
    p_id = p.id_pacient
    desv_d0 = model.NewIntVar(0, 40, f"desv_d0_{p_id}")
    model.AddAbsEquality(
        desv_d0,
        dia_var[(p_id, ACTIVITAT_D0[0], ACTIVITAT_D0[1])]
        - _obtenir_d0_preferit_int(p),
    )
    return [ESCALES_BASE["d0"] * w["d0"] * desv_d0]

def _obtenir_pesos_pacient(
    p: Pacient,
    perfil_defecte: Optional[str],
    perfils_per_pacient: Optional[Dict[str, str]],
    pesos_custom: Optional[Dict[str, int]],
) -> Dict[str, int]:
    p_id = p.id_pacient
    nom_perfil = (
        (perfils_per_pacient or {}).get(p_id)
        or perfil_defecte
        or getattr(p, "perfil", None)
        or PERFIL_DEFECTE
    )
    return {
        **PERFILS_PACIENT.get(nom_perfil, PERFILS_PACIENT[PERFIL_DEFECTE]),
        **(pesos_custom or {}),
    }

def _objectiu_sales(
    model: cp_model.CpModel,
    p: Pacient,
    w: Dict[str, int],
    franges_index: IndexFranges,
    variables: Dict[str, Any],
) -> List[Any]:
    if w["sala"] <= 0:
        return []
    p_id = p.id_pacient
    seleccio_franges = variables["seleccio_franges"]
    tasques_p = variables["tasques_per_pacient"][p_id]
    terms: List[Any] = []

    recs = sorted({
        r
        for f_id, a_id, _ in tasques_p
        for c in franges_index[(p_id, f_id, a_id)]
        for r in c.recursos_assignats
    })
    rec_a_int = {r: idx for idx, r in enumerate(recs)}
    tasques_grup: Dict[str, List[Tuple[str, str]]] = defaultdict(list)
    sala_var: Dict[Tuple[str, str], cp_model.IntVar] = {}

    for f_id, a_id, act in tasques_p:
        grups = [g for g in act.grups_consultoris_simultanis if g in GRUPS_SALA_FIDELITAT]
        if not grups:
            continue
        tasques_grup[grups[0]].append((f_id, a_id))
        sv = model.NewIntVar(0, max(1, len(rec_a_int)), f"sala_{p_id}_{f_id}_{a_id}")
        sala_var[(f_id, a_id)] = sv
        for b, cand in seleccio_franges[(p_id, f_id, a_id)]:
            model.Add(sv == rec_a_int[cand.recursos_assignats[-1]]).OnlyEnforceIf(b)

    for grup_s, llista_t in tasques_grup.items():
        for k in range(len(llista_t) - 1):
            canvi_s = model.NewBoolVar(f"csala_{p_id}_{grup_s}_{k}")
            model.Add(sala_var[llista_t[k]] != sala_var[llista_t[k + 1]]).OnlyEnforceIf(canvi_s)
            model.Add(sala_var[llista_t[k]] == sala_var[llista_t[k + 1]]).OnlyEnforceIf(canvi_s.Not())
            terms.append(ESCALES_BASE["sala"] * w["sala"] * canvi_s)

    return terms

def _objectiu_respiracio(
    model: cp_model.CpModel,
    p: Pacient,
    w: Dict[str, int],
    variables: Dict[str, Any],
) -> List[Any]:
    if w["respir"] <= 0:
        return []
    p_id = p.id_pacient
    dia_var = variables["dia_var"]
    inici_var = variables["inici_var"]
    fi_var = variables["fi_var"]
    dies_candidats_tasca = variables["dies_candidats_tasca"]
    tasques_p = variables["tasques_per_pacient"][p_id]
    terms: List[Any] = []

    for i, (f1, a1, act1) in enumerate(tasques_p):
        if act1.minuts_durada < 75:
            continue
        c1 = (p_id, f1, a1)
        for j, (f2, a2, _) in enumerate(tasques_p):
            c2 = (p_id, f2, a2)
            if i == j or not dies_candidats_tasca[c1].intersection(dies_candidats_tasca[c2]):
                continue
            ambdos_r = model.NewBoolVar(f"ramb_{p_id}_{f1}_{a1}_{f2}_{a2}")
            model.Add(dia_var[c1] == dia_var[c2]).OnlyEnforceIf(ambdos_r)
            model.Add(inici_var[c2] >= fi_var[c1]).OnlyEnforceIf(ambdos_r)
            deficit = model.NewIntVar(0, 30, f"defresp_{p_id}_{f1}_{a1}_{f2}_{a2}")
            model.Add(deficit >= 30 - (inici_var[c2] - fi_var[c1])).OnlyEnforceIf(ambdos_r)
            terms.append(ESCALES_BASE["respir"] * w["respir"] * deficit)

    return terms

def _objectiu_span_fase(
    model: cp_model.CpModel,
    p: Pacient,
    w: Dict[str, int],
    protocol: Protocol,
    variables: Dict[str, Any],
) -> List[Any]:
    if w["span_fase"] <= 0:
        return []
    p_id = p.id_pacient
    dia_var = variables["dia_var"]
    tasques_p = variables["tasques_per_pacient"][p_id]
    terms: List[Any] = []

    for fase_obj in protocol.llista_fase:
        f_id = fase_obj.id_fase
        dies_fase = [dia_var[(p_id, f_id, a_id)] for f, a_id, _ in tasques_p if f == f_id]
        if (
            len(dies_fase) >= 2
            and (p_id, f_id, ACTIVITAT_FINAL_FASE) in dia_var
        ):
            min_d_fase = model.NewIntVar(0, 450, f"mindf_{p_id}_{f_id}")
            model.AddMinEquality(min_d_fase, dies_fase)
            span_f = model.NewIntVar(0, 60, f"spanf_{p_id}_{f_id}")
            model.Add(
                span_f
                == dia_var[(p_id, f_id, ACTIVITAT_FINAL_FASE)] - min_d_fase
            )
            terms.append(ESCALES_BASE["span_fase"] * w["span_fase"] * span_f)

    return terms

def _objectiu_estabilitat(
    model: cp_model.CpModel,
    cites_ref: Optional[Dict[Tuple[str, str, str], Tuple[int, int]]],
    pes_estabilitat: int,
    variables: Dict[str, Any],
) -> List[Any]:
    if not cites_ref or pes_estabilitat <= 0:
        return []
    dia_var = variables["dia_var"]
    slot_var = variables["slot_var"]
    terms: List[Any] = []
    variables.setdefault("mogut_dia_vars", [])
    variables.setdefault("mogut_slot_vars", [])

    for clau, (d_ref, s_ref) in cites_ref.items():
        if clau not in dia_var:
            continue
        mogut_dia = model.NewBoolVar(f"stab_d_{clau[0]}_{clau[1]}_{clau[2]}")
        mogut_slot = model.NewBoolVar(f"stab_s_{clau[0]}_{clau[1]}_{clau[2]}")
        model.Add(dia_var[clau] != d_ref).OnlyEnforceIf(mogut_dia)
        model.Add(dia_var[clau] == d_ref).OnlyEnforceIf(mogut_dia.Not())
        model.Add(slot_var[clau] != s_ref).OnlyEnforceIf(mogut_slot)
        model.Add(slot_var[clau] == s_ref).OnlyEnforceIf(mogut_slot.Not())
        variables["mogut_dia_vars"].append(mogut_dia)
        variables["mogut_slot_vars"].append(mogut_slot)
        terms.append(pes_estabilitat * ESCALA_ESTABILITAT_DIA * mogut_dia)
        terms.append(pes_estabilitat * ESCALA_ESTABILITAT_SLOT * mogut_slot)

    return terms

def _afegir_objectiu(
    model: cp_model.CpModel,
    pacients: List[Pacient],
    protocol: Protocol,
    franges_index: IndexFranges,
    variables: Dict[str, Any],
    perfil_defecte: Optional[str],
    perfils_per_pacient: Optional[Dict[str, str]],
    pesos_custom: Optional[Dict[str, int]],
    cites_referencia_estabilitat: Optional[Dict[Tuple[str, str, str], Tuple[int, int]]],
    pes_estabilitat: int,
    nomes_estabilitat: bool = False,
) -> None:
    dia_var = variables["dia_var"]
    objectiu_terms: List[Any] = []

    if not nomes_estabilitat:
        for p in pacients:
            w = _obtenir_pesos_pacient(p, perfil_defecte, perfils_per_pacient, pesos_custom)
            objectiu_terms.extend(_objectiu_d0(model, p, w, dia_var))
            contexts = _preparar_context_dies(model, p, w, variables)
            objectiu_terms.extend(_objectiu_dies_presencials(w, contexts))
            objectiu_terms.extend(_objectiu_canvi_edifici(model, w, contexts))
            objectiu_terms.extend(_objectiu_espera(model, w, contexts))
            objectiu_terms.extend(_objectiu_sales(model, p, w, franges_index, variables))
            objectiu_terms.extend(_objectiu_respiracio(model, p, w, variables))
            objectiu_terms.extend(_objectiu_span_fase(model, p, w, protocol, variables))

    objectiu_terms.extend(
        _objectiu_estabilitat(model, cites_referencia_estabilitat, pes_estabilitat, variables)
    )

    if objectiu_terms:
        model.Minimize(sum(objectiu_terms))

def _construir_model_base(
    pacients: List[Pacient],
    protocol: Protocol,
    franges_index: IndexFranges,
    incloure_objectiu: bool = True,
    perfil_defecte: Optional[str] = None,
    perfils_per_pacient: Optional[Dict[str, str]] = None,
    pesos_custom: Optional[Dict[str, int]] = None,
    assignacions_fixades: Optional[Dict[Tuple[str, str, str], Tuple[int, int, int]]] = None,
    cites_referencia_estabilitat: Optional[Dict[Tuple[str, str, str], Tuple[int, int]]] = None,
    pes_estabilitat: int = PLANIFICACIO.pes_estabilitat,
    nomes_estabilitat: bool = False,
    max_moguts: Optional[int] = None,
) -> Tuple[cp_model.CpModel, Dict[str, Any]]:
    """Construeix el model CP-SAT base per a un conjunt de pacients."""
    model = cp_model.CpModel()
    variables = _crear_variables_i_franges(
        model, pacients, protocol, franges_index, assignacions_fixades or {}
    )

    _afegir_no_solapament_recursos(model, variables["intervals_per_recurs_dia"])

    info_fases = {f.id_fase: f for f in protocol.llista_fase}
    for p in pacients:
        _afegir_restriccions_pacient(model, p, protocol, info_fases, variables)

    if incloure_objectiu:
        _afegir_objectiu(
            model,
            pacients,
            protocol,
            franges_index,
            variables,
            perfil_defecte,
            perfils_per_pacient,
            pesos_custom,
            cites_referencia_estabilitat,
            pes_estabilitat,
            nomes_estabilitat=nomes_estabilitat,
        )

    if max_moguts is not None and variables.get("mogut_dia_vars"):
        model.Add(sum(variables["mogut_dia_vars"]) <= max_moguts)

    return model, variables

def _obtenir_franja_escollida(
    solver: cp_model.CpSolver, vars_dict: Dict[str, Any], clau: Tuple[str, str, str]
) -> Tuple[int, FranjaHoraria]:
    return next((idx, f) for idx, (b, f) in enumerate(vars_dict["seleccio_franges"][clau]) if solver.Value(b) == 1)

def _extreure_assignacions(
    solver: cp_model.CpSolver, vars_dict: Dict[str, Any]
) -> Dict[Tuple[str, str, str], Tuple[int, int, int]]:
    return {
        clau: (solver.Value(d_v), solver.Value(vars_dict["slot_var"][clau]), _obtenir_franja_escollida(solver, vars_dict, clau)[0])
        for clau, d_v in vars_dict["dia_var"].items()
    }

def _aplicar_hints(
    assignacions: Dict[Tuple[str, str, str], Tuple[int, int, int]],
    model: cp_model.CpModel,
    vars_dict: Dict[str, Any],
) -> None:
    for clau, (d_val, s_val, idx_franja) in assignacions.items():
        if clau in vars_dict["dia_var"]:
            model.AddHint(vars_dict["dia_var"][clau], d_val)
            model.AddHint(vars_dict["slot_var"][clau], s_val)
            model.AddHint(vars_dict["seleccio_franges"][clau][idx_franja][0], 1)

def _executar_solver(model: cp_model.CpModel, temps_segons: float) -> Tuple[cp_model.CpSolver, int]:
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = temps_segons
    solver.parameters.num_search_workers = 8
    return solver, solver.Solve(model)

def _prohibir_assignacio(
    model: cp_model.CpModel,
    variables: Dict[str, Any],
    clau: Tuple[str, str, str],
    assignacio: Tuple[int, int],
) -> None:
    """Impedeix que la tasca `clau` torni exactament al dia i slot indicats."""
    if clau not in variables["dia_var"]:
        return

    d_old, s_old = assignacio
    mateix_dia = model.NewBoolVar(f"no_rep_dia_{clau[0]}_{clau[1]}_{clau[2]}")
    mateix_slot = model.NewBoolVar(f"no_rep_slot_{clau[0]}_{clau[1]}_{clau[2]}")
    model.Add(variables["dia_var"][clau] == d_old).OnlyEnforceIf(mateix_dia)
    model.Add(variables["dia_var"][clau] != d_old).OnlyEnforceIf(mateix_dia.Not())
    model.Add(variables["slot_var"][clau] == s_old).OnlyEnforceIf(mateix_slot)
    model.Add(variables["slot_var"][clau] != s_old).OnlyEnforceIf(mateix_slot.Not())
    model.AddBoolOr([mateix_dia.Not(), mateix_slot.Not()])

def _construir_i_resoldre(
    pacients: List[Pacient],
    protocol: Protocol,
    franges_index: IndexFranges,
    temps_segons: float,
    perfil_defecte: Optional[str] = None,
    perfils_per_pacient: Optional[Dict[str, str]] = None,
    pesos_custom: Optional[Dict[str, int]] = None,
    fixades_estrictes: Optional[Dict[Tuple[str, str, str], Tuple[int, int, int]]] = None,
    cites_ref: Optional[Dict[Tuple[str, str, str], Tuple[int, int]]] = None,
    pes_estabilitat: int = 0,
    prohibit_assignacio: Optional[Tuple[Tuple[str, str, str], Tuple[int, int]]] = None,
    hints: Optional[Dict[Tuple[str, str, str], Tuple[int, int, int]]] = None,
    incloure_objectiu: bool = True,
    nomes_estabilitat: bool = False,
    max_moguts: Optional[int] = None,
) -> Tuple[cp_model.CpSolver, Dict[str, Any], int]:
    model, variables = _construir_model_base(
        pacients,
        protocol,
        franges_index,
        incloure_objectiu=incloure_objectiu,
        perfil_defecte=perfil_defecte,
        perfils_per_pacient=perfils_per_pacient,
        pesos_custom=pesos_custom,
        assignacions_fixades=fixades_estrictes or {},
        cites_referencia_estabilitat=cites_ref,
        pes_estabilitat=pes_estabilitat,
        nomes_estabilitat=nomes_estabilitat,
        max_moguts=max_moguts,
    )
    if prohibit_assignacio is not None:
        _prohibir_assignacio(model, variables, *prohibit_assignacio)
    if hints:
        _aplicar_hints(hints, model, variables)
    solver, status = _executar_solver(model, temps_segons)
    return solver, variables, status

def _resoldre_amb_fixacions(
    pacients: List[Pacient],
    protocol: Protocol,
    franges_index: IndexFranges,
    fixades_estrictes: Dict[Tuple[str, str, str], Tuple[int, int, int]],
    cites_ref: Dict[Tuple[str, str, str], Tuple[int, int]],
    permetre_moure_existents: bool,
    temps_limit_segons: float,
    pes_estabilitat: int,
    mode_estricte: str,
    mode_flexible: str,
    perfil_defecte: Optional[str] = None,
    prohibit_assignacio: Optional[Tuple[Tuple[str, str, str], Tuple[int, int]]] = None,
) -> Tuple[Optional[cp_model.CpSolver], Optional[Dict[str, Any]], Optional[str], Optional[int]]:
    """Resol primer amb cites fixades i, si cal, amb estabilitat."""
    solver, variables, status = _construir_i_resoldre(
        pacients,
        protocol,
        franges_index,
        min(TEMPS_MINIM_ETAPA, temps_limit_segons * 0.35),
        perfil_defecte=perfil_defecte,
        fixades_estrictes=fixades_estrictes,
        prohibit_assignacio=prohibit_assignacio,
    )
    if _es_factible(status):
        return solver, variables, mode_estricte, status

    if not permetre_moure_existents:
        logger.warning("Sense solució sense moure cites existents (%s).", solver.StatusName(status))
        return None, None, None, None

    logger.info("Reajustant calendari amb pes_estabilitat=%d...", pes_estabilitat)
    temps_restant = max(TEMPS_MINIM_ETAPA, temps_limit_segons - solver.WallTime())

    # Fase A: minimitzar NOMÉS els canvis (sense SOFT) per trobar una solució
    # factible que mogui el mínim de cites possible.
    solver_a, vars_a, status_a = _construir_i_resoldre(
        pacients,
        protocol,
        franges_index,
        min(temps_restant * 0.5, 60.0),
        perfil_defecte=perfil_defecte,
        cites_ref=cites_ref,
        pes_estabilitat=pes_estabilitat,
        nomes_estabilitat=True,
        prohibit_assignacio=prohibit_assignacio,
        hints=fixades_estrictes,
    )
    if not _es_factible(status_a):
        return None, None, None, None

    moguts = sum(solver_a.Value(v) for v in vars_a.get("mogut_dia_vars", []))

    # Fase B: optimitzar el SOFT mantenint els canvis dins del mínim trobat.
    temps_b = max(TEMPS_MINIM_ETAPA, temps_restant - solver_a.WallTime())
    solver_b, vars_b, status_b = _construir_i_resoldre(
        pacients,
        protocol,
        franges_index,
        temps_b,
        perfil_defecte=perfil_defecte,
        cites_ref=cites_ref,
        pes_estabilitat=pes_estabilitat,
        max_moguts=moguts,
        prohibit_assignacio=prohibit_assignacio,
        hints=fixades_estrictes,
    )
    if _es_factible(status_b):
        return solver_b, vars_b, mode_flexible, status_b

    # Si la fase B no acaba, ens quedem amb la solució de la fase A.
    return solver_a, vars_a, mode_flexible, status_a

def _extreure_cites_estudi(
    solver: cp_model.CpSolver, variables: Dict[str, Any], pacients: List[Pacient]
) -> List[Cita]:
    cites: List[Cita] = []
    for p in pacients:
        for id_fase, id_act, act in variables["tasques_per_pacient"][p.id_pacient]:
            clau = (p.id_pacient, id_fase, id_act)
            _, franja = _obtenir_franja_escollida(solver, variables, clau)
            cites.append(
                Cita(
                    id_consultori=";".join(franja.recursos_assignats),
                    id_pacient=p.id_pacient,
                    id_prova=act.id_prova,
                    dia=int_a_data(solver.Value(variables["dia_var"][clau])),
                    hora_inici=min_to_hhmm(solver.Value(variables["inici_var"][clau])),
                    hora_fi=min_to_hhmm(solver.Value(variables["fi_var"][clau])),
                )
            )
    return cites

