from __future__ import annotations

from src.models import Estudi
from src.scheduler import planificar_protocol
from src.utils import resol_ruta


def main() -> None:
    """Executa el planificador sobre l'Estudi generat a data/processed/estudi.json."""
    estudi = Estudi.carregar(resol_ruta("data/processed/estudi.json"))

    if not estudi.llista_protocols:
        print("No hi ha cap protocol a l'estudi.")
        return

    for protocol in estudi.llista_protocols:
        cites = planificar_protocol(estudi, protocol.id_protocol)
        if cites is None:
            print(f"Protocol {protocol.id_protocol}: sense solució factible.")
            continue

        print(
            f"Protocol {protocol.id_protocol}: {len(cites)} cites planificades"
        )
        for c in sorted(cites, key=lambda x: (x.id_pacient, x.dia, x.hora_inici)):
            print(
                f"  {c.dia} | {c.hora_inici}-{c.hora_fi} | "
                f"{c.id_prova:7s} | {c.id_pacient} | {c.id_consultori}"
            )


if __name__ == "__main__":
    main()
