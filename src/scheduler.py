from __future__ import annotations
import argparse
import json
import logging
import warnings
from collections import defaultdict
from typing import List, Dict, Tuple, Any, Optional
from ortools.sat.python import cp_model

from src.models import Pacient, Protocol, Cita, Estudi
from src.preparar_franges import generar_finestres_valides, FranjaHoraria
from src.utils import resol_ruta, data_a_int, int_a_data, min_to_hhmm, hhmm_to_min
from src.config import (
    MINUT_INFORME_DISPONIBLE,
    GRUPS_SALA_FIDELITAT,
    PERFILS_PACIENT,
    ESCALES_BASE,
)

logger = logging.getLogger("neuro_ruta.scheduler")


def _obtenir_d0_preferit_int(pacient: Pacient) -> int:
    d0_pref = getattr(pacient, "d0_preferit", None)
    if d0_pref:
        return data_a_int(d0_pref)
    d_min, d_max = data_a_int(pacient.d0_min), data_a_int(pacient.d0_max)
    return d_min + (d_max - d_min) // 2


def calcular_index_dificultat(
    pacient: Pacient,
    protocol: Protocol,
    franges_index: Dict[Tuple[str, str, str], List[FranjaHoraria]],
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

    counts = [
        len(franges_index.get((p_id, f.id_fase, a.id_activitat), []))
        for f in protocol.llista_fase
        for a in f.llista_activitats
        if not (a.opcional and not te_tau)
    ]
    min_franges = min(counts) if counts else 0
    mitjana_franges = (sum(counts) / len(counts)) if counts else 0.0

    index_total = round(
        ((3 if te_tau else 1) * 35.0 + 40.0)
        + (120.0 / finestra_d0)
        + (250.0 / (dies_setm * hores_dia))
        + (500.0 / max(1.0, float(min_franges)))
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
        "min_franges_tasca": min_franges,
        "mitjana_franges": round(mitjana_franges, 1),
        "max_min_dia": pacient.temps_max_estudi,
    }


def ordenar_pacients_per_index(
    pacients: List[Pacient],
    protocol: Protocol,
    franges_index: Dict[Tuple[str, str, str], List[FranjaHoraria]],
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


def _construir_model_base(
    pacients: List[Pacient],
    protocol: Protocol,
    franges_index: Dict[Tuple[str, str, str], List[FranjaHoraria]],
    incloure_objectiu: bool = True,
    perfil_defecte: Optional[str] = None,
    perfils_per_pacient: Optional[Dict[str, str]] = None,
    pesos_custom: Optional[Dict[str, int]] = None,
    assignacions_fixades: Optional[Dict[Tuple[str, str, str], Tuple[int, int, int]]] = None,
    cites_referencia_estabilitat: Optional[Dict[Tuple[str, str, str], Tuple[int, int]]] = None,
    pes_estabilitat: int = 10,
) -> Tuple[cp_model.CpModel, Dict[str, Any]]:
    """Construeix el model CP-SAT base per a un conjunt de pacients.

    El model s'organitza en tres grans blocs:
      1. Variables i franges candidates: per a cada (pacient, fase, activitat)
         es decideix el dia, l'hora d'inici/fi i quina franja vàlida s'usa,
         reservant els recursos corresponents.
      2. Restriccions clíniques i de calendari: D0, finestres de cada fase,
         incompatibilitats, precedències, ordre dins del dia i límit de minuts.
      3. Funció objectiu (opcional): penalitza desviacions de D0, dies
         presencials, canvis d'edifici, esperes, canvis de sala, etc.

    Retorna el model i el diccionari de variables que necessitaran el solver
    i l'extracció de cites.
    """
    info_fases = {f.id_fase: f for f in protocol.llista_fase}
    fixades = assignacions_fixades or {}
    model = cp_model.CpModel()

    # --- 1. Variables del model -------------------------------------------
    # Cada tasca es identifica per la clau (pacient, fase, activitat) i té:
    # dia, slot de 5 min, inici/fi en minuts i si es fa a l'edifici B.
    dia_var: Dict[Tuple[str, str, str], cp_model.IntVar] = {}
    slot_var: Dict[Tuple[str, str, str], cp_model.IntVar] = {}
    inici_var: Dict[Tuple[str, str, str], cp_model.IntVar] = {}
    fi_var: Dict[Tuple[str, str, str], cp_model.IntVar] = {}
    edifici_b_var: Dict[Tuple[str, str, str], cp_model.BoolVar] = {}

    # Estructures auxiliars: intervals per recurs/dia (no-solapament), franges
    # seleccionables de cada tasca, dies possibles i tasques de cada pacient.
    intervals_per_recurs_dia: Dict[Tuple[str, int], List[cp_model.IntervalVar]] = defaultdict(list)
    seleccio_franges: Dict[Tuple[str, str, str], List[Tuple[cp_model.BoolVar, FranjaHoraria]]] = {}
    dies_candidats_tasca: Dict[Tuple[str, str, str], set] = {}
    tasques_per_pacient: Dict[str, List[Tuple[str, str, Any]]] = {}

    # --- 2. Tasques i franges candidates per pacient ----------------------
    for p in pacients:
        p_id = p.id_pacient
        # Totes les activitats del protocol, excepte les opcionals que aquest
        # pacient no compleix (per exemple, les proves de tau).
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
                raise ValueError(f"El pacient {p_id} no té cap franja disponible per a {id_fase}-{id_act}.")

            # Variables de la tasca. Els horaris es treballen en slots de 5 min:
            # l'inici és múltiple de 5 i la fi és l'inici més la durada.
            durada = act.minuts_durada
            durada_slots_rec = (candidats[0].durada_reserva_recurs_min + 4) // 5
            dies_set = {data_a_int(c.dia) for c in candidats}
            dies_candidats_tasca[clau] = dies_set

            min_slot = (min(c.inici_min for c in candidats) + 4) // 5
            max_slot = (max(c.fi_min for c in candidats) - durada) // 5

            d_v = model.NewIntVar(min(dies_set), max(dies_set), f"dia_{p_id}_{id_fase}_{id_act}")
            s_v = model.NewIntVar(min_slot, max_slot, f"slot_{p_id}_{id_fase}_{id_act}")
            i_v = model.NewIntVar(min_slot * 5, max_slot * 5, f"ini_{p_id}_{id_fase}_{id_act}")
            f_v = model.NewIntVar(min_slot * 5 + durada, max_slot * 5 + durada, f"fi_{p_id}_{id_fase}_{id_act}")
            ed_v = model.NewBoolVar(f"edifB_{p_id}_{id_fase}_{id_act}")

            model.Add(i_v == s_v * 5)
            model.Add(f_v == i_v + durada)

            dia_var[clau], slot_var[clau], inici_var[clau], fi_var[clau], edifici_b_var[clau] = d_v, s_v, i_v, f_v, ed_v

            # Agrupem les franges candidates per (dia, recursos): totes les
            # franges d'un mateix grup comparteixen dia i recursos, així que
            # n'hi ha prou amb una binària per grup.
            per_dia_i_rec: Dict[Tuple[int, Tuple[str, ...]], List[FranjaHoraria]] = defaultdict(list)
            for cand in candidats:
                per_dia_i_rec[(data_a_int(cand.dia), tuple(cand.recursos_assignats))].append(cand)

            bools_tasca: List[cp_model.BoolVar] = []
            seleccio_franges[clau] = []

            # Una binària per grup de franges. Quan s'activa, fixa el dia,
            # l'edifici i les hores vàlides (o un subconjunt de franges).
            for idx, ((d_cand, tupla_r), franges_cands) in enumerate(sorted(per_dia_i_rec.items())):
                b = model.NewBoolVar(f"sel_{p_id}_{id_fase}_{id_act}_{idx}")
                bools_tasca.append(b)
                seleccio_franges[clau].append((b, franges_cands[0]))

                model.Add(d_v == d_cand).OnlyEnforceIf(b)
                model.Add(ed_v == int("B" in franges_cands[0].edificis)).OnlyEnforceIf(b)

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

                # Reserva opcional del recurs per a aquest dia: només ocupa
                # l'interval si el grup de franges està seleccionat.
                for rec_id in tupla_r:
                    intervals_per_recurs_dia[(rec_id, d_cand)].append(
                        model.NewOptionalFixedSizeIntervalVar(
                            s_v, durada_slots_rec, b, f"int_{rec_id}_d{d_cand}_{p_id}_{id_fase}_{id_act}_{idx}"
                        )
                    )

            # Cada tasca ha de triar exactament un grup de franges.
            model.AddExactlyOne(bools_tasca)
            # En planificació incremental, algunes tasques ja venen fixades.
            if clau in fixades:
                d_fix, s_fix, idx_fix = fixades[clau]
                model.Add(d_v == d_fix)
                model.Add(s_v == s_fix)
                model.Add(bools_tasca[idx_fix] == 1)

    # --- 3. No-solapament de recursos -------------------------------------
    # Dins de cada recurs i dia, els intervals reservats no es poden encavalcar.
    for llista_ints in intervals_per_recurs_dia.values():
        if len(llista_ints) >= 2:
            model.AddNoOverlap(llista_ints)

    # --- 4. Restriccions clíniques i de calendari per pacient -------------
    for p in pacients:
        p_id = p.id_pacient
        tasques_p = tasques_per_pacient[p_id]

        # D0 és el dia de l'activitat B-A09 i la referència temporal del
        # protocol. Ha de caure dins la finestra D0 del pacient.
        d0_var = dia_var[(p_id, "B", "A09")]
        model.AddLinearConstraint(d0_var, data_a_int(p.d0_min), data_a_int(p.d0_max))

        # Cada tasca ha de caure dins [D0 + dia_min, D0 + dia_max] de la fase.
        for id_fase, id_act, _ in tasques_p:
            fase_obj = info_fases[id_fase]
            model.Add(dia_var[(p_id, id_fase, id_act)] >= d0_var + fase_obj.dia_min)
            model.Add(dia_var[(p_id, id_fase, id_act)] <= d0_var + fase_obj.dia_max)

        # Incompatibilitats i precedències entre proves del mateix pacient.
        for f_id, a_id, act in tasques_p:
            c_dest = (p_id, f_id, a_id)
            # Proves que no poden coincidir el mateix dia.
            for ref in act.incompatible_dia_amb:
                rf, ra = ref.split("-", 1)
                if (p_id, rf, ra) in dia_var:
                    model.Add(dia_var[c_dest] != dia_var[(p_id, rf, ra)])

            # Una prova que en requereix una altra (o el seu informe) només pot
            # anar-hi després, afegint el retard de l'informe si escau.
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

        # Ordre i separació entre tasques que poden coincidir el mateix dia.
        for i in range(len(tasques_p)):
            f1, a1, act1 = tasques_p[i]
            c1 = (p_id, f1, a1)
            for j in range(i + 1, len(tasques_p)):
                f2, a2, act2 = tasques_p[j]
                c2 = (p_id, f2, a2)
                if not dies_candidats_tasca[c1].intersection(dies_candidats_tasca[c2]):
                    continue

                # Binàries auxiliars: mateix dia, ordre entre tasques i canvi
                # d'edifici.
                mateix_dia = model.NewBoolVar(f"pmd_{p_id}_{f1}_{a1}_{f2}_{a2}")
                model.Add(dia_var[c1] == dia_var[c2]).OnlyEnforceIf(mateix_dia)
                model.Add(dia_var[c1] != dia_var[c2]).OnlyEnforceIf(mateix_dia.Not())

                t1_abans_t2 = model.NewBoolVar(f"ord_{p_id}_{f1}_{a1}_{f2}_{a2}")
                canvi_edif = model.NewBoolVar(f"ced_{p_id}_{f1}_{a1}_{f2}_{a2}")
                model.Add(edifici_b_var[c1] != edifici_b_var[c2]).OnlyEnforceIf(canvi_edif)
                model.Add(edifici_b_var[c1] == edifici_b_var[c2]).OnlyEnforceIf(canvi_edif.Not())

                # Si comparteixen dia, la segona ha de començar després de la
                # primera + trasllat (15 min entre edificis, 5 min al mateix)
                # respectant el descans posterior de la prova.
                for cond, c_a, c_b, desc in (
                    (t1_abans_t2, c1, c2, act1.descans_posterior_min),
                    (t1_abans_t2.Not(), c2, c1, act2.descans_posterior_min),
                ):
                    if desc > 0:
                        model.Add(inici_var[c_b] >= fi_var[c_a] + max(15, desc)).OnlyEnforceIf([mateix_dia, cond])
                    else:
                        model.Add(inici_var[c_b] >= fi_var[c_a] + 15).OnlyEnforceIf([mateix_dia, cond, canvi_edif])
                        model.Add(inici_var[c_b] >= fi_var[c_a] + 5).OnlyEnforceIf([mateix_dia, cond, canvi_edif.Not()])

        # Límit de minuts actius per dia (temps_max_estudi). Només cal
        # restringir els dies en què la suma de durades pot superar el límit.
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

    # --- 5. Funció objectiu (opcional) ------------------------------------
    # Cada perfil de pacient pondera els criteris; els pesos es combinen amb
    # ESCALES_BASE per fer-los comparables en una única suma.
    if incloure_objectiu:
        objectiu_terms = []

        for p in pacients:
            p_id = p.id_pacient
            tasques_p = tasques_per_pacient[p_id]
            # Perfil efectiu: el del pacient, el passat per paràmetre o el
            # perfil per defecte.
            nom_perfil = (
                (perfils_per_pacient or {}).get(p_id)
                or perfil_defecte
                or getattr(p, "perfil", None)
                or "equilibrat"
            )
            w = {**PERFILS_PACIENT.get(nom_perfil, PERFILS_PACIENT["equilibrat"]), **(pesos_custom or {})}

            # Penalitza allunyar D0 del dia preferit pel pacient.
            if w["d0"] > 0:
                desv_d0 = model.NewIntVar(0, 40, f"desv_d0_{p_id}")
                model.AddAbsEquality(desv_d0, dia_var[(p_id, "B", "A09")] - _obtenir_d0_preferit_int(p))
                objectiu_terms.append(ESCALES_BASE["d0"] * w["d0"] * desv_d0)

            # Reuneix, per a cada dia possible, les tasques que hi podrien caure.
            dies_amb_tasques: Dict[int, List[Tuple[str, str, int]]] = defaultdict(list)
            for f_id, a_id, act in tasques_p:
                for d_c in dies_candidats_tasca[(p_id, f_id, a_id)]:
                    dies_amb_tasques[d_c].append((f_id, a_id, act.minuts_durada))

            # Per a cada dia: presència, canvis d'edifici, esperes i sales.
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
                        # Inici/fi de la tasca només si és activa aquell dia
                        # (si no, s'usa 1440/0 perquè no afecti el mínim/màxim).
                        ini_d = model.NewIntVar(0, 1440, f"inid_{p_id}_d{d}_{f_id}_{a_id}")
                        fi_d = model.NewIntVar(0, 1440, f"fid_{p_id}_d{d}_{f_id}_{a_id}")
                        model.Add(ini_d == inici_var[c]).OnlyEnforceIf(b_d)
                        model.Add(ini_d == 1440).OnlyEnforceIf(b_d.Not())
                        model.Add(fi_d == fi_var[c]).OnlyEnforceIf(b_d)
                        model.Add(fi_d == 0).OnlyEnforceIf(b_d.Not())
                        inicis_dia.append(ini_d)
                        fins_dia.append(fi_d)

                    if len(tasques_dia) >= 2 and w["edifici"] > 0:
                        # Edifici de la tasca: 1 = no B, 2 = B, 0 = inactiva.
                        ed_d = model.NewIntVar(0, 2, f"edd_{p_id}_d{d}_{f_id}_{a_id}")
                        model.Add(ed_d == edifici_b_var[c] + 1).OnlyEnforceIf(b_d)
                        model.Add(ed_d == 0).OnlyEnforceIf(b_d.Not())
                        edifs_dia.append(ed_d)

                # dia_presencial val 1 si el pacient té alguna tasca aquell dia.
                dia_presencial = model.NewBoolVar(f"pres_{p_id}_d{d}")
                model.Add(sum(bools_dia) >= 1).OnlyEnforceIf(dia_presencial)
                model.Add(sum(bools_dia) == 0).OnlyEnforceIf(dia_presencial.Not())

                if w["dies"] > 0:
                    objectiu_terms.append(ESCALES_BASE["dies"] * w["dies"] * dia_presencial)

                # Penalitza els dies amb tasques en tots dos edificis (B i no B).
                if len(tasques_dia) >= 2 and w["edifici"] > 0:
                    te_b = model.NewBoolVar(f"teb_{p_id}_d{d}")
                    canvi_dia = model.NewBoolVar(f"ced_dia_{p_id}_d{d}")
                    max_ed = model.NewIntVar(0, 2, f"maxed_{p_id}_d{d}")
                    model.AddMaxEquality(max_ed, edifs_dia)
                    model.Add(max_ed == 2).OnlyEnforceIf(te_b)
                    model.Add(max_ed < 2).OnlyEnforceIf(te_b.Not())
                    model.Add(sum(edifs_dia) < 2 * sum(bools_dia)).OnlyEnforceIf([te_b, canvi_dia])
                    model.Add(sum(edifs_dia) == 2 * sum(bools_dia)).OnlyEnforceIf([te_b, canvi_dia.Not()])
                    model.Add(canvi_dia == 0).OnlyEnforceIf(te_b.Not())
                    objectiu_terms.append(ESCALES_BASE["edifici"] * w["edifici"] * canvi_dia)

                # Penalitza l'espera: de la primera entrada a l'última sortida
                # menys el temps realment actiu.
                if len(tasques_dia) >= 2 and w["espera"] > 0:
                    min_ini_dia = model.NewIntVar(0, 1440, f"minini_{p_id}_d{d}")
                    max_fi_dia = model.NewIntVar(0, 1440, f"maxfi_{p_id}_d{d}")
                    model.AddMinEquality(min_ini_dia, inicis_dia)
                    model.AddMaxEquality(max_fi_dia, fins_dia)
                    espera_dia = model.NewIntVar(0, 1440, f"esp_{p_id}_d{d}")
                    model.Add(espera_dia == (max_fi_dia - min_ini_dia) - sum(actius_dia)).OnlyEnforceIf(dia_presencial)
                    model.Add(espera_dia == 0).OnlyEnforceIf(dia_presencial.Not())
                    objectiu_terms.append(ESCALES_BASE["espera"] * w["espera"] * espera_dia)

            # Penalitza canviar de sala entre tasques consecutives del mateix
            # grup (per exemple, consulta, box o cadira).
            if w["sala"] > 0:
                recs = sorted({r for f_id, a_id, _ in tasques_p for c in franges_index[(p_id, f_id, a_id)] for r in c.recursos_assignats})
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
                        objectiu_terms.append(ESCALES_BASE["sala"] * w["sala"] * canvi_s)

            # Penalitza començar una altra tasca abans de 30 min després
            # d'una prova llarga (>= 75 min).
            if w["respir"] > 0:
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
                        objectiu_terms.append(ESCALES_BASE["respir"] * w["respir"] * deficit)

            # Penalitza l'amplitud temporal de cada fase: dies des de la primera
            # tasca fins a A10 (la darrera visita de la fase).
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

        # Penalitza moure cites ja confirmades d'altres pacients (estabilitat d'agenda).
        if cites_referencia_estabilitat and pes_estabilitat > 0:
            for clau, (d_ref, s_ref) in cites_referencia_estabilitat.items():
                if clau not in dia_var:
                    continue
                mogut_dia = model.NewBoolVar(f"stab_d_{clau[0]}_{clau[1]}_{clau[2]}")
                mogut_slot = model.NewBoolVar(f"stab_s_{clau[0]}_{clau[1]}_{clau[2]}")
                model.Add(dia_var[clau] != d_ref).OnlyEnforceIf(mogut_dia)
                model.Add(dia_var[clau] == d_ref).OnlyEnforceIf(mogut_dia.Not())
                model.Add(slot_var[clau] != s_ref).OnlyEnforceIf(mogut_slot)
                model.Add(slot_var[clau] == s_ref).OnlyEnforceIf(mogut_slot.Not())
                objectiu_terms.append(pes_estabilitat * 1000 * mogut_dia)
                objectiu_terms.append(pes_estabilitat * 250 * mogut_slot)

        # Minimitzem la suma ponderada de totes les penalitzacions.
        if objectiu_terms:
            model.Minimize(sum(objectiu_terms))

    # Retornem el model i les variables necessàries per resoldre'l i extreure
    # les cites resultants.
    return model, {
        "dia_var": dia_var,
        "slot_var": slot_var,
        "inici_var": inici_var,
        "fi_var": fi_var,
        "seleccio_franges": seleccio_franges,
        "tasques_per_pacient": tasques_per_pacient,
    }


def _obtenir_franja_escollida(solver: cp_model.CpSolver, vars_dict: Dict[str, Any], clau: Tuple[str, str, str]) -> Tuple[int, FranjaHoraria]:
    return next((idx, f) for idx, (b, f) in enumerate(vars_dict["seleccio_franges"][clau]) if solver.Value(b) == 1)


def _extreure_assignacions(solver: cp_model.CpSolver, vars_dict: Dict[str, Any]) -> Dict[Tuple[str, str, str], Tuple[int, int, int]]:
    return {
        clau: (solver.Value(d_v), solver.Value(vars_dict["slot_var"][clau]), _obtenir_franja_escollida(solver, vars_dict, clau)[0])
        for clau, d_v in vars_dict["dia_var"].items()
    }


def _aplicar_hints(assignacions: Dict[Tuple[str, str, str], Tuple[int, int, int]], model: cp_model.CpModel, vars_dict: Dict[str, Any]) -> None:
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


def _extreure_cites_estudi(solver: cp_model.CpSolver, variables: Dict[str, Any], pacients: List[Pacient]) -> List[Cita]:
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


def _planificar_pacients_estudi(
    pacients: List[Pacient],
    protocol: Protocol,
    franges_index: Dict[Tuple[str, str, str], List[FranjaHoraria]],
    temps_limit_segons: float,
    perfil_defecte: Optional[str],
    estrategia_ordre: str,
    mode: str = "sequential",
    perfils_per_pacient: Optional[Dict[str, str]] = None,
    pesos_custom: Optional[Dict[str, int]] = None,
):
    if not pacients:
        logger.warning("No hi ha pacients per planificar.")
        return None

    ordenats, metriques = ordenar_pacients_per_index(pacients, protocol, franges_index, estrategia=estrategia_ordre)
    logger.info("Rànquing d'ordenació (%s):", estrategia_ordre)
    for pos, m in enumerate(metriques, start=1):
        logger.info(
            "  #%2d %s | Índex Dificultat: %6.1f | Tau: %-5s | Finestra D0: %2d dies | Dies setmana: %d | Mín. franges/tasca: %d",
            pos, m["id_pacient"], m["index_dificultat"], "sí" if m["tau"] else "no",
            m["finestra_d0_dies"], m["dies_setmana"], m["min_franges_tasca"],
        )

    if mode == "global":
        logger.info("Mode GLOBAL simultani: resolent %d pacients alhora (límit %.1fs)...", len(ordenats), temps_limit_segons)
        model, variables = _construir_model_base(
            ordenats, protocol, franges_index, incloure_objectiu=True,
            perfil_defecte=perfil_defecte, perfils_per_pacient=perfils_per_pacient, pesos_custom=pesos_custom,
        )
        solver, status = _executar_solver(model, temps_limit_segons)
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            logger.info("Mode GLOBAL: %s | score objectiu: %d | %.2fs", solver.StatusName(status), int(solver.ObjectiveValue()), solver.WallTime())
            return solver, variables
        logger.warning("Mode GLOBAL: %s (%.1fs) — conflicte de capacitat o temps esgotat (R07/R11).", solver.StatusName(status), solver.WallTime())
        return None

    acumulats: List[Pacient] = []
    assignacions: Dict[Tuple[str, str, str], Tuple[int, int, int]] = {}
    solver_feasible = vars_feasible = None
    temps_acumulat = 0.0

    for pacient in ordenats:
        acumulats.append(pacient)
        model, variables = _construir_model_base(acumulats, protocol, franges_index, incloure_objectiu=False, assignacions_fixades=assignacions)
        solver, status = _executar_solver(model, max(20.0, temps_limit_segons * 0.25))
        temps_acumulat += solver.WallTime()

        if status == cp_model.INFEASIBLE and len(acumulats) > 1:
            logger.warning("[Etapa 1] +%s xoca amb els anteriors fixats -> reajustant calendari global...", pacient.id_pacient)
            model, variables = _construir_model_base(acumulats, protocol, franges_index, incloure_objectiu=False)
            _aplicar_hints(assignacions, model, variables)
            solver, status = _executar_solver(model, max(20.0, max(0.0, temps_limit_segons - temps_acumulat) * 0.7))
            temps_acumulat += solver.WallTime()

        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            noms_ok = [x.id_pacient for x in acumulats[:-1]]
            logger.warning("No s'ha pogut encaixar %s amb %s (%s, %.1fs; R07/R11).", pacient.id_pacient, noms_ok, solver.StatusName(status), solver.WallTime())
            return None

        logger.info("[Etapa 1] +%s (%d/%d) -> %s (%.2fs)", pacient.id_pacient, len(acumulats), len(ordenats), solver.StatusName(status), solver.WallTime())
        solver_feasible, vars_feasible = solver, variables
        assignacions = _extreure_assignacions(solver, variables)

    temps_opt = max(20.0, temps_limit_segons - temps_acumulat)
    logger.info("[Etapa 2] Optimitzant criteris SOFT globalment (Warm-Start) durant màx %.1fs...", temps_opt)
    model, variables = _construir_model_base(
        ordenats, protocol, franges_index, incloure_objectiu=True,
        perfil_defecte=perfil_defecte, perfils_per_pacient=perfils_per_pacient, pesos_custom=pesos_custom,
    )
    _aplicar_hints(assignacions, model, variables)
    solver, status = _executar_solver(model, temps_opt)

    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        logger.info("[Etapa 2] %s | score objectiu: %d | %.2fs", solver.StatusName(status), int(solver.ObjectiveValue()), solver.WallTime())
        return solver, variables

    logger.warning("Etapa 2 (%s, %.1fs); retornant solució factible de l'Etapa 1.", solver.StatusName(status), solver.WallTime())
    return solver_feasible, vars_feasible


def planificar_protocol(
    estudi: Estudi,
    id_protocol: str,
    temps_limit_segons: float = 300.0,
    perfil_defecte: Optional[str] = None,
    estrategia_ordre: str = "facil_primer",
    mode: str = "sequential",
    perfils_per_pacient: Optional[Dict[str, str]] = None,
    pesos_custom: Optional[Dict[str, int]] = None,
    ids_pacients: Optional[List[str]] = None,
) -> Optional[List[Cita]]:
    protocol = next((p for p in estudi.llista_protocols if p.id_protocol == id_protocol), None)
    if protocol is None:
        raise ValueError(f"No s'ha trobat el protocol {id_protocol} a l'estudi.")

    pacients = [
        p for p in estudi.llista_pacients
        if p.id_protocol == id_protocol and (ids_pacients is None or p.id_pacient in ids_pacients)
    ]
    if not pacients:
        return []

    logger.info(
        "Planificant protocol %s: %d pacients | perfil %s | ordre %s | mode %s.",
        id_protocol, len(pacients), perfil_defecte or "per pacient", estrategia_ordre, mode,
    )

    franges = generar_finestres_valides(estudi, id_protocol, guardar_json_sortida=None)
    logger.info("Franges candidates generades: %d.", len(franges))

    franges_index: Dict[Tuple[str, str, str], List[FranjaHoraria]] = defaultdict(list)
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


def avaluar_viabilitat_pacient(
    estudi: Estudi,
    id_protocol: str,
    pacient: Pacient,
) -> Dict[str, Any]:
    """Calcula la dificultat i viabilitat d'inserir `pacient` sobre l'agenda actual de `estudi`."""
    protocol = next((p for p in estudi.llista_protocols if p.id_protocol == id_protocol), None)
    if protocol is None:
        raise ValueError(f"No s'ha trobat el protocol {id_protocol} a l'estudi.")

    te_tau = bool(pacient.accepta_tau and pacient.elegible_tau)
    pacient_eval = Pacient(
        id_pacient=pacient.id_pacient,
        id_protocol=id_protocol,
        d0_min=pacient.d0_min,
        d0_max=pacient.d0_max,
        accepta_tau=pacient.accepta_tau,
        elegible_tau=pacient.elegible_tau,
        temps_max_estudi=pacient.temps_max_estudi,
        requereix_acompanyant=pacient.requereix_acompanyant,
        restriccions_calendari=list(pacient.restriccions_calendari),
        dies_setmana_disponibles=list(pacient.dies_setmana_disponibles),
        hora_inicial=pacient.hora_inicial,
        hora_final=pacient.hora_final,
        perfil=pacient.perfil,
    )

    estudi_buit = Estudi(
        llista_pacients=[pacient_eval],
        llista_consultoris=estudi.llista_consultoris,
        llista_protocols=[protocol],
        llista_bloquejos=estudi.llista_bloquejos + pacient_eval.restriccions_calendari,
        llista_cites=[],
    )
    franges_teoriques = generar_finestres_valides(estudi_buit, id_protocol)
    index_teoric: Dict[Tuple[str, str, str], List[FranjaHoraria]] = defaultdict(list)
    for f in franges_teoriques:
        index_teoric[(f.id_pacient, f.id_fase, f.id_activitat)].append(f)

    estudi_ocupat = Estudi(
        llista_pacients=estudi.llista_pacients + [pacient_eval],
        llista_consultoris=estudi.llista_consultoris,
        llista_protocols=estudi.llista_protocols,
        llista_bloquejos=estudi.llista_bloquejos + pacient_eval.restriccions_calendari,
        llista_cites=estudi.llista_cites,
    )
    franges_reals = generar_finestres_valides(estudi_ocupat, id_protocol)
    index_real: Dict[Tuple[str, str, str], List[FranjaHoraria]] = defaultdict(list)
    for f in franges_reals:
        if f.id_pacient == pacient_eval.id_pacient:
            index_real[(f.id_pacient, f.id_fase, f.id_activitat)].append(f)

    tasques_sense_franja: List[str] = []
    tasques_critiques: List[Dict[str, Any]] = []
    total_teoric = 0
    total_real = 0

    for fase in protocol.llista_fase:
        for act in fase.llista_activitats:
            if act.opcional and not te_tau:
                continue
            clau = (pacient_eval.id_pacient, fase.id_fase, act.id_activitat)
            n_teor = len(index_teoric.get(clau, []))
            n_real = len(index_real.get(clau, []))
            total_teoric += n_teor
            total_real += n_real

            if n_real == 0:
                tasques_sense_franja.append(f"{act.id_prova} ({act.nom_activitat})")
            elif n_real <= 3:
                tasques_critiques.append({
                    "id_prova": act.id_prova,
                    "nom_activitat": act.nom_activitat,
                    "franges_lliures": n_real,
                    "franges_teoriques": n_teor,
                })

    metriques = calcular_index_dificultat(pacient_eval, protocol, index_real)
    percentatge_ocupacio = round((1.0 - (total_real / max(1, total_teoric))) * 100.0, 1)

    if tasques_sense_franja:
        nivell = "INVIABLE"
        resum = (
            f"Impossible sense moure cites existents: {len(tasques_sense_franja)} prova/es "
            f"no tenen cap franja lliure ({', '.join(tasques_sense_franja[:3])})."
        )
    elif metriques["min_franges_tasca"] <= 2 or metriques["index_dificultat"] >= 340:
        nivell = "CRÍTICA"
        resum = (
            f"Marge mínim (només {metriques['min_franges_tasca']} franges a la prova més crítica; "
            f"{percentatge_ocupacio}% de franges ja ocupades). Probablement caldrà reajustar cites existents."
        )
    elif metriques["min_franges_tasca"] <= 5 or metriques["index_dificultat"] >= 280:
        nivell = "ALTA"
        resum = (
            f"Dificultat alta ({percentatge_ocupacio}% de franges ocupades, "
            f"mín. {metriques['min_franges_tasca']} franges/tasca), però factible."
        )
    elif metriques["index_dificultat"] >= 220:
        nivell = "MODERADA"
        resum = f"Encaix factible amb marge raonable ({percentatge_ocupacio}% de franges ocupades)."
    else:
        nivell = "BAIXA"
        resum = f"Encaix directe molt favorable ({percentatge_ocupacio}% de franges ocupades)."

    return {
        "id_pacient": pacient_eval.id_pacient,
        "id_protocol": id_protocol,
        "nivell_dificultat": nivell,
        "viabilitat_directa": len(tasques_sense_franja) == 0,
        "index_dificultat": metriques["index_dificultat"],
        "percentatge_franges_ocupades": percentatge_ocupacio,
        "min_franges_tasca": metriques["min_franges_tasca"],
        "mitjana_franges_tasca": metriques["mitjana_franges"],
        "tasques_sense_franja": tasques_sense_franja,
        "tasques_critiques": sorted(tasques_critiques, key=lambda x: x["franges_lliures"]),
        "resum": resum,
    }


def _indexar_franges(
    franges: List[FranjaHoraria],
) -> Dict[Tuple[str, str, str], List[FranjaHoraria]]:
    index: Dict[Tuple[str, str, str], List[FranjaHoraria]] = defaultdict(list)
    for f in franges:
        index[(f.id_pacient, f.id_fase, f.id_activitat)].append(f)
    return index


def _obtenir_clau_cita(cita: Cita) -> Tuple[str, str, str]:
    id_fase, id_activitat = cita.id_prova.split("-", 1)
    return (cita.id_pacient, id_fase, id_activitat)


def _obtenir_dia_i_slot_cita(cita: Cita) -> Tuple[int, int]:
    return data_a_int(cita.dia), hhmm_to_min(cita.hora_inici) // 5


def _calcular_referencies_i_fixacions(
    cites: List[Cita],
    franges_index: Dict[Tuple[str, str, str], List[FranjaHoraria]],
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
                "anterior": f"{int_a_data(d_ant)} {min_to_hhmm(s_ant * 5)}",
                "nova": f"{c.dia} {c.hora_inici}",
                "id_consultori": c.id_consultori,
            })
    return mogudes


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
    franges_index: Dict[Tuple[str, str, str], List[FranjaHoraria]],
    temps_segons: float,
    perfil_defecte: Optional[str] = None,
    fixades_estrictes: Optional[Dict[Tuple[str, str, str], Tuple[int, int, int]]] = None,
    cites_ref: Optional[Dict[Tuple[str, str, str], Tuple[int, int]]] = None,
    pes_estabilitat: int = 0,
    prohibit_assignacio: Optional[Tuple[Tuple[str, str, str], Tuple[int, int]]] = None,
    aplicar_hints: bool = False,
):
    model, variables = _construir_model_base(
        pacients,
        protocol,
        franges_index,
        incloure_objectiu=True,
        perfil_defecte=perfil_defecte,
        assignacions_fixades=fixades_estrictes or {},
        cites_referencia_estabilitat=cites_ref,
        pes_estabilitat=pes_estabilitat,
    )
    if prohibit_assignacio is not None:
        _prohibir_assignacio(model, variables, *prohibit_assignacio)
    if aplicar_hints and fixades_estrictes:
        _aplicar_hints(fixades_estrictes, model, variables)
    solver, status = _executar_solver(model, temps_segons)
    return solver, variables, status


def _resoldre_amb_fixacions(
    pacients: List[Pacient],
    protocol: Protocol,
    franges_index: Dict[Tuple[str, str, str], List[FranjaHoraria]],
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
        min(20.0, temps_limit_segons * 0.35),
        perfil_defecte,
        fixades_estrictes,
        prohibit_assignacio=prohibit_assignacio,
    )
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return solver, variables, mode_estricte, status

    if not permetre_moure_existents:
        logger.warning("Sense solució sense moure cites existents (%s).", solver.StatusName(status))
        return None, None, None, None

    logger.info("Reajustant calendari amb pes_estabilitat=%d...", pes_estabilitat)
    solver, variables, status = _construir_i_resoldre(
        pacients,
        protocol,
        franges_index,
        max(20.0, temps_limit_segons - solver.WallTime()),
        perfil_defecte,
        fixades_estrictes,
        cites_ref,
        pes_estabilitat,
        prohibit_assignacio,
        aplicar_hints=True,
    )
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return solver, variables, mode_flexible, status
    return None, None, None, None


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
) -> Optional[Dict[str, Any]]:
    """Encaixa `nou_pacient` dins `id_protocol` aprofitant les `Cita` existents a `estudi`."""
    pes_estabilitat = 10

    protocol = next((p for p in estudi.llista_protocols if p.id_protocol == id_protocol), None)
    if protocol is None:
        raise ValueError(f"No s'ha trobat el protocol {id_protocol} a l'estudi.")

    pacients = [p for p in estudi.llista_pacients if p.id_protocol == id_protocol]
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
):
    protocol = next((p for p in estudi.llista_protocols if p.id_protocol == id_protocol), None)
    if protocol is None:
        raise ValueError(f"No s'ha trobat el protocol {id_protocol} a l'estudi.")

    pacients = [p for p in estudi.llista_pacients if p.id_protocol == id_protocol]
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
) -> Optional[Dict[str, Any]]:
    """Reprograma una cita cancel·lada dins del seu protocol.

    La cita ja no és a `estudi.llista_cites`: el mètode de domini l'ha eliminada
    abans de cridar aquesta funció. La resta de cites es mantenen fixes si és
    possible; si no, es reajusten amb una penalització d'estabilitat.
    """
    pes_estabilitat = 10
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


def _imprimir_resultats(cites: List[Cita], nomes_resum: bool) -> None:
    perfils_pacients: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"cites": [], "dies": set()})
    for c in sorted(cites, key=lambda x: (x.id_pacient, x.dia, x.hora_inici)):
        perfils_pacients[c.id_pacient]["cites"].append(c)
        perfils_pacients[c.id_pacient]["dies"].add(c.dia)

    total_dies = sum(len(v["dies"]) for v in perfils_pacients.values())
    n_pac = len(perfils_pacients)
    print(f"\nKPIs globals:\n  - pacients_planificats: {n_pac}\n  - cites_totals: {len(cites)}\n  - dies_presencials_totals: {total_dies}\n  - mitjana_dies_per_pacient: {round(total_dies / max(1, n_pac), 2)}\n\nResum per pacient:")
    for p_id, info in sorted(perfils_pacients.items()):
        dies = sorted(info["dies"])
        print(f"  {p_id}: {len(info['cites']):2d} cites | {len(dies):2d} dies | {dies[0]} .. {dies[-1]}")

    if nomes_resum:
        return

    for p_id, info in sorted(perfils_pacients.items()):
        print(f"\n{'=' * 96}\nPACIENT {p_id} ({len(info['dies'])} dies presencials)\n{'=' * 96}")
        dia_ant = None
        for c in info["cites"]:
            if dia_ant and c.dia != dia_ant:
                print("-" * 96)
            dia_ant = c.dia
            print(f"{c.dia} | {c.hora_inici}-{c.hora_fi} | {c.id_prova:7s} | {c.id_pacient} | {c.id_consultori}")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
    parser = argparse.ArgumentParser(description="Motor d'optimització clínica CP-SAT (NEURO-RUTA-02).")
    parser.add_argument("--estudi", default="data/processed/estudi.json")
    parser.add_argument("--protocol", default=None)
    parser.add_argument("-p", "--pacients", nargs="+", default=None)
    parser.add_argument("--perfil", choices=["treballador", "jubilat", "equilibrat"], default=None)
    parser.add_argument("--perfils", nargs="+", default=[])
    parser.add_argument("--ordre", choices=["facil_primer", "dificil_primer", "id"], default="facil_primer")
    parser.add_argument("--mode", choices=["sequential", "global"], default="sequential")
    parser.add_argument("-t", "--temps", type=float, default=300.0)
    parser.add_argument("--resum", action="store_true")
    parser.add_argument("--exportar", default=None)
    parser.add_argument("--html", default=None, help="Ruta per generar el calendari visual en HTML.")
    parser.add_argument("--grafic", default=None, help="Ruta de sortida per a la imatge del calendari (ex: calendari.png).")
    args = parser.parse_args()

    mapa_perfils = dict(item.split(":", 1) for item in args.perfils)
    estudi = Estudi.carregar(resol_ruta(args.estudi))
    if not (id_protocol := args.protocol or (estudi.llista_protocols[0].id_protocol if estudi.llista_protocols else None)):
        raise SystemExit("No hi ha cap protocol a l'estudi.")

    print(f"{'=' * 96}\nEXECUCIÓ PLANIFICADOR | Protocol: {id_protocol} | Pacients: {', '.join(args.pacients) if args.pacients else 'TOTS'} | Perfil: {args.perfil.upper() if args.perfil else 'per pacient'} | Ordre: {args.ordre} | Mode: {args.mode} | Límit: {args.temps:.0f}s\n{'=' * 96}")

    cites = planificar_protocol(
        estudi, id_protocol, temps_limit_segons=args.temps, perfil_defecte=args.perfil,
        estrategia_ordre=args.ordre, mode=args.mode, perfils_per_pacient=mapa_perfils or None, ids_pacients=args.pacients,
    )
    if cites is None:
        raise SystemExit("No s'ha trobat cap solució factible.")

    print(f"\nProtocol {id_protocol}: {len(cites)} cites planificades")
    _imprimir_resultats(cites, args.resum)

    if args.exportar:
        ruta = resol_ruta(args.exportar)
        with open(ruta, "w", encoding="utf-8") as f:
            json.dump([c.to_dict() for c in cites], f, indent=2, ensure_ascii=False)
        print(f"\nExportat a {ruta}")

    if args.html:
        estudi.llista_cites = cites
        ruta_html = estudi.exportar_calendari_html(args.html, id_protocol=id_protocol)
        print(f"Calendari visual generat a {ruta_html}")

    if args.grafic:
        estudi.llista_cites = cites
        ruta_img = estudi.exportar_grafic_calendari(args.grafic, id_protocol=id_protocol)
        print(f"Gràfic del calendari desat a {ruta_img}")