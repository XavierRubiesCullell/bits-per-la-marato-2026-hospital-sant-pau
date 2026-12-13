from __future__ import annotations

import copy
import json
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

# Assegurem que l'arrel del projecte estigui al PYTHONPATH
ARREL = Path(__file__).resolve().parent.parent
if str(ARREL) not in sys.path:
    sys.path.insert(0, str(ARREL))

from src.config import (
    ESCALES_BASE,
    GRUPS_SALA_FIDELITAT,
    MINUT_INFORME_DISPONIBLE,
    ORDRE_FASES,
    PERFILS_PACIENT,
)
from src.models import Cita, Estudi, Pacient, Protocol
from src.preparar_franges import BUFFER_POST_ACTIVITAT_MIN
from src.scheduler import planificar_protocol
from src.utils import data_a_int, hhmm_to_min, int_a_data, min_to_hhmm, resol_ruta

RUTA_ESTUDI_BASE = "data/processed/estudi.json"
RUTA_ESTUDI_PLANIFICAT = "data/processed/estudi_planificat.json"
RUTA_CACHE_SEQ = "outputs/resultats_sequential.json"
RUTA_CACHE_GLOB = "outputs/resultats_global.json"
TEMPS_GLOBAL = 300.0  # El mode global simultani necessita el mateix timing que abans

NOMS_DIES = ["Dl", "Dt", "Dc", "Dj", "Dv", "Ds", "Dg"]

st.set_page_config(
    page_title="NEURO-RUTA-02 · Planificació Clínica",
    page_icon="🧠",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown(
    """
    <style>
    .block-container { padding-top: 1.5rem; padding-bottom: 3rem; max-width: 1380px; }
    div[data-testid="stMetric"] {
        background: #ffffff;
        border: 1px solid #e2e8f0;
        border-radius: 10px;
        padding: 12px 16px;
        box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
    }
    .seccio-box {
        background: #f8fafc;
        border: 1px solid #e2e8f0;
        border-radius: 10px;
        padding: 16px 20px;
        margin-bottom: 14px;
    }
    .regla-humana {
        background: #ffffff;
        border: 1px solid #e2e8f0;
        border-left: 4px solid #2563eb;
        border-radius: 8px;
        padding: 12px 16px;
        margin-bottom: 10px;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


# ==============================================================================
# CÀRREGA DE DADES I PERSISTÈNCIA LLEUGERA DE RESULTATS
# ==============================================================================
def carregar_estudi_base() -> Estudi:
    return Estudi.carregar(resol_ruta(RUTA_ESTUDI_BASE))


def desar_resultat_mode(ruta_rel: str, cites: Optional[List[Cita]], temps_s: float) -> Dict[str, Any]:
    payload = {
        "factible": cites is not None,
        "temps_s": round(temps_s, 2),
        "cites": [c.to_dict() for c in (cites or [])],
    }
    ruta = Path(resol_ruta(ruta_rel))
    ruta.parent.mkdir(parents=True, exist_ok=True)
    with open(ruta, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    return {
        "factible": payload["factible"],
        "temps_s": payload["temps_s"],
        "cites": cites or [],
    }


def carregar_resultat_mode(ruta_rel: str) -> Optional[Dict[str, Any]]:
    p = Path(resol_ruta(ruta_rel))
    if not p.exists():
        return None
    with open(p, "r", encoding="utf-8") as f:
        data = json.load(f)
    return {
        "factible": bool(data.get("factible", False)),
        "temps_s": float(data.get("temps_s", 0.0)),
        "cites": [Cita.from_dict(x) for x in data.get("cites", [])],
    }


# ==============================================================================
# TAULES DESCRIPTIVES: PACIENTS I ACTIVITATS DEL PROTOCOL
# ==============================================================================
def construir_taula_pacients(estudi: Estudi, id_protocol: str) -> pd.DataFrame:
    blocs_globals: Dict[str, List[str]] = defaultdict(list)
    for b in estudi.llista_bloquejos:
        if b.entitat == "Pacient" and b.id:
            franja = f" ({b.hora_inici}-{b.hora_fi})" if b.hora_inici and b.hora_fi else ""
            blocs_globals[b.id].append(f"{b.dia}{franja}")

    files = []
    pacients = sorted(
        [p for p in estudi.llista_pacients if p.id_protocol == id_protocol],
        key=lambda x: x.id_pacient,
    )
    for p in pacients:
        dies_hab = ", ".join(NOMS_DIES[i] for i, ok in enumerate(p.dies_setmana_disponibles) if ok)
        finestra_dies = data_a_int(p.d0_max) - data_a_int(p.d0_min) + 1
        blocs_propis = [
            f"{b.dia}" + (f" ({b.hora_inici}-{b.hora_fi})" if b.hora_inici and b.hora_fi else "")
            for b in p.restriccions_calendari
        ]
        tots_blocs = sorted(set(blocs_globals.get(p.id_pacient, []) + blocs_propis))
        resum_blocs = (
            f"{len(tots_blocs)} ({', '.join(tots_blocs[:3])}{'…' if len(tots_blocs) > 3 else ''})"
            if tots_blocs
            else "Cap"
        )

        files.append({
            "Pacient": p.id_pacient,
            "Perfil SOFT": (p.perfil or "equilibrat").capitalize(),
            "Finestra Basal D0": f"{p.d0_min} → {p.d0_max} ({finestra_dies}d)",
            "Subestudi Tau": "Sí (3 PETs)" if (p.accepta_tau and p.elegible_tau) else "No (1 PET)",
            "Dies Disponibles": dies_hab or "Cap",
            "Horari": f"{p.hora_inicial or '08:00'} – {p.hora_final or '17:00'}",
            "Màx. Actiu/Dia": f"{p.temps_max_estudi} min",
            "Acompanyant": "Sí" if p.requereix_acompanyant else "No",
            "Bloquejos Calendari": resum_blocs,
        })
    return pd.DataFrame(files)


def construir_taula_activitats_protocol(protocol: Protocol, filtre_fase: str = "Resum per activitat") -> pd.DataFrame:
    ordre = {f: i for i, f in enumerate(ORDRE_FASES)}
    fases_ord = sorted(protocol.llista_fase, key=lambda x: ordre.get(x.id_fase, 99))

    if filtre_fase != "Resum per activitat":
        fase = next((f for f in fases_ord if f.id_fase == filtre_fase), None)
        if not fase:
            return pd.DataFrame()
        files = []
        for act in fase.llista_activitats:
            reqs = [
                f"{r['id_prova']}" + (" (amb informe)" if r.get("informe") else " (mateix dia/ant.)")
                for r in act.requereix
            ]
            files.append({
                "Prova": act.id_prova,
                "Activitat": act.nom_activitat,
                "Finestra Fase (vs D0)": f"[{fase.dia_min:+d}, {fase.dia_max:+d}] dies",
                "Durada": f"{act.minuts_durada} min",
                "Recursos Simultanis": " + ".join(act.grups_consultoris_simultanis) or "—",
                "Servei": act.servei,
                "Condició": "Només Tau" if act.opcional else "Obligatòria",
                "Genera Informe": f"D+{act.dies_generacio_informe} (08:00h)" if act.dies_generacio_informe > 0 else "—",
                "Precedències (Requereix)": ", ".join(reqs) if reqs else "—",
                "Incompatible Dia Amb": ", ".join(act.incompatible_dia_amb) if act.incompatible_dia_amb else "—",
                "Descans Post": f"{act.descans_posterior_min} min" if act.descans_posterior_min > 0 else "5m / 15m (A↔B)",
            })
        return pd.DataFrame(files)

    # Vista agrupada per codi d'activitat (A01..A11) mostrant en quines fases apareix
    agrupat: Dict[str, Dict[str, Any]] = {}
    for fase in fases_ord:
        for act in fase.llista_activitats:
            if act.id_activitat not in agrupat:
                reqs = [
                    f"{r['id_prova'].split('-')[-1]}" + ("+Inf" if r.get("informe") else "")
                    for r in act.requereix
                ]
                incomps = [x.split("-")[-1] for x in act.incompatible_dia_amb]
                agrupat[act.id_activitat] = {
                    "Codi": act.id_activitat,
                    "Activitat": act.nom_activitat,
                    "Fases on s'aplica": [fase.id_fase],
                    "Durada": f"{act.minuts_durada} min",
                    "Recursos Simultanis (+10m neteja)": " + ".join(act.grups_consultoris_simultanis) or "—",
                    "Condició": "Opcional (Tau)" if act.opcional else "Obligatòria",
                    "Informe Clínic": f"D+{act.dies_generacio_informe} (08:00h)" if act.dies_generacio_informe > 0 else "—",
                    "Precedències": ", ".join(reqs) if reqs else "—",
                    "Incompatible Dia": ", ".join(incomps) if incomps else "—",
                    "Descans Post-Prova": f"{act.descans_posterior_min} min" if act.descans_posterior_min > 0 else "Estàndard (5/15m)",
                }
            else:
                agrupat[act.id_activitat]["Fases on s'aplica"].append(fase.id_fase)

    files_resum = []
    for k in sorted(agrupat.keys()):
        item = agrupat[k]
        item["Fases on s'aplica"] = ", ".join(item["Fases on s'aplica"])
        files_resum.append(item)
    return pd.DataFrame(files_resum)


# ==============================================================================
# CÀLCUL DE KPIS, SCORE Z I COMPARATIVA DE CALENDARI
# ==============================================================================
def calcular_kpis_pacient(
    estudi_base: Estudi,
    cites_totals: List[Cita],
    pacient: Pacient,
    protocol: Protocol,
) -> Dict[str, Any]:
    cites = sorted(
        [c for c in cites_totals if c.id_pacient == pacient.id_pacient],
        key=lambda x: (x.dia, x.hora_inici),
    )
    edifici_rec = {c.id_consultori: c.edifici for c in estudi_base.llista_consultoris}
    per_dia: Dict[str, List[Cita]] = defaultdict(list)
    for c in cites:
        per_dia[c.dia].append(c)

    espera_total = canvis_edifici = deficit_respir = 0
    for llista in per_dia.values():
        ord_d = sorted(llista, key=lambda x: hhmm_to_min(x.hora_inici))
        if len(ord_d) >= 2:
            ini_min = hhmm_to_min(ord_d[0].hora_inici)
            fi_max = max(hhmm_to_min(x.hora_fi) for x in ord_d)
            actiu = sum(hhmm_to_min(x.hora_fi) - hhmm_to_min(x.hora_inici) for x in ord_d)
            espera_total += max(0, (fi_max - ini_min) - actiu)

            edifs_dia = {
                "B" if "B" in {edifici_rec.get(r.strip(), "") for r in x.id_consultori.split(";")} else "A"
                for x in ord_d
            }
            if len(edifs_dia) > 1:
                canvis_edifici += 1

            for i in range(len(ord_d) - 1):
                dur_i = hhmm_to_min(ord_d[i].hora_fi) - hhmm_to_min(ord_d[i].hora_inici)
                if dur_i >= 75:
                    pausa = hhmm_to_min(ord_d[i + 1].hora_inici) - hhmm_to_min(ord_d[i].hora_fi)
                    deficit_respir += max(0, 30 - pausa)

    sales_per_grup: Dict[str, List[str]] = defaultdict(list)
    dies_per_fase: Dict[str, List[int]] = defaultdict(list)
    dia_a10_fase: Dict[str, int] = {}
    desv_d0 = 0
    dia_d0_str = None

    d_min_p, d_max_p = data_a_int(pacient.d0_min), data_a_int(pacient.d0_max)
    d0_pref = d_min_p + (d_max_p - d_min_p) // 2

    for c in cites:
        f_id, a_id = c.id_prova.split("-", 1)
        d_int = data_a_int(c.dia)
        dies_per_fase[f_id].append(d_int)
        if a_id == "A10":
            dia_a10_fase[f_id] = d_int
        if c.id_prova == "B-A09":
            desv_d0 = abs(d_int - d0_pref)
            dia_d0_str = c.dia

        act = protocol.obtenir_prova(c.id_prova)
        if act:
            grups = [g for g in act.grups_consultoris_simultanis if g in GRUPS_SALA_FIDELITAT]
            if grups:
                sales_per_grup[grups[0]].append(c.id_consultori.split(";")[-1].strip())

    canvis_sala = sum(
        sum(1 for i in range(len(s) - 1) if s[i] != s[i + 1])
        for s in sales_per_grup.values()
    )
    span_fases = sum(
        max(0, dia_a10_fase[f_id] - min(dies_f))
        for f_id, dies_f in dies_per_fase.items()
        if len(dies_f) >= 2 and f_id in dia_a10_fase
    )

    perf = pacient.perfil or "equilibrat"
    w = PERFILS_PACIENT.get(perf, PERFILS_PACIENT["equilibrat"])
    score_pacient = (
        ESCALES_BASE["dies"] * w["dies"] * len(per_dia)
        + ESCALES_BASE["d0"] * w["d0"] * desv_d0
        + ESCALES_BASE["edifici"] * w["edifici"] * canvis_edifici
        + ESCALES_BASE["espera"] * w["espera"] * espera_total
        + ESCALES_BASE["sala"] * w["sala"] * canvis_sala
        + ESCALES_BASE["respir"] * w["respir"] * deficit_respir
        + ESCALES_BASE["span_fase"] * w["span_fase"] * span_fases
    )

    return {
        "cites": len(cites),
        "dia_d0": dia_d0_str,
        "dies_presencials": len(per_dia),
        "desv_d0": desv_d0,
        "espera_min": espera_total,
        "canvis_edifici": canvis_edifici,
        "canvis_sala": canvis_sala,
        "deficit_respir": deficit_respir,
        "span_fase": span_fases,
        "score_z": score_pacient,
        "llista_cites": cites,
    }


def resumir_execucio_global(
    estudi_base: Estudi,
    protocol: Protocol,
    res_mode: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    if not res_mode or not res_mode.get("factible") or not res_mode.get("cites"):
        return {
            "disponible": False,
            "temps_s": res_mode["temps_s"] if res_mode else 0.0,
        }

    cites = res_mode["cites"]
    ids_Amb_cites = {c.id_pacient for c in cites}
    pacients = [
        p for p in estudi_base.llista_pacients
        if p.id_protocol == protocol.id_protocol and p.id_pacient in ids_Amb_cites
    ]
    kpis_p = [calcular_kpis_pacient(estudi_base, cites, p, protocol) for p in pacients]

    return {
        "disponible": True,
        "pacients": len(pacients),
        "cites": len(cites),
        "dies_totals": sum(k["dies_presencials"] for k in kpis_p),
        "dies_mitjana": round(sum(k["dies_presencials"] for k in kpis_p) / max(1, len(pacients)), 1),
        "espera_total": sum(k["espera_min"] for k in kpis_p),
        "canvis_edifici": sum(k["canvis_edifici"] for k in kpis_p),
        "canvis_sala": sum(k["canvis_sala"] for k in kpis_p),
        "score_z": sum(k["score_z"] for k in kpis_p),
        "temps_s": res_mode["temps_s"],
    }


def generar_ics_pacient(pacient: Pacient, cites: List[Cita], protocol: Protocol) -> str:
    linies = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Hospital de Sant Pau//NEURO-RUTA-02//CA",
        "CALSCALE:GREGORIAN",
    ]
    for c in cites:
        act = protocol.obtenir_prova(c.id_prova)
        titol = f"[{c.id_prova}] {act.nom_activitat if act else 'Visita Assaig'}"
        d_clean = c.dia.replace("-", "")
        h_ini = c.hora_inici.replace(":", "") + "00"
        h_fi = c.hora_fi.replace(":", "") + "00"
        linies.extend([
            "BEGIN:VEVENT",
            f"UID:{c.id_cita}@santpau.cat",
            f"DTSTART:{d_clean}T{h_ini}",
            f"DTEND:{d_clean}T{h_fi}",
            f"SUMMARY:{titol} ({pacient.id_pacient})",
            f"LOCATION:Hospital de Sant Pau - Sala {c.id_consultori}",
            f"DESCRIPTION:Protocol {pacient.id_protocol} · Recursos: {c.id_consultori}",
            "END:VEVENT",
        ])
    linies.append("END:VCALENDAR")
    return "\r\n".join(linies)


# ==============================================================================
# GRÀFICS: PESOS SOFT I EXPLORADOR DE CALENDARI PER FASE AMB RESTRICCIONS
# ==============================================================================
def construir_grafic_pesos_soft() -> go.Figure:
    etiquetes = {
        "dies": "Dies presencials a l'hospital",
        "d0": "Fidelitat al D0 preferit",
        "edifici": "Evitar canvi d'edifici (A↔B)",
        "espera": "Minimitzar espera al passadís",
        "sala": "Fidelitat de consulta / box",
        "respir": "Respir post-prova llarga (≥75m)",
        "span_fase": "Compactar amplitud de fase",
    }
    fig = go.Figure()
    colors_perf = {"treballador": "#2563eb", "equilibrat": "#64748b", "jubilat": "#059669"}
    y_labels = [etiquetes[k] for k in etiquetes]

    for perf_nom, col_hex in colors_perf.items():
        fig.add_trace(
            go.Bar(
                y=y_labels,
                x=[PERFILS_PACIENT[perf_nom].get(k, 0) for k in etiquetes],
                name=perf_nom.capitalize(),
                orientation="h",
                marker_color=col_hex,
            )
        )
    fig.update_layout(
        barmode="group",
        title="Comparativa de Pesos SOFT (0..10) segons el Perfil del Pacient",
        height=340,
        margin=dict(l=15, r=15, t=45, b=25),
        plot_bgcolor="#ffffff",
        paper_bgcolor="#ffffff",
        xaxis=dict(title="Pes relatiu w (0 = irrellevant, 10 = màxima prioritat)", range=[0, 10.5], gridcolor="#f1f5f9"),
        yaxis=dict(autorange="reversed"),
        legend=dict(orientation="h", y=1.13, x=0),
    )
    return fig


def construir_calendari_fase_pacient(
    estudi_base: Estudi,
    pacient: Pacient,
    protocol: Protocol,
    cites_pacient: List[Cita],
    id_fase: str,
    dia_d0_str: Optional[str],
) -> Tuple[go.Figure, List[str]]:
    """Dibuixa l'agenda horària de la fase mostrant la finestra vàlida, els dies/hores
    restringits del pacient, els límits d'informes R09 i les activitats programades.
    """
    fase = next(f for f in protocol.llista_fase if f.id_fase == id_fase)
    edifici_rec = {c.id_consultori: c.edifici for c in estudi_base.llista_consultoris}
    cites_mapa = {c.id_prova: c for c in cites_pacient}
    cites_fase = [c for c in cites_pacient if c.id_prova.startswith(f"{id_fase}-")]

    # Determinem la finestra temporal exacta [D0 + dia_min, D0 + dia_max]
    if dia_d0_str:
        d0_int = data_a_int(dia_d0_str)
    else:
        d0_int = data_a_int(pacient.d0_min)

    ini_fase_int = d0_int + fase.dia_min
    fi_fase_int = d0_int + fase.dia_max
    if id_fase == "B":
        # Mostrem també la finestra D0 del pacient per visualitzar l'àncora B-A09
        ini_fase_int = min(ini_fase_int, data_a_int(pacient.d0_min) + fase.dia_min)
        fi_fase_int = max(fi_fase_int, data_a_int(pacient.d0_max))

    dies_finestra = [int_a_data(d) for d in range(ini_fase_int, fi_fase_int + 1)]
    etiquetes_x = [
        f"{NOMS_DIES[datetime.strptime(d, '%Y-%m-%d').weekday()]} {d[8:]}/{d[5:7]}"
        for d in dies_finestra
    ]
    mapa_x = dict(zip(dies_finestra, etiquetes_x))

    tancaments = {
        b.dia for b in estudi_base.llista_bloquejos if b.entitat == "Consultori" and b.id is None
    }
    blocs_p_tot_dia: Set[str] = set()
    blocs_p_parcials: Dict[str, List[Tuple[int, int]]] = defaultdict(list)
    for b in list(estudi_base.llista_bloquejos) + list(pacient.restriccions_calendari):
        if b.entitat == "Pacient" and b.id == pacient.id_pacient:
            if b.hora_inici and b.hora_fi:
                blocs_p_parcials[b.dia].append((hhmm_to_min(b.hora_inici), hhmm_to_min(b.hora_fi)))
            else:
                blocs_p_tot_dia.add(b.dia)

    h_p_ini = hhmm_to_min(pacient.hora_inicial or "08:00") / 60.0
    h_p_fi = hhmm_to_min(pacient.hora_final or "17:00") / 60.0

    fig = go.Figure()

    # 1. Ombrejat de dies NO disponibles dins la finestra de la fase (cap de setmana, no hàbil pel pacient o bloquejat)
    dies_no_disp_x, dies_no_disp_txt = [], []
    for d_str, x_lbl in zip(dies_finestra, etiquetes_x):
        wd = datetime.strptime(d_str, "%Y-%m-%d").weekday()
        motiu = None
        if d_str in tancaments:
            motiu = "Tancament general hospital"
        elif d_str in blocs_p_tot_dia:
            motiu = "Bloqueig de calendari del pacient"
        elif not pacient.dies_setmana_disponibles[wd]:
            motiu = f"Pacient no disponible els {NOMS_DIES[wd]}"

        if motiu:
            dies_no_disp_x.append(x_lbl)
            dies_no_disp_txt.append(f"<b>{d_str}</b><br>Restricció: {motiu}")

    if dies_no_disp_x:
        fig.add_trace(
            go.Bar(
                x=dies_no_disp_x,
                y=[10.5] * len(dies_no_disp_x),
                base=[7.5] * len(dies_no_disp_x),
                name="Dia bloquejat / No disponible",
                marker=dict(color="rgba(226, 232, 240, 0.7)", line=dict(width=0)),
                hovertemplate="%{text}<extra></extra>",
                text=dies_no_disp_txt,
            )
        )

    # Bloquejos horaris parcials del pacient
    bp_x, bp_base, bp_dur, bp_txt = [], [], [], []
    for d_str, intervals in blocs_p_parcials.items():
        if d_str in mapa_x:
            for b_i, b_f in intervals:
                bp_x.append(mapa_x[d_str])
                bp_base.append(b_i / 60.0)
                bp_dur.append((b_f - b_i) / 60.0)
                bp_txt.append(f"<b>{d_str}</b><br>Bloqueig pacient: {min_to_hhmm(b_i)}–{min_to_hhmm(b_f)}")
    if bp_x:
        fig.add_trace(
            go.Bar(
                x=bp_x, y=bp_dur, base=bp_base,
                name="Bloqueig horari pacient",
                marker=dict(color="rgba(254, 202, 202, 0.75)", line=dict(color="#ef4444", width=1)),
                text=bp_txt, hovertemplate="%{text}<extra></extra>",
            )
        )

    # 2. Activitats programades en aquesta fase (Edifici A vs Edifici B)
    for edif_nom, color_barra in (("Edifici A", "#2563eb"), ("Edifici B", "#7c3aed")):
        bx, bbase, bdur, btxt, blbl = [], [], [], [], []
        for c in cites_fase:
            if c.dia not in mapa_x:
                continue
            es_b = "B" in {edifici_rec.get(r.strip(), "") for r in c.id_consultori.split(";")}
            if (edif_nom == "Edifici B") != es_b:
                continue

            act = protocol.obtenir_prova(c.id_prova)
            ini_m = hhmm_to_min(c.hora_inici)
            fi_m = hhmm_to_min(c.hora_fi)
            bx.append(mapa_x[c.dia])
            bbase.append(ini_m / 60.0)
            bdur.append(max(0.25, (fi_m - ini_m) / 60.0))
            blbl.append(f"{c.id_prova} ({c.hora_inici})")
            btxt.append(
                f"<b>{c.id_prova} · {act.nom_activitat if act else ''}</b><br>"
                f"Data: {c.dia} ({c.hora_inici} – {c.hora_fi})<br>"
                f"Consultoris: {c.id_consultori} ({edif_nom})<br>"
                f"Reserva recurs (+10m neteja): fins a {min_to_hhmm(fi_m + BUFFER_POST_ACTIVITAT_MIN)}"
            )
        if bx:
            fig.add_trace(
                go.Bar(
                    x=bx, y=bdur, base=bbase,
                    name=f"Cita assignada ({edif_nom})",
                    marker=dict(color=color_barra, line=dict(color="#ffffff", width=1.2)),
                    text=blbl,
                    textposition="inside",
                    insidetextanchor="middle",
                    customdata=btxt,
                    hovertemplate="%{customdata}<extra></extra>",
                )
            )

    # Línies horitzontals de la franja horària disponible del pacient
    fig.add_hline(
        y=h_p_ini, line_dash="dash", line_color="#059669",
        annotation_text=f"Inici disp. pacient ({pacient.hora_inicial})",
        annotation_position="top left", annotation_font_color="#059669",
    )
    fig.add_hline(
        y=h_p_fi, line_dash="dash", line_color="#dc2626",
        annotation_text=f"Fi disp. pacient ({pacient.hora_final})",
        annotation_position="bottom left", annotation_font_color="#dc2626",
    )

    ticks_h = list(range(8, 18))
    fig.update_layout(
        barmode="overlay",
        title=f"Calendari Horari · Fase {fase.id_fase} ({fase.nom_fase}) — Finestra [{int_a_data(d0_int + fase.dia_min)} → {int_a_data(d0_int + fase.dia_max)}]",
        height=400,
        margin=dict(l=20, r=20, t=45, b=40),
        plot_bgcolor="#ffffff",
        paper_bgcolor="#ffffff",
        xaxis=dict(
            title="Dies dins la finestra clínica de la fase",
            categoryorder="array",
            categoryarray=etiquetes_x,
            showgrid=True,
            gridcolor="#f1f5f9",
        ),
        yaxis=dict(
            title="Hora del dia",
            range=[17.5, 7.5],
            tickvals=ticks_h,
            ticktext=[f"{h:02d}:00" for h in ticks_h],
            gridcolor="#f1f5f9",
        ),
        legend=dict(orientation="h", y=1.13, x=0),
    )

    # Resum textual de les restriccions verificades en aquesta fase
    notes_restriccions: List[str] = [
        f"**Finestra clínica de la fase `{fase.id_fase}`:** respecte a `D0 = {dia_d0_str or 'N/D'}`, "
        f"totes les activitats han de caure entre `{int_a_data(d0_int + fase.dia_min)}` i `{int_a_data(d0_int + fase.dia_max)}` "
        f"(`D0 {fase.dia_min:+d}` .. `D0 {fase.dia_max:+d}` dies).",
        f"**Disponibilitat del pacient (`{pacient.id_pacient}`):** només dies `{', '.join(NOMS_DIES[i] for i, ok in enumerate(pacient.dies_setmana_disponibles) if ok)}` "
        f"dins la franja `{pacient.hora_inicial} – {pacient.hora_final}` i màxim `{pacient.temps_max_estudi} min` actius per dia.",
    ]

    te_tau = bool(pacient.accepta_tau and pacient.elegible_tau)
    for act in fase.llista_activitats:
        if act.opcional and not te_tau:
            notes_restriccions.append(f"**`{act.id_prova}` ({act.nom_activitat}):** omesa automàticament perquè `{pacient.id_pacient}` no participa al subestudi Tau.")
            continue
        c_dest = cites_mapa.get(act.id_prova)
        for req in act.requereix:
            p_orig = protocol.obtenir_prova(req["id_prova"])
            c_orig = cites_mapa.get(req["id_prova"])
            if req.get("informe") and p_orig and c_orig and c_dest:
                d_disp = int_a_data(data_a_int(c_orig.dia) + p_orig.dies_generacio_informe)
                notes_restriccions.append(
                    f"**Informe Clínic (`{req['id_prova']} → {act.id_prova}`):** feta el `{c_orig.dia}`, "
                    f"informe (+{p_orig.dies_generacio_informe}d) disponible el `{d_disp} a les 08:00h` → programada el `{c_dest.dia} ({c_dest.hora_inici})`."
                )
            elif c_orig and c_dest:
                notes_restriccions.append(
                    f"**Precedència (`{req['id_prova']} → {act.id_prova}`):** `{c_orig.dia} {c_orig.hora_fi}` ≤ `{c_dest.dia} {c_dest.hora_inici}`."
                )
        for inc in act.incompatible_dia_amb:
            if inc in cites_mapa and c_dest:
                notes_restriccions.append(
                    f"**Incompatibilitat de dia (`{act.id_prova} ≠ {inc}`):** assignades en dies diferents (`{c_dest.dia}` vs. `{cites_mapa[inc].dia}`)."
                )

    return fig, notes_restriccions


# ==============================================================================
# INICIALITZACIÓ D'ESTAT EN SESSIÓ
# ==============================================================================
if "estudi_base" not in st.session_state:
    est_base = carregar_estudi_base()
    st.session_state["estudi_base"] = est_base

    # Carreguem resultats pre-calculats si existeixen per arrencada instantània
    cache_seq = carregar_resultat_mode(RUTA_CACHE_SEQ)
    if cache_seq is None and Path(resol_ruta(RUTA_ESTUDI_PLANIFICAT)).exists():
        est_plan = Estudi.carregar(resol_ruta(RUTA_ESTUDI_PLANIFICAT))
        if est_plan.llista_cites:
            cache_seq = {"factible": True, "temps_s": 0.0, "cites": est_plan.llista_cites}

    st.session_state["res_sequential"] = cache_seq
    st.session_state["res_global"] = carregar_resultat_mode(RUTA_CACHE_GLOB)
    st.session_state["estudi_9p"] = None
    st.session_state["pacient_lliure_9p"] = None
    st.session_state["viabilitat_9p"] = None
    st.session_state["resultat_9p_mes_1"] = None
    st.session_state["vista_activa"] = "Seqüencial"

estudi_base: Estudi = st.session_state["estudi_base"]
id_protocol = estudi_base.llista_protocols[0].id_protocol
protocol_obj = estudi_base.llista_protocols[0]
pacients_test = sorted(
    [p for p in estudi_base.llista_pacients if p.id_protocol == id_protocol],
    key=lambda x: x.id_pacient,
)


# ==============================================================================
# MENÚ LATERAL DESPLEGABLE: EXECUCIÓ 10 PACIENTS I SIMULADOR NEXT_PATIENT (9+1)
# ==============================================================================
with st.sidebar:
    st.markdown("## 🧠 NEURO-RUTA-02")
    st.caption("Hospital de Sant Pau · Panell d'Execució")

    temps_limit_sidebar = st.slider(
        "Límit de temps CP-SAT (s)", min_value=20, max_value=240, value=60, step=10
    )

    with st.expander("🚀 1. Executar els 10 Pacients del Test", expanded=True):
        st.caption("Executa el motor sobre la cohort completa de 10 pacients per comparar l'estratègia Seqüencial i la Global.")
        c_s1, c_s2 = st.columns(2)
        if c_s1.button("▶️ Seqüencial", use_container_width=True, type="primary"):
            est_tmp = copy.deepcopy(estudi_base)
            with st.spinner("Resolent 10 pacients (Seqüencial)..."):
                t0 = time.perf_counter()
                cites_s = planificar_protocol(
                    est_tmp, id_protocol, temps_limit_segons=float(temps_limit_sidebar), mode="sequential"
                )
                dt_s = time.perf_counter() - t0
                st.session_state["res_sequential"] = desar_resultat_mode(RUTA_CACHE_SEQ, cites_s, dt_s)
                st.session_state["vista_activa"] = "Seqüencial"
                st.rerun()

        if c_s2.button("▶️ Global", use_container_width=True):
            est_tmp = copy.deepcopy(estudi_base)
            with st.spinner(f"Resolent 10 pacients (Global, {TEMPS_GLOBAL:.0f}s)..."):
                t0 = time.perf_counter()
                cites_g = planificar_protocol(
                    est_tmp, id_protocol, temps_limit_segons=TEMPS_GLOBAL, mode="global"
                )
                dt_g = time.perf_counter() - t0
                st.session_state["res_global"] = desar_resultat_mode(RUTA_CACHE_GLOB, cites_g, dt_g)
                if cites_g:
                    st.session_state["vista_activa"] = "Global"
                st.rerun()

    with st.expander("➕ 2. Simulador d'Admissió en Viu (9 + 1)", expanded=True):
        st.caption(
            "Parteix de 9 pacients del test ja col·locats i tria quin dels 10 pacients queda lliure per incorporar-lo en viu."
        )
        ids_tots = [p.id_pacient for p in pacients_test]
        pid_lliure = st.selectbox(
            "Pacient que deixem lliure (10è pacient)",
            options=ids_tots,
            index=len(ids_tots) - 1,
        )

        if st.button("1️⃣ Planificar Base amb els altres 9 pacients", use_container_width=True):
            est_9 = copy.deepcopy(estudi_base)
            pac_out = next(p for p in est_9.llista_pacients if p.id_pacient == pid_lliure)
            est_9.llista_pacients = [p for p in est_9.llista_pacients if p.id_pacient != pid_lliure]
            est_9.llista_cites = []
            with st.spinner(f"Col·locant els 9 pacients previs (sense {pid_lliure})..."):
                cites_9 = planificar_protocol(
                    est_9, id_protocol, temps_limit_segons=float(temps_limit_sidebar), mode="sequential"
                )
                if cites_9 is not None:
                    est_9.llista_cites = cites_9
                    st.session_state["estudi_9p"] = est_9
                    st.session_state["pacient_lliure_9p"] = pac_out
                    st.session_state["viabilitat_9p"] = None
                    st.session_state["resultat_9p_mes_1"] = None
                    st.session_state["vista_activa"] = "Simulació 9+1"
                    st.rerun()
                else:
                    st.error("No s'ha pogut planificar la base de 9 pacients.")

        est_9_act: Optional[Estudi] = st.session_state.get("estudi_9p")
        pac_lliure_obj: Optional[Pacient] = st.session_state.get("pacient_lliure_9p")

        if est_9_act and pac_lliure_obj:
            if pac_lliure_obj.id_pacient != pid_lliure:
                st.warning(f"La base actual de 9 pacients té `{pac_lliure_obj.id_pacient}` com a pacient lliure. Torna a prémer el pas 1️⃣ si vols canviar a `{pid_lliure}`.")

            st.info(
                f"Base activa: **{len(est_9_act.llista_pacients)} pacients** ({len(est_9_act.llista_cites)} cites). "
                f"Candidat lliure: **`{pac_lliure_obj.id_pacient}`**"
            )
            permetre_moure_sb = st.checkbox("Permetre reajustament mínim", value=True)
            pes_stab_sb = st.slider("Pes d'estabilitat", 1, 30, 12, disabled=not permetre_moure_sb)

            b_v9, b_i9 = st.columns(2)
            if b_v9.button("🔍 Viabilitat", use_container_width=True):
                if any(p.id_pacient == pac_lliure_obj.id_pacient for p in est_9_act.llista_pacients):
                    st.warning(f"{pac_lliure_obj.id_pacient} ja ha estat inserit. Prem 1️⃣ per reiniciar els 9.")
                else:
                    st.session_state["viabilitat_9p"] = est_9_act.viabilitat_pacient(id_protocol, pac_lliure_obj)

            if b_i9.button(f"✅ Afegir {pac_lliure_obj.id_pacient}", use_container_width=True, type="primary"):
                if any(p.id_pacient == pac_lliure_obj.id_pacient for p in est_9_act.llista_pacients):
                    st.warning(f"{pac_lliure_obj.id_pacient} ja està dins l'agenda.")
                else:
                    with st.spinner(f"Inserint {pac_lliure_obj.id_pacient} sobre els 9 pacients..."):
                        res_ins = est_9_act.afegir_pacient_al_protocol(
                            id_protocol=id_protocol,
                            pacient=copy.deepcopy(pac_lliure_obj),
                            permetre_moure_existents=permetre_moure_sb,
                            pes_estabilitat=pes_stab_sb,
                            temps_limit_segons=float(temps_limit_sidebar),
                        )
                        st.session_state["resultat_9p_mes_1"] = res_ins
                        st.session_state["vista_activa"] = "Simulació 9+1"
                        st.rerun()

            viab_9 = st.session_state.get("viabilitat_9p")
            if viab_9:
                st.markdown(
                    f"**Viabilitat `{viab_9['id_pacient']}`:** `{viab_9['nivell_dificultat']}` "
                    f"(Índex `{viab_9['index_dificultat']}` · `{viab_9['percentatge_franges_ocupades']}%` ocupat)"
                )
                st.caption(viab_9["resum"])

            res_9 = st.session_state.get("resultat_9p_mes_1")
            if res_9:
                if res_9["estat"] == "INFEASIBLE":
                    st.error("INFEASIBLE (Rollback aplicat, els 9 pacients segueixen intactes).")
                else:
                    st.success(
                        f"{res_9['estat']} · {len(res_9['cites_noves_pacient'])} cites noves · "
                        f"{res_9['num_cites_mogudes']} cites mogudes."
                    )


# ==============================================================================
# COS PRINCIPAL EN SCROLL VERTICAL (SENSE PESTANYES)
# ==============================================================================
st.title("NEURO-RUTA-02 · Planificació Clínica d'Assajos d'Alta Complexitat")
st.caption("Hospital de Sant Pau · Modelització i Optimització Combinatòria amb OR-Tools CP-SAT")

# ------------------------------------------------------------------------------
# SECCIÓ 1: COHORT DE PACIENTS I RESTRICCIONS PER ACTIVITAT
# ------------------------------------------------------------------------------
st.header("1. Cohort de Pacients i Restriccions del Protocol")
st.markdown(
    "Cada participant entra a l'estudi amb una **finestra basal d'inici ($D_0$)**, l'elegibilitat per al **subestudi Tau** "
    "(que afegeix 3 proves PET crítiques), les seves **franges de disponibilitat setmanal i horària**, un **límit diari de fatiga** "
    "i un **perfil humà de preferències**."
)

st.subheader("1.1 Característiques dels Pacients del Test")
df_pacients = construir_taula_pacients(estudi_base, id_protocol)
st.dataframe(df_pacients, use_container_width=True, hide_index=True)

st.subheader("1.2 Catàleg d'Activitats i Restriccions Clíniques del Protocol")
opcions_filtre_act = ["Resum per activitat"] + [f.id_fase for f in protocol_obj.llista_fase]
filtre_fase_act = st.selectbox(
    "Visualitzar les restriccions d'activitat segons:",
    options=opcions_filtre_act,
    format_func=lambda x: "Catàleg consolidat per tipus d'activitat (A01..A11)" if x == "Resum per activitat" else f"Detall de la Fase {x}",
)
st.dataframe(
    construir_taula_activitats_protocol(protocol_obj, filtre_fase_act),
    use_container_width=True,
    hide_index=True,
)

st.divider()

# ------------------------------------------------------------------------------
# SECCIÓ 2: MOTOR MATEMÀTIC (REGLES HARD INTERPRETADES, OBJECTIU I GRÀFIC PESOS)
# ------------------------------------------------------------------------------
st.header("2. Formulació del Motor Matemàtic")

st.subheader("2.1 Regles Clíniques Obligatòries (`HARD Constraints`)")
st.markdown(
    "Totes les solucions generades pel motor compleixen de manera estricta les normes mèdiques i logístiques de l'hospital:"
)
rh1, rh2 = st.columns(2)
with rh1:
    st.markdown(
        """
        <div class="regla-humana">
            <strong>Àncora Basal D0 i Finestres de Fase</strong><br>
            <span style="font-size:0.9rem; color:#475569;">
            L'administració basal (<code>B-A09</code>) defineix el dia <b>D0</b> del pacient dins la seva finestra permesa
            <code>[d0_min, d0_max]</code>. Tota la resta de visites de les 8 fases (<code>S</code> fins a <code>W24</code>)
            queden acotades dins <code>[D0 + dia_min, D0 + dia_max]</code>.
            </span>
        </div>
        <div class="regla-humana">
            <strong>Precedències, Incompatibilitats i Informes a les 08:00h</strong><br>
            <span style="font-size:0.9rem; color:#475569;">
            Les proves incompatibles s'assignen obligatòriament en dies diferents. Quan una visita requereix l'informe clínic
            d'una prova prèvia amb retard <i>k</i> dies, només es pot programar a partir de les <b>08:00h del dia D + k</b>.
            </span>
        </div>
        """,
        unsafe_allow_html=True,
    )
with rh2:
    st.markdown(
        """
        <div class="regla-humana">
            <strong>Capacitat Compartida i Neteja de Sales (+10 min)</strong><br>
            <span style="font-size:0.9rem; color:#475569;">
            Cap consultori ni equipament crític (<code>PET01</code>, <code>RM01</code>, sales simultànies metge + espai)
            pot tenir solapaments entre pacients, reservant sempre <b>+10 minuts addicionals</b> post-prova per a preparació i neteja.
            </span>
        </div>
        <div class="regla-humana">
            <strong>Trasllats entre Edificis (A↔B), Descansos i Fatiga Diària</strong><br>
            <span style="font-size:0.9rem; color:#475569;">
            En un mateix dia es garanteixen almenys <b>5 min</b> entre proves al mateix edifici, <b>15 min</b> si cal canviar entre
            l'Edifici A i l'Edifici B, els descansos clínics post-prova i no superar mai el límit de minuts actius diaris del pacient.
            </span>
        </div>
        """,
        unsafe_allow_html=True,
    )

st.subheader("2.2 Definició de la Funció Objectiu Multi-Criteri i Proposta `SOFT`")
st.markdown(
    "Un cop garantides totes les regles clíniques dures, el model minimitza una funció de cost ponderada que combina "
    "**l'escala física de normalització ($E_k$)** —per fer comparables dies sencers amb minuts d'espera—, "
    "**el vector de pesos del perfil humà de cada pacient ($w_{p,k} \\in [0, 10]$)** i, en l'admissió dinàmica, "
    "**la penalització d'estabilitat d'agenda ($\\lambda_{\\text{stab}}$)**:"
)
st.latex(
    r"""
    \min \; Z \;=\; \sum_{p \in P} \sum_{k \in \mathcal{C}_{\text{soft}}} \Big( E_k \cdot w_{p,k} \cdot \Phi_{p,k}(x) \Big)
    \;+\; \lambda_{\text{stab}} \sum_{c \in C_{\text{confirmades}}} \Big( 1000 \cdot \mathbb{I}[\text{dia}_c \neq \text{dia}_c^{\text{ref}}] + 250 \cdot \mathbb{I}[\text{slot}_c \neq \text{slot}_c^{\text{ref}}] \Big)
    """
)
st.markdown(
    "**La nostra proposta de 7 criteris `SOFT` ($\\Phi_{p,k}$):** "
    "*(1)* reduir el nombre total de **dies presencials** a l'hospital, "
    "*(2)* apropar l'inici al **dia $D_0$ preferit**, "
    "*(3)* evitar **canvis d'edifici A↔B** dins del mateix dia, "
    "*(4)* minimitzar els **minuts d'espera al passadís** entre la primera i l'última prova del dia, "
    "*(5)* mantenir la **fidelitat de consulta/box** al llarg de les fases, "
    "*(6)* donar fins a **30 min de respir** després de proves feixugues ($\\ge 75$ min) i "
    "*(7)* compactar l'**amplitud en dies de cada fase** fins a la visita de tancament `A10`."
)

st.plotly_chart(construir_grafic_pesos_soft(), use_container_width=True)

st.divider()

# ------------------------------------------------------------------------------
# SECCIÓ 3: RESULTATS D'EXECUCIÓ GLOBAL VS. SEQÜENCIAL
# ------------------------------------------------------------------------------
st.header("3. Comparativa d'Execució: Mode Seqüencial vs. Mode Global")
st.markdown(
    " Comparem l'estratègia **Seqüencial (*Fix & Relax + Warm-Start* per índex de dificultat)** amb la resolució "
    "**Global Simultània** de tots els pacients alhora."
)

if st.button("⚡ Executar / Actualitzar Tots Dos Modes (Seqüencial + Global)", type="primary"):
    for nom_m, clau_st, ruta_c in (
        ("sequential", "res_sequential", RUTA_CACHE_SEQ),
        ("global", "res_global", RUTA_CACHE_GLOB),
    ):
        est_run = copy.deepcopy(estudi_base)
        temps_mode = TEMPS_GLOBAL if nom_m == "global" else float(temps_limit_sidebar)
        with st.spinner(f"Executant model en mode {nom_m.upper()} (límit {temps_mode:.0f}s)..."):
            t0 = time.perf_counter()
            cites_m = planificar_protocol(
                est_run, id_protocol, temps_limit_segons=temps_mode, mode=nom_m
            )
            dt_m = time.perf_counter() - t0
            st.session_state[clau_st] = desar_resultat_mode(ruta_c, cites_m, dt_m)
    st.rerun()

resum_seq = resumir_execucio_global(estudi_base, protocol_obj, st.session_state.get("res_sequential"))
resum_glob = resumir_execucio_global(estudi_base, protocol_obj, st.session_state.get("res_global"))

col_m1, col_m2 = st.columns(2)
for col_ui, titol_m, r_data in (
    (col_m1, "🔹 Mode Seqüencial (Fix & Relax + Warm-Start)", resum_seq),
    (col_m2, "🔸 Mode Global Simultani", resum_glob),
):
    with col_ui:
        with st.container(border=True):
            st.markdown(f"#### {titol_m}")
            if not r_data["disponible"]:
                if r_data["temps_s"] > 0:
                    st.warning(f"Sense solució factible dins el límit ({r_data['temps_s']}s).")
                else:
                    st.info("Pendent d'executar. Prem el botó superior o executa'l des del menú lateral.")
            else:
                a1, a2, a3 = st.columns(3)
                a1.metric("Score Objectiu Z", f"{r_data['score_z']:,}")
                a2.metric("Dies Presencials", f"{r_data['dies_totals']}", f"{r_data['dies_mitjana']} d/pacient")
                a3.metric("Temps Càlcul", f"{r_data['temps_s']}s" if r_data["temps_s"] > 0 else "Cache")
                st.caption(
                    f"**{r_data['pacients']}** pacients · **{r_data['cites']}** cites · "
                    f"Espera total: **{r_data['espera_total']} min** · "
                    f"Canvis edifici A↔B: **{r_data['canvis_edifici']}** · "
                    f"Canvis sala/box: **{r_data['canvis_sala']}**"
                )

opcions_vista = ["Seqüencial", "Global"]
if st.session_state.get("estudi_9p") is not None:
    opcions_vista.append("Simulació 9+1")

if st.session_state.get("vista_activa") not in opcions_vista:
    st.session_state["vista_activa"] = opcions_vista[0]

vista_seleccionada = st.radio(
    "Selecciona quina planificació vols explorar en detall al calendari inferior:",
    options=opcions_vista,
    index=opcions_vista.index(st.session_state["vista_activa"]),
    horizontal=True,
)
st.session_state["vista_activa"] = vista_seleccionada

# Obtenim la llista de cites i pacients segons la vista triada
if vista_seleccionada == "Seqüencial":
    cites_actives = (st.session_state.get("res_sequential") or {}).get("cites", [])
    pacients_actius = pacients_test
elif vista_seleccionada == "Global":
    cites_actives = (st.session_state.get("res_global") or {}).get("cites", [])
    pacients_actius = pacients_test
else:
    est_9_sel: Estudi = st.session_state["estudi_9p"]
    cites_actives = est_9_sel.llista_cites
    pacients_actius = sorted(est_9_sel.llista_pacients, key=lambda x: x.id_pacient)
    res_9_detall = st.session_state.get("resultat_9p_mes_1")
    if res_9_detall and res_9_detall.get("cites_mogudes"):
        st.markdown("##### Detall de cites reajustades en inserir el 10è pacient (`abans → ara`)")
        st.dataframe(pd.DataFrame(res_9_detall["cites_mogudes"]), use_container_width=True, hide_index=True)

st.divider()

# ------------------------------------------------------------------------------
# SECCIÓ 4: EXPLORADOR DEL CALENDARI PER PACIENT I FASE + SOFT + ENTREGABLES
# ------------------------------------------------------------------------------
st.header(f"4. Explorador del Calendari per Pacient i Fase ({vista_seleccionada})")

if not cites_actives:
    st.warning("La vista seleccionada encara no té cites calculades. Executa aquest mode a la Secció 3 o al menú lateral.")
else:
    sel_c1, sel_c2 = st.columns([1, 1.4])
    ids_pac_actius = [p.id_pacient for p in pacients_actius]
    # Si venim d'afegir el 10è pacient, el preseleccionem per defecte si ja hi és
    idx_pac_def = 0
    if vista_seleccionada == "Simulació 9+1" and st.session_state.get("pacient_lliure_9p"):
        pid_cand = st.session_state["pacient_lliure_9p"].id_pacient
        if pid_cand in ids_pac_actius:
            idx_pac_def = ids_pac_actius.index(pid_cand)

    with sel_c1:
        pid_sel = st.selectbox("Selecciona un Pacient", options=ids_pac_actius, index=idx_pac_def)
    with sel_c2:
        fases_disp = [f.id_fase for f in protocol_obj.llista_fase]
        idx_fase_def = fases_disp.index("B") if "B" in fases_disp else 0
        fase_sel = st.selectbox(
            "Selecciona una Fase per inspeccionar les activitats i restriccions",
            options=fases_disp,
            index=idx_fase_def,
            format_func=lambda fid: f"Fase {fid} — {next(f.nom_fase for f in protocol_obj.llista_fase if f.id_fase == fid)}",
        )

    pac_obj = next(p for p in pacients_actius if p.id_pacient == pid_sel)
    kpis_pac = calcular_kpis_pacient(estudi_base, cites_actives, pac_obj, protocol_obj)

    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Perfil del Pacient", (pac_obj.perfil or "equilibrat").capitalize())
    m2.metric("Data Basal D0", kpis_pac["dia_d0"] or "—")
    m3.metric("Dies Presencials", kpis_pac["dies_presencials"])
    m4.metric("Espera Intradia Total", f"{kpis_pac['espera_min']} min")
    m5.metric("Canvis Edifici / Sala", f"{kpis_pac['canvis_edifici']} edif · {kpis_pac['canvis_sala']} sala")

    # Visualització horària de la fase i les seves restriccions
    fig_fase, notes_fase = construir_calendari_fase_pacient(
        estudi_base=estudi_base,
        pacient=pac_obj,
        protocol=protocol_obj,
        cites_pacient=kpis_pac["llista_cites"],
        id_fase=fase_sel,
        dia_d0_str=kpis_pac["dia_d0"],
    )
    st.plotly_chart(fig_fase, use_container_width=True)

    with st.container(border=True):
        st.markdown(f"##### Restriccions actives i verificades sobre `{pid_sel}` a la Fase `{fase_sel}`")
        for nota in notes_fase:
            st.markdown(f"- {nota}")

    # Full de Cites, Efecte real dels pesos SOFT i Entregables
    col_cites, col_soft = st.columns([1.25, 1])

    df_cites_p = pd.DataFrame([
        {
            "Data": c.dia,
            "Fase": c.id_prova.split("-", 1)[0],
            "Horari": f"{c.hora_inici} – {c.hora_fi}",
            "Prova": c.id_prova,
            "Activitat": (
                protocol_obj.obtenir_prova(c.id_prova).nom_activitat
                if protocol_obj.obtenir_prova(c.id_prova)
                else ""
            ),
            "Consultoris / Equips": c.id_consultori,
        }
        for c in kpis_pac["llista_cites"]
    ])

    with col_cites:
        st.subheader(f"Full de Cites del Pacient ({pid_sel})")
        st.dataframe(df_cites_p, use_container_width=True, hide_index=True, height=340)

    with col_soft:
        st.subheader(f"Efecte real dels pesos SOFT sobre {pid_sel}")
        st.caption("Com canvia l'agenda d'aquest mateix pacient segons el perfil de preferències aplicat:")
        if st.button(f"⚖️ Simular els 3 perfils per a {pid_sel}", use_container_width=True):
            comp_rows = []
            with st.spinner(f"Calculant Treballador / Equilibrat / Jubilat per a {pid_sel}..."):
                est_ind = Estudi(
                    llista_pacients=[copy.deepcopy(pac_obj)],
                    llista_consultoris=estudi_base.llista_consultoris,
                    llista_protocols=[protocol_obj],
                    llista_bloquejos=estudi_base.llista_bloquejos,
                    llista_cites=[],
                )
                for perf_test in ("treballador", "equilibrat", "jubilat"):
                    cites_sim = planificar_protocol(
                        est_ind, id_protocol, temps_limit_segons=12.0, perfil_defecte=perf_test, mode="global"
                    )
                    if cites_sim:
                        kp = calcular_kpis_pacient(est_ind, cites_sim, pac_obj, protocol_obj)
                        comp_rows.append({
                            "Perfil": perf_test.capitalize(),
                            "Dies Hospital": kp["dies_presencials"],
                            "Espera (min)": kp["espera_min"],
                            "Canvis A↔B": kp["canvis_edifici"],
                            "Canvis Sala": kp["canvis_sala"],
                        })
            st.session_state["comparativa_perfils"] = (pid_sel, comp_rows)

        comp_guardada = st.session_state.get("comparativa_perfils")
        if comp_guardada and comp_guardada[0] == pid_sel and comp_guardada[1]:
            st.dataframe(pd.DataFrame(comp_guardada[1]), use_container_width=True, hide_index=True)
        else:
            st.info(f"Prem el botó superior per comparar l'efecte dels 3 perfils sobre `{pid_sel}`.")

        st.markdown(f"#### Entregables per al Pacient ({pid_sel})")
        dl1, dl2 = st.columns(2)
        dl1.download_button(
            "📅 Descarregar Calendari (.ics)",
            data=generar_ics_pacient(pac_obj, kpis_pac["llista_cites"], protocol_obj),
            file_name=f"SantPau_{pid_sel}_{id_protocol}.ics",
            mime="text/calendar",
            use_container_width=True,
        )
        dl2.download_button(
            "📄 Descarregar Full Cites (.csv)",
            data=df_cites_p.to_csv(index=False).encode("utf-8"),
            file_name=f"Full_Cites_{pid_sel}.csv",
            mime="text/csv",
            use_container_width=True,
        )