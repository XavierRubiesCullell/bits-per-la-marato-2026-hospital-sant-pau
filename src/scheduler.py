from __future__ import annotations

from src.planificacio_calendari_protocol import ModePlanificacio, planificar_protocol
from src.reprogramacio_cites import reprogramar_cita_protocol
from src.viabilitat_i_insercio_pacients import (
    avaluar_viabilitat_pacient,
    inserir_pacient_protocol,
)


if __name__ == "__main__":
    from src.interficie_terminal import main

    main()
