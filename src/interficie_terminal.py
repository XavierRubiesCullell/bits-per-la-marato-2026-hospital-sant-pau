from __future__ import annotations

import argparse
import json
import logging
from collections import defaultdict
from typing import Any, Dict, List

from src.config import PERFILS_PACIENT
from src.models import Cita, Estudi
from src.planificacio_calendari_protocol import planificar_protocol
from src.utils import resol_ruta


def _imprimir_resultats(cites: List[Cita], nomes_resum: bool) -> None:
    perfils_pacients: Dict[str, Dict[str, Any]] = defaultdict(
        lambda: {"cites": [], "dies": set()}
    )
    for c in sorted(cites, key=lambda x: (x.id_pacient, x.dia, x.hora_inici)):
        perfils_pacients[c.id_pacient]["cites"].append(c)
        perfils_pacients[c.id_pacient]["dies"].add(c.dia)

    total_dies = sum(len(v["dies"]) for v in perfils_pacients.values())
    n_pac = len(perfils_pacients)
    print(
        f"\nKPIs globals:\n"
        f"  - pacients_planificats: {n_pac}\n"
        f"  - cites_totals: {len(cites)}\n"
        f"  - dies_presencials_totals: {total_dies}\n"
        f"  - mitjana_dies_per_pacient: {round(total_dies / max(1, n_pac), 2)}"
        "\n\nResum per pacient:"
    )
    for p_id, info in sorted(perfils_pacients.items()):
        dies = sorted(info["dies"])
        print(
            f"  {p_id}: {len(info['cites']):2d} cites | "
            f"{len(dies):2d} dies | {dies[0]} .. {dies[-1]}"
        )

    if nomes_resum:
        return

    for p_id, info in sorted(perfils_pacients.items()):
        print(
            f"\n{'=' * 96}\n"
            f"PACIENT {p_id} ({len(info['dies'])} dies presencials)\n"
            f"{'=' * 96}"
        )
        dia_ant = None
        for c in info["cites"]:
            if dia_ant and c.dia != dia_ant:
                print("-" * 96)
            dia_ant = c.dia
            print(
                f"{c.dia} | {c.hora_inici}-{c.hora_fi} | "
                f"{c.id_prova:7s} | {c.id_pacient} | {c.id_consultori}"
            )


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )
    parser = argparse.ArgumentParser(
        description="Motor d'optimització clínica CP-SAT (NEURO-RUTA-02)."
    )
    parser.add_argument("--estudi", default="data/processed/estudi.json")
    parser.add_argument("--protocol", default=None)
    parser.add_argument("-p", "--pacients", nargs="+", default=None)
    parser.add_argument(
        "--perfil",
        choices=list(PERFILS_PACIENT),
        default=None,
    )
    parser.add_argument("--perfils", nargs="+", default=[])
    parser.add_argument(
        "--ordre",
        choices=["facil_primer", "dificil_primer", "id"],
        default="facil_primer",
    )
    parser.add_argument(
        "--mode", choices=["sequential", "global"], default="sequential"
    )
    parser.add_argument("-t", "--temps", type=float, default=300.0)
    parser.add_argument("--resum", action="store_true")
    parser.add_argument("--exportar", default=None)
    parser.add_argument(
        "--html",
        default=None,
        help="Ruta per generar el calendari visual en HTML.",
    )
    parser.add_argument(
        "--grafic",
        default=None,
        help="Ruta de sortida per a la imatge del calendari (ex: calendari.png).",
    )
    args = parser.parse_args()

    mapa_perfils = dict(item.split(":", 1) for item in args.perfils)
    estudi = Estudi.carregar(resol_ruta(args.estudi))
    if not (
        id_protocol := args.protocol
        or (
            estudi.llista_protocols[0].id_protocol
            if estudi.llista_protocols
            else None
        )
    ):
        raise SystemExit("No hi ha cap protocol a l'estudi.")

    print(
        f"{'=' * 96}\n"
        f"EXECUCIÓ PLANIFICADOR | Protocol: {id_protocol} | "
        f"Pacients: {', '.join(args.pacients) if args.pacients else 'TOTS'} | "
        f"Perfil: {args.perfil.upper() if args.perfil else 'per pacient'} | "
        f"Ordre: {args.ordre} | Mode: {args.mode} | Límit: {args.temps:.0f}s\n"
        f"{'=' * 96}"
    )

    cites = planificar_protocol(
        estudi,
        id_protocol,
        temps_limit_segons=args.temps,
        perfil_defecte=args.perfil,
        estrategia_ordre=args.ordre,
        mode=args.mode,
        perfils_per_pacient=mapa_perfils or None,
        ids_pacients=args.pacients,
    )
    if cites is None:
        raise SystemExit("No s'ha trobat cap solució factible.")

    print(f"\nProtocol {id_protocol}: {len(cites)} cites planificades")
    _imprimir_resultats(cites, args.resum)

    if args.exportar:
        ruta = resol_ruta(args.exportar)
        with open(ruta, "w", encoding="utf-8") as f:
            json.dump([c.to_dict() for c in cites], f, indent=2, ensure_ascii=False)
        print(f"\nExportat a {ruta}")

    if args.html:
        estudi.llista_cites = cites
        ruta_html = estudi.exportar_calendari_html(args.html, id_protocol=id_protocol)
        print(f"Calendari visual generat a {ruta_html}")

    if args.grafic:
        estudi.llista_cites = cites
        ruta_img = estudi.exportar_grafic_calendari(
            args.grafic, id_protocol=id_protocol
        )
        print(f"Gràfic del calendari desat a {ruta_img}")


if __name__ == "__main__":
    main()
