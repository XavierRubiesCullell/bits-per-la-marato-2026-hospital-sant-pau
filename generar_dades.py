import os
from typing import Dict, List, Tuple, Optional
import pandas as pd

from models import (
    Pacient,
    Consultori,
    Protocol,
    Fase,
    Activitat,
    Cita,
    Bloqueig,
    desar_json,
)


def _iso_days_to_bool_list(iso_str: str) -> List[bool]:
    """Converteix '1;2;3;4' (1=Dilluns .. 7=Diumenge) en [True, True, True, True, False, False, False]."""
    dies = [False] * 7
    if pd.isna(iso_str) or not str(iso_str).strip():
        return dies
    for token in str(iso_str).split(";"):
        token = token.strip()
        if token.isdigit():
            idx = int(token) - 1
            if 0 <= idx < 7:
                dies[idx] = True
    return dies


def _str_to_bool(val) -> bool:
    if isinstance(val, bool):
        return val
    return str(val).strip().upper() in {"YES", "TRUE", "1", "SI", "SÍ"}


def _llegir_taula(base_dir: str, prefix_csv: str, nom_taula: str, excel_path: Optional[str] = None) -> pd.DataFrame:
    """Llegeix la taula des del CSV corresponent; si no existeix com a CSV, la busca dins el llibre Excel."""
    ruta_csv = os.path.join(base_dir, f"{prefix_csv}{nom_taula}.csv")
    if os.path.exists(ruta_csv):
        return pd.read_csv(ruta_csv)
    if excel_path and os.path.exists(excel_path):
        return pd.read_excel(excel_path, sheet_name=nom_taula)
    raise FileNotFoundError(f"No s'ha trobat ni {ruta_csv} ni la pestanya '{nom_taula}' a {excel_path}")


def carregar_i_generar_objectes(
    base_dir: str = ".",
    prefix_csv: str = "NEURO_RUTA_02_calendaris_i_dades_2027.xlsm - ",
    excel_fallback: str = "NEURO_RUTA_02_calendaris_i_dades_2027.xlsm",
) -> Dict[str, List]:
    excel_path = os.path.join(base_dir, excel_fallback)

    df_tancaments = _llegir_taula(base_dir, prefix_csv, "tancaments", excel_path)
    df_recursos = _llegir_taula(base_dir, prefix_csv, "recursos", excel_path)
    df_visites = _llegir_taula(base_dir, prefix_csv, "visites", excel_path)
    df_activitats = _llegir_taula(base_dir, prefix_csv, "activitats", excel_path)
    df_soa = _llegir_taula(base_dir, prefix_csv, "schedule_of_activities", excel_path)
    df_participants = _llegir_taula(base_dir, prefix_csv, "participants", excel_path)
    df_disp = _llegir_taula(base_dir, prefix_csv, "disponibilitat_participants", excel_path)
    df_cal = _llegir_taula(base_dir, prefix_csv, "calendaris_2027", excel_path)

    # Cites inicials (pot estar com a CSV o dins l'Excel)
    try:
        df_cites = _llegir_taula(base_dir, prefix_csv, "cites_inicials", excel_path)
    except FileNotFoundError:
        df_cites = pd.DataFrame(columns=[
            "appointment_id", "participant_id", "visit_id", "activity_id",
            "data", "inici", "fi", "resource_ids", "status"
        ])

    # 1. BLOQUEIGS (tancaments generals + franges BUSY/RESERVED dels recursos)
    llista_bloqueig: List[Bloqueig] = []
    dates_tancament_generals: List[str] = []

    for _, row in df_tancaments.iterrows():
        dia_str = str(row["data"])[:10]
        motiu_str = str(row.get("motiu", "Tancament general"))
        dates_tancament_generals.append(dia_str)
        llista_bloqueig.append(
            Bloqueig(
                entitat="Consultori",
                id=None,  # Nul perquè aplica a tots els consultoris
                dia=dia_str,
                hora_inici=None,
                hora_fi=None,
                motiu=motiu_str,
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
                motiu=f"{row['status']}: {row.get('reference', '')}",
            )
        )

    # 2. CONSULTORIS
    llista_consultori: List[Consultori] = []
    for _, row in df_recursos.iterrows():
        llista_consultori.append(
            Consultori(
                id_consultori=str(row["resource_id"]),
                id_grup_consultoris=str(row["group_id"]),
                dies_setmana_disponibles=_iso_days_to_bool_list(row["dies_setmana_iso"]),
                hora_inicial=str(row["inici_habitual"]),
                hora_final=str(row["fi_habitual"]),
                dates_tancament=list(dates_tancament_generals),
                nom=str(row.get("nom", "")),
                edifici=str(row.get("edifici", "")),
                capacitat=int(row.get("capacitat", 1)),
            )
        )

    # 3. ACTIVITATS (catàleg base) & FASES & PROTOCOL
    cataleg_activitats: Dict[str, dict] = {}
    llista_activitat_cataleg: List[Activitat] = []

    for _, row in df_activitats.iterrows():
        act_id = str(row["activity_id"])
        grups = [g.strip() for g in str(row["grups_simultanis"]).split(";") if g.strip()]
        info = {
            "id_activitat": act_id,
            "nom_activitat": str(row["nom"]),
            "minuts_durada": int(row["durada_min"]),
            "grups_consultoris_simultanis": grups,
            "servei": str(row["servei"]),
            "restriccio_implicada": str(row.get("nota", "")),
        }
        cataleg_activitats[act_id] = info
        llista_activitat_cataleg.append(
            Activitat(
                id_activitat=act_id,
                nom_activitat=info["nom_activitat"],
                id_fase=None,
                minuts_durada=info["minuts_durada"],
                grups_consultoris_simultanis=info["grups_consultoris_simultanis"],
                servei=info["servei"],
                restriccio_implicada=info["restriccio_implicada"],
                obligatoria=True,
            )
        )

    id_protocol = str(df_participants["study_id"].iloc[0]) if not df_participants.empty else "NEURO-RUTA-02"
    llista_fase: List[Fase] = []
    llista_activitat_per_fase: List[Activitat] = []

    for _, v_row in df_visites.iterrows():
        v_id = str(v_row["visit_id"])
        acts_fase: List[Activitat] = []
        if v_id in df_soa.columns:
            for _, s_row in df_soa.iterrows():
                act_id = str(s_row["activity_id"])
                marca = str(s_row[v_id]).strip().upper()
                if marca in {"X", "O"} and act_id in cataleg_activitats:
                    base = cataleg_activitats[act_id]
                    act_inst = Activitat(
                        id_activitat=act_id,
                        nom_activitat=base["nom_activitat"],
                        id_fase=v_id,
                        minuts_durada=base["minuts_durada"],
                        grups_consultoris_simultanis=list(base["grups_consultoris_simultanis"]),
                        servei=base["servei"],
                        restriccio_implicada=base["restriccio_implicada"],
                        obligatoria=(marca == "X"),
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
                ancora=str(v_row.get("ancora", "D0")),
            )
        )

    protocol = Protocol(id_protocol=id_protocol, llista_fase=llista_fase)

    # 4. CITES INICIALS
    llista_cita: List[Cita] = []
    cites_per_pacient: Dict[str, List[Cita]] = {}

    for _, row in df_cites.iterrows():
        p_id = str(row["participant_id"])
        cita = Cita(
            id_consultori=str(row["resource_ids"]),
            id_pacient=p_id,
            id_activitat=str(row["activity_id"]),
            dia=str(row["data"])[:10],
            hora_inici=str(row["inici"]),
            hora_fi=str(row["fi"]),
            observacions=f"Cita inicial {row.get('appointment_id', '')} ({row.get('status', '')})",
            id_cita=str(row.get("appointment_id", "")),
            id_fase=str(row.get("visit_id", "")),
            estat=str(row.get("status", "CONFIRMED")),
        )
        llista_cita.append(cita)
        cites_per_pacient.setdefault(p_id, []).append(cita)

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

        # Bloquejos associats a les cites ja confirmades del pacient
        restriccions_p = [
            Bloqueig(
                entitat="Pacient",
                id=p_id,
                dia=c.dia,
                hora_inici=c.hora_inici,
                hora_fi=c.hora_fi,
                motiu=f"Cita confirmada {c.id_cita} ({c.id_activitat})",
            )
            for c in cites_per_pacient.get(p_id, [])
        ]
        llista_bloqueig.extend(restriccions_p)

        llista_pacient.append(
            Pacient(
                id_pacient=p_id,
                id_assaig=str(p_row["study_id"]),
                d0_min=str(p_row["d0_min"])[:10],
                d0_max=str(p_row["d0_max"])[:10],
                accepta_tau=_str_to_bool(p_row["accepta_tau"]),
                elegible_tau=_str_to_bool(p_row["elegible_tau"]),
                temps_max_estudi=int(p_row["max_min_actius_dia"]),
                requereix_acompanyant=_str_to_bool(p_row["acompanyant_nps"]),
                llista_proves_programades=cites_per_pacient.get(p_id, []),
                restriccions_calendari=restriccions_p,
                dies_setmana_disponibles=dies_bool,
                hora_inicial=h_ini,
                hora_final=h_fi,
                d0_preferit=str(p_row["d0_preferit"])[:10],
                estat=str(p_row["estat"]),
                preferencia=str(p_row.get("preferencia", "")),
            )
        )

    return {
        "pacients": llista_pacient,
        "consultoris": llista_consultori,
        "protocols": [protocol],
        "fases": llista_fase,
        "activitats_cataleg": llista_activitat_cataleg,
        "activitats_per_fase": llista_activitat_per_fase,
        "cites": llista_cita,
        "bloquejos": llista_bloqueig,
    }


def main():
    dades = carregar_i_generar_objectes(base_dir=".")
    os.makedirs("data_json", exist_ok=True)

    desar_json(dades["pacients"], "data_json/pacients.json")
    desar_json(dades["consultoris"], "data_json/consultoris.json")
    desar_json(dades["protocols"], "data_json/protocols.json")
    desar_json(dades["fases"], "data_json/fases.json")
    desar_json(dades["activitats_cataleg"], "data_json/activitats.json")
    desar_json(dades["activitats_per_fase"], "data_json/activitats_per_fase.json")
    desar_json(dades["cites"], "data_json/cites.json")
    desar_json(dades["bloquejos"], "data_json/bloquejos.json")

    print("JSONs generats correctament a ./data_json/:")
    for k, v in dades.items():
        print(f"  - {k}: {len(v)} elements")


if __name__ == "__main__":
    main()
