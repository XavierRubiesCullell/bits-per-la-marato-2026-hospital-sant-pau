import os
from pathlib import Path
from typing import Dict, List
import pandas as pd
import yaml

from src.models import (
    Pacient,
    Consultori,
    Protocol,
    Fase,
    Prova,
    Cita,
    Bloqueig,
    desar_json,
)
from src.utils import resol_ruta, iso_days_to_bool_list, str_to_bool, llegir_taula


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


def carregar_i_generar_objectes(
    base_dir: str = "data/raw",
    prefix_csv: str = "NEURO_RUTA_02_calendaris_i_dades_2027.xlsm - ",
    excel_fallback: str = "NEURO_RUTA_02_calendaris_i_dades_2027.xlsm",
) -> Dict[str, List]:
    excel_path = os.path.join(resol_ruta(base_dir), excel_fallback)

    df_tancaments = llegir_taula(base_dir, prefix_csv, "tancaments", excel_path)
    df_recursos = llegir_taula(base_dir, prefix_csv, "recursos", excel_path)
    df_visites = llegir_taula(base_dir, prefix_csv, "visites", excel_path)
    df_activitats = llegir_taula(base_dir, prefix_csv, "activitats", excel_path)
    df_soa = llegir_taula(base_dir, prefix_csv, "schedule_of_activities", excel_path)
    df_participants = llegir_taula(base_dir, prefix_csv, "participants", excel_path)
    df_disp = llegir_taula(base_dir, prefix_csv, "disponibilitat_participants", excel_path)
    df_cal = llegir_taula(base_dir, prefix_csv, "calendaris_2027", excel_path)

    # 1. BLOQUEIGS (tancaments generals + franges BUSY/RESERVED dels recursos)
    llista_bloqueig: List[Bloqueig] = []

    for _, row in df_tancaments.iterrows():
        dia_str = str(row["data"])[:10]
        llista_bloqueig.append(
            Bloqueig(
                entitat="Consultori",
                id=None,  # Nul perquè aplica a tots els consultoris
                dia=dia_str,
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

    # 2. CONSULTORIS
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

    # 3. ACTIVITATS & FASES & PROTOCOL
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

    id_protocol = str(df_participants["study_id"].iloc[0]) if not df_participants.empty else "NEURO-RUTA-02"
    llista_fase: List[Fase] = []
    llista_activitat_per_fase: List[Prova] = []

    # Informes (R04, R05, R09): el YAML indica, per (fase, origen), el retard de
    # l'informe i qui el consumeix. Es desplega a:
    #   - dies_generacio_informe a l'activitat origen
    #   - una entrada a `requereix` (amb informe=True) de cada consumidor
    informes = carregar_informes(base_dir)
    dies_generacio: Dict[tuple, int] = {}                # (fase, origen) -> dies_retard
    requereix: Dict[tuple, List[Dict[str, Any]]] = {}    # (fase, consumidor) -> [{"id_prova", "informe"}]
    for informe in informes:
        fase, origen = informe["fase"], informe["origen"]
        dies_retard = int(informe["dies_retard"])
        dies_generacio[(fase, origen)] = dies_retard
        for consumidor in informe.get("consumidors", []):
            requereix.setdefault((fase, consumidor), []).append(
                {"id_prova": f"{fase}-{origen}", "informe": True}
            )

    # Restriccions que són regles (R01, R03, R05, R06, R08, R10).
    restriccions = carregar_restriccions(base_dir)
    regles_per_prova: Dict[tuple, Dict[str, Any]] = {
        (r["fase"], r["activitat"]): r for r in restriccions
    }
    for (fase, activitat), r in regles_per_prova.items():
        for ref in r.get("requereix", []):
            requereix.setdefault((fase, activitat), []).append(
                {"id_prova": ref, "informe": False}
            )

    for _, v_row in df_visites.iterrows():
        v_id = str(v_row["visit_id"])
        acts_fase: List[Prova] = []
        if v_id in df_soa.columns:
            for _, s_row in df_soa.iterrows():
                act_id = str(s_row["activity_id"])
                marca = str(s_row[v_id]).strip().upper()
                if marca in {"X", "O"} and act_id in cataleg_activitats:
                    base = cataleg_activitats[act_id]
                    regla = regles_per_prova.get((v_id, act_id), {})
                    act_inst = Prova(
                        id_activitat=act_id,
                        nom_activitat=base["nom_activitat"],
                        id_fase=v_id,
                        minuts_durada=base["minuts_durada"],
                        grups_consultoris_simultanis=list(base["grups_consultoris_simultanis"]),
                        servei=base["servei"],
                        dies_generacio_informe=dies_generacio.get((v_id, act_id), 0),
                        requereix=list(requereix.get((v_id, act_id), [])),
                        descans_posterior_min=int(regla.get("descans_posterior_min", 0)),
                        opcional=bool(regla.get("opcional", False)),
                        incompatible_dia_amb=list(regla.get("incompatible_dia_amb", [])),
                    )
                    acts_fase.append(act_inst)
                    llista_activitat_per_fase.append(act_inst)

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

    protocol = Protocol(id_protocol=id_protocol, llista_fase=llista_fase)

    # 4. CITES INICIALS (cap: no se n'agafen de l'Excel)
    llista_cita: List[Cita] = []

    # 5. PACIENTS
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

        h_ini = min(hores_inici) if hores_inici else None
        h_fi = max(hores_fi) if hores_fi else None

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
                llista_proves_programades=[],
                restriccions_calendari=[],
                dies_setmana_disponibles=dies_bool,
                hora_inicial=h_ini,
                hora_final=h_fi,
            )
        )

    return {
        "pacients": llista_pacient,
        "consultoris": llista_consultori,
        "protocols": [protocol],
        "fases": llista_fase,
        "activitats": llista_activitat_per_fase,
        "cites": llista_cita,
        "bloquejos": llista_bloqueig,
    }


def main():
    dades = carregar_i_generar_objectes(base_dir="data/raw")
    out_dir = Path(resol_ruta("data/processed"))
    out_dir.mkdir(parents=True, exist_ok=True)

    desar_json(dades["pacients"], str(out_dir / "pacients.json"))
    desar_json(dades["consultoris"], str(out_dir / "consultoris.json"))
    desar_json(dades["protocols"], str(out_dir / "protocols.json"))
    desar_json(dades["fases"], str(out_dir / "fases.json"))
    desar_json(dades["activitats"], str(out_dir / "activitats.json"))
    desar_json(dades["cites"], str(out_dir / "cites.json"))
    desar_json(dades["bloquejos"], str(out_dir / "bloquejos.json"))

    print(f"JSONs generats correctament a {out_dir}/:")
    for k, v in dades.items():
        print(f"  - {k}: {len(v)} elements")


if __name__ == "__main__":
    main()
