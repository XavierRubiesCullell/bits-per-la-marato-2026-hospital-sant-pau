from __future__ import annotations

import copy
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
import sys
from typing import Any, Dict, List, Set, Tuple

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

# Assegurem que l'arrel del projecte estigui al PYTHONPATH quan s'executa amb `streamlit run src/app.py`
ARREL = Path(__file__).resolve().parent.parent
if str(ARREL) not in sys.path:
    sys.path.insert(0, str(ARREL))

from src.config import ESCALES_BASE, GRUPS_SALA_FIDELITAT, MINUT_INFORME_DISPONIBLE, PERFILS_PACIENT
from src.models import Bloqueig, Cita, Estudi, Pacient, Protocol
from src.preparar_franges import BUFFER_POST_ACTIVITAT_MIN, generar_finestres_valides
from src.scheduler import ordenar_pacients_per_index, planificar_protocol
from src.utils import data_a_int, hhmm_to_min, resol_ruta

st.set_page_config(
    page_title="NEURO-RUTA-02 · Clinical Trial Command Center",
    page_icon="🧠",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Estil CSS net per donar acabat de producte SaaS clínic
st.markdown(
    """
    <style>
    .block-container { padding-top: 1.4rem; padding-bottom: 2rem; }
    div[data-testid="stMetric"] {
        background: #ffffff;
        border: 1px solid #e2e8f0;
        border-radius: 10px;
        padding: 12px 16px;
        box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
    }
    .card-regla {
        background: #ffffff;
        border: 1px solid #e2e8f0;
        border-left: 4px solid #10b981;
        border-radius: 8px;
        padding: 14px 16px;
        margin-bottom: 12px;
    }
    .card-regla.error { border-left-color: #ef4444; }
    .badge-ok {
        background: #dcfce7; color: #166534; font-weight: 700;
        padding: 2px 8px; border-radius: 999px; font-size: 0.78rem;
    }
    .badge-err {
        background: #fee2e2; color: #991b1b; font-weight: 700;
        padding: 2px 8px; border-radius: 999px; font-size: 0.78rem;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


# ==============================================================================
# FUNCIONS AUXILIARS D'ANÀLISI, AUDITORIA I GRÀFICS
# ==============================================================================
def carregar_estudi_inicial(ruta: str) -> Estudi:
    return Estudi.carregar(resol_ruta(ruta))


RUTA_ESTUDI_BASE = "data/processed/estudi.json"
RUTA_ESTUDI_PLANIFICAT = "data/processed/estudi_planificat.json"


def carregar_estudi_arrencada() -> Estudi:
    """Carrega l'Estudi planificat si existeix (arrencada ràpida); si no, la base."""
    if Path(resol_ruta(RUTA_ESTUDI_PLANIFICAT)).exists():
        return carregar_estudi_inicial(RUTA_ESTUDI_PLANIFICAT)
    return carregar_estudi_inicial(RUTA_ESTUDI_BASE)


def auditar_restriccions_dures(estudi: Estudi, id_protocol: str) -> Dict[str, Dict[str, Any]]:
    """Verifica matemàticament les cites actuals contra les regles dures R01-R12."""
    protocol = next((p for p in estudi.llista_protocols if p.id_protocol == id_protocol), None)
    if protocol is None:
        return {}

    pacients = {p.id_pacient: p for p in estudi.llista_pacients if p.id_protocol == id_protocol}
    cites = [c for c in estudi.llista_cites if c.id_pacient in pacients]
    info_fases = {f.id_fase: f for f in protocol.llista_fase}
    edifici_rec = {c.id_consultori: c.edifici for c in estudi.llista_consultoris}

    cites_p: Dict[str, Dict[str, Cita]] = defaultdict(dict)
    cites_p_dia: Dict[Tuple[str, str], List[Cita]] = defaultdict(list)
    ocupacio_rec_dia: Dict[Tuple[str, str], List[Tuple[int, int, str]]] = defaultdict(list)

    for c in cites:
        cites_p[c.id_pacient][c.id_prova] = c
        cites_p_dia[(c.id_pacient, c.dia)].append(c)
        ini, fi = hhmm_to_min(c.hora_inici), hhmm_to_min(c.hora_fi)
        for r in c.id_consultori.split(";"):
            r = r.strip()
            if r:
                ocupacio_rec_dia[(r, c.dia)].append((ini, fi + BUFFER_POST_ACTIVITAT_MIN, c.id_pacient))

    # 1. Finestres D0 i Fases
    err_finestres = 0
    checks_finestres = 0
    for pid, p in pacients.items():
        if "B-A09" not in cites_p[pid]:
            continue
        d0_int = data_a_int(cites_p[pid]["B-A09"].dia)
        checks_finestres += 1
        if not (data_a_int(p.d0_min) <= d0_int <= data_a_int(p.d0_max)):
            err_finestres += 1
        for id_prova, c in cites_p[pid].items():
            f_id = id_prova.split("-", 1)[0]
            if f_id in info_fases:
                checks_finestres += 1
                d_c = data_a_int(c.dia)
                f_obj = info_fases[f_id]
                if not (d0_int + f_obj.dia_min <= d_c <= d0_int + f_obj.dia_max):
                    err_finestres += 1

    # 2. Precedències, Incompatibilitats i Informes (R06, R09)
    err_prec = 0
    checks_prec = 0
    for pid, mapa_c in cites_p.items():
        for id_prova, c_dest in mapa_c.items():
            act = protocol.obtenir_prova(id_prova)
            if not act:
                continue
            d_dest = data_a_int(c_dest.dia)
            ini_dest = hhmm_to_min(c_dest.hora_inici)

            for incomp in act.incompatible_dia_amb:
                if incomp in mapa_c:
                    checks_prec += 1
                    if mapa_c[incomp].dia == c_dest.dia:
                        err_prec += 1

            for req in act.requereix:
                ref = req["id_prova"]
                if ref not in mapa_c:
                    continue
                checks_prec += 1
                c_orig = mapa_c[ref]
                p_orig = protocol.obtenir_prova(ref)
                retard = p_orig.dies_generacio_informe if (req.get("informe") and p_orig) else 0
                d_disp = data_a_int(c_orig.dia) + retard
                h_min = MINUT_INFORME_DISPONIBLE if retard > 0 else hhmm_to_min(c_orig.hora_fi)
                if d_dest < d_disp or (d_dest == d_disp and ini_dest < h_min):
                    err_prec += 1

    # 3. NoOverlap de Recursos + Buffer 10 min (R07, R11)
    err_rec = 0
    checks_rec = 0
    for _, intervals in ocupacio_rec_dia.items():
        ints_ord = sorted(intervals, key=lambda x: x[0])
        for i in range(len(ints_ord) - 1):
            checks_rec += 1
            if ints_ord[i][1] > ints_ord[i + 1][0]:
                err_rec += 1

    # 4. Trasllats Edifici A<->B, Descans i Màxim 240 min/dia (R08, R12)
    err_pac = 0
    checks_pac = 0
    for (pid, _), llista_c in cites_p_dia.items():
        p = pacients[pid]
        ord_c = sorted(llista_c, key=lambda x: hhmm_to_min(x.hora_inici))
        checks_pac += 1
        dur_total = sum(hhmm_to_min(x.hora_fi) - hhmm_to_min(x.hora_inici) for x in ord_c)
        if dur_total > p.temps_max_estudi:
            err_pac += 1

        for i in range(len(ord_c) - 1):
            checks_pac += 1
            c1, c2 = ord_c[i], ord_c[i + 1]
            act1 = protocol.obtenir_prova(c1.id_prova)
            ed1 = "B" in {edifici_rec.get(r.strip(), "") for r in c1.id_consultori.split(";")}
            ed2 = "B" in {edifici_rec.get(r.strip(), "") for r in c2.id_consultori.split(";")}
            desc = act1.descans_posterior_min if act1 else 0
            marge_req = max(15, desc) if desc > 0 else (15 if ed1 != ed2 else 5)
            if hhmm_to_min(c2.hora_inici) < hhmm_to_min(c1.hora_fi) + marge_req:
                err_pac += 1

    return {
        "finestres": {
            "titol": "Finestres Temporals i Àncora Basal D0 (R01–R05)",
            "detall": "Visita basal B-A09 dins [d0_min, d0_max] i totes les fases S..W24 dins la seva finestra clínica.",
            "infraccions": err_finestres,
            "comprovacions": checks_finestres,
        },
        "precedencies": {
            "titol": "Precedències, Incompatibilitats i Informes a 08:00 (R06, R09)",
            "detall": "Proves incompatibles en dies separats i visites de resultats a partir de D+k (08:00h).",
            "infraccions": err_prec,
            "comprovacions": checks_prec,
        },
        "recursos": {
            "titol": "Capacitat Compartida i +10 min Preparació Sala (R07, R11)",
            "detall": "Zero solapaments en els 18 consultoris/equips (PET01, RM01, sales) incloent 10 min de neteja post-prova.",
            "infraccions": err_rec,
            "comprovacions": checks_rec,
        },
        "seguretat": {
            "titol": "Trasllats A↔B, Descansos i Fatiga Màxima Diària (R08, R12)",
            "detall": "Mínim 5 min mateix edifici, 15 min si canvia d'edifici (A↔B), descans post-prova i límit <= 240 min actius/dia.",
            "infraccions": err_pac,
            "comprovacions": checks_pac,
        },
    }


def calcular_kpis_pacient(estudi: Estudi, pacient: Pacient, protocol: Protocol) -> Dict[str, Any]:
    cites = sorted(
        [c for c in estudi.llista_cites if c.id_pacient == pacient.id_pacient],
        key=lambda x: (x.dia, x.hora_inici),
    )
    edifici_rec = {c.id_consultori: c.edifici for c in estudi.llista_consultoris}
    per_dia: Dict[str, List[Cita]] = defaultdict(list)
    for c in cites:
        per_dia[c.dia].append(c)

    espera_total = 0
    canvis_edifici = 0
    for llista in per_dia.values():
        if len(llista) >= 2:
            ini_min = min(hhmm_to_min(x.hora_inici) for x in llista)
            fi_max = max(hhmm_to_min(x.hora_fi) for x in llista)
            actiu = sum(hhmm_to_min(x.hora_fi) - hhmm_to_min(x.hora_inici) for x in llista)
            espera_total += max(0, (fi_max - ini_min) - actiu)

            edifs_dia = {
                "B" if "B" in {edifici_rec.get(r.strip(), "") for r in x.id_consultori.split(";")} else "A"
                for x in llista
            }
            if len(edifs_dia) > 1:
                canvis_edifici += 1

    # Canvis de sala en grups de fidelitat
    sales_per_grup: Dict[str, List[str]] = defaultdict(list)
    for c in cites:
        act = protocol.obtenir_prova(c.id_prova)
        if not act:
            continue
        grups = [g for g in act.grups_consultoris_simultanis if g in GRUPS_SALA_FIDELITAT]
        if grups:
            sales_per_grup[grups[0]].append(c.id_consultori.split(";")[-1].strip())
    canvis_sala = sum(
        sum(1 for i in range(len(s) - 1) if s[i] != s[i + 1])
        for s in sales_per_grup.values()
    )

    return {
        "cites": len(cites),
        "dies_presencials": len(per_dia),
        "espera_min": espera_total,
        "canvis_edifici": canvis_edifici,
        "canvis_sala": canvis_sala,
        "llista_cites": cites,
    }


def construir_plotly_swimlane(
    estudi: Estudi,
    id_protocol: str,
    resultat_insercio: Dict[str, Any] | None = None,
) -> go.Figure:
    """Construeix el gràfic Swimlane interactiu (estil calendari anual per pacient)."""
    protocol = next(p for p in estudi.llista_protocols if p.id_protocol == id_protocol)
    pacients = sorted(
        [p for p in estudi.llista_pacients if p.id_protocol == id_protocol],
        key=lambda x: x.id_pacient,
        reverse=True,  # Perquè P001 quedi a dalt de tot a l'eix Y
    )
    ids_p = {p.id_pacient for p in pacients}
    cites = [c for c in estudi.llista_cites if c.id_pacient in ids_p]

    offset_min = min((f.dia_min for f in protocol.llista_fase), default=-28)
    offset_max = max((f.dia_max for f in protocol.llista_fase), default=175)

    tancaments: Set[str] = {
        b.dia for b in estudi.llista_bloquejos if b.entitat == "Consultori" and b.id is None
    }
    blocs_p: Dict[str, Set[str]] = defaultdict(set)
    for b in estudi.llista_bloquejos:
        if b.entitat == "Pacient" and b.id and b.hora_inici is None:
            blocs_p[b.id].add(b.dia)
    for p in pacients:
        for b in p.restriccions_calendari:
            if b.hora_inici is None:
                blocs_p[p.id_pacient].add(b.dia)

    cites_pd: Dict[Tuple[str, str], List[Cita]] = defaultdict(list)
    for c in cites:
        cites_pd[(c.id_pacient, c.dia)].append(c)

    id_nou = None
    dies_moguts: Set[Tuple[str, str]] = set()
    if resultat_insercio:
        noves = resultat_insercio.get("cites_noves_pacient", [])
        if noves:
            id_nou = noves[0].id_pacient
        for m in resultat_insercio.get("cites_mogudes", []):
            dies_moguts.add((m["id_pacient"], m["nova"].split(" ")[0]))

    fig = go.Figure()

    # 1. Bandes horitzontals d'horitzó i finestra D0
    first_horitzo = True
    first_d0 = True
    for p in pacients:
        d0_min_dt = datetime.strptime(p.d0_min, "%Y-%m-%d")
        d0_max_dt = datetime.strptime(p.d0_max, "%Y-%m-%d")
        ini_h = (d0_min_dt + timedelta(days=offset_min)).strftime("%Y-%m-%d")
        fi_h = (d0_max_dt + timedelta(days=offset_max)).strftime("%Y-%m-%d")

        fig.add_trace(
            go.Scatter(
                x=[ini_h, fi_h],
                y=[p.id_pacient, p.id_pacient],
                mode="lines",
                line=dict(color="#e2e8f0", width=12),
                name="Horitzó protocol (S..W24)",
                showlegend=first_horitzo,
                hoverinfo="skip",
            )
        )
        first_horitzo = False

        fig.add_trace(
            go.Scatter(
                x=[p.d0_min, p.d0_max],
                y=[p.id_pacient, p.id_pacient],
                mode="lines",
                line=dict(color="#bae6fd", width=12),
                name="Finestra basal D0",
                showlegend=first_d0,
                hovertemplate=f"<b>{p.id_pacient}</b> · Finestra D0: {p.d0_min} → {p.d0_max}<extra></extra>",
            )
        )
        first_d0 = False

    # 2. Punts de disponibilitat base i cites assignades
    disp_x, disp_y, disp_txt = [], [], []
    norm_x, norm_y, norm_txt = [], [], []
    crit_x, crit_y, crit_txt = [], [], []
    nou_x, nou_y, nou_txt = [], [], []
    mog_x, mog_y, mog_txt = [], [], []

    for p in pacients:
        d0_min_dt = datetime.strptime(p.d0_min, "%Y-%m-%d")
        d0_max_dt = datetime.strptime(p.d0_max, "%Y-%m-%d")
        ini_dt = d0_min_dt + timedelta(days=offset_min)
        fi_dt = d0_max_dt + timedelta(days=offset_max)

        for off in range((fi_dt - ini_dt).days + 1):
            dt = ini_dt + timedelta(days=off)
            d_str = dt.strftime("%Y-%m-%d")
            if d_str in tancaments or not p.dies_setmana_disponibles[dt.weekday()] or d_str in blocs_p[p.id_pacient]:
                continue
            disp_x.append(d_str)
            disp_y.append(p.id_pacient)
            disp_txt.append(f"<b>{p.id_pacient}</b> · {d_str}<br>Disponible ({p.hora_inicial}–{p.hora_final})")

        dies_amb_cita = sorted({d for (pid, d) in cites_pd if pid == p.id_pacient})
        for d_str in dies_amb_cita:
            llista = sorted(cites_pd[(p.id_pacient, d_str)], key=lambda x: x.hora_inici)
            detall = "<br>".join(f"• {c.hora_inici}-{c.hora_fi} | <b>{c.id_prova}</b> ({c.id_consultori})" for c in llista)
            hover = f"<b>{p.id_pacient}</b> · {d_str} ({len(llista)} proves)<br>{detall}"
            es_critic = any("PET01" in c.id_consultori or "RM01" in c.id_consultori for c in llista)

            if p.id_pacient == id_nou:
                nou_x.append(d_str)
                nou_y.append(p.id_pacient)
                nou_txt.append(hover)
            elif (p.id_pacient, d_str) in dies_moguts:
                mog_x.append(d_str)
                mog_y.append(p.id_pacient)
                mog_txt.append(hover + "<br><i>(Cita reajustada per estabilitat)</i>")
            elif es_critic:
                crit_x.append(d_str)
                crit_y.append(p.id_pacient)
                crit_txt.append(hover)
            else:
                norm_x.append(d_str)
                norm_y.append(p.id_pacient)
                norm_txt.append(hover)

    fig.add_trace(
        go.Scatter(
            x=disp_x, y=disp_y, mode="markers",
            marker=dict(color="#60a5fa", size=6, opacity=0.65),
            name="Dia disponible base",
            text=disp_txt, hovertemplate="%{text}<extra></extra>",
        )
    )
    fig.add_trace(
        go.Scatter(
            x=norm_x, y=norm_y, mode="markers",
            marker=dict(color="#1d4ed8", size=10, symbol="diamond"),
            name="Visita assignada",
            text=norm_txt, hovertemplate="%{text}<extra></extra>",
        )
    )
    fig.add_trace(
        go.Scatter(
            x=crit_x, y=crit_y, mode="markers",
            marker=dict(color="#dc2626", size=11, symbol="diamond"),
            name="Visita amb PET01 / RM01",
            text=crit_txt, hovertemplate="%{text}<extra></extra>",
        )
    )
    if nou_x:
        fig.add_trace(
            go.Scatter(
                x=nou_x, y=nou_y, mode="markers",
                marker=dict(color="#16a34a", size=12, symbol="diamond", line=dict(width=1.5, color="#bbf7d0")),
                name=f"Nou pacient ({id_nou})",
                text=nou_txt, hovertemplate="%{text}<extra></extra>",
            )
        )
    if mog_x:
        fig.add_trace(
            go.Scatter(
                x=mog_x, y=mog_y, mode="markers",
                marker=dict(color="#f59e0b", size=12, symbol="diamond", line=dict(width=1.5, color="#78350f")),
                name="Cita reajustada",
                text=mog_txt, hovertemplate="%{text}<extra></extra>",
            )
        )

    fig.update_layout(
        height=max(440, len(pacients) * 44 + 110),
        margin=dict(l=20, r=20, t=35, b=40),
        plot_bgcolor="#ffffff",
        paper_bgcolor="#ffffff",
        xaxis=dict(title="Calendari de l'assaig", showgrid=True, gridcolor="#f1f5f9", tickformat="%b %Y"),
        yaxis=dict(title="Pacient", showgrid=False),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0),
    )
    return fig


def construir_ocupacio_setmanal_critics(estudi: Estudi) -> go.Figure:
    """Gràfic de càrrega setmanal dels equips coll d'ampolla PET01 i RM01."""
    files = []
    for c in estudi.llista_cites:
        recs = [r.strip() for r in c.id_consultori.split(";")]
        dur = hhmm_to_min(c.hora_fi) - hhmm_to_min(c.hora_inici) + BUFFER_POST_ACTIVITAT_MIN
        dt = datetime.strptime(c.dia, "%Y-%m-%d")
        inici_setm = (dt - timedelta(days=dt.weekday())).strftime("%Y-%m-%d")
        for r in ("PET01", "RM01", "NPSALA01"):
            if r in recs:
                files.append({"Setmana": inici_setm, "Recurs": r, "Hores": round(dur / 60.0, 2)})

    fig = go.Figure()
    if not files:
        return fig

    df = pd.DataFrame(files).groupby(["Setmana", "Recurs"], as_index=False)["Hores"].sum()
    colors = {"PET01": "#dc2626", "RM01": "#2563eb", "NPSALA01": "#7c3aed"}
    for rec in ("PET01", "RM01", "NPSALA01"):
        sub = df[df["Recurs"] == rec]
        fig.add_trace(
            go.Bar(x=sub["Setmana"], y=sub["Hores"], name=rec, marker_color=colors[rec])
        )

    fig.update_layout(
        barmode="group",
        height=290,
        margin=dict(l=20, r=20, t=25, b=30),
        plot_bgcolor="#ffffff",
        paper_bgcolor="#ffffff",
        xaxis=dict(title="Setmana (Dilluns)", showgrid=False),
        yaxis=dict(title="Hores reservades (+buffer 10m)", gridcolor="#f1f5f9"),
        legend=dict(orientation="h", y=1.12),
    )
    return fig


# ==============================================================================
# ESTAT DE LA SESSIÓ I BARRA LATERAL (CONTROL CENTER)
# ==============================================================================
if "estudi" not in st.session_state:
    estudi_ini = carregar_estudi_arrencada()
    if not estudi_ini.llista_cites and estudi_ini.llista_protocols:
        with st.spinner("Planificant calendari base inicial amb OR-Tools CP-SAT..."):
            estudi_ini.planificar_protocol(
                estudi_ini.llista_protocols[0].id_protocol,
                temps_limit_segons=90.0,
            )
    st.session_state["estudi"] = estudi_ini
    st.session_state["ultim_resultat_insercio"] = None
    st.session_state["ultima_viabilitat"] = None

estudi: Estudi = st.session_state["estudi"]
protocols_ids = [p.id_protocol for p in estudi.llista_protocols]
id_protocol = protocols_ids[0] if protocols_ids else "NEURO-RUTA-02"
protocol_obj = next(p for p in estudi.llista_protocols if p.id_protocol == id_protocol)

with st.sidebar:
    st.markdown("## 🧠 NEURO-RUTA-02")
    st.caption("Hospital de Sant Pau · Planificador Clínic CP-SAT")
    st.divider()

    id_protocol = st.selectbox("Protocol actiu", protocols_ids, index=0)
    mode_solver = st.radio(
        "Estratègia del Solver",
        options=["sequential", "global"],
        format_func=lambda m: "Seqüencial (Fix & Relax + Warm-Start)" if m == "sequential" else "Global Simultani",
    )
    ordre_solver = st.selectbox(
        "Ordre per Índex de Dificultat",
        options=["facil_primer", "dificil_primer", "id"],
    )
    perfil_global = st.selectbox(
        "Perfil SOFT global",
        options=["(Perfil propi de cada pacient)", "equilibrat", "treballador", "jubilat"],
    )
    temps_limit = st.slider("Temps màxim CP-SAT (s)", min_value=20, max_value=300, value=90, step=10)

    col_b1, col_b2 = st.columns(2)
    if col_b1.button("🚀 Replanificar", use_container_width=True, type="primary"):
        with st.spinner("Executant motor CP-SAT..."):
            perf_arg = None if perfil_global.startswith("(") else perfil_global
            noves_cites = planificar_protocol(
                estudi,
                id_protocol,
                temps_limit_segons=float(temps_limit),
                perfil_defecte=perf_arg,
                estrategia_ordre=ordre_solver,
                mode=mode_solver,
            )
            if noves_cites is not None:
                ids_p = {p.id_pacient for p in estudi.llista_pacients if p.id_protocol == id_protocol}
                estudi.llista_cites = [c for c in estudi.llista_cites if c.id_pacient not in ids_p] + noves_cites
                st.session_state["ultim_resultat_insercio"] = None
                st.success(f"Agenda optimitzada ({len(noves_cites)} cites).")
            else:
                st.error("No s'ha trobat cap solució factible.")

    if col_b2.button("🔄 Reset Dades", use_container_width=True):
        est_reset = carregar_estudi_arrencada()
        if not est_reset.llista_cites and est_reset.llista_protocols:
            with st.spinner("Planificant calendari base..."):
                est_reset.planificar_protocol(
                    id_protocol,
                    temps_limit_segons=float(temps_limit),
                    perfil_defecte=None if perfil_global.startswith("(") else perfil_global,
                    estrategia_ordre=ordre_solver,
                    mode=mode_solver,
                )
        st.session_state["estudi"] = est_reset
        st.session_state["ultim_resultat_insercio"] = None
        st.session_state["ultima_viabilitat"] = None
        st.rerun()


# ==============================================================================
# CAPÇALERA DE KPIS GLOBALS
# ==============================================================================
st.title("Clinical Trial Scheduling Command Center")
pacients_prot = [p for p in estudi.llista_pacients if p.id_protocol == id_protocol]
cites_prot = [c for c in estudi.llista_cites if c.id_pacient in {p.id_pacient for p in pacients_prot}]
dies_presencials_totals = sum(
    len({c.dia for c in cites_prot if c.id_pacient == p.id_pacient}) for p in pacients_prot
)
auditoria = auditar_restriccions_dures(estudi, id_protocol)
total_infraccions = sum(v["infraccions"] for v in auditoria.values())

k1, k2, k3, k4 = st.columns(4)
k1.metric("Pacients Planificats", f"{len(pacients_prot)}", f"Protocol {id_protocol}")
k2.metric("Cites Programades", f"{len(cites_prot)}", "8 fases (S → W24)")
k3.metric(
    "Dies Presencials Totals",
    f"{dies_presencials_totals}",
    f"{round(dies_presencials_totals / max(1, len(pacients_prot)), 1)} dies / pacient",
)
k4.metric(
    "Compliment Regles Clíniques",
    "100% OK" if total_infraccions == 0 else f"{total_infraccions} errors",
    "0 solapaments R01–R12" if total_infraccions == 0 else "Revisar auditoria",
)

# ==============================================================================
# LES 4 PESTANYES DE VENDA I DEMOSTRACIÓ
# ==============================================================================
tab1, tab2, tab3, tab4 = st.tabs([
    "📅 1. Visió Global i Colls d'Ampolla",
    "➕ 2. Simulador d'Admissió en Viu (next_patient)",
    "👤 3. Experiència del Pacient i Perfils",
    "📐 4. Motor Matemàtic: Hard, Soft & Objectiu",
])

# ------------------------------------------------------------------------------
# PESTANYA 1: VISIÓ GLOBAL I TIMELINE SWIMLANE
# ------------------------------------------------------------------------------
with tab1:
    st.subheader(" Planificació Anual sobre Disponibilitat Base")
    st.caption(
        "Cada fila mostra l'horitzó complet del pacient (S..W24), la seva finestra basal D0 (blau clar), "
        "els dies hàbils on estava disponible (punts blaus) i on el solver ha col·locat les visites (rombes)."
    )
    fig_swim = construir_plotly_swimlane(
        estudi, id_protocol, resultat_insercio=st.session_state.get("ultim_resultat_insercio")
    )
    st.plotly_chart(fig_swim, use_container_width=True)

    c_left, c_right = st.columns([1.35, 1])
    with c_left:
        st.markdown("#### Càrrega Setmanal d'Equips Crítics (`PET01`, `RM01`, `NPSALA01`)")
        st.plotly_chart(construir_ocupacio_setmanal_critics(estudi), use_container_width=True)

    with c_right:
        st.markdown("#### Rànquing per Índex de Dificultat")
        franges_totes = generar_finestres_valides(estudi, id_protocol)
        idx_f = defaultdict(list)
        for f in franges_totes if "franges_totes" in locals() else []:
            pass
        # Calculem l'índex sobre disponibilitat base perquè sigui informatiu
        est_buit = Estudi(
            llista_pacients=pacients_prot,
            llista_consultoris=estudi.llista_consultoris,
            llista_protocols=[protocol_obj],
            llista_bloquejos=estudi.llista_bloquejos,
            llista_cites=[],
        )
        fr_base = generar_finestres_valides(est_buit, id_protocol)
        fr_idx = defaultdict(list)
        for f in fr_base:
            fr_idx[(f.id_pacient, f.id_fase, f.id_activitat)].append(f)
        _, metriques_ord = ordenar_pacients_per_index(pacients_prot, protocol_obj, fr_idx, estrategia="dificil_primer")
        df_rank = pd.DataFrame(metriques_ord)[
            ["id_pacient", "index_dificultat", "tau", "finestra_d0_dies", "dies_setmana", "min_franges_tasca"]
        ].rename(columns={
            "id_pacient": "Pacient",
            "index_dificultat": "Índex",
            "tau": "Subestudi Tau",
            "finestra_d0_dies": "Finestra D0 (d)",
            "dies_setmana": "Dies/setm",
            "min_franges_tasca": "Mín. franges",
        })
        st.dataframe(df_rank, use_container_width=True, hide_index=True, height=285)


# ------------------------------------------------------------------------------
# PESTANYA 2: SIMULADOR D'ADMISSIÓ DINÀMICA (NEXT_PATIENT)
# ------------------------------------------------------------------------------
with tab2:
    st.subheader("Incorporació Dinàmica d'un Nou Pacient amb l'Agenda en Marxa")
    st.caption(
        "Avalua a l'instant si un nou participant cap als buits residuals dels consultoris i incorpora'l "
        "protegint les cites ja confirmades dels pacients anteriors."
    )

    col_form, col_res = st.columns([1.05, 1.25])
    suggerit_id = f"P{len(estudi.llista_pacients) + 1:03d}"

    with col_form:
        with st.container(border=True):
            st.markdown("#### 1. Dades del Nou Candidat")
            f1, f2 = st.columns(2)
            nou_id = f1.text_input("ID del Pacient", value=suggerit_id)
            nou_perfil = f2.selectbox("Perfil de preferències", ["equilibrat", "treballador", "jubilat"])

            d1, d2 = st.columns(2)
            nou_d0_min = d1.date_input("Inici finestra D0", value=datetime(2027, 2, 8)).strftime("%Y-%m-%d")
            nou_d0_max = d2.date_input("Fi finestra D0", value=datetime(2027, 2, 13)).strftime("%Y-%m-%d")

            t1, t2 = st.columns(2)
            es_tau = t1.checkbox("Subestudi Tau (3 PETs crítics)", value=True)
            max_min_dia = t2.number_input("Màx. minuts actius/dia", min_value=120, max_value=300, value=240, step=15)

            dies_noms = ["Dl", "Dt", "Dc", "Dj", "Dv", "Ds", "Dg"]
            dies_sel = st.multiselect("Dies disponibles", options=dies_noms[:5], default=dies_noms[:5])
            dies_bool = [d in dies_sel for d in dies_noms]

            h1, h2 = st.columns(2)
            hora_ini = h1.selectbox("Hora inicial", ["08:00", "08:30", "09:00", "09:30"], index=0)
            hora_fi = h2.selectbox("Hora final", ["13:00", "14:00", "15:00", "16:00", "17:00"], index=2)

            st.markdown("#### 2. Política d'Estabilitat d'Agenda")
            permetre_moure = st.toggle(
                "Permetre reajustament mínim si no hi ha buit directe",
                value=True,
                help="Primer intenta 0 canvis. Si és inviable i està actiu, penalitza moure cites confirmades.",
            )
            pes_stab = st.slider("Pes d'estabilitat (penalització per moure cites)", 1, 30, 12, disabled=not permetre_moure)

            pacient_candidat = Pacient(
                id_pacient=nou_id.strip(),
                id_protocol=id_protocol,
                d0_min=nou_d0_min,
                d0_max=nou_d0_max,
                accepta_tau=es_tau,
                elegible_tau=es_tau,
                temps_max_estudi=int(max_min_dia),
                requereix_acompanyant=False,
                dies_setmana_disponibles=dies_bool,
                hora_inicial=hora_ini,
                hora_final=hora_fi,
                perfil=nou_perfil,
            )

            b_viab, b_ins = st.columns(2)
            if b_viab.button("🔍 1. Avaluar Viabilitat", use_container_width=True):
                try:
                    st.session_state["ultima_viabilitat"] = estudi.viabilitat_pacient(id_protocol, pacient_candidat)
                except ValueError as err:
                    st.error(str(err))

            if b_ins.button("✅ 2. Incorporar a l'Assaig", use_container_width=True, type="primary"):
                try:
                    with st.spinner(f"Encaixant {pacient_candidat.id_pacient} al calendari..."):
                        res_ins = estudi.afegir_pacient_al_protocol(
                            id_protocol=id_protocol,
                            pacient=pacient_candidat,
                            permetre_moure_existents=permetre_moure,
                            pes_estabilitat=pes_stab,
                            temps_limit_segons=60.0,
                        )
                        st.session_state["ultim_resultat_insercio"] = res_ins
                        if res_ins["estat"] != "INFEASIBLE":
                            st.rerun()
                except ValueError as err:
                    st.error(str(err))

    with col_res:
        viab = st.session_state.get("ultima_viabilitat")
        if viab:
            colors_nivell = {
                "BAIXA": "🟢", "MODERADA": "🟡", "ALTA": "🟠", "CRÍTICA": "🔴", "INVIABLE": "⛔"
            }
            icona = colors_nivell.get(viab["nivell_dificultat"], "ℹ️")
            with st.container(border=True):
                st.markdown(f"#### Diagnòstic Previ de Viabilitat · `{viab['id_pacient']}`")
                v1, v2, v3 = st.columns(3)
                v1.metric("Dificultat d'Encaix", f"{icona} {viab['nivell_dificultat']}")
                v2.metric("Índex Dificultat Real", f"{viab['index_dificultat']}")
                v3.metric("Franges ja Ocupades", f"{viab['percentatge_franges_ocupades']}%")
                st.info(viab["resum"])

                if viab["tasques_sense_franja"]:
                    st.warning("Proves sense cap buit directe (requereixen reajustament): " + ", ".join(viab["tasques_sense_franja"]))
                elif viab["tasques_critiques"]:
                    st.markdown("**Colls d'ampolla detectats (≤ 3 franges lliures):**")
                    st.dataframe(pd.DataFrame(viab["tasques_critiques"]), use_container_width=True, hide_index=True)

        res_ins = st.session_state.get("ultim_resultat_insercio")
        if res_ins:
            with st.container(border=True):
                st.markdown("#### Resultat de l'Última Inserció")
                if res_ins["estat"] == "INFEASIBLE":
                    st.error(
                        "Inserció INFEASIBLE amb la política actual. S'ha executat Rollback automàtic: "
                        "l'agenda dels pacients existents segueix 100% intacta."
                    )
                else:
                    st.success(
                        f" Estat: **{res_ins['estat']}** · Mode: `{res_ins['mode_resolucio']}` · "
                        f"**{len(res_ins['cites_noves_pacient'])}** cites creades · "
                        f"**{res_ins['num_cites_mogudes']}** cites anteriors reajustades."
                    )
                    if res_ins["cites_mogudes"]:
                        st.markdown("**Registre exacte de cites reajustades (`abans → ara`):**")
                        st.dataframe(pd.DataFrame(res_ins["cites_mogudes"]), use_container_width=True, hide_index=True)
                    else:
                        st.caption("Zero cites mogudes: tots els pacients previs conserven dia i hora exactes.")


# ------------------------------------------------------------------------------
# PESTANYA 3: EXPERIÈNCIA DEL PACIENT I COMPARADOR DE PERFILS
# ------------------------------------------------------------------------------
with tab3:
    st.subheader("Personalització de l'Agenda segons el Perfil Humà del Pacient")
    col_sel, col_sim = st.columns([1, 2])

    with col_sel:
        pid_sel = st.selectbox("Selecciona un pacient", [p.id_pacient for p in pacients_prot])
        pac_obj = next(p for p in pacients_prot if p.id_pacient == pid_sel)
        kpis_actuals = calcular_kpis_pacient(estudi, pac_obj, protocol_obj)

        st.markdown(
            f"**Perfil assignat:** `{(pac_obj.perfil or 'equilibrat').upper()}`  \n"
            f"**Finestra D0:** `{pac_obj.d0_min}` → `{pac_obj.d0_max}`  \n"
            f"**Subestudi Tau:** `{'Sí (3 PETs)' if (pac_obj.accepta_tau and pac_obj.elegible_tau) else 'No (1 PET)'}`  \n"
            f"**Horari disponible:** `{pac_obj.hora_inicial} – {pac_obj.hora_final}`"
        )

        if st.button("⚖️ Comparar aquest pacient sota els 3 perfils (Treballador / Equilibrat / Jubilat)", use_container_width=True):
            comp_rows = []
            with st.spinner(f"Simulant els 3 perfils per a {pid_sel}..."):
                est_individual = Estudi(
                    llista_pacients=[copy.deepcopy(pac_obj)],
                    llista_consultoris=estudi.llista_consultoris,
                    llista_protocols=[protocol_obj],
                    llista_bloquejos=estudi.llista_bloquejos,
                    llista_cites=[],
                )
                for perf_test in ("treballador", "equilibrat", "jubilat"):
                    cites_sim = planificar_protocol(
                        est_individual, id_protocol, temps_limit_segons=25.0,
                        perfil_defecte=perf_test, mode="global",
                    )
                    if cites_sim:
                        est_individual.llista_cites = cites_sim
                        kp = calcular_kpis_pacient(est_individual, pac_obj, protocol_obj)
                        comp_rows.append({
                            "Perfil Simulat": perf_test.capitalize(),
                            "Dies a l'Hospital": kp["dies_presencials"],
                            "Espera Passadís (min)": kp["espera_min"],
                            "Canvis Edifici (A↔B)": kp["canvis_edifici"],
                            "Canvis de Sala/Box": kp["canvis_sala"],
                        })
            st.session_state["comparativa_perfils"] = (pid_sel, comp_rows)

    with col_sim:
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Dies Presencials", kpis_actuals["dies_presencials"])
        m2.metric("Espera Intradia Total", f"{kpis_actuals['espera_min']} min")
        m3.metric("Canvis d'Edifici A↔B", kpis_actuals["canvis_edifici"])
        m4.metric("Canvis de Consulta/Box", kpis_actuals["canvis_sala"])

        comp_guardada = st.session_state.get("comparativa_perfils")
        if comp_guardada and comp_guardada[0] == pid_sel and comp_guardada[1]:
            st.markdown(f"##### Efecte real dels pesos `SOFT` sobre `{pid_sel}`")
            st.dataframe(pd.DataFrame(comp_guardada[1]), use_container_width=True, hide_index=True)

        st.markdown(f"##### Full de Cites del Pacient (`{pid_sel}`)")
        df_cites_p = pd.DataFrame([
            {
                "Data": c.dia,
                "Horari": f"{c.hora_inici} – {c.hora_fi}",
                "Prova": c.id_prova,
                "Activitat": (protocol_obj.obtenir_prova(c.id_prova).nom_activitat if protocol_obj.obtenir_prova(c.id_prova) else ""),
                "Consultoris / Equips": c.id_consultori,
            }
            for c in kpis_actuals["llista_cites"]
        ])
        st.dataframe(df_cites_p, use_container_width=True, hide_index=True, height=320)


# ------------------------------------------------------------------------------
# PESTANYA 4: EL MOTOR MATEMÀTIC (HARD, FUNCIÓ OBJECTIU I SOFT CONSTRAINTS)
# ------------------------------------------------------------------------------
with tab4:
    st.subheader("Formulació CP-SAT: Restriccions Dures, Funció Objectiu i Criteris SOFT")

    # 1. Auditoria en viu de les Hard Constraints
    st.markdown("### 1. Restriccions Dures (`HARD Constraints` — Compliment Obligatori)")
    st.caption("Verificació matemàtica en temps real executada sobre totes les cites carregades actualment a l'Estudi.")

    hc1, hc2 = st.columns(2)
    for idx, clau_aud in enumerate(("finestres", "precedencies", "recursos", "seguretat")):
        item = auditoria[clau_aud]
        ok = item["infraccions"] == 0
        badge = f'<span class="badge-ok">✓ 0 infraccions ({item["comprovacions"]} checks)</span>' if ok else f'<span class="badge-err">✗ {item["infraccions"]} infraccions</span>'
        target_col = hc1 if idx % 2 == 0 else hc2
        target_col.markdown(
            f"""
            <div class="card-regla {'error' if not ok else ''}">
                <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:6px;">
                    <strong>{item['titol']}</strong>
                    {badge}
                </div>
                <div style="font-size:0.88rem; color:#475569;">{item['detall']}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )

    with st.expander("Veure formulació algebraica exacta de les restriccions HARD (discretització en slots de 5 min)"):
        st.latex(r"""
        \begin{aligned}
        &\text{Discretització temporal:} && \text{inici}_{p,f,a} = 5 \cdot s_{p,f,a}, \quad \text{fi}_{p,f,a} = \text{inici}_{p,f,a} + \text{durada}_{f,a} \\
        &\text{Finestra basal i fases:} && d_{0,p} = \text{dia}_{p,\text{B},\text{A09}} \in [d_{0,\min,p},\; d_{0,\max,p}], \quad \text{dia}_{p,f,a} \in [d_{0,p} + \text{min}_f,\; d_{0,p} + \text{max}_f] \\
        &\text{Informes clínics (R09):} && \text{dia}_{p,b} \ge \text{dia}_{p,a} + k_a, \quad (\text{dia}_{p,b} = \text{dia}_{p,a} + k_a) \implies \text{inici}_{p,b} \ge 480 \text{ (08:00h)} \\
        &\text{Capacitat + neteja (R07):} && \text{NoOverlap}\Big(\big\{ [s_{p,f,a},\; s_{p,f,a} + \lceil(\text{durada}_{f,a} + 10)/5\rceil] \big\}_{(r, d)}\Big) \\
        &\text{Trasllats i fatiga (R08, R12):} && \Delta t_{a \to b} \ge \begin{cases} \max(15, \text{descans}_a) & \text{si descans}_a > 0 \\ 15 \text{ min} & \text{si Edifici}_a \neq \text{Edifici}_b \\ 5 \text{ min} & \text{altrament} \end{cases}, \quad \sum_{(f,a) \in \text{dia } d} \text{durada}_{f,a} \le \text{temps\_max}_p
        \end{aligned}
        """)

    st.divider()

    # 2. Funció Objectiu Multi-Criteri
    st.markdown("### 2. Definició de la Funció Objectiu Multi-Criteri")
    st.markdown(
        "El model minimitza una suma ponderada que combina **l'escala física de normalització ($E_k$)** —per fer comparables "
        "dies sencers amb minuts d'espera—, **el vector de pesos del perfil de cada pacient ($w_{p,k} \\in [0, 10]$)** i, "
        "quan s'afegeixen pacients en viu, **la penalització d'estabilitat d'agenda ($\\lambda_{\\text{stab}}$)**:"
    )
    st.latex(r"""
    \min \; Z \;=\; \sum_{p \in P} \sum_{k \in \mathcal{C}_{\text{soft}}} \Big( E_k \cdot w_{p,k} \cdot \Phi_{p,k}(x) \Big)
    \;+\; \lambda_{\text{stab}} \sum_{c \in C_{\text{confirmades}}} \Big( 1000 \cdot \mathbb{I}[\text{dia}_c \neq \text{dia}_c^{\text{ref}}] + 250 \cdot \mathbb{I}[\text{slot}_c \neq \text{slot}_c^{\text{ref}}] \Big)
    """)

    st.divider()

    # 3. Soft Constraints i Matriu de Perfils
    st.markdown("### 3. Criteris `SOFT` ($\\Phi_{p,k}$) i Parametrització per Perfil")
    descripcions_soft = {
        "dies": ("Dies presencials a l'hospital", "Nombre total de dies amb ≥1 prova assignada (agrupa visites)."),
        "d0": ("Desviació del D0 preferit", "|dia(B-A09) - d0_preferit| dins la finestra basal del pacient."),
        "edifici": ("Canvis d'edifici intradia (A↔B)", "Dies en què el pacient ha de creuar entre l'Edifici A i l'Edifici B."),
        "espera": ("Temps mort d'espera intradia (min)", "(Última sortida - Primera entrada) - Temps realment actiu en proves."),
        "sala": ("Canvis de consulta / box (fidelitat)", "Canvis d'espai entre visites del mateix grup (CONS, BOX, SALA_NPS, CADIRA)."),
        "respir": ("Dèficit de respir post-prova llarga", "Minuts que falten per arribar a 30 min de pausa rere una prova ≥ 75 min."),
        "span_fase": ("Amplitud temporal de fase (dies)", "Dies transcorreguts des de la 1a prova de la fase fins a la visita A10."),
    }

    c_mat, c_bar = st.columns([1.35, 1])
    with c_mat:
        files_soft = []
        for clau, (nom_curt, explicacio) in descripcions_soft.items():
            files_soft.append({
                "Codi": clau,
                "Criteri SOFT": nom_curt,
                "Escala Base (E_k)": ESCALES_BASE.get(clau, 0),
                "Treballador": PERFILS_PACIENT["treballador"].get(clau, 0),
                "Equilibrat": PERFILS_PACIENT["equilibrat"].get(clau, 0),
                "Jubilat": PERFILS_PACIENT["jubilat"].get(clau, 0),
                "Impacte Clínic": explicacio,
            })
        st.dataframe(pd.DataFrame(files_soft), use_container_width=True, hide_index=True)

    with c_bar:
        fig_pesos = go.Figure()
        criteris_labels = [ descripcions_soft[k][0] for k in descripcions_soft ]
        colors_perf = {"treballador": "#2563eb", "equilibrat": "#64748b", "jubilat": "#059669"}
        for perf_nom, col_hex in colors_perf.items():
            fig_pesos.add_trace(
                go.Bar(
                    y=criteris_labels,
                    x=[PERFILS_PACIENT[perf_nom].get(k, 0) for k in descripcions_soft],
                    name=perf_nom.capitalize(),
                    orientation="h",
                    marker_color=col_hex,
                )
            )
        fig_pesos.update_layout(
            barmode="group",
            title="Comparativa de Pesos (0..10) segons Perfil",
            height=330,
            margin=dict(l=10, r=10, t=40, b=20),
            plot_bgcolor="#ffffff",
            paper_bgcolor="#ffffff",
            xaxis=dict(range=[0, 10.5], gridcolor="#f1f5f9"),
            legend=dict(orientation="h", y=1.12),
        )
        st.plotly_chart(fig_pesos, use_container_width=True)