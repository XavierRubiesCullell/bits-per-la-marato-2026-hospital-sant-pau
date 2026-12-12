from __future__ import annotations
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta
from typing import List, Dict, Tuple, Optional
import json

from src.models import Estudi, Pacient, Consultori, Protocol, Cita
from src.utils import (
    resol_ruta,
    hhmm_to_min,
    min_to_hhmm,
    restar_intervals,
    intersecar_intervals,
)

BUFFER_POST_ACTIVITAT_MIN = 10  # Regla R07: +10 min postactivitat a cada recurs


@dataclass
class FranjaHoraria:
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
    estudi: Estudi,
    id_protocol: Optional[str] = None,
    guardar_json_sortida: Optional[str] = None,
) -> List[FranjaHoraria]:
    """Genera les franges candidates d'un protocol a partir d'un `Estudi`.

    Creua la disponibilitat dels pacients amb la dels consultoris, resta els
    tancaments, els bloquejos i les cites ja planificades d'altres protocols,
    aplica el buffer de 10 min (R07) i les finestres de fase. No llegeix cap
    fitxer: tot surt dels atributs de l'`Estudi`.
    """
    from itertools import product

    from src.models import Consultori

    if not estudi.llista_protocols:
        return []

    if id_protocol is None:
        protocol = estudi.llista_protocols[0]
    else:
        protocol = next(
            (p for p in estudi.llista_protocols if p.id_protocol == id_protocol), None
        )
        if protocol is None:
            raise ValueError(f"No s'ha trobat el protocol {id_protocol} a l'estudi.")

    pacients: List[Pacient] = [
        p for p in estudi.llista_pacients if p.id_protocol == protocol.id_protocol
    ]
    ids_target = {p.id_pacient for p in pacients}
    cites_ocupacio: List[Cita] = [
        c for c in estudi.llista_cites if c.id_pacient not in ids_target
    ]

    noms_dies = ["Dl", "Dt", "Dc", "Dj", "Dv", "Ds", "Dg"]

    # Indexar tancaments generals i bloquejos per recurs i dia
    tancaments_generals = set()
    blocs_recurs: Dict[Tuple[str, str], List[Tuple[int, int]]] = {}
    blocs_pacient: Dict[Tuple[str, str], List[Tuple[int, int]]] = {}

    for b in estudi.llista_bloquejos:
        if b.entitat == "Consultori" and b.id is None:
            tancaments_generals.add(b.dia)
        elif b.entitat == "Consultori" and b.id is not None:
            ini = hhmm_to_min(b.hora_inici) if b.hora_inici and b.hora_fi else 0
            fi = hhmm_to_min(b.hora_fi) if b.hora_inici and b.hora_fi else 24 * 60
            blocs_recurs.setdefault((b.id, b.dia), []).append((ini, fi))
        elif b.entitat == "Pacient" and b.id is not None:
            ini = hhmm_to_min(b.hora_inici) if b.hora_inici and b.hora_fi else 0
            fi = hhmm_to_min(b.hora_fi) if b.hora_inici and b.hora_fi else 24 * 60
            blocs_pacient.setdefault((b.id, b.dia), []).append((ini, fi))

    # Les cites d'altres protocols bloquegen els recursos.
    for c in cites_ocupacio:
        c_ini = hhmm_to_min(c.hora_inici)
        c_fi = hhmm_to_min(c.hora_fi)
        for rec in c.id_consultori.split(";"):
            rec = rec.strip()
            if rec:
                blocs_recurs.setdefault((rec, c.dia), []).append(
                    (c_ini, c_fi + BUFFER_POST_ACTIVITAT_MIN)
                )

    recursos_per_grup: Dict[str, List[Consultori]] = {}
    edifici_per_recurs: Dict[str, str] = {}
    for c in estudi.llista_consultoris:
        recursos_per_grup.setdefault(c.id_grup_consultoris, []).append(c)
        edifici_per_recurs[c.id_consultori] = c.edifici

    def _intervals_recurs_dia(c: Consultori, dt: datetime) -> List[Tuple[int, int]]:
        dia_str = dt.strftime("%Y-%m-%d")
        if dia_str in tancaments_generals:
            return []
        if not c.dies_setmana_disponibles[dt.weekday()]:
            return []
        base = [(hhmm_to_min(c.hora_inicial), hhmm_to_min(c.hora_final))]
        return restar_intervals(base, blocs_recurs.get((c.id_consultori, dia_str), []))

    franges_totals: List[FranjaHoraria] = []

    for p in pacients:
        if not p.hora_inicial or not p.hora_final:
            continue

        p_ini = hhmm_to_min(p.hora_inicial)
        p_fi = hhmm_to_min(p.hora_final)
        d0_min_dt = datetime.strptime(p.d0_min, "%Y-%m-%d")
        d0_max_dt = datetime.strptime(p.d0_max, "%Y-%m-%d")

        for fase in protocol.llista_fase:
            data_inici_fase = d0_min_dt + timedelta(days=fase.dia_min)
            data_fi_fase = d0_max_dt + timedelta(days=fase.dia_max)

            for act in fase.llista_activitats:
                if act.opcional and not (p.accepta_tau and p.elegible_tau):
                    continue
                if act.id_activitat == "A07" and not (p.accepta_tau and p.elegible_tau):
                    continue

                grups = act.grups_consultoris_simultanis
                opcions = (
                    list(product(*[recursos_per_grup.get(g, []) for g in grups]))
                    if grups
                    else [()]
                )
                if grups and not opcions:
                    continue

                durada_total_recurs = act.minuts_durada + BUFFER_POST_ACTIVITAT_MIN
                n_dies = (data_fi_fase - data_inici_fase).days + 1

                for offset in range(n_dies):
                    dt = data_inici_fase + timedelta(days=offset)
                    dia_str = dt.strftime("%Y-%m-%d")

                    if fase.id_fase == "B" and act.id_activitat == "A09":
                        if not (d0_min_dt <= dt <= d0_max_dt):
                            continue
                    if dia_str in tancaments_generals:
                        continue
                    if not p.dies_setmana_disponibles[dt.weekday()]:
                        continue

                    intervals_p = restar_intervals(
                        [(p_ini, p_fi)],
                        blocs_pacient.get((p.id_pacient, dia_str), []),
                    )
                    if not intervals_p:
                        continue

                    for tupla_rec in opcions:
                        intervals_rec = [(0, 24 * 60)]
                        for r in tupla_rec:
                            intervals_rec = intersecar_intervals(
                                intervals_rec, _intervals_recurs_dia(r, dt)
                            )
                        if not intervals_rec:
                            continue

                        intervals_rec_ajustats = [
                            (r_ini, r_fi - BUFFER_POST_ACTIVITAT_MIN)
                            for r_ini, r_fi in intervals_rec
                            if (r_fi - r_ini) >= durada_total_recurs
                        ]
                        intervals_comuns = intersecar_intervals(
                            intervals_p, intervals_rec_ajustats
                        )

                        for c_ini, c_fi in intervals_comuns:
                            if (c_fi - c_ini) < act.minuts_durada:
                                continue
                            recs_ids = [r.id_consultori for r in tupla_rec]
                            edifs = sorted(
                                {
                                    edifici_per_recurs.get(r, "")
                                    for r in recs_ids
                                }
                                - {""}
                            )
                            franges_totals.append(
                                FranjaHoraria(
                                    id_pacient=p.id_pacient,
                                    id_fase=fase.id_fase,
                                    id_activitat=act.id_activitat,
                                    nom_activitat=act.nom_activitat,
                                    dia=dia_str,
                                    dia_setmana=noms_dies[dt.weekday()],
                                    inici_min=c_ini,
                                    fi_min=c_fi,
                                    hora_inici=min_to_hhmm(c_ini),
                                    hora_fi_activitat=min_to_hhmm(c_fi),
                                    hora_fi_recurs=min_to_hhmm(
                                        c_fi + BUFFER_POST_ACTIVITAT_MIN
                                    ),
                                    durada_activitat_min=act.minuts_durada,
                                    durada_reserva_recurs_min=durada_total_recurs,
                                    recursos_assignats=recs_ids,
                                    edificis=edifs,
                                )
                            )

    if guardar_json_sortida:
        ruta = resol_ruta(guardar_json_sortida)
        with open(ruta, "w", encoding="utf-8") as f:
            json.dump(
                [x.to_dict() for x in franges_totals], f, indent=2, ensure_ascii=False
            )

    return franges_totals


if __name__ == "__main__":
    from src.models import Estudi
    from src.utils import resol_ruta

    estudi = Estudi.carregar(resol_ruta("data/processed/estudi.json"))
    franges = generar_finestres_valides(estudi)
    print(f"Total d'intervals candidats vàlids generats: {len(franges)}")
