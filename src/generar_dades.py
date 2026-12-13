import os
from pathlib import Path
from typing import Any, Dict, List, Tuple
import pandas as pd
import yaml

from src.models import (
    Pacient,
    Consultori,
    Protocol,
    Fase,
    Prova,
    Bloqueig,
    Estudi,
)
from src.utils import resol_ruta, iso_days_to_bool_list, str_to_bool, llegir_taula
from src.config import PER_PACIENT, PERFIL_DEFECTE


def carregar_informes(base_dir: str = "data/raw") -> List[Dict]:
    """Llegeix els informes del YAML (font única de relacions origen→consumidor)."""
    ruta = os.path.join(resol_ruta(base_dir), "informes.yaml")
    with open(ruta, "r", encoding="utf-8") as f:
        contingut = yaml.safe_load(f) or {}
    return contingut.get("informes", [])


def carregar_restriccions(base_dir: str = "data/raw") -> List[Dict]:
    """Llegeix les restriccions que són regles per prova (R01, R03, R05, R06, R08, R10)."""
    ruta = os.path.join(resol_ruta(base_dir), "restriccions.yaml")
    with open(ruta, "r", encoding="utf-8") as f:
        contingut = yaml.safe_load(f) or {}
    return contingut.get("restriccions", [])


def _construir_bloquejos(df_tancaments, df_cal) -> List[Bloqueig]:
    llista_bloqueig: List[Bloqueig] = []

    for _, row in df_tancaments.iterrows():
        llista_bloqueig.append(
            Bloqueig(
                entitat="Consultori",
                id=None,
                dia=str(row["data"])[:10],
                hora_inici=None,
                hora_fi=None,
            )
        )

    df_cal_no_free = df_cal[df_cal["status"].isin(["BUSY", "RESERVED"])]
    for _, row in df_cal_no_free.iterrows():
        llista_bloqueig.append(
            Bloqueig(
                entitat="Consultori",
                id=str(row["resource_id"]),
                dia=str(row["data"])[:10],
                hora_inici=str(row["inici"]),
                hora_fi=str(row["fi"]),
            )
        )

    return llista_bloqueig


def _construir_consultoris(df_recursos) -> List[Consultori]:
    llista_consultori: List[Consultori] = []
    for _, row in df_recursos.iterrows():
        llista_consultori.append(
            Consultori(
                id_consultori=str(row["resource_id"]),
                id_grup_consultoris=str(row["group_id"]),
                dies_setmana_disponibles=iso_days_to_bool_list(row["dies_setmana_iso"]),
                hora_inicial=str(row["inici_habitual"]),
                hora_final=str(row["fi_habitual"]),
                edifici=str(row.get("edifici", "")),
            )
        )
    return llista_consultori


def _construir_cataleg_activitats(df_activitats) -> Dict[str, dict]:
    cataleg_activitats: Dict[str, dict] = {}
    for _, row in df_activitats.iterrows():
        act_id = str(row["activity_id"])
        grups = [g.strip() for g in str(row["grups_simultanis"]).split(";") if g.strip()]
        cataleg_activitats[act_id] = {
            "id_activitat": act_id,
            "nom_activitat": str(row["nom"]),
            "minuts_durada": int(row["durada_min"]),
            "grups_consultoris_simultanis": grups,
            "servei": str(row["servei"]),
        }
    return cataleg_activitats


def _carregar_regles_protocol(
    base_dir: str,
) -> Tuple[Dict[tuple, int], Dict[tuple, List[Dict[str, Any]]], Dict[tuple, Dict[str, Any]]]:
    informes = carregar_informes(base_dir)
    dies_generacio: Dict[tuple, int] = {}
    requereix: Dict[tuple, List[Dict[str, Any]]] = {}

    for informe in informes:
        fase, origen = informe["fase"], informe["origen"]
        dies_retard = int(informe["dies_retard"])
        dies_generacio[(fase, origen)] = dies_retard
        for consumidor in informe.get("consumidors", []):
            requereix.setdefault((fase, consumidor), []).append(
                {"id_prova": f"{fase}-{origen}", "informe": True}
            )

    restriccions = carregar_restriccions(base_dir)
    regles_per_prova: Dict[tuple, Dict[str, Any]] = {
        (r["fase"], r["activitat"]): r for r in restriccions
    }
    for (fase, activitat), regla in regles_per_prova.items():
        for ref in regla.get("requereix", []):
            requereix.setdefault((fase, activitat), []).append(
                {"id_prova": ref, "informe": False}
            )

    return dies_generacio, requereix, regles_per_prova


def _construir_protocol(
    df_visites,
    df_soa,
    df_participants,
    cataleg_activitats: Dict[str, dict],
    dies_generacio: Dict[tuple, int],
    requereix: Dict[tuple, List[Dict[str, Any]]],
    regles_per_prova: Dict[tuple, Dict[str, Any]],
) -> Protocol:
    id_protocol = (
        str(df_participants["study_id"].iloc[0])
        if not df_participants.empty
        else "NEURO-RUTA-02"
    )
    llista_fase: List[Fase] = []

    for _, v_row in df_visites.iterrows():
        v_id = str(v_row["visit_id"])
        acts_fase: List[Prova] = []
        if v_id in df_soa.columns:
            for _, s_row in df_soa.iterrows():
                act_id = str(s_row["activity_id"])
                marca = str(s_row[v_id]).strip().upper()
                if marca not in {"X", "O"} or act_id not in cataleg_activitats:
                    continue

                base = cataleg_activitats[act_id]
                regla = regles_per_prova.get((v_id, act_id), {})
                acts_fase.append(
                    Prova(
                        id_activitat=act_id,
                        nom_activitat=base["nom_activitat"],
                        id_fase=v_id,
                        minuts_durada=base["minuts_durada"],
                        grups_consultoris_simultanis=list(
                            base["grups_consultoris_simultanis"]
                        ),
                        servei=base["servei"],
                        dies_generacio_informe=dies_generacio.get((v_id, act_id), 0),
                        requereix=list(requereix.get((v_id, act_id), [])),
                        descans_posterior_min=int(
                            regla.get("descans_posterior_min", 0)
                        ),
                        opcional=bool(regla.get("opcional", False)),
                        incompatible_dia_amb=list(
                            regla.get("incompatible_dia_amb", [])
                        ),
                    )
                )

        llista_fase.append(
            Fase(
                id_fase=v_id,
                nom_fase=str(v_row["nom"]),
                id_protocol=id_protocol,
                dia_min=int(v_row["dia_min"]),
                dia_max=int(v_row["dia_max"]),
                llista_activitats=acts_fase,
            )
        )

    return Protocol(id_protocol=id_protocol, llista_fase=llista_fase)


def _construir_pacients(df_participants, df_disp) -> List[Pacient]:
    llista_pacient: List[Pacient] = []

    for _, p_row in df_participants.iterrows():
        p_id = str(p_row["participant_id"])
        disp_p = df_disp[df_disp["participant_id"] == p_id]

        dies_bool = [False] * 7
        hores_inici: List[str] = []
        hores_fi: List[str] = []
        for _, d_row in disp_p.iterrows():
            idx = int(d_row["dia_setmana_iso"]) - 1
            if 0 <= idx < 7:
                dies_bool[idx] = True
            hores_inici.append(str(d_row["inici"]))
            hores_fi.append(str(d_row["fi"]))

        llista_pacient.append(
            Pacient(
                id_pacient=p_id,
                id_protocol=str(p_row["study_id"]),
                d0_min=str(p_row["d0_min"])[:10],
                d0_max=str(p_row["d0_max"])[:10],
                accepta_tau=str_to_bool(p_row["accepta_tau"]),
                elegible_tau=str_to_bool(p_row["elegible_tau"]),
                temps_max_estudi=int(p_row["max_min_actius_dia"]),
                requereix_acompanyant=str_to_bool(p_row["acompanyant_nps"]),
                perfil=PER_PACIENT.get(p_id, PERFIL_DEFECTE),
                restriccions_calendari=[],
                dies_setmana_disponibles=dies_bool,
                hora_inicial=min(hores_inici) if hores_inici else None,
                hora_final=max(hores_fi) if hores_fi else None,
            )
        )

    return llista_pacient


def carregar_i_generar_objectes(
    base_dir: str = "data/raw",
    prefix_csv: str = "NEURO_RUTA_02_calendaris_i_dades_2027.xlsm - ",
    excel_fallback: str = "NEURO_RUTA_02_calendaris_i_dades_2027.xlsm",
) -> Estudi:
    excel_path = os.path.join(resol_ruta(base_dir), excel_fallback)

    df_tancaments = llegir_taula(base_dir, prefix_csv, "tancaments", excel_path)
    df_recursos = llegir_taula(base_dir, prefix_csv, "recursos", excel_path)
    df_visites = llegir_taula(base_dir, prefix_csv, "visites", excel_path)
    df_activitats = llegir_taula(base_dir, prefix_csv, "activitats", excel_path)
    df_soa = llegir_taula(base_dir, prefix_csv, "schedule_of_activities", excel_path)
    df_participants = llegir_taula(base_dir, prefix_csv, "participants", excel_path)
    df_disp = llegir_taula(
        base_dir, prefix_csv, "disponibilitat_participants", excel_path
    )
    df_cal = llegir_taula(base_dir, prefix_csv, "calendaris_2027", excel_path)

    cataleg_activitats = _construir_cataleg_activitats(df_activitats)
    dies_generacio, requereix, regles_per_prova = _carregar_regles_protocol(base_dir)

    return Estudi(
        llista_pacients=_construir_pacients(df_participants, df_disp),
        llista_consultoris=_construir_consultoris(df_recursos),
        llista_protocols=[
            _construir_protocol(
                df_visites,
                df_soa,
                df_participants,
                cataleg_activitats,
                dies_generacio,
                requereix,
                regles_per_prova,
            )
        ],
        llista_bloquejos=_construir_bloquejos(df_tancaments, df_cal),
        llista_cites=[],
    )


def main() -> None:
    estudi = carregar_i_generar_objectes(base_dir="data/raw")
    out_dir = Path(resol_ruta("data/processed"))
    out_dir.mkdir(parents=True, exist_ok=True)

    # Font de veritat per al planificador.
    estudi.desar(str(out_dir / "estudi.json"))

    print(f"Estudi generat correctament a {out_dir / 'estudi.json'}")
    print(f"  - pacients: {len(estudi.llista_pacients)}")
    print(f"  - consultoris: {len(estudi.llista_consultoris)}")
    print(f"  - protocols: {len(estudi.llista_protocols)}")
    print(f"  - bloquejos: {len(estudi.llista_bloquejos)}")
    print(f"  - cites: {len(estudi.llista_cites)}")


if __name__ == "__main__":
    main()
