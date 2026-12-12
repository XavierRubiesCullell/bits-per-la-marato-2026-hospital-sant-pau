from __future__ import annotations
import json
import sys
from pathlib import Path
from typing import Dict, Any, List

from src.scheduler import planificar_assaig, PERFILS_PACIENT
from src.utils import resol_ruta


def mostrar_resultat(titol: str, res: Dict[str, Any], mostrar_cites: bool = False, exportar_json: str | None = None) -> None:
    """Imprimeix de forma neta l'estat, KPIs, avisos/conflictes i (opcionalment) l'agenda i exportació JSON."""
    print("\n" + "=" * 96)
    print(f"ESCENARI: {titol}")
    print("=" * 96)
    print(f"Estat final del solver: {res['estat']}")

    if res.get("kpis"):
        print("\nKPIs globals:")
        for k, v in res["kpis"].items():
            print(f"  - {k}: {v}")

    if res.get("conflictes_r11"):
        print("\n⚠️  CONFLICTES DE CAPACITAT (R11):")
        for msg in res["conflictes_r11"]:
            print(f"  * {msg}")

    if res.get("avisos_timeout"):
        print("\n⏱️  AVISOS DE TEMPS:")
        for msg in res["avisos_timeout"]:
            print(f"  * {msg}")

    if res.get("cites") and mostrar_cites:
        p_ant = None
        dia_ant = None
        for c in res["cites"]:
            if c["pacient_id"] != p_ant:
                p_ant = c["pacient_id"]
                dia_ant = None
                dies_p = len({x["dia"] for x in res["cites"] if x["pacient_id"] == p_ant})
                print(f"\n{'-' * 96}\nPACIENT {p_ant} ({dies_p} dies presencials)\n{'-' * 96}")
            if c["dia"] != dia_ant:
                if dia_ant is not None:
                    print("  " + "." * 90)
                dia_ant = c["dia"]
            print(
                f"  {c['dia']} | {c['hora_inici']}-{c['hora_fi']} ({c['durada_min']:3d}m) | "
                f"{c['id_prova']:7s} ({c['nom_activitat'][:26]:26s}) | Rec: {c['recursos']}"
            )

    if exportar_json and res.get("cites"):
        ruta_sortida = Path(resol_ruta(exportar_json))
        ruta_sortida.parent.mkdir(parents=True, exist_ok=True)
        with open(ruta_sortida, "w", encoding="utf-8") as f:
            json.dump(res, f, indent=2, ensure_ascii=False)
        print(f"\n💾 Resultat exportat correctament a: {ruta_sortida}")


# =============================================================================
# CATÀLEG D'ESCENARIS D'EXECUCIÓ
# =============================================================================

def escenari_1_comparativa_perfils_p001() -> None:
    """1. Compara el mateix pacient (P001) amb perfil 'treballador' vs 'jubilat'."""
    for perfil in ("treballador", "jubilat"):
        res = planificar_assaig(
            ids_pacients=["P001"],
            perfil_defecte=perfil,
            temps_limit_segons=25.0,
        )
        mostrar_resultat(
            f"P001 individual — Perfil {perfil.upper()}",
            res,
            mostrar_cites=True,
        )


def escenari_2_tots_equilibrat_rapid() -> None:
    """2. Planifica TOTS els pacients (P001..P010) amb perfil equilibrat (execució ràpida ~45s)."""
    res = planificar_assaig(
        ids_pacients=None,
        perfil_defecte="equilibrat",
        estrategia_ordre="facil_primer",
        temps_limit_segons=45.0,
    )
    mostrar_resultat(
        "Cohort completa (P001..P010) — Perfil EQUILIBRAT (45s)",
        res,
        mostrar_cites=False,
        exportar_json="data/processed/solucio_equilibrat.json",
    )


def escenari_3_tots_perfils_mixtos() -> None:
    """3. Cohort completa (P001..P010) combinant perfils individuals (treballador / jubilat / equilibrat)."""
    perfils_cohort: Dict[str, str] = {
        "P001": "treballador",
        "P002": "jubilat",
        "P003": "treballador",
        "P004": "jubilat",
        "P005": "equilibrat",
        "P006": "treballador",
        "P007": "jubilat",
        "P008": "equilibrat",
        "P009": "jubilat",
        "P010": "treballador",
    }
    res = planificar_assaig(
        ids_pacients=None,
        perfil_defecte="equilibrat",
        perfils_per_pacient=perfils_cohort,
        estrategia_ordre="facil_primer",
        temps_limit_segons=60.0,
    )
    mostrar_resultat(
        "Cohort completa (P001..P010) — Perfils personalitzats per pacient",
        res,
        mostrar_cites=False,
        exportar_json="data/processed/solucio_perfils_mixtos.json",
    )


def escenari_4_comparar_ordres_insercio() -> None:
    """4. Compara l'impacte de l'ordre d'inserció ('facil_primer' vs 'dificil_primer') sobre tota la cohort."""
    for ordre in ("facil_primer", "dificil_primer"):
        res = planificar_assaig(
            ids_pacients=None,
            perfil_defecte="equilibrat",
            estrategia_ordre=ordre,
            temps_limit_segons=45.0,
        )
        mostrar_resultat(
            f"Comparativa d'ordenació — Ordre: {ordre.upper()}",
            res,
            mostrar_cites=False,
        )


def escenari_5_pesos_personalitzats() -> None:
    """5. Execució amb pesos SOFT personalitzats a mida (ex: màxima fidelitat D0 i zero canvis d'edifici)."""
    pesos_a_mida = {
        "dies": 8,
        "d0": 10,         # Clavar D0 preferit per sobre de tot
        "edifici": 10,    # Prohibir gairebé canvis d'edifici A <-> B el mateix dia
        "espera": 6,
        "sala": 7,
        "respir": 5,
        "span_fase": 6,
    }
    res = planificar_assaig(
        ids_pacients=["P001", "P002", "P003"],
        pesos_custom=pesos_a_mida,
        estrategia_ordre="facil_primer",
        temps_limit_segons=35.0,
    )
    mostrar_resultat(
        "Subgrup (P001..P003) — Pesos SOFT personalitzats (D0=10, Edifici=10)",
        res,
        mostrar_cites=True,
    )


def escenari_6_optimitzacio_profunda_5min() -> None:
    """6. Optimització global màxima (5 minuts = 300s) per obtenir el millor score possible de l'assaig."""
    res = planificar_assaig(
        ids_pacients=None,
        perfil_defecte="equilibrat",
        estrategia_ordre="facil_primer",
        temps_limit_segons=300.0,
    )
    mostrar_resultat(
        "Optimització profunda (300s) — Cohort completa P001..P010",
        res,
        mostrar_cites=True,
        exportar_json="data/processed/solucio_optima_300s.json",
    )


ESCENARIS = {
    "1": ("Comparativa P001: Treballador vs Jubilat (amb cites detallades)", escenari_1_comparativa_perfils_p001),
    "2": ("Tots els pacients (P001..P010) — Equilibrat ràpid (~45s + JSON)", escenari_2_tots_equilibrat_rapid),
    "3": ("Tots els pacients (P001..P010) — Perfils mixtos per pacient (~60s + JSON)", escenari_3_tots_perfils_mixtos),
    "4": ("Comparativa d'ordenació: facil_primer vs dificil_primer", escenari_4_comparar_ordres_insercio),
    "5": ("Pesos SOFT personalitzats a mida (P001..P003)", escenari_5_pesos_personalitzats),
    "6": ("Optimització profunda de 5 minuts (300s + cites + JSON)", escenari_6_optimitzacio_profunda_5min),
}


def main() -> None:
    # Permet passar el número d'escenari directe pel terminal: uv run python executar_proves.py 2
    if len(sys.argv) > 1:
        opcio = sys.argv[1].strip()
    else:
        print("=" * 96)
        print("LLANÇADOR D'ESCENARIS — PLANIFICADOR D'ASSAIG CLÍNIC (NEURO-RUTA-02)")
        print("=" * 96)
        for clau, (desc, _) in ESCENARIS.items():
            print(f"  [{clau}] {desc}")
        print("  [0] Sortir")
        opcio = input("\nTria l'escenari que vols executar (1-6): ").strip()

    if opcio == "0":
        print("Sortint.")
        return

    if opcio not in ESCENARIS:
        print(f"Opció '{opcio}' no vàlida. Tria un número de l'1 al 6.")
        return

    _, funcio_escenari = ESCENARIS[opcio]
    funcio_escenari()


if __name__ == "__main__":
    main()