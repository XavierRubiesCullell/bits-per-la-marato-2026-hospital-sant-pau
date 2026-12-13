from __future__ import annotations
import calendar
import html
import json
from collections import defaultdict
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D

from src.config import PLANIFICACIO

if TYPE_CHECKING:
    from src.models import Estudi

PALETA_PACIENTS = [
    "#2563eb", "#059669", "#d97706", "#7c3aed", "#db2777",
    "#0891b2", "#4f46e5", "#65a30d", "#ea580c", "#0d9488",
    "#e11d48", "#9333ea", "#0284c7", "#16a34a", "#ca8a04",
]


def generar_html_calendari(
    estudi: "Estudi",
    ruta_sortida: str,
    id_protocol: Optional[str] = None,
    resultat_insercio: Optional[Dict[str, Any]] = None,
) -> str:
    """Genera un fitxer HTML interactiu amb la vista mensual de l'estudi."""
    if id_protocol is None and estudi.llista_protocols:
        id_protocol = estudi.llista_protocols[0].id_protocol

    pacients = [
        p for p in estudi.llista_pacients
        if id_protocol is None or p.id_protocol == id_protocol
    ]
    ids_pacients = {p.id_pacient for p in pacients}
    cites = [c for c in estudi.llista_cites if c.id_pacient in ids_pacients]

    colors_pacient = {
        p.id_pacient: PALETA_PACIENTS[i % len(PALETA_PACIENTS)]
        for i, p in enumerate(sorted(pacients, key=lambda x: x.id_pacient))
    }

    edifici_recurs = {c.id_consultori: c.edifici for c in estudi.llista_consultoris}

    # Identifiquem cites noves o mogudes si venim d'afegir_pacient_al_protocol
    ids_cites_noves: Set[str] = set()
    cites_mogudes_map: Dict[tuple, str] = {}
    if resultat_insercio:
        for c_nova in resultat_insercio.get("cites_noves_pacient", []):
            ids_cites_noves.add(c_nova.id_cita)
        for m in resultat_insercio.get("cites_mogudes", []):
            cites_mogudes_map[(m["id_pacient"], m["id_prova"])] = m["anterior"]

    # Indexem cites per dia
    cites_per_dia: Dict[str, List[Any]] = defaultdict(list)
    recursos_usats: Set[str] = set()
    for c in sorted(cites, key=lambda x: (x.dia, x.hora_inici, x.id_pacient)):
        cites_per_dia[c.dia].append(c)
        for r in c.id_consultori.split(";"):
            if r.strip():
                recursos_usats.add(r.strip())

    # Indexem bloquejos (base sobre la qual treballa el solver)
    tancaments_generals: Set[str] = set()
    bloquejos_dia: Dict[str, List[str]] = defaultdict(list)
    for b in estudi.llista_bloquejos:
        if b.entitat == "Consultori" and b.id is None:
            tancaments_generals.add(b.dia)
        else:
            franja = f" ({b.hora_inici}-{b.hora_fi})" if b.hora_inici and b.hora_fi else " (tot el dia)"
            bloquejos_dia[b.dia].append(f"{b.entitat} {b.id}{franja}")

    # Finestres D0 de cada pacient
    finestres_d0_dia: Dict[str, List[str]] = defaultdict(list)
    for p in pacients:
        finestres_d0_dia[p.d0_min].append(f"Inici finestra D0 {p.id_pacient}")
        finestres_d0_dia[p.d0_max].append(f"Fi finestra D0 {p.id_pacient}")

    # Determinem el rang de mesos a dibuixar
    totes_dates = [c.dia for c in cites] + [p.d0_min for p in pacients] + [p.d0_max for p in pacients]
    if not totes_dates:
        totes_dates = ["2027-01-01"]
    dt_min = datetime.strptime(min(totes_dates), "%Y-%m-%d")
    dt_max = datetime.strptime(max(totes_dates), "%Y-%m-%d")

    mesos: List[tuple[int, int]] = []
    any_act, mes_act = dt_min.year, dt_min.month
    while (any_act, mes_act) <= (dt_max.year, dt_max.month):
        mesos.append((any_act, mes_act))
        mes_act += 1
        if mes_act > 12:
            mes_act = 1
            any_act += 1

    noms_mesos = [
        "", "Gener", "Febrer", "Març", "Abril", "Maig", "Juny",
        "Juliol", "Agost", "Setembre", "Octubre", "Novembre", "Desembre",
    ]

    # Construïm el HTML de cada mes
    blocs_mesos_html: List[str] = []
    for any_m, mes_m in mesos:
        setmanes = calendar.monthcalendar(any_m, mes_m)
        files_html: List[str] = []

        for setmana in setmanes:
            celles: List[str] = []
            for idx_dia, num_dia in enumerate(setmana):
                if num_dia == 0:
                    celles.append('<td class="fora-mes"></td>')
                    continue

                dia_str = f"{any_m:04d}-{mes_m:02d}-{num_dia:02d}"
                es_cap_setmana = idx_dia >= 5
                es_tancat = dia_str in tancaments_generals
                blocs_avui = bloquejos_dia.get(dia_str, [])
                d0_avui = finestres_d0_dia.get(dia_str, [])
                cites_avui = cites_per_dia.get(dia_str, [])

                classes = ["dia"]
                if es_cap_setmana:
                    classes.append("cap-setmana")
                if es_tancat:
                    classes.append("tancat")

                badges_base: List[str] = []
                if es_tancat:
                    badges_base.append('<span class="badge-base tancat-lbl">TANCAT</span>')
                for bl in blocs_avui:
                    badges_base.append(f'<span class="badge-base bloc-lbl" title="{html.escape(bl)}">Blq: {html.escape(bl)}</span>')
                for d0_lbl in d0_avui:
                    badges_base.append(f'<span class="badge-base d0-lbl">{html.escape(d0_lbl)}</span>')

                cites_html: List[str] = []
                for c in cites_avui:
                    color = colors_pacient.get(c.id_pacient, "#334155")
                    edifs = sorted({edifici_recurs.get(r.strip(), "") for r in c.id_consultori.split(";")} - {""})
                    edif_str = f"Ed.{''.join(edifs)}" if edifs else ""
                    es_nova = c.id_cita in ids_cites_noves
                    anterior = cites_mogudes_map.get((c.id_pacient, c.id_prova))
                    es_d0 = c.id_prova == PLANIFICACIO.activitat_d0

                    tag_extra = ""
                    if es_nova:
                        tag_extra = '<span class="tag-nou">NOU</span>'
                    elif anterior:
                        tag_extra = f'<span class="tag-mogut" title="Abans: {html.escape(anterior)}">MOGUT</span>'
                    elif es_d0:
                        tag_extra = '<span class="tag-d0">D0</span>'

                    tooltip = (
                        f"{c.id_pacient} | Prova: {c.id_prova} | {c.hora_inici}-{c.hora_fi} | "
                        f"Recurs: {c.id_consultori} ({edif_str})"
                        + (f" | Mogut des de: {anterior}" if anterior else "")
                    )
                    recs_attr = html.escape(c.id_consultori)
                    cites_html.append(
                        f'<div class="cita" data-pacient="{html.escape(c.id_pacient)}" '
                        f'data-recursos="{recs_attr}" title="{html.escape(tooltip)}" '
                        f'style="border-left: 4px solid {color}; background: {color}14;">'
                        f'<span class="cita-top"><strong style="color:{color}">{html.escape(c.id_pacient)}</strong> '
                        f'<span class="hora">{c.hora_inici}</span> {tag_extra}</span>'
                        f'<span class="cita-sub">{html.escape(c.id_prova)} · {html.escape(c.id_consultori)}</span>'
                        f'</div>'
                    )

                celles.append(
                    f'<td class="{" ".join(classes)}">'
                    f'<div class="num-dia">{num_dia}</div>'
                    f'<div class="base-info">{"".join(badges_base)}</div>'
                    f'<div class="llista-cites">{"".join(cites_html)}</div>'
                    f'</td>'
                )
            files_html.append(f"<tr>{''.join(celles)}</tr>")

        blocs_mesos_html.append(
            f'<section class="mes-card" id="mes-{any_m}-{mes_m:02d}">'
            f'<h2>{noms_mesos[mes_m]} {any_m}</h2>'
            f'<table><thead><tr>'
            f'<th>Dilluns</th><th>Dimarts</th><th>Dimecres</th><th>Dijous</th>'
            f'<th>Divendres</th><th>Dissabte</th><th>Diumenge</th>'
            f'</tr></thead><tbody>{"".join(files_html)}</tbody></table>'
            f'</section>'
        )

    # Llegenda de pacients (amb finestra D0 i perfil)
    llegenda_items: List[str] = []
    for p in sorted(pacients, key=lambda x: x.id_pacient):
        color = colors_pacient[p.id_pacient]
        tau_lbl = " · Tau" if (p.accepta_tau and p.elegible_tau) else ""
        perf_lbl = f" · {p.perfil}" if p.perfil else ""
        llegenda_items.append(
            f'<button class="pill-pacient" data-pacient="{html.escape(p.id_pacient)}" '
            f'onclick="togglePacient(\'{html.escape(p.id_pacient)}\')" '
            f'style="border-color:{color};">'
            f'<span class="dot" style="background:{color};"></span>'
            f'<strong>{html.escape(p.id_pacient)}</strong> '
            f'<span class="meta">D0:[{p.d0_min[5:]}..{p.d0_max[5:]}]{tau_lbl}{perf_lbl}</span>'
            f'</button>'
        )

    opcions_recursos = "".join(
        f'<option value="{html.escape(r)}">{html.escape(r)}</option>'
        for r in sorted(recursos_usats)
    )
    links_mesos = "".join(
        f'<a href="#mes-{y}-{m:02d}">{noms_mesos[m][:3]} {y}</a>'
        for y, m in mesos
    )

    total_dies = len({c.dia for c in cites})
    html_final = f"""<!DOCTYPE html>
<html lang="ca">
<head>
<meta charset="utf-8">
<title>Calendari Assaig {html.escape(id_protocol or "")}</title>
<style>
  * {{ box-sizing: border-box; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }}
  body {{ margin: 0; background: #f8fafc; color: #0f172a; }}
  header {{ position: sticky; top: 0; z-index: 20; background: #ffffff; border-bottom: 1px solid #e2e8f0; padding: 14px 24px; box-shadow: 0 1px 3px rgba(0,0,0,.05); }}
  .top-bar {{ display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; }}
  h1 {{ margin: 0; font-size: 18px; }}
  .kpis {{ font-size: 13px; color: #475569; }}
  .controls {{ display: flex; flex-wrap: wrap; align-items: center; gap: 10px; margin-top: 10px; }}
  select, button.reset {{ padding: 5px 10px; border: 1px solid #cbd5e1; border-radius: 6px; background: #fff; font-size: 13px; cursor: pointer; }}
  .nav-mesos a {{ text-decoration: none; font-size: 12px; padding: 4px 8px; border-radius: 5px; background: #f1f5f9; color: #334155; margin-right: 4px; }}
  .nav-mesos a:hover {{ background: #e2e8f0; }}
  .llegenda {{ display: flex; flex-wrap: wrap; gap: 6px; margin-top: 10px; }}
  .pill-pacient {{ display: inline-flex; align-items: center; gap: 6px; padding: 4px 9px; border-radius: 999px; border: 1.5px solid; background: #fff; font-size: 12px; cursor: pointer; }}
  .pill-pacient.inactiu {{ opacity: 0.35; }}
  .dot {{ width: 9px; height: 9px; border-radius: 50%; display: inline-block; }}
  .meta {{ color: #64748b; font-size: 11px; }}
  main {{ padding: 20px 24px; max-width: 1600px; margin: 0 auto; }}
  .mes-card {{ background: #fff; border: 1px solid #e2e8f0; border-radius: 10px; padding: 16px; margin-bottom: 28px; box-shadow: 0 1px 2px rgba(0,0,0,.03); }}
  .mes-card h2 {{ margin: 0 0 12px 0; font-size: 16px; color: #1e293b; }}
  table {{ width: 100%; border-collapse: collapse; table-layout: fixed; }}
  th {{ background: #f1f5f9; color: #475569; font-size: 12px; font-weight: 600; padding: 8px; border: 1px solid #e2e8f0; text-align: left; }}
  td {{ border: 1px solid #e2e8f0; vertical-align: top; height: 125px; padding: 5px; background: #fff; }}
  td.fora-mes {{ background: #f8fafc; }}
  td.cap-setmana {{ background: #f8fafc; }}
  td.tancat {{ background: #fef2f2; }}
  .num-dia {{ font-size: 12px; font-weight: 700; color: #64748b; margin-bottom: 3px; }}
  .badge-base {{ display: block; font-size: 10px; padding: 1px 4px; border-radius: 3px; margin-bottom: 2px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
  .tancat-lbl {{ background: #fee2e2; color: #991b1b; font-weight: 600; }}
  .bloc-lbl {{ background: #ffedd5; color: #9a3412; }}
  .d0-lbl {{ background: #e0f2fe; color: #075985; }}
  .cita {{ padding: 3px 5px; border-radius: 4px; margin-bottom: 3px; font-size: 11px; line-height: 1.25; }}
  .cita.oculta {{ display: none; }}
  .cita-top {{ display: flex; align-items: center; justify-content: space-between; gap: 3px; }}
  .hora {{ color: #475569; font-size: 10px; }}
  .cita-sub {{ display: block; color: #334155; font-size: 10px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
  .tag-nou {{ background: #16a34a; color: #fff; font-size: 9px; font-weight: 700; padding: 0 4px; border-radius: 3px; }}
  .tag-mogut {{ background: #f59e0b; color: #fff; font-size: 9px; font-weight: 700; padding: 0 4px; border-radius: 3px; }}
  .tag-d0 {{ background: #0284c7; color: #fff; font-size: 9px; font-weight: 700; padding: 0 3px; border-radius: 3px; }}
</style>
</head>
<body>
<header>
  <div class="top-bar">
    <div>
      <h1>Planificació Clínica · {html.escape(id_protocol or "Estudi")}</h1>
      <div class="kpis">{len(pacients)} pacients · {len(cites)} cites totals · {total_dies} dies amb activitat · Ombrejat gris/vermell = dies no hàbils o bloquejats</div>
    </div>
    <div class="nav-mesos">{links_mesos}</div>
  </div>
  <div class="controls">
    <label for="filtre-recurs" style="font-size:13px;">Recurs / Sala:</label>
    <select id="filtre-recurs" onchange="aplicarFiltres()">
      <option value="">Tots els recursos</option>
      {opcions_recursos}
    </select>
    <button class="reset" onclick="resetFiltres()">Mostra tots els pacients</button>
  </div>
  <div class="llegenda">{"".join(llegenda_items)}</div>
</header>
<main>{"".join(blocs_mesos_html)}</main>
<script>
  const pacientsActius = new Set({json.dumps(sorted(ids_pacients))});
  function togglePacient(id) {{
    if (pacientsActius.has(id)) pacientsActius.delete(id);
    else pacientsActius.add(id);
    document.querySelectorAll('.pill-pacient').forEach(btn => {{
      btn.classList.toggle('inactiu', !pacientsActius.has(btn.dataset.pacient));
    }});
    aplicarFiltres();
  }}
  function resetFiltres() {{
    document.querySelectorAll('.pill-pacient').forEach(btn => {{
      pacientsActius.add(btn.dataset.pacient);
      btn.classList.remove('inactiu');
    }});
    document.getElementById('filtre-recurs').value = '';
    aplicarFiltres();
  }}
  function aplicarFiltres() {{
    const rec = document.getElementById('filtre-recurs').value;
    document.querySelectorAll('.cita').forEach(el => {{
      const okPac = pacientsActius.has(el.dataset.pacient);
      const okRec = !rec || el.dataset.recursos.split(';').includes(rec);
      el.classList.toggle('oculta', !(okPac && okRec));
    }});
  }}
</script>
</body>
</html>"""

    with open(ruta_sortida, "w", encoding="utf-8") as f:
        f.write(html_final)
    return ruta_sortida


def generar_grafic_timeline(
    estudi: "Estudi",
    ruta_sortida: str = "timeline_estudi.png",
    id_protocol: Optional[str] = None,
    resultat_insercio: Optional[Dict[str, Any]] = None,
    mostrar_finestra_d0: bool = True,
) -> str:
    """Genera un gràfic horitzontal (estil swimlane) amb la disponibilitat base
    de cada pacient i els dies assignats pel planificador al llarg de tot l'assaig.
    """
    if id_protocol is None and estudi.llista_protocols:
        id_protocol = estudi.llista_protocols[0].id_protocol

    protocol = next(
        (p for p in estudi.llista_protocols if p.id_protocol == id_protocol),
        estudi.llista_protocols[0] if estudi.llista_protocols else None,
    )
    if protocol is None:
        raise ValueError("No s'ha trobat cap protocol a l'estudi.")

    pacients = sorted(
        [p for p in estudi.llista_pacients if p.id_protocol == protocol.id_protocol],
        key=lambda x: x.id_pacient,
    )
    if not pacients:
        raise ValueError(f"No hi ha pacients assignats al protocol {protocol.id_protocol}.")

    ids_pacients = {p.id_pacient for p in pacients}
    cites = [c for c in estudi.llista_cites if c.id_pacient in ids_pacients]

    offset_min = min((f.dia_min for f in protocol.llista_fase), default=-28)
    offset_max = max((f.dia_max for f in protocol.llista_fase), default=175)

    tancaments_generals: Set[str] = set()
    blocs_pacient: Dict[str, Set[str]] = defaultdict(set)
    for b in estudi.llista_bloquejos:
        if b.entitat == "Consultori" and b.id is None:
            tancaments_generals.add(b.dia)
        elif b.entitat == "Pacient" and b.id is not None and b.hora_inici is None:
            blocs_pacient[b.id].add(b.dia)
    for p in pacients:
        for b in p.restriccions_calendari:
            if b.hora_inici is None:
                blocs_pacient[p.id_pacient].add(b.dia)

    cites_per_pacient_dia: Dict[str, Dict[str, List[Any]]] = defaultdict(lambda: defaultdict(list))
    for c in cites:
        cites_per_pacient_dia[c.id_pacient][c.dia].append(c)

    id_nou_pacient: Optional[str] = None
    dies_moguts_pacient: Dict[str, Set[str]] = defaultdict(set)
    if resultat_insercio:
        noves = resultat_insercio.get("cites_noves_pacient", [])
        if noves:
            id_nou_pacient = noves[0].id_pacient
        for m in resultat_insercio.get("cites_mogudes", []):
            dies_moguts_pacient[m["id_pacient"]].add(m["nova"].split(" ")[0])

    n_pac = len(pacients)
    fig, ax = plt.subplots(figsize=(15, max(5.5, n_pac * 0.65 + 1.8)), dpi=150)

    for idx, p in enumerate(pacients):
        y = n_pac - 1 - idx
        p_id = p.id_pacient

        d0_min_dt = datetime.strptime(p.d0_min, "%Y-%m-%d")
        d0_max_dt = datetime.strptime(p.d0_max, "%Y-%m-%d")
        inici_horitzo = d0_min_dt + timedelta(days=offset_min)
        fi_horitzo = d0_max_dt + timedelta(days=offset_max)

        ax.plot(
            [inici_horitzo, fi_horitzo], [y, y],
            color="#e2e8f0", linewidth=8, solid_capstyle="butt", zorder=1,
        )

        if mostrar_finestra_d0:
            ax.plot(
                [d0_min_dt, d0_max_dt], [y, y],
                color="#bae6fd", linewidth=8, solid_capstyle="butt", zorder=2,
            )

        dies_disp: List[datetime] = []
        dies_bloq: List[datetime] = []
        n_dies = (fi_horitzo - inici_horitzo).days + 1
        for d_off in range(n_dies):
            dt = inici_horitzo + timedelta(days=d_off)
            dia_s = dt.strftime("%Y-%m-%d")
            if dia_s in tancaments_generals:
                continue
            if not p.dies_setmana_disponibles[dt.weekday()]:
                continue
            if dia_s in blocs_pacient[p_id]:
                dies_bloq.append(dt)
            else:
                dies_disp.append(dt)

        if dies_disp:
            ax.scatter(dies_disp, [y] * len(dies_disp), color="#60a5fa", s=18, alpha=0.65, zorder=3)
        if dies_bloq:
            ax.scatter(dies_bloq, [y] * len(dies_bloq), color="#94a3b8", marker="x", s=22, linewidths=1.1, zorder=3)

        dies_normals: List[datetime] = []
        dies_critics: List[datetime] = []
        dies_moguts: List[datetime] = []

        for dia_s, llista_c in cites_per_pacient_dia[p_id].items():
            dt = datetime.strptime(dia_s, "%Y-%m-%d")
            te_critic = any(
                any(r in c.id_consultori for r in ("PET01", "RM01"))
                for c in llista_c
            )
            if dia_s in dies_moguts_pacient[p_id]:
                dies_moguts.append(dt)
            elif te_critic:
                dies_critics.append(dt)
            else:
                dies_normals.append(dt)

        es_nou = p_id == id_nou_pacient
        if dies_normals:
            ax.scatter(
                dies_normals, [y] * len(dies_normals),
                color="#16a34a" if es_nou else "#1d4ed8", marker="D", s=36, zorder=4,
            )
        if dies_critics:
            ax.scatter(
                dies_critics, [y] * len(dies_critics),
                color="#15803d" if es_nou else "#dc2626",
                edgecolors="#fef08a" if es_nou else "none",
                linewidths=1.2 if es_nou else 0, marker="D", s=44, zorder=5,
            )
        if dies_moguts:
            ax.scatter(
                dies_moguts, [y] * len(dies_moguts),
                color="#f59e0b", edgecolors="#7c2d12", linewidths=1.0, marker="D", s=48, zorder=6,
            )

    ax.set_yticks([n_pac - 1 - i for i in range(n_pac)])
    etiquetes_y = [
        f"{p.id_pacient} {'(NOU)' if p.id_pacient == id_nou_pacient else ''}".strip()
        for p in pacients
    ]
    ax.set_yticklabels(etiquetes_y, fontsize=10, fontweight="medium")
    ax.set_ylabel("Pacient", fontsize=11, fontweight="bold")

    ax.xaxis.set_major_locator(mdates.MonthLocator())
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %Y"))
    ax.grid(axis="x", linestyle="--", alpha=0.5, color="#cbd5e1")
    ax.set_ylim(-0.7, n_pac - 0.3)

    total_dies = sum(len(d) for d in cites_per_pacient_dia.values())
    ax.set_title(
        f"Planificació sobre disponibilitat base · {protocol.id_protocol} "
        f"({n_pac} pacients · {len(cites)} cites · {total_dies} dies presencials)",
        fontsize=12.5, fontweight="bold", pad=14,
    )

    elements_llegenda = [
        Line2D([0], [0], color="#e2e8f0", lw=6, label="Horitzó protocol (S..W24)"),
        Line2D([0], [0], color="#bae6fd", lw=6, label="Finestra D0"),
        Line2D([0], [0], marker="o", color="w", markerfacecolor="#60a5fa", markersize=6, label="Dia disponible base"),
        Line2D([0], [0], marker="x", color="#94a3b8", linestyle="None", markersize=6, label="Bloqueig pacient"),
        Line2D([0], [0], marker="D", color="w", markerfacecolor="#1d4ed8", markersize=7, label="Dia visita assignat"),
        Line2D([0], [0], marker="D", color="w", markerfacecolor="#dc2626", markersize=7, label="Dia amb PET01 / RM01"),
    ]
    if id_nou_pacient:
        elements_llegenda.append(
            Line2D([0], [0], marker="D", color="w", markerfacecolor="#16a34a", markersize=7, label=f"Nou pacient ({id_nou_pacient})")
        )
    if any(dies_moguts_pacient.values()):
        elements_llegenda.append(
            Line2D([0], [0], marker="D", color="w", markerfacecolor="#f59e0b", markeredgecolor="#7c2d12", markersize=7, label="Cita reajustada")
        )

    ax.legend(
        handles=elements_llegenda, loc="upper center", bbox_to_anchor=(0.5, -0.08),
        ncol=4, frameon=False, fontsize=9,
    )

    plt.tight_layout()
    fig.savefig(ruta_sortida, bbox_inches="tight")
    plt.close(fig)
    return ruta_sortida