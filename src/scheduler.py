from __future__ import annotations
import argparse
import json
import logging
import warnings
from dataclasses import dataclass
from typing import List, Dict, Tuple, Any, Optional
from ortools.sat.python import cp_model

from src.models import Pacient, Protocol, Cita, Estudi
from src.preparar_forats import generar_finestres_valides, ForatValid
from src.utils import resol_ruta, data_a_int, int_a_data, min_to_hhmm, hhmm_to_min

logger = logging.getLogger("neuro_ruta.scheduler")

ORDRE_FASES = ["S", "B", "W4", "W8", "W12", "W16", "W20", "W24"]
MINUT_INFORME_DISPONIBLE = 8 * 60  # 08:00 del matí (Regla R09)
GRUPS_SALA_FIDELITAT = {"CONS", "BOX", "SALA_NPS", "CADIRA"}

PERFILS_PACIENT: Dict[str, Dict[str, int]] = {
    "treballador": {
        "dies": 10,
        "d0": 6,
        "edifici": 5,
        "espera": 9,
        "sala": 2,
        "respir": 0,
        "span_fase": 9,
    },
    "jubilat": {
        "dies": 3,
        "d0": 5,
        "edifici": 9,
        "espera": 3,
        "sala": 8,
        "respir": 9,
        "span_fase": 3,
    },
    "equilibrat": {
        "dies": 6,
        "d0": 5,
        "edifici": 5,
        "espera": 5,
        "sala": 4,
        "respir": 3,
        "span_fase": 5,
    },
}

ESCALES_BASE: Dict[str, int] = {
    "dies": 1000,
    "d0": 150,
    "edifici": 80,
    "espera": 2,
    "sala": 50,
    "respir": 4,
    "span_fase": 40,
}


@dataclass(frozen=True)
class Informe:
    id_informe: str
    id_fase: str
    id_activitat_origen: str
    dies_retard: int
    minut_disponible: int = MINUT_INFORME_DISPONIBLE


def construir_informes(protocol: Protocol) -> List[Informe]:
    informes: List[Informe] = []
    for fase in protocol.llista_fase:
        for act in fase.llista_activitats:
            if act.dies_generacio_informe > 0:
                informes.append(
                    Informe(
                        id_informe=act.id_prova,
                        id_fase=fase.id_fase,
                        id_activitat_origen=act.id_activitat,
                        dies_retard=act.dies_generacio_informe,
                    )
                )
    return informes


def _obtenir_d0_preferit_int(pacient: Pacient) -> int:
    d0_pref = getattr(pacient, "d0_preferit", None)
    if d0_pref:
        return data_a_int(d0_pref)
    d_min = data_a_int(pacient.d0_min)
    d_max = data_a_int(pacient.d0_max)
    return d_min + (d_max - d_min) // 2


def calcular_index_dificultat(
    pacient: Pacient,
    protocol: Protocol,
    forats_index: Dict[Tuple[str, str, str], List[ForatValid]],
) -> Dict[str, Any]:
    """
    Calcula un índex numèric de dificultat de planificació (més alt = més difícil/restringit)
    combinant:
      1. Càrrega de proves crítiques (PET tau opcional + PET amiloide + RMs).
      2. Estretor de la finestra D0 [d0_min, d0_max].
      3. Disponibilitat horària i dies de la setmana del pacient.
      4. Escassetat de forats candidats a la tasca més crítica (coll d'ampolla).
      5. Límit diari actiu (temps_max_estudi).
    """
    p_id = pacient.id_pacient
    te_tau = bool(pacient.accepta_tau and pacient.elegible_tau)
    num_pets = 3 if te_tau else 1
    num_rms = 4

    finestra_d0_dies = max(1, data_a_int(pacient.d0_max) - data_a_int(pacient.d0_min) + 1)
    dies_setmana = max(1, sum(1 for d in pacient.dies_setmana_disponibles if d))
    hores_dia = 6.0
    if pacient.hora_inicial and pacient.hora_final:
        hores_dia = max(1.0, (hhmm_to_min(pacient.hora_final) - hhmm_to_min(pacient.hora_inicial)) / 60.0)

    forats_per_tasca_counts: List[int] = []
    for fase in protocol.llista_fase:
        for act in fase.llista_activitats:
            if act.opcional and not te_tau:
                continue
            n_cands = len(forats_index.get((p_id, fase.id_fase, act.id_activitat), []))
            forats_per_tasca_counts.append(n_cands)

    min_forats_tasca = min(forats_per_tasca_counts) if forats_per_tasca_counts else 0
    mitjana_forats = (sum(forats_per_tasca_counts) / len(forats_per_tasca_counts)) if forats_per_tasca_counts else 0.0

    score_critiques = (num_pets * 35.0) + (num_rms * 10.0)
    score_finestra = 120.0 / finestra_d0_dies
    score_disp = 250.0 / (dies_setmana * hores_dia)
    score_escassetat = 500.0 / max(1.0, float(min_forats_tasca))
    score_fatiga = max(0.0, (240 - pacient.temps_max_estudi) * 0.5)

    index_total = round(score_critiques + score_finestra + score_disp + score_escassetat + score_fatiga, 2)

    return {
        "id_pacient": p_id,
        "index_dificultat": index_total,
        "tau": te_tau,
        "finestra_d0_dies": finestra_d0_dies,
        "dies_setmana": dies_setmana,
        "hores_dia": round(hores_dia, 1),
        "min_forats_tasca": min_forats_tasca,
        "mitjana_forats": round(mitjana_forats, 1),
        "max_min_dia": pacient.temps_max_estudi,
    }


def ordenar_pacients_per_index(
    pacients: List[Pacient],
    protocol: Protocol,
    forats_index: Dict[Tuple[str, str, str], List[ForatValid]],
    estrategia: str = "facil_primer",
) -> Tuple[List[Pacient], List[Dict[str, Any]]]:
    """
    Ordena els pacients segons l'estratègia escollida:
      - 'facil_primer': de menor a major index_dificultat (col·loca ràpidament el màxim de pacients).
      - 'dificil_primer': de major a menor index_dificultat (prioritza els casos més restringits/Tau).
      - 'id': ordre original (P001..P010).
    """
    metriques = [calcular_index_dificultat(p, protocol, forats_index) for p in pacients]
    mapa_metriques = {m["id_pacient"]: m for m in metriques}

    if estrategia == "facil_primer":
        ordenats = sorted(pacients, key=lambda p: mapa_metriques[p.id_pacient]["index_dificultat"])
    elif estrategia == "dificil_primer":
        ordenats = sorted(pacients, key=lambda p: mapa_metriques[p.id_pacient]["index_dificultat"], reverse=True)
    else:
        ordenats = list(pacients)

    metriques_ordenades = [mapa_metriques[p.id_pacient] for p in ordenats]
    return ordenats, metriques_ordenades


def _construir_model_base(
    pacients: List[Pacient],
    protocol: Protocol,
    forats_index: Dict[Tuple[str, str, str], List[ForatValid]],
    incloure_objectiu: bool = True,
    perfil_defecte: str = "equilibrat",
    perfils_per_pacient: Optional[Dict[str, str]] = None,
    pesos_custom: Optional[Dict[str, int]] = None,
    assignacions_fixades: Optional[Dict[Tuple[str, str, str], Tuple[int, int, int]]] = None,
) -> Tuple[cp_model.CpModel, Dict[str, Any]]:
    info_fases: Dict[str, Any] = {f.id_fase: f for f in protocol.llista_fase}
    informes_protocol = construir_informes(protocol)
    fixades = assignacions_fixades or {}

    model = cp_model.CpModel()

    dia_var: Dict[Tuple[str, str, str], cp_model.IntVar] = {}
    slot_var: Dict[Tuple[str, str, str], cp_model.IntVar] = {}
    inici_var: Dict[Tuple[str, str, str], cp_model.IntVar] = {}
    fi_var: Dict[Tuple[str, str, str], cp_model.IntVar] = {}
    edifici_b_var: Dict[Tuple[str, str, str], cp_model.BoolVar] = {}

    intervals_per_recurs_dia: Dict[Tuple[str, int], List[cp_model.IntervalVar]] = {}
    seleccio_forats: Dict[Tuple[str, str, str], List[Tuple[cp_model.BoolVar, ForatValid]]] = {}
    dies_candidats_tasca: Dict[Tuple[str, str, str], set] = {}
    tasques_per_pacient: Dict[str, List[Tuple[str, str, Any]]] = {}

    for p in pacients:
        p_id = p.id_pacient
        tasques_p: List[Tuple[str, str, Any]] = []
        for fase in protocol.llista_fase:
            for act in fase.llista_activitats:
                if act.opcional and not (p.accepta_tau and p.elegible_tau):
                    continue
                tasques_p.append((fase.id_fase, act.id_activitat, act))
        tasques_per_pacient[p_id] = tasques_p

        for id_fase, id_act, act in tasques_p:
            clau = (p_id, id_fase, id_act)
            candidats = forats_index.get(clau, [])
            if not candidats:
                raise ValueError(f"El pacient {p_id} no té cap forat disponible per a {id_fase}-{id_act}.")

            durada = act.minuts_durada
            durada_slots_rec = (candidats[0].durada_reserva_recurs_min + 4) // 5
            dies_set = {data_a_int(c.dia) for c in candidats}
            dies_candidats_tasca[clau] = dies_set
            min_dia, max_dia = min(dies_set), max(dies_set)
            min_ini = min(c.inici_min for c in candidats)
            max_fi = max(c.fi_min for c in candidats)

            min_slot = (min_ini + 4) // 5
            max_slot = (max_fi - durada) // 5

            d_v = model.NewIntVar(min_dia, max_dia, f"dia_{p_id}_{id_fase}_{id_act}")
            s_v = model.NewIntVar(min_slot, max_slot, f"slot_{p_id}_{id_fase}_{id_act}")
            i_v = model.NewIntVar(min_slot * 5, max_slot * 5, f"ini_{p_id}_{id_fase}_{id_act}")
            f_v = model.NewIntVar(min_slot * 5 + durada, max_slot * 5 + durada, f"fi_{p_id}_{id_fase}_{id_act}")
            ed_v = model.NewBoolVar(f"edifB_{p_id}_{id_fase}_{id_act}")

            model.Add(i_v == s_v * 5)
            model.Add(f_v == i_v + durada)

            dia_var[clau] = d_v
            slot_var[clau] = s_v
            inici_var[clau] = i_v
            fi_var[clau] = f_v
            edifici_b_var[clau] = ed_v

            per_dia_i_rec: Dict[Tuple[int, Tuple[str, ...]], List[ForatValid]] = {}
            for cand in candidats:
                per_dia_i_rec.setdefault((data_a_int(cand.dia), tuple(cand.recursos_assignats)), []).append(cand)

            bools_tasca: List[cp_model.BoolVar] = []
            seleccio_forats[clau] = []

            for idx, ((d_cand, tupla_r), franges_cands) in enumerate(sorted(per_dia_i_rec.items())):
                b = model.NewBoolVar(f"sel_{p_id}_{id_fase}_{id_act}_{idx}")
                bools_tasca.append(b)
                seleccio_forats[clau].append((b, franges_cands[0]))

                model.Add(d_v == d_cand).OnlyEnforceIf(b)
                es_edif_b = 1 if "B" in franges_cands[0].edificis else 0
                model.Add(ed_v == es_edif_b).OnlyEnforceIf(b)

                if len(franges_cands) == 1:
                    c0 = franges_cands[0]
                    model.Add(i_v >= c0.inici_min).OnlyEnforceIf(b)
                    model.Add(f_v <= c0.fi_min).OnlyEnforceIf(b)
                else:
                    sub_bools = []
                    for s_idx, c_sub in enumerate(franges_cands):
                        bs = model.NewBoolVar(f"sub_{p_id}_{id_fase}_{id_act}_{idx}_{s_idx}")
                        sub_bools.append(bs)
                        model.Add(i_v >= c_sub.inici_min).OnlyEnforceIf(bs)
                        model.Add(f_v <= c_sub.fi_min).OnlyEnforceIf(bs)
                    model.Add(sum(sub_bools) == b)

                for rec_id in tupla_r:
                    int_rec = model.NewOptionalFixedSizeIntervalVar(
                        s_v, durada_slots_rec, b, f"int_{rec_id}_d{d_cand}_{p_id}_{id_fase}_{id_act}_{idx}"
                    )
                    intervals_per_recurs_dia.setdefault((rec_id, d_cand), []).append(int_rec)

            model.AddExactlyOne(bools_tasca)

            if clau in fixades:
                d_fix, s_fix, idx_fix = fixades[clau]
                model.Add(d_v == d_fix)
                model.Add(s_v == s_fix)
                model.Add(bools_tasca[idx_fix] == 1)

    for (rec_id, d_cand), llista_ints in intervals_per_recurs_dia.items():
        if len(llista_ints) >= 2:
            model.AddNoOverlap(llista_ints)

    for p in pacients:
        p_id = p.id_pacient
        tasques_p = tasques_per_pacient[p_id]

        dia_informe_var: Dict[str, cp_model.IntVar] = {}
        min_informe_var: Dict[str, cp_model.IntVar] = {}
        for inf in informes_protocol:
            clau_orig = (p_id, inf.id_fase, inf.id_activitat_origen)
            if clau_orig in dia_var:
                df_v = model.NewIntVar(0, 450, f"dinf_{p_id}_{inf.id_informe}")
                mf_v = model.NewIntVar(0, 1440, f"minf_{p_id}_{inf.id_informe}")
                model.Add(df_v == dia_var[clau_orig] + inf.dies_retard)
                model.Add(mf_v == inf.minut_disponible)
                dia_informe_var[inf.id_informe] = df_v
                min_informe_var[inf.id_informe] = mf_v

        d0_var = dia_var[(p_id, "B", "A09")]
        model.Add(d0_var >= data_a_int(p.d0_min))
        model.Add(d0_var <= data_a_int(p.d0_max))

        for id_fase, id_act, _ in tasques_p:
            fase_obj = info_fases[id_fase]
            model.Add(dia_var[(p_id, id_fase, id_act)] >= d0_var + fase_obj.dia_min)
            model.Add(dia_var[(p_id, id_fase, id_act)] <= d0_var + fase_obj.dia_max)

        def _prec_tasques(t1: Tuple[str, str, str], t2: Tuple[str, str, str]):
            if t1 not in dia_var or t2 not in dia_var:
                return
            model.Add(dia_var[t2] >= dia_var[t1])
            if dies_candidats_tasca[t1].intersection(dies_candidats_tasca[t2]):
                md = model.NewBoolVar(f"prec_{t1[0]}_{t1[1]}_{t1[2]}_{t2[1]}_{t2[2]}")
                model.Add(dia_var[t2] == dia_var[t1]).OnlyEnforceIf(md)
                model.Add(dia_var[t2] != dia_var[t1]).OnlyEnforceIf(md.Not())
                model.Add(inici_var[t2] >= fi_var[t1]).OnlyEnforceIf(md)

        def _despres_informe(id_inf: str, t2: Tuple[str, str, str]):
            if id_inf not in dia_informe_var or t2 not in dia_var:
                return
            model.Add(dia_var[t2] >= dia_informe_var[id_inf])
            md_i = model.NewBoolVar(f"inf_{p_id}_{id_inf}_{t2[1]}_{t2[2]}")
            model.Add(dia_var[t2] == dia_informe_var[id_inf]).OnlyEnforceIf(md_i)
            model.Add(dia_var[t2] != dia_informe_var[id_inf]).OnlyEnforceIf(md_i.Not())
            model.Add(inici_var[t2] >= min_informe_var[id_inf]).OnlyEnforceIf(md_i)

        for f_id, a_id, act in tasques_p:
            clau_dest = (p_id, f_id, a_id)
            for ref in act.incompatible_dia_amb:
                ref_f, ref_a = ref.split("-", 1)
                if (p_id, ref_f, ref_a) in dia_var:
                    model.Add(dia_var[clau_dest] != dia_var[(p_id, ref_f, ref_a)])

            for req in act.requereix:
                ref_f, ref_a = req["id_prova"].split("-", 1)
                if req.get("informe"):
                    _despres_informe(req["id_prova"], clau_dest)
                else:
                    _prec_tasques((p_id, ref_f, ref_a), clau_dest)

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

                if act1.descans_posterior_min > 0:
                    marge_1_2 = max(15, act1.descans_posterior_min)
                else:
                    marge_1_2 = model.NewIntVar(5, 15, f"m12_{p_id}_{f1}_{a1}_{f2}_{a2}")
                    model.Add(marge_1_2 == 15).OnlyEnforceIf(canvi_edif)
                    model.Add(marge_1_2 == 5).OnlyEnforceIf(canvi_edif.Not())

                if act2.descans_posterior_min > 0:
                    marge_2_1 = max(15, act2.descans_posterior_min)
                else:
                    marge_2_1 = model.NewIntVar(5, 15, f"m21_{p_id}_{f1}_{a1}_{f2}_{a2}")
                    model.Add(marge_2_1 == 15).OnlyEnforceIf(canvi_edif)
                    model.Add(marge_2_1 == 5).OnlyEnforceIf(canvi_edif.Not())

                model.Add(inici_var[c2] >= fi_var[c1] + marge_1_2).OnlyEnforceIf([mateix_dia, t1_abans_t2])
                model.Add(inici_var[c1] >= fi_var[c2] + marge_2_1).OnlyEnforceIf([mateix_dia, t1_abans_t2.Not()])

        tasques_per_dia_cand: Dict[int, List[Tuple[str, str, int]]] = {}
        for f_id, a_id, act in tasques_p:
            for d_c in dies_candidats_tasca[(p_id, f_id, a_id)]:
                tasques_per_dia_cand.setdefault(d_c, []).append((f_id, a_id, act.minuts_durada))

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

    if incloure_objectiu:
        objectiu_terms = []

        for p in pacients:
            p_id = p.id_pacient
            tasques_p = tasques_per_pacient[p_id]

            nom_perfil = (
                (perfils_per_pacient or {}).get(p_id)
                or getattr(p, "perfil_pacient", None)
                or perfil_defecte
            )
            w = dict(PERFILS_PACIENT.get(nom_perfil, PERFILS_PACIENT["equilibrat"]))
            if pesos_custom:
                w.update(pesos_custom)

            if w["d0"] > 0:
                d0_pref_int = _obtenir_d0_preferit_int(p)
                desv_d0 = model.NewIntVar(0, 40, f"desv_d0_{p_id}")
                model.AddAbsEquality(desv_d0, dia_var[(p_id, "B", "A09")] - d0_pref_int)
                objectiu_terms.append(ESCALES_BASE["d0"] * w["d0"] * desv_d0)

            dies_amb_tasques: Dict[int, List[Tuple[str, str, int]]] = {}
            for f_id, a_id, act in tasques_p:
                for d_c in dies_candidats_tasca[(p_id, f_id, a_id)]:
                    dies_amb_tasques.setdefault(d_c, []).append((f_id, a_id, act.minuts_durada))

            for d, tasques_dia in dies_amb_tasques.items():
                bools_dia = []
                actius_dia = []
                inicis_dia = []
                fins_dia = []
                te_edif_a = []
                te_edif_b = []

                for f_id, a_id, dur in tasques_dia:
                    c = (p_id, f_id, a_id)
                    b_d = model.NewBoolVar(f"obj_{p_id}_d{d}_{f_id}_{a_id}")
                    model.Add(dia_var[c] == d).OnlyEnforceIf(b_d)
                    model.Add(dia_var[c] != d).OnlyEnforceIf(b_d.Not())

                    bools_dia.append(b_d)
                    actius_dia.append(b_d * dur)

                    if w["espera"] > 0 and len(tasques_dia) >= 2:
                        ini_d = model.NewIntVar(0, 1440, f"inid_{p_id}_d{d}_{f_id}_{a_id}")
                        fi_d = model.NewIntVar(0, 1440, f"fid_{p_id}_d{d}_{f_id}_{a_id}")
                        model.Add(ini_d == inici_var[c]).OnlyEnforceIf(b_d)
                        model.Add(ini_d == 1440).OnlyEnforceIf(b_d.Not())
                        model.Add(fi_d == fi_var[c]).OnlyEnforceIf(b_d)
                        model.Add(fi_d == 0).OnlyEnforceIf(b_d.Not())
                        inicis_dia.append(ini_d)
                        fins_dia.append(fi_d)

                    if w["edifici"] > 0 and len(tasques_dia) >= 2:
                        b_ed_b = model.NewBoolVar(f"edb_{p_id}_d{d}_{f_id}_{a_id}")
                        b_ed_a = model.NewBoolVar(f"eda_{p_id}_d{d}_{f_id}_{a_id}")
                        model.AddBoolAnd([b_d, edifici_b_var[c]]).OnlyEnforceIf(b_ed_b)
                        model.AddBoolOr([b_d.Not(), edifici_b_var[c].Not()]).OnlyEnforceIf(b_ed_b.Not())
                        model.AddBoolAnd([b_d, edifici_b_var[c].Not()]).OnlyEnforceIf(b_ed_a)
                        model.AddBoolOr([b_d.Not(), edifici_b_var[c]]).OnlyEnforceIf(b_ed_a.Not())
                        te_edif_a.append(b_ed_a)
                        te_edif_b.append(b_ed_b)

                dia_presencial = model.NewBoolVar(f"pres_{p_id}_d{d}")
                model.Add(sum(bools_dia) >= 1).OnlyEnforceIf(dia_presencial)
                model.Add(sum(bools_dia) == 0).OnlyEnforceIf(dia_presencial.Not())

                if w["dies"] > 0:
                    objectiu_terms.append(ESCALES_BASE["dies"] * w["dies"] * dia_presencial)

                if w["edifici"] > 0 and len(tasques_dia) >= 2:
                    alg_a = model.NewBoolVar(f"alga_{p_id}_d{d}")
                    alg_b = model.NewBoolVar(f"algb_{p_id}_d{d}")
                    canvi_dia = model.NewBoolVar(f"ced_dia_{p_id}_d{d}")
                    model.Add(sum(te_edif_a) >= 1).OnlyEnforceIf(alg_a)
                    model.Add(sum(te_edif_a) == 0).OnlyEnforceIf(alg_a.Not())
                    model.Add(sum(te_edif_b) >= 1).OnlyEnforceIf(alg_b)
                    model.Add(sum(te_edif_b) == 0).OnlyEnforceIf(alg_b.Not())
                    model.AddBoolAnd([alg_a, alg_b]).OnlyEnforceIf(canvi_dia)
                    model.AddBoolOr([alg_a.Not(), alg_b.Not()]).OnlyEnforceIf(canvi_dia.Not())
                    objectiu_terms.append(ESCALES_BASE["edifici"] * w["edifici"] * canvi_dia)

                if w["espera"] > 0 and len(tasques_dia) >= 2:
                    min_ini_dia = model.NewIntVar(0, 1440, f"minini_{p_id}_d{d}")
                    max_fi_dia = model.NewIntVar(0, 1440, f"maxfi_{p_id}_d{d}")
                    model.AddMinEquality(min_ini_dia, inicis_dia)
                    model.AddMaxEquality(max_fi_dia, fins_dia)

                    espera_dia = model.NewIntVar(0, 1440, f"esp_{p_id}_d{d}")
                    model.Add(espera_dia == (max_fi_dia - min_ini_dia) - sum(actius_dia)).OnlyEnforceIf(dia_presencial)
                    model.Add(espera_dia == 0).OnlyEnforceIf(dia_presencial.Not())
                    objectiu_terms.append(ESCALES_BASE["espera"] * w["espera"] * espera_dia)

            if w["sala"] > 0:
                tots_consultoris_p = sorted({
                    rec
                    for f_id, a_id, _ in tasques_p
                    for cand in forats_index[(p_id, f_id, a_id)]
                    for rec in cand.recursos_assignats
                })
                rec_a_int = {r: idx for idx, r in enumerate(tots_consultoris_p)}

                tasques_per_grup_sala: Dict[str, List[Tuple[str, str]]] = {}
                sala_var: Dict[Tuple[str, str], cp_model.IntVar] = {}

                for f_id, a_id, act in tasques_p:
                    grups_sala = [g for g in act.grups_consultoris_simultanis if g in GRUPS_SALA_FIDELITAT]
                    if not grups_sala:
                        continue
                    grup_s = grups_sala[0]
                    tasques_per_grup_sala.setdefault(grup_s, []).append((f_id, a_id))

                    sv = model.NewIntVar(0, max(1, len(rec_a_int)), f"sala_{p_id}_{f_id}_{a_id}")
                    sala_var[(f_id, a_id)] = sv
                    for b, cand in seleccio_forats[(p_id, f_id, a_id)]:
                        rec_sala = cand.recursos_assignats[-1]
                        model.Add(sv == rec_a_int[rec_sala]).OnlyEnforceIf(b)

                for grup_s, llista_t in tasques_per_grup_sala.items():
                    for k in range(len(llista_t) - 1):
                        t_a = llista_t[k]
                        t_b = llista_t[k + 1]
                        canvi_s = model.NewBoolVar(f"csala_{p_id}_{grup_s}_{k}")
                        model.Add(sala_var[t_a] != sala_var[t_b]).OnlyEnforceIf(canvi_s)
                        model.Add(sala_var[t_a] == sala_var[t_b]).OnlyEnforceIf(canvi_s.Not())
                        objectiu_terms.append(ESCALES_BASE["sala"] * w["sala"] * canvi_s)

            if w["respir"] > 0:
                for i in range(len(tasques_p)):
                    f1, a1, act1 = tasques_p[i]
                    if act1.minuts_durada < 75:
                        continue
                    c1 = (p_id, f1, a1)
                    for j in range(len(tasques_p)):
                        if i == j:
                            continue
                        f2, a2, _ = tasques_p[j]
                        c2 = (p_id, f2, a2)
                        if not dies_candidats_tasca[c1].intersection(dies_candidats_tasca[c2]):
                            continue

                        md_r = model.NewBoolVar(f"rmd_{p_id}_{f1}_{a1}_{f2}_{a2}")
                        despres_r = model.NewBoolVar(f"rdes_{p_id}_{f1}_{a1}_{f2}_{a2}")
                        ambdos_r = model.NewBoolVar(f"ramb_{p_id}_{f1}_{a1}_{f2}_{a2}")

                        model.Add(dia_var[c1] == dia_var[c2]).OnlyEnforceIf(md_r)
                        model.Add(dia_var[c1] != dia_var[c2]).OnlyEnforceIf(md_r.Not())
                        model.Add(inici_var[c2] >= fi_var[c1]).OnlyEnforceIf(despres_r)
                        model.Add(inici_var[c2] < fi_var[c1]).OnlyEnforceIf(despres_r.Not())

                        model.AddBoolAnd([md_r, despres_r]).OnlyEnforceIf(ambdos_r)
                        model.AddBoolOr([md_r.Not(), despres_r.Not()]).OnlyEnforceIf(ambdos_r.Not())

                        deficit_respir = model.NewIntVar(0, 30, f"defresp_{p_id}_{f1}_{a1}_{f2}_{a2}")
                        model.Add(deficit_respir >= 30 - (inici_var[c2] - fi_var[c1])).OnlyEnforceIf(ambdos_r)
                        model.Add(deficit_respir == 0).OnlyEnforceIf(ambdos_r.Not())
                        objectiu_terms.append(ESCALES_BASE["respir"] * w["respir"] * deficit_respir)

            if w["span_fase"] > 0:
                for fase_obj in protocol.llista_fase:
                    f_id = fase_obj.id_fase
                    dies_fase = [dia_var[(p_id, f_id, a_id)] for f, a_id, _ in tasques_p if f == f_id]
                    if len(dies_fase) >= 2 and (p_id, f_id, "A10") in dia_var:
                        min_d_fase = model.NewIntVar(0, 450, f"mindf_{p_id}_{f_id}")
                        model.AddMinEquality(min_d_fase, dies_fase)
                        span_f = model.NewIntVar(0, 60, f"spanf_{p_id}_{f_id}")
                        model.Add(span_f == dia_var[(p_id, f_id, "A10")] - min_d_fase)
                        objectiu_terms.append(ESCALES_BASE["span_fase"] * w["span_fase"] * span_f)

        if objectiu_terms:
            model.Minimize(sum(objectiu_terms))

    return model, {
        "dia_var": dia_var,
        "slot_var": slot_var,
        "inici_var": inici_var,
        "fi_var": fi_var,
        "seleccio_forats": seleccio_forats,
        "tasques_per_pacient": tasques_per_pacient,
    }


def _extreure_assignacions(
    solver: cp_model.CpSolver,
    vars_dict: Dict[str, Any],
) -> Dict[Tuple[str, str, str], Tuple[int, int, int]]:
    res: Dict[Tuple[str, str, str], Tuple[int, int, int]] = {}
    for clau, d_v in vars_dict["dia_var"].items():
        d_val = solver.Value(d_v)
        s_val = solver.Value(vars_dict["slot_var"][clau])
        idx_forat = next(
            idx for idx, (b, _) in enumerate(vars_dict["seleccio_forats"][clau]) if solver.Value(b) == 1
        )
        res[clau] = (d_val, s_val, idx_forat)
    return res


def _aplicar_hints(
    assignacions: Dict[Tuple[str, str, str], Tuple[int, int, int]],
    model_desti: cp_model.CpModel,
    vars_desti: Dict[str, Any],
) -> None:
    for clau, (d_val, s_val, idx_forat) in assignacions.items():
        if clau not in vars_desti["dia_var"]:
            continue
        model_desti.AddHint(vars_desti["dia_var"][clau], d_val)
        model_desti.AddHint(vars_desti["slot_var"][clau], s_val)
        model_desti.AddHint(vars_desti["seleccio_forats"][clau][idx_forat][0], 1)


# =============================================================================
# PLANIFICACIÓ A PARTIR D'UN ESTUDI
# =============================================================================
# Aquestes funcions construeixen l'input del model a partir dels atributs de
# models.Estudi, sense dependre de fitxers JSON intermedis.

def _extreure_cites_estudi(solver, variables, pacients: List[Pacient]) -> List[Cita]:
    cites: List[Cita] = []
    for pacient in pacients:
        for id_fase, id_act, act in variables["tasques_per_pacient"][pacient.id_pacient]:
            clau = (pacient.id_pacient, id_fase, id_act)
            dia = solver.Value(variables["dia_var"][clau])
            inici = solver.Value(variables["inici_var"][clau])
            fi = solver.Value(variables["fi_var"][clau])
            forat = next(
                f for b, f in variables["seleccio_forats"][clau] if solver.Value(b) == 1
            )
            cites.append(
                Cita(
                    id_consultori=";".join(forat.recursos_assignats),
                    id_pacient=pacient.id_pacient,
                    id_prova=act.id_prova,
                    dia=int_a_data(dia),
                    hora_inici=min_to_hhmm(inici),
                    hora_fi=min_to_hhmm(fi),
                )
            )
    return cites


def _log_ranking(metriques: List[Dict[str, Any]], estrategia: str) -> None:
    logger.info("Rànquing d'ordenació (%s):", estrategia)
    for pos, m in enumerate(metriques, start=1):
        logger.info(
            "  #%2d %s | Índex Dificultat: %6.1f | Tau: %-5s | Finestra D0: %2d dies | "
            "Dies setmana: %d | Mín. forats/tasca: %d",
            pos,
            m["id_pacient"],
            m["index_dificultat"],
            "sí" if m["tau"] else "no",
            m["finestra_d0_dies"],
            m["dies_setmana"],
            m["min_forats_tasca"],
        )


def _diagnostic_r11(acumulats: List[Pacient], pacient: Pacient) -> str:
    """Missatge de diagnòstic quan un pacient no encaixa amb els ja planificats."""
    noms_ok = [x.id_pacient for x in acumulats if x.id_pacient != pacient.id_pacient]
    return (
        f"Conflicte de capacitat compartida (R07/R11) en incorporar el pacient "
        f"{pacient.id_pacient} amb el grup ja planificat {noms_ok}. "
        f"Causa probable: saturació dels recursos crítics (PET01 o RM01) dins de la "
        f"finestra D0 [{pacient.d0_min} .. {pacient.d0_max}]."
    )


def _planificar_pacients_estudi(
    pacients: List[Pacient],
    protocol: Protocol,
    forats_index: Dict[Tuple[str, str, str], List[ForatValid]],
    temps_limit_segons: float,
    perfil_defecte: str,
    estrategia_ordre: str,
    mode: str = "sequential",
    perfils_per_pacient: Optional[Dict[str, str]] = None,
    pesos_custom: Optional[Dict[str, int]] = None,
):
    """Resol la planificació d'una llista de pacients.

    Modes:
      - 'sequential': Etapa 1 (fix & relax per dificultat) + Etapa 2 (optimització global amb Warm-Start).
      - 'global': resol i optimitza tots els pacients simultàniament des de zero.
    """
    if not pacients:
        logger.warning("No hi ha pacients per planificar.")
        return None

    ordenats, metriques = ordenar_pacients_per_index(
        pacients, protocol, forats_index, estrategia=estrategia_ordre
    )
    _log_ranking(metriques, estrategia_ordre)

    if mode == "global":
        logger.info(
            "Mode GLOBAL simultani: resolent %d pacients alhora (límit %.1fs)...",
            len(ordenats),
            temps_limit_segons,
        )
        model, variables = _construir_model_base(
            ordenats,
            protocol,
            forats_index,
            incloure_objectiu=True,
            perfil_defecte=perfil_defecte,
            perfils_per_pacient=perfils_per_pacient,
            pesos_custom=pesos_custom,
        )
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = temps_limit_segons
        solver.parameters.num_search_workers = 8
        status = solver.Solve(model)
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            logger.info(
                "Mode GLOBAL: %s | score objectiu: %d | %.2fs",
                solver.StatusName(status),
                int(solver.ObjectiveValue()),
                solver.WallTime(),
            )
            return solver, variables
        if status == cp_model.INFEASIBLE:
            logger.warning(
                "Mode GLOBAL: INFEASIBLE. Conflicte global de capacitat (R07/R11): "
                "impossible encaixar tots els pacients alhora amb els recursos disponibles."
            )
        else:
            logger.warning(
                "Mode GLOBAL: temps esgotat (%.1fs) sense trobar solució factible (R11: no s'ha "
                "demostrat INFEASIBLE).",
                solver.WallTime(),
            )
        return None

    acumulats: List[Pacient] = []
    assignacions: Dict[Tuple[str, str, str], Tuple[int, int, int]] = {}
    solver_feasible = None
    vars_feasible = None
    temps_acumulat = 0.0

    for pacient in ordenats:
        acumulats.append(pacient)
        model, variables = _construir_model_base(
            acumulats,
            protocol,
            forats_index,
            incloure_objectiu=False,
            assignacions_fixades=assignacions,
        )
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = max(20.0, temps_limit_segons * 0.25)
        solver.parameters.num_search_workers = 8
        status = solver.Solve(model)
        temps_acumulat += solver.WallTime()

        if status == cp_model.INFEASIBLE and len(acumulats) > 1:
            logger.warning(
                "[Etapa 1] +%s xoca amb els anteriors fixats -> reajustant calendari global...",
                pacient.id_pacient,
            )
            model, variables = _construir_model_base(
                acumulats,
                protocol,
                forats_index,
                incloure_objectiu=False,
                assignacions_fixades=None,
            )
            _aplicar_hints(assignacions, model, variables)
            solver = cp_model.CpSolver()
            solver.parameters.max_time_in_seconds = max(
                20.0, max(0.0, temps_limit_segons - temps_acumulat) * 0.7
            )
            solver.parameters.num_search_workers = 8
            status = solver.Solve(model)
            temps_acumulat += solver.WallTime()

        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            if status == cp_model.INFEASIBLE:
                logger.warning(_diagnostic_r11(acumulats, pacient))
            else:
                logger.warning(
                    "El solver ha exhaurit el temps (%.1fs) verificant el pacient %s "
                    "(no s'ha demostrat INFEASIBLE; R11).",
                    solver.WallTime(),
                    pacient.id_pacient,
                )
            return None

        logger.info(
            "[Etapa 1] +%s (%d/%d) -> %s (%.2fs)",
            pacient.id_pacient,
            len(acumulats),
            len(ordenats),
            solver.StatusName(status),
            solver.WallTime(),
        )
        solver_feasible, vars_feasible = solver, variables
        assignacions = _extreure_assignacions(solver, variables)

    temps_opt = max(20.0, temps_limit_segons - temps_acumulat)
    logger.info(
        "[Etapa 2] Optimitzant criteris SOFT globalment (Warm-Start) durant màx %.1fs...",
        temps_opt,
    )
    model, variables = _construir_model_base(
        ordenats,
        protocol,
        forats_index,
        incloure_objectiu=True,
        perfil_defecte=perfil_defecte,
        perfils_per_pacient=perfils_per_pacient,
        pesos_custom=pesos_custom,
    )
    _aplicar_hints(assignacions, model, variables)
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = temps_opt
    solver.parameters.num_search_workers = 8
    status = solver.Solve(model)

    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        logger.info(
            "[Etapa 2] %s | score objectiu: %d | %.2fs",
            solver.StatusName(status),
            int(solver.ObjectiveValue()),
            solver.WallTime(),
        )
        return solver, variables

    if status == cp_model.INFEASIBLE:
        logger.warning(
            "Etapa 2 INFEASIBLE: conflicte global de capacitat (R07/R11)."
        )
    else:
        logger.warning(
            "Etapa 2: temps esgotat (%.1fs); retornant la solució factible de l'Etapa 1 (R11).",
            solver.WallTime(),
        )
    return solver_feasible, vars_feasible


def planificar_protocol(
    estudi,
    id_protocol: str,
    temps_limit_segons: float = 300.0,
    perfil_defecte: str = "equilibrat",
    estrategia_ordre: str = "facil_primer",
    mode: str = "sequential",
    perfils_per_pacient: Optional[Dict[str, str]] = None,
    pesos_custom: Optional[Dict[str, int]] = None,
    ids_pacients: Optional[List[str]] = None,
) -> Optional[List[Cita]]:
    """Planifica els pacients d'un protocol a partir dels atributs d'Estudi.

    Construeix els forats candidats amb `estudi.llista_pacients`,
    `estudi.llista_consultoris`, `estudi.llista_bloquejos` i les cites dels
    altres protocols, i després executa el model CP-SAT.

    Si `ids_pacients` s'indica, només planifica aquest subconjunt de pacients
    del protocol.

    Retorna només les cites noves del protocol, o `None` si no hi ha solució.
    No modifica `estudi.llista_cites`.
    """
    protocol = next(
        (p for p in estudi.llista_protocols if p.id_protocol == id_protocol), None
    )
    if protocol is None:
        raise ValueError(f"No s'ha trobat el protocol {id_protocol} a l'estudi.")

    pacients = [p for p in estudi.llista_pacients if p.id_protocol == id_protocol]
    if ids_pacients is not None:
        pacients = [p for p in pacients if p.id_pacient in ids_pacients]
    if not pacients:
        return []

    logger.info(
        "Planificant protocol %s: %d pacients | perfil %s | ordre %s | mode %s.",
        id_protocol,
        len(pacients),
        perfil_defecte,
        estrategia_ordre,
        mode,
    )

    forats = generar_finestres_valides(
        estudi, id_protocol, guardar_json_sortida=None
    )
    logger.info("Forats candidats generats: %d.", len(forats))

    forats_index: Dict[Tuple[str, str, str], List[ForatValid]] = {}
    for f in forats:
        forats_index.setdefault((f.id_pacient, f.id_fase, f.id_activitat), []).append(f)

    try:
        resultat = _planificar_pacients_estudi(
            pacients,
            protocol,
            forats_index,
            temps_limit_segons,
            perfil_defecte,
            estrategia_ordre,
            mode=mode,
            perfils_per_pacient=perfils_per_pacient,
            pesos_custom=pesos_custom,
        )
    except ValueError as err:
        warnings.warn(
            f"No s'ha pogut planificar el protocol {id_protocol}: {err}",
            RuntimeWarning,
            stacklevel=2,
        )
        return None

    if resultat is None:
        warnings.warn(
            f"No s'ha trobat cap solució factible per al protocol {id_protocol}.",
            RuntimeWarning,
            stacklevel=2,
        )
        return None

    solver, variables = resultat
    return _extreure_cites_estudi(solver, variables, pacients)


def _imprimir_cites(cites: List[Cita]) -> None:
    """Imprimeix les cites agrupades per pacient i per dia."""
    p_ant = None
    dia_ant = None
    cites_ordenades = sorted(cites, key=lambda x: (x.id_pacient, x.dia, x.hora_inici))
    for c in cites_ordenades:
        if c.id_pacient != p_ant:
            p_ant = c.id_pacient
            dia_ant = None
            dies_p = len({x.dia for x in cites_ordenades if x.id_pacient == p_ant})
            print(f"\n{'=' * 96}\nPACIENT {p_ant} ({dies_p} dies presencials)\n{'=' * 96}")
        if c.dia != dia_ant:
            if dia_ant is not None:
                print("-" * 96)
            dia_ant = c.dia
        print(
            f"{c.dia} | {c.hora_inici}-{c.hora_fi} | {c.id_prova:7s} | "
            f"{c.id_pacient} | {c.id_consultori}"
        )


def _imprimir_resum(cites: List[Cita]) -> None:
    """Mostra KPIs i resum per pacient calculats a partir de les cites."""
    from collections import defaultdict

    per_pacient: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"cites": 0, "dies": set()})
    for c in cites:
        per_pacient[c.id_pacient]["cites"] += 1
        per_pacient[c.id_pacient]["dies"].add(c.dia)

    total_dies = sum(len(v["dies"]) for v in per_pacient.values())
    n_pac = len(per_pacient)
    print("\nKPIs globals:")
    print(f"  - pacients_planificats: {n_pac}")
    print(f"  - cites_totals: {len(cites)}")
    print(f"  - dies_presencials_totals: {total_dies}")
    print(f"  - mitjana_dies_per_pacient: {round(total_dies / max(1, n_pac), 2)}")

    print("\nResum per pacient:")
    for p_id in sorted(per_pacient):
        info = per_pacient[p_id]
        dies = sorted(info["dies"])
        print(
            f"  {p_id}: {info['cites']:2d} cites | {len(dies):2d} dies | "
            f"{dies[0]} .. {dies[-1]}"
        )


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )
    parser = argparse.ArgumentParser(description="Motor d'optimització clínica CP-SAT (NEURO-RUTA-02).")
    parser.add_argument(
        "--estudi",
        default="data/processed/estudi.json",
        help="Ruta del fitxer Estudi (defecte: data/processed/estudi.json).",
    )
    parser.add_argument(
        "--protocol",
        default=None,
        help="ID del protocol a planificar (defecte: el primer de l'estudi).",
    )
    parser.add_argument(
        "-p",
        "--pacients",
        nargs="+",
        default=None,
        help="IDs dels pacients (ex: -p P001 P002). Defecte: TOTS.",
    )
    parser.add_argument(
        "--perfil",
        choices=["treballador", "jubilat", "equilibrat"],
        default="equilibrat",
    )
    parser.add_argument(
        "--perfils",
        nargs="+",
        default=[],
        help="Perfils individuals (ex: --perfils P001:treballador P002:jubilat).",
    )
    parser.add_argument(
        "--ordre",
        choices=["facil_primer", "dificil_primer", "id"],
        default="facil_primer",
        help="Ordre d'inserció segons índex de dificultat.",
    )
    parser.add_argument(
        "--mode",
        choices=["sequential", "global"],
        default="sequential",
        help=(
            "Estratègia de resolució: sequential (Fix & Relax + optimització global) | "
            "global (tots alhora amb optimització)."
        ),
    )
    parser.add_argument(
        "-t",
        "--temps",
        type=float,
        default=300.0,
        help="Temps màxim en segons (defecte: 300.0).",
    )
    parser.add_argument(
        "--resum",
        action="store_true",
        help="Mostra només KPIs i resum sense imprimir totes les cites.",
    )
    parser.add_argument(
        "--exportar",
        default=None,
        help="Ruta on exportar les cites planificades en JSON.",
    )
    args = parser.parse_args()

    mapa_perfils: Dict[str, str] = {}
    for item in args.perfils:
        pid, perf = item.split(":", 1)
        mapa_perfils[pid.strip()] = perf.strip()

    estudi = Estudi.carregar(resol_ruta(args.estudi))
    id_protocol = args.protocol
    if id_protocol is None:
        if not estudi.llista_protocols:
            raise SystemExit("No hi ha cap protocol a l'estudi.")
        id_protocol = estudi.llista_protocols[0].id_protocol

    etiqueta_p = ", ".join(args.pacients) if args.pacients else "TOTS"
    print("=" * 96)
    print(
        f"EXECUCIÓ PLANIFICADOR | Protocol: {id_protocol} | Pacients: {etiqueta_p} | "
        f"Perfil: {args.perfil.upper()} | Ordre: {args.ordre} | Mode: {args.mode} | "
        f"Límit: {args.temps:.0f}s"
    )
    print("=" * 96)

    cites = planificar_protocol(
        estudi,
        id_protocol,
        temps_limit_segons=args.temps,
        perfil_defecte=args.perfil,
        estrategia_ordre=args.ordre,
        mode=args.mode,
        perfils_per_pacient=mapa_perfils or None,
        ids_pacients=args.pacients,
    )

    if cites is None:
        raise SystemExit("No s'ha trobat cap solució factible.")

    print(f"\nProtocol {id_protocol}: {len(cites)} cites planificades")
    _imprimir_resum(cites)

    if not args.resum:
        _imprimir_cites(cites)

    if args.exportar:
        ruta = resol_ruta(args.exportar)
        with open(ruta, "w", encoding="utf-8") as f:
            json.dump([c.to_dict() for c in cites], f, indent=2, ensure_ascii=False)
        print(f"\nExportat a {ruta}")
