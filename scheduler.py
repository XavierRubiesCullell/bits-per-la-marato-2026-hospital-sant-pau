import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from src.scheduler import resoldre_pacient_unic


def main() -> None:
    plan = resoldre_pacient_unic("P001")
    for cita in plan:
        print(
            f"{cita['dia']} | {cita['hora_inici']}-{cita['hora_fi']} | "
            f"Fase {cita['fase_id']:3s} | {cita['activitat_id']} ({cita['nom_activitat'][:28]:28s}) | "
            f"Recursos: {cita['recursos']}"
        )


if __name__ == "__main__":
    main()
