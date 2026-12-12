from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime
from typing import List, Dict, Tuple, Any
from ortools.sat.python import cp_model

from src.models import Pacient, Protocol, carregar_json
from src.preparar_forats import generar_finestres_valides, ForatValid
from src.utils import resol_ruta, data_a_int, int_a_data, min_to_hhmm

ORDRE_FASES = ["S", "B", "W4", "W8", "W12", "W16", "W20", "W24"]

# Hora (minuts des de mitjanit) en què un informe se suposa disponible (08:00, R09)
MINUT_INFORME_DISPONIBLE = 8 * 60


@dataclass(frozen=True)
class Informe:
    """Disponibilitat del resultat/informe d'una prova.

    No consumeix sala, personal ni temps actiu del pacient: és una dependència
    que s'allibera a les 08:00 de D + dies_retard (R04, R05, R09).
    """
    id_informe: str
    id_fase: str
    id_activitat_origen: str
    dies_retard: int
    minut_disponible: int = MINUT_INFORME_DISPONIBLE


def construir_informes(protocol: Protocol) -> List[Informe]:
    """Deriva els informes a partir del camp `dies_generacio_informe` de cada
    Prova del protocol (id = id_prova, p.ex. "S-A03")."""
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


def resoldre_pacient_unic(
    id_pacient_obj: str = "P001",
    data_dir: str = "data/processed",
    forats: List[ForatValid] | None = None,
) -> Dict[str, List[Dict[str, Any]]]:
    """
    Resol la planificació d'un sol pacient amb:
      1. Un espai de solucions a partir dels forats vàlids.
      2. Informes explícits (Informe) desacoblats de recursos i sales.
      3. Les restriccions dures R01-R12 (sense funció objectiu: cerca factible).

    Retorna un diccionari amb:
      - 'cites': activitats amb els seus recursos.
      - 'informes': moments en què un informe queda disponible.
    """
    pacients = carregar_json(Pacient, f"{resol_ruta(data_dir)}/pacients.json")
    protocols = carregar_json(Protocol, f"{resol_ruta(data_dir)}/protocols.json")
    protocol = protocols[0]

    pacient = next(p for p in pacients if p.id_pacient == id_pacient_obj)

    if forats is None:
        forats = generar_finestres_valides(data_dir=data_dir, guardar_json_sortida=None)

    # Filtrem només els forats del pacient que estem provant
    forats_p = [f for f in forats if f.id_pacient == id_pacient_obj]

    # Agrupem els forats candidats per tasca: clau = (id_fase, id_activitat)
    forats_per_tasca: Dict[Tuple[str, str], List[ForatValid]] = {}
    for f in forats_p:
        forats_per_tasca.setdefault((f.id_fase, f.id_activitat), []).append(f)

    # Identifiquem totes les tasques actives d'aquest pacient segons el protocol i R06 (PET tau)
    tasques: List[Tuple[str, str, int]] = []  # (id_fase, id_activitat, durada_min)
    _tasques_amb_act: List[Tuple[str, str, Any]] = []  # (id_fase, id_activitat, objecte Prova)
    info_fases: Dict[str, Any] = {}

    for fase in protocol.llista_fase:
        info_fases[fase.id_fase] = fase
        for act in fase.llista_activitats:
            # R06: les proves opcionals (p.ex. A07 PET tau) només entren si el pacient compleix la condició
            if act.opcional and not (pacient.accepta_tau and pacient.elegible_tau):
                continue
            tasques.append((fase.id_fase, act.id_activitat, act.minuts_durada))
            _tasques_amb_act.append((fase.id_fase, act.id_activitat, act))

    # =========================================================================
    # PAS 1: CREACIÓ DEL MODEL I ESPAI DE SOLUCIONS (VARIABLES)
    # =========================================================================
    model = cp_model.CpModel()

    dia_var: Dict[Tuple[str, str], cp_model.IntVar] = {}
    inici_var: Dict[Tuple[str, str], cp_model.IntVar] = {}
    fi_var: Dict[Tuple[str, str], cp_model.IntVar] = {}
    edifici_b_var: Dict[Tuple[str, str], cp_model.BoolVar] = {}  # 0 = Edifici A, 1 = Edifici B

    # Intervals opcionals per a cada recurs físic/personal (per aplicar NoOverlap - R07)
    intervals_per_recurs: Dict[str, List[cp_model.IntervalVar]] = {}
    seleccio_forats: Dict[Tuple[str, str], List[Tuple[cp_model.BoolVar, ForatValid]]] = {}

    for id_fase, id_act, durada in tasques:
        clau = (id_fase, id_act)
        candidats = forats_per_tasca.get(clau, [])
        if not candidats:
            raise ValueError(f"Sense forats candidats per a {id_pacient_obj} -> {clau}")

        dies_possibles = sorted({data_a_int(c.dia) for c in candidats})
        min_ini = min(c.inici_min for c in candidats)
        max_fi = max(c.fi_min for c in candidats)

        d_v = model.NewIntVar(min(dies_possibles), max(dies_possibles), f"dia_{id_fase}_{id_act}")
        i_v = model.NewIntVar(min_ini, max_fi - durada, f"ini_{id_fase}_{id_act}")
        f_v = model.NewIntVar(min_ini + durada, max_fi, f"fi_{id_fase}_{id_act}")
        ed_v = model.NewBoolVar(f"edifB_{id_fase}_{id_act}")

        model.Add(f_v == i_v + durada)

        dia_var[clau] = d_v
        inici_var[clau] = i_v
        fi_var[clau] = f_v
        edifici_b_var[clau] = ed_v

        # Cada tasca ha d'escollir EXACTAMENT un forat candidat (que ja porta associada la parella de recursos)
        bools_tasca: List[cp_model.BoolVar] = []
        seleccio_forats[clau] = []

        for idx, cand in enumerate(candidats):
            b = model.NewBoolVar(f"sel_{id_fase}_{id_act}_{idx}")
            bools_tasca.append(b)
            seleccio_forats[clau].append((b, cand))

            d_cand = data_a_int(cand.dia)
            model.Add(d_v == d_cand).OnlyEnforceIf(b)
            model.Add(i_v >= cand.inici_min).OnlyEnforceIf(b)
            model.Add(f_v <= cand.fi_min).OnlyEnforceIf(b)

            # Codifiquem edifici: A -> 0, B -> 1 (RM i PET són a B; la resta a A)
            es_edif_b = 1 if "B" in cand.edificis else 0
            model.Add(ed_v == es_edif_b).OnlyEnforceIf(b)

            # R07: Bloqueig del recurs durant (durada + 10 min) en temps absolut de l'any
            inici_abs = d_cand * 1440 + i_v
            durada_rec = cand.durada_reserva_recurs_min  # durada + 10 min
            for rec_id in cand.recursos_assignats:
                int_rec = model.NewOptionalFixedSizeIntervalVar(
                    inici_abs, durada_rec, b, f"int_{rec_id}_{id_fase}_{id_act}_{idx}"
                )
                intervals_per_recurs.setdefault(rec_id, []).append(int_rec)

        model.AddExactlyOne(bools_tasca)

    # --- Informes: variables de disponibilitat (sense sala ni temps actiu) ---
    informes_protocol = construir_informes(protocol)
    dia_informe_var: Dict[str, cp_model.IntVar] = {}
    min_informe_var: Dict[str, cp_model.IntVar] = {}

    for informe in informes_protocol:
        clau_origen = (informe.id_fase, informe.id_activitat_origen)
        if clau_origen not in dia_var:
            continue
        df_v = model.NewIntVar(0, 400, f"dia_{informe.id_informe}")
        mf_v = model.NewIntVar(0, 1440, f"min_{informe.id_informe}")
        # L'informe queda disponible a D + dies_retard a les 08:00 (R09)
        model.Add(df_v == dia_var[clau_origen] + informe.dies_retard)
        model.Add(mf_v == informe.minut_disponible)
        dia_informe_var[informe.id_informe] = df_v
        min_informe_var[informe.id_informe] = mf_v

    # =========================================================================
    # PAS 2: RESTRICCIONS DURES (R01 - R12)
    # =========================================================================

    # --- R07: Cap solapament en cap recurs (sales + professionals/equips) ---
    for rec_id, llista_ints in intervals_per_recurs.items():
        model.AddNoOverlap(llista_ints)

    # --- R02: Dia D0 (A09 de Basal) dins [d0_min, d0_max] i finestres de cada fase ---
    d0_var = dia_var[("B", "A09")]
    model.Add(d0_var >= data_a_int(pacient.d0_min))
    model.Add(d0_var <= data_a_int(pacient.d0_max))

    for id_fase, id_act, _ in tasques:
        fase_obj = info_fases[id_fase]
        model.Add(dia_var[(id_fase, id_act)] >= d0_var + fase_obj.dia_min)
        model.Add(dia_var[(id_fase, id_act)] <= d0_var + fase_obj.dia_max)

    # --- R12: Seqüència estricta de visites (no iniciar fase f+1 fins tancar A10 de fase f) ---
    fases_actives = [f for f in ORDRE_FASES if any(t[0] == f for t in tasques)]
    for idx in range(len(fases_actives) - 1):
        f_actual = fases_actives[idx]
        f_seguent = fases_actives[idx + 1]
        fi_tancament = fi_var[(f_actual, "A10")]
        dia_tancament = dia_var[(f_actual, "A10")]

        for f_t, a_t, _ in tasques:
            if f_t == f_seguent:
                # Dia posterior o mateix dia però hora d'inici >= fi d'A10 anterior
                model.Add(dia_var[(f_t, a_t)] >= dia_tancament)
                mateix_dia_f = model.NewBoolVar(f"md_fases_{f_actual}_{f_seguent}_{a_t}")
                model.Add(dia_var[(f_t, a_t)] == dia_tancament).OnlyEnforceIf(mateix_dia_f)
                model.Add(dia_var[(f_t, a_t)] != dia_tancament).OnlyEnforceIf(mateix_dia_f.Not())
                model.Add(inici_var[(f_t, a_t)] >= fi_tancament).OnlyEnforceIf(mateix_dia_f)

    # Funció auxiliar per imposar: tasca A acaba abans que comenci tasca B (mateix dia o posteriors)
    def _precedencia_estricta(t_abans: Tuple[str, str], t_despres: Tuple[str, str]):
        if t_abans not in dia_var or t_despres not in dia_var:
            return
        model.Add(dia_var[t_despres] >= dia_var[t_abans])
        mateix_d = model.NewBoolVar(f"prec_{t_abans}_{t_despres}")
        model.Add(dia_var[t_despres] == dia_var[t_abans]).OnlyEnforceIf(mateix_d)
        model.Add(dia_var[t_despres] != dia_var[t_abans]).OnlyEnforceIf(mateix_d.Not())
        model.Add(inici_var[t_despres] >= fi_var[t_abans]).OnlyEnforceIf(mateix_d)

    # Funció auxiliar per imposar: la tasca B va després que l'informe sigui disponible
    def _despres_de_informe(id_informe: str, t_despres: Tuple[str, str]):
        if id_informe not in dia_informe_var or t_despres not in dia_var:
            return
        model.Add(dia_var[t_despres] >= dia_informe_var[id_informe])
        mateix_d_informe = model.NewBoolVar(f"informe_{id_informe}_{t_despres}")
        model.Add(dia_var[t_despres] == dia_informe_var[id_informe]).OnlyEnforceIf(mateix_d_informe)
        model.Add(dia_var[t_despres] != dia_informe_var[id_informe]).OnlyEnforceIf(mateix_d_informe.Not())
        model.Add(inici_var[t_despres] >= min_informe_var[id_informe]).OnlyEnforceIf(mateix_d_informe)

    # --- Regles declarades a cada Prova (R06) ---
    for f_id, a_id, act in _tasques_amb_act:
        activa = (f_id, a_id)

        # R06: dies diferents respecte de les proves incompatibles
        for ref in act.incompatible_dia_amb:
            ref_fase, ref_act = ref.split("-", 1)
            if (ref_fase, ref_act) in dia_var:
                model.Add(dia_var[activa] != dia_var[(ref_fase, ref_act)])

    # --- Dependències declarades a `requereix` (R03, R04, R05, R09) ---
    # Cada activitat pot requerir d'altres (per id fase-activitat), amb o sense
    # esperar el seu informe. Si l'informe és requerit, s'aplica `_despres_de_informe`.
    for f_despres, a_despres, act_despres in _tasques_amb_act:
        t_despres = (f_despres, a_despres)
        for req in act_despres.requereix:
            ref_fase, ref_act = req["id_prova"].split("-", 1)
            if req.get("informe"):
                _despres_de_informe(req["id_prova"], t_despres)
            else:
                _precedencia_estricta((ref_fase, ref_act), t_despres)

    # --- R08: No solapament del pacient, descans post-A04 (15m), trasllat (5m o 15m) i límit actiu diari ---
    # --- R08: No solapament del pacient, descans posterior, trasllat (5m o 15m) i límit actiu diari ---
    proves_per_clau = {(f, a): act for f, a, act in _tasques_amb_act}
    for i in range(len(tasques)):
        f1, a1, dur1 = tasques[i]
        for j in range(i + 1, len(tasques)):
            f2, a2, dur2 = tasques[j]
            mateix_dia = model.NewBoolVar(f"p_md_{f1}_{a1}_{f2}_{a2}")
            model.Add(dia_var[(f1, a1)] == dia_var[(f2, a2)]).OnlyEnforceIf(mateix_dia)
            model.Add(dia_var[(f1, a1)] != dia_var[(f2, a2)]).OnlyEnforceIf(mateix_dia.Not())

            # Si cauen el mateix dia, una ha d'anar abans que l'altra
            t1_abans_t2 = model.NewBoolVar(f"ord_{f1}_{a1}_{f2}_{a2}")

            # Canvi d'edifici (edifici_b_var diferents -> 15 min trasllat; iguals -> 5 min trasllat)
            canvi_edif = model.NewBoolVar(f"cedif_{f1}_{a1}_{f2}_{a2}")
            model.Add(edifici_b_var[(f1, a1)] != edifici_b_var[(f2, a2)]).OnlyEnforceIf(canvi_edif)
            model.Add(edifici_b_var[(f1, a1)] == edifici_b_var[(f2, a2)]).OnlyEnforceIf(canvi_edif.Not())

            # Marge entre t1 -> t2: 15 si la prova té descans posterior o canvi d'edifici, sinó 5
            if proves_per_clau[(f1, a1)].descans_posterior_min > 0:
                marge_1_2 = 15
            else:
                marge_1_2 = model.NewIntVar(5, 15, f"m12_{f1}_{a1}_{f2}_{a2}")
                model.Add(marge_1_2 == 15).OnlyEnforceIf(canvi_edif)
                model.Add(marge_1_2 == 5).OnlyEnforceIf(canvi_edif.Not())

            # Marge entre t2 -> t1
            if proves_per_clau[(f2, a2)].descans_posterior_min > 0:
                marge_2_1 = 15
            else:
                marge_2_1 = model.NewIntVar(5, 15, f"m21_{f1}_{a1}_{f2}_{a2}")
                model.Add(marge_2_1 == 15).OnlyEnforceIf(canvi_edif)
                model.Add(marge_2_1 == 5).OnlyEnforceIf(canvi_edif.Not())

            model.Add(inici_var[(f2, a2)] >= fi_var[(f1, a1)] + marge_1_2).OnlyEnforceIf([mateix_dia, t1_abans_t2])
            model.Add(inici_var[(f1, a1)] >= fi_var[(f2, a2)] + marge_2_1).OnlyEnforceIf([mateix_dia, t1_abans_t2.Not()])

    # Límit diari de minuts actius (max_min_actius_dia, ex. 240 min) per cada dia amb activitat
    tots_dies_candidats = sorted({data_a_int(f.dia) for f in forats_p})
    for d in tots_dies_candidats:
        terms_actius = []
        for f_id, a_id, dur in tasques:
            b_dia = model.NewBoolVar(f"act_d{d}_{f_id}_{a_id}")
            model.Add(dia_var[(f_id, a_id)] == d).OnlyEnforceIf(b_dia)
            model.Add(dia_var[(f_id, a_id)] != d).OnlyEnforceIf(b_dia.Not())
            terms_actius.append(b_dia * dur)
        model.Add(sum(terms_actius) <= pacient.temps_max_estudi)

    # =========================================================================
    # RESOLUCIÓ (SENSE FUNCIÓ OBJECTIU ENCARA)
    # =========================================================================
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = 15.0
    status = solver.Solve(model)

    print(f"Estat del solver per a {id_pacient_obj}: {solver.StatusName(status)}")
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return {"cites": [], "fites_informe": []}

    print(f"Dia D0 assignat: {int_a_data(solver.Value(d0_var))}\n")

    agenda: List[Dict[str, Any]] = []
    for f_id, a_id, dur in tasques:
        clau = (f_id, a_id)
        d_val = solver.Value(dia_var[clau])
        i_val = solver.Value(inici_var[clau])
        f_val = solver.Value(fi_var[clau])

        cand_escollit = next(cand for b, cand in seleccio_forats[clau] if solver.Value(b) == 1)
        agenda.append({
            "tipus": "ACTIVITAT",
            "pacient_id": id_pacient_obj,
            "fase_id": f_id,
            "activitat_id": a_id,
            "nom_activitat": cand_escollit.nom_activitat,
            "dia": int_a_data(d_val),
            "hora_inici": min_to_hhmm(i_val),
            "hora_fi": min_to_hhmm(f_val),
            "durada_min": dur,
            "recursos": cand_escollit.recursos_assignats,
        })

    informes_resolts: List[Dict[str, Any]] = []
    for informe in informes_protocol:
        if informe.id_informe in dia_informe_var:
            informes_resolts.append({
                "tipus": "INFORME",
                "id_informe": informe.id_informe,
                "pacient_id": id_pacient_obj,
                "fase_id": informe.id_fase,
                "activitat_origen": informe.id_activitat_origen,
                "dia": int_a_data(solver.Value(dia_informe_var[informe.id_informe])),
                "hora_disponible": min_to_hhmm(solver.Value(min_informe_var[informe.id_informe])),
                "durada_min": 0,
                "recursos": [],
            })

    agenda.sort(key=lambda x: (x["dia"], x["hora_inici"]))
    informes_resolts.sort(key=lambda x: (x["dia"], x["hora_disponible"]))
    return {"cites": agenda, "informes": informes_resolts}


if __name__ == "__main__":
    res = resoldre_pacient_unic("P001")
    dia_anterior = None
    for cita in res["cites"]:
        if cita["dia"] != dia_anterior:
            if dia_anterior is not None:
                print("-" * 92)
            dia_anterior = cita["dia"]
        print(
            f"{cita['dia']} | {cita['hora_inici']}-{cita['hora_fi']} ({cita['durada_min']:3d}m) | "
            f"Fase {cita['fase_id']:3s} | {cita['activitat_id']} ({cita['nom_activitat'][:26]:26s}) | "
            f"Recursos: {cita['recursos']}"
        )

    print("\n=== INFORMES (sense consum de recursos) ===")
    for informe in res["informes"]:
        print(
            f"{informe['dia']} | {informe['hora_disponible']} | Fase {informe['fase_id']:3s} | "
            f"{informe['id_informe']} (origen: {informe['activitat_origen']})"
        )