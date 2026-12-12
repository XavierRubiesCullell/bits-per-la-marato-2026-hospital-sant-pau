import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from src.scheduler import resoldre_pacient_unic


def main() -> None:
    res = resoldre_pacient_unic("P001")
    dia_anterior = None
    for cita in res["cites"]:
        if cita["dia"] != dia_anterior:
            if dia_anterior is not None:
                print("-" * 92)
            dia_anterior = cita["dia"]
        print(
            f"{cita['dia']} | {cita['hora_inici']}-{cita['hora_fi']} ({cita['durada_min']:3d}m) | "
            f"Fase {cita['fase_id']:3s} | {cita['activitat_id']} ({cita['nom_activitat'][:26]:26s}) | "
            f"Recursos: {cita['recursos']}"
        )

    print("\n=== INFORMES (sense consum de recursos) ===")
    for informe in res["informes"]:
        print(
            f"{informe['dia']} | {informe['hora_disponible']} | Fase {informe['fase_id']:3s} | "
            f"{informe['id_informe']} (origen: {informe['activitat_origen']})"
        )


if __name__ == "__main__":
    main()
