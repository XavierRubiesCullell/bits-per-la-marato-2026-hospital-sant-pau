from __future__ import annotations
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta
from typing import List, Dict, Tuple, Optional
import json

from src.models import (
    Pacient,
    Consultori,
    Protocol,
    Fase,
    Activitat,
    Bloqueig,
    Cita,
    carregar_json,
)

BUFFER_POST_ACTIVITAT_MIN = 10  # Regla R07: +10 min postactivitat a cada recurs


def _hhmm_to_min(hhmm: str) -> int:
    h, m = map(int, hhmm.split(":"))
    return h * 60 + m


def _min_to_hhmm(mins: int) -> str:
    return f"{mins // 60:02d}:{mins % 60:02d}"


def _restar_intervals(
    base: List[Tuple[int, int]], bloquejats: List[Tuple[int, int]]
) -> List[Tuple[int, int]]:
    """Donada una llista d'intervals lliures [ini, fi), hi resta els intervals ocupats."""
    lliures = list(base)
    for b_ini, b_fi in bloquejats:
        nous_lliures: List[Tuple[int, int]] = []
        for l_ini, l_fi in lliures:
            if b_fi <= l_ini or b_ini >= l_fi:
                nous_lliures.append((l_ini, l_fi))
            else:
                if b_ini > l_ini:
                    nous_lliures.append((l_ini, b_ini))
                if b_fi < l_fi:
                    nous_lliures.append((b_fi, l_fi))
        lliures = nous_lliures
    return [(a, b) for a, b in lliures if b > a]


def _intersecar_intervals(
    llista_a: List[Tuple[int, int]], llista_b: List[Tuple[int, int]]
) -> List[Tuple[int, int]]:
    """Calcula la intersecció temporal entre dues llistes d'intervals [ini, fi)."""
    resultat: List[Tuple[int, int]] = []
    for a_ini, a_fi in llista_a:
        for b_ini, b_fi in llista_b:
            ini = max(a_ini, b_ini)
            fi = min(a_fi, b_fi)
            if fi > ini:
                resultat.append((ini, fi))
    return resultat


@dataclass
class ForatValid:
    id_pacient: str
    id_fase: str
    id_activitat: str
    nom_activitat: str
    dia: str
    dia_setmana: str
    inici_min: int
    fi_min: int
    hora_inici: str
    hora_fi_activitat: str
    hora_fi_recurs: str
    durada_activitat_min: int
    durada_reserva_recurs_min: int
    recursos_assignats: List[str]
    edificis: List[str]

    def to_dict(self) -> Dict:
        return asdict(self)


def generar_finestres_valides(
    data_dir: str = "data/processed",
    guardar_json_sortida: Optional[str] = "data/processed/forats_valids.json",
) -> List[ForatValid]:
    """
    Capa 1 (Pre-processament):
    Creua disponibilitats de pacients, disponibilitats de consultoris/recursos,
    tancaments generals, bloquejos BUSY/RESERVED, buffer de 10 min (R07) i
    finestres màximes per fase (D0_min + dia_min .. D0_max + dia_max) per obtenir
    tots els forats candidats reals per a cada pacient, fase i activitat.
    """
    pacients: List[Pacient] = carregar_json(Pacient, f"{data_dir}/pacients.json")
    consultoris: List[Consultori] = carregar_json(Consultori, f"{data_dir}/consultoris.json")
    protocols: List[Protocol] = carregar_json(Protocol, f"{data_dir}/protocols.json")
    bloquejos: List[Bloqueig] = carregar_json(Bloqueig, f"{data_dir}/bloquejos.json")
    cites: List[Cita] = carregar_json(Cita, f"{data_dir}/cites.json")

    protocol = protocols[0]
    noms_dies = ["Dl", "Dt", "Dc", "Dj", "Dv", "Ds", "Dg"]

    # Indexar tancaments generals i bloquejos per recurs i dia
    tancaments_generals = set()
    blocs_recurs: Dict[Tuple[str, str], List[Tuple[int, int]]] = {}
    blocs_pacient: Dict[Tuple[str, str], List[Tuple[int, int]]] = {}

    for b in bloquejos:
        if b.entitat == "Consultori" and b.id is None:
            tancaments_generals.add(b.dia)
        elif b.entitat == "Consultori" and b.id is not None:
            if b.hora_inici is None or b.hora_fi is None:
                blocs_recurs.setdefault((b.id, b.dia), []).append((0, 24 * 60))
            else:
                blocs_recurs.setdefault((b.id, b.dia), []).append(
                    (_hhmm_to_min(b.hora_inici), _hhmm_to_min(b.hora_fi))
                )
        elif b.entitat == "Pacient" and b.id is not None:
            if b.hora_inici is None or b.hora_fi is None:
                blocs_pacient.setdefault((b.id, b.dia), []).append((0, 24 * 60))
            else:
                blocs_pacient.setdefault((b.id, b.dia), []).append(
                    (_hhmm_to_min(b.hora_inici), _hhmm_to_min(b.hora_fi))
                )

    # Indexar consultoris per grup
    recursos_per_grup: Dict[str, List[Consultori]] = {}
    for c in consultoris:
        recursos_per_grup.setdefault(c.id_grup_consultoris, []).append(c)

    # Cites inicials confirmades per (pacient, activitat)
    cites_confirmades: Dict[Tuple[str, str], Cita] = {}
    for c in cites:
        cites_confirmades[(c.id_pacient, c.id_activitat)] = c

    def _intervals_recurs_dia(c: Consultori, dt: datetime) -> List[Tuple[int, int]]:
        dia_str = dt.strftime("%Y-%m-%d")
        if dia_str in tancaments_generals:
            return []
        if not c.dies_setmana_disponibles[dt.weekday()]:
            return []
        base = [(_hhmm_to_min(c.hora_inicial), _hhmm_to_min(c.hora_final))]
        ocupats = blocs_recurs.get((c.id_consultori, dia_str), [])
        return _restar_intervals(base, ocupats)

    forats_totals: List[ForatValid] = []

    for p in pacients:
        if not p.hora_inicial or not p.hora_final:
            continue
        p_ini = _hhmm_to_min(p.hora_inicial)
        p_fi = _hhmm_to_min(p.hora_final)
        d0_min_dt = datetime.strptime(p.d0_min, "%Y-%m-%d")
        d0_max_dt = datetime.strptime(p.d0_max, "%Y-%m-%d")

        for fase in protocol.llista_fase:
            # Rang de dates possibles per aquesta fase combinant [d0_min, d0_max] i [dia_min, dia_max]
            data_inici_fase = d0_min_dt + timedelta(days=fase.dia_min)
            data_fi_fase = d0_max_dt + timedelta(days=fase.dia_max)

            for act in fase.llista_activitats:
                # Regla R06: A07 (PET tau) només si accepta_tau i elegible_tau
                if act.id_activitat == "A07":
                    if not (p.accepta_tau and p.elegible_tau):
                        continue

                # Si l'activitat ja té cita confirmada (ex. AP001, AP002), aquest és el seu únic slot fix
                cita_fixa = cites_confirmades.get((p.id_pacient, act.id_activitat))
                if cita_fixa:
                    dt_fixa = datetime.strptime(cita_fixa.dia, "%Y-%m-%d")
                    ini_m = _hhmm_to_min(cita_fixa.hora_inici)
                    fi_m = _hhmm_to_min(cita_fixa.hora_fi)
                    recs = [r.strip() for r in cita_fixa.id_consultori.split(";") if r.strip()]
                    edifs = sorted({c.edifici for c in consultoris if c.id_consultori in recs and c.edifici})
                    forats_totals.append(
                        ForatValid(
                            id_pacient=p.id_pacient,
                            id_fase=fase.id_fase,
                            id_activitat=act.id_activitat,
                            nom_activitat=act.nom_activitat,
                            dia=cita_fixa.dia,
                            dia_setmana=noms_dies[dt_fixa.weekday()],
                            inici_min=ini_m,
                            fi_min=fi_m,
                            hora_inici=cita_fixa.hora_inici,
                            hora_fi_activitat=cita_fixa.hora_fi,
                            hora_fi_recurs=_min_to_hhmm(fi_m + BUFFER_POST_ACTIVITAT_MIN),
                            durada_activitat_min=act.minuts_durada,
                            durada_reserva_recurs_min=act.minuts_durada + BUFFER_POST_ACTIVITAT_MIN,
                            recursos_assignats=recs,
                            edificis=edifs,
                        )
                    )
                    continue

                # Combinacions de recursos dels grups simultanis requerits (ex. NEU x CONS)
                grups = act.grups_consultoris_simultanis
                if len(grups) == 1:
                    parelles_recursos = [(r,) for r in recursos_per_grup.get(grups[0], [])]
                else:
                    parelles_recursos = [
                        (r1, r2)
                        for r1 in recursos_per_grup.get(grups[0], [])
                        for r2 in recursos_per_grup.get(grups[1], [])
                    ]

                durada_total_recurs = act.minuts_durada + BUFFER_POST_ACTIVITAT_MIN

                n_dies = (data_fi_fase - data_inici_fase).days + 1
                for offset in range(n_dies):
                    dt = data_inici_fase + timedelta(days=offset)
                    dia_str = dt.strftime("%Y-%m-%d")

                    # Regla R02: a la fase B, A09 només pot caure dins [d0_min, d0_max]
                    if fase.id_fase == "B" and act.id_activitat == "A09":
                        if not (d0_min_dt <= dt <= d0_max_dt):
                            continue

                    # Disponibilitat del pacient aquell dia (R09)
                    if dia_str in tancaments_generals:
                        continue
                    if not p.dies_setmana_disponibles[dt.weekday()]:
                        continue

                    intervals_p = _restar_intervals(
                        [(p_ini, p_fi)], blocs_pacient.get((p.id_pacient, dia_str), [])
                    )
                    if not intervals_p:
                        continue

                    for tupla_rec in parelles_recursos:
                        # Intersecció de disponibilitat de tots els recursos simultanis
                        intervals_rec = _intervals_recurs_dia(tupla_rec[0], dt)
                        for extra_rec in tupla_rec[1:]:
                            intervals_rec = _intersecar_intervals(
                                intervals_rec, _intervals_recurs_dia(extra_rec, dt)
                            )
                        if not intervals_rec:
                            continue

                        # L'activitat del pacient ha de cabre dins intervals_p,
                        # i l'activitat + 10 min buffer ha de cabre dins intervals_rec (R07)
                        intervals_rec_ajustats = [
                            (r_ini, r_fi - BUFFER_POST_ACTIVITAT_MIN)
                            for r_ini, r_fi in intervals_rec
                            if (r_fi - r_ini) >= durada_total_recurs
                        ]
                        intervals_comuns = _intersecar_intervals(intervals_p, intervals_rec_ajustats)

                        for c_ini, c_fi in intervals_comuns:
                            if (c_fi - c_ini) >= act.minuts_durada:
                                recs_ids = [r.id_consultori for r in tupla_rec]
                                edifs = sorted({r.edifici for r in tupla_rec if r.edifici})
                                forats_totals.append(
                                    ForatValid(
                                        id_pacient=p.id_pacient,
                                        id_fase=fase.id_fase,
                                        id_activitat=act.id_activitat,
                                        nom_activitat=act.nom_activitat,
                                        dia=dia_str,
                                        dia_setmana=noms_dies[dt.weekday()],
                                        inici_min=c_ini,
                                        fi_min=c_fi,
                                        hora_inici=_min_to_hhmm(c_ini),
                                        hora_fi_activitat=_min_to_hhmm(c_fi),
                                        hora_fi_recurs=_min_to_hhmm(c_fi + BUFFER_POST_ACTIVITAT_MIN),
                                        durada_activitat_min=act.minuts_durada,
                                        durada_reserva_recurs_min=durada_total_recurs,
                                        recursos_assignats=recs_ids,
                                        edificis=edifs,
                                    )
                                )

    if guardar_json_sortida:
        with open(guardar_json_sortida, "w", encoding="utf-8") as f:
            json.dump([x.to_dict() for x in forats_totals], f, indent=2, ensure_ascii=False)

    return forats_totals


if __name__ == "__main__":
    forats = generar_finestres_valides()
    print(f"Total d'intervals candidats vàlids generats: {len(forats)}")
