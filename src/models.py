from __future__ import annotations
from dataclasses import dataclass, field, asdict
from typing import List, Optional, Dict, Any
from uuid import uuid4
import json


@dataclass
class Bloqueig:
    entitat: str  # "Pacient" o "Consultori"
    id: Optional[str]  # ID del pacient/consultori, o None si és tancament general
    dia: str  # YYYY-MM-DD
    hora_inici: Optional[str] = None  # HH:MM o None (tot el dia)
    hora_fi: Optional[str] = None     # HH:MM o None (tot el dia)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Bloqueig":
        return cls(**data)


@dataclass
class Cita:
    id_consultori: str  # Pot contenir diversos IDs separats per ";" (ex. "NEU01;CON01")
    id_pacient: str
    id_prova: str  # Format "{id_fase}-{id_activitat}" (ex. "B-A09"), igual que Prova.id_prova
    dia: str  # YYYY-MM-DD
    hora_inici: str  # HH:MM
    hora_fi: str     # HH:MM
    id_cita: str = field(default_factory=lambda: uuid4().hex)
    observacions: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Cita":
        return cls(**data)


@dataclass
class Prova:
    @property
    def id_prova(self) -> str:
        return f"{self.id_fase}-{self.id_activitat}"

    id_activitat: str
    nom_activitat: str
    id_fase: Optional[str]  # None al catàleg base; assignat quan s'instancia dins una Fase
    minuts_durada: int
    grups_consultoris_simultanis: List[str]
    servei: str
    dies_generacio_informe: int = 0  # 0 = no genera informe; k>0 = disponible a D+k (08:00)
    requereix: List[Dict[str, Any]] = field(default_factory=list)  # [{"id_prova": "S-A01", "informe": True}]
    descans_posterior_min: int = 0      # R08: descans mínim després d'aquesta prova
    opcional: bool = False              # R06: només si el pacient compleix la condició (p. ex. tau)
    incompatible_dia_amb: List[str] = field(default_factory=list)  # R06: ids de prova en dies diferents

    def to_dict(self) -> Dict[str, Any]:
        return {"id_prova": self.id_prova, **asdict(self)}

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Prova":
        data = {k: v for k, v in data.items() if k != "id_prova"}
        return cls(**data)


@dataclass
class Fase:
    id_fase: str
    nom_fase: str
    id_protocol: str
    dia_min: int
    dia_max: int
    llista_activitats: List[Prova] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id_fase": self.id_fase,
            "nom_fase": self.nom_fase,
            "id_protocol": self.id_protocol,
            "dia_min": self.dia_min,
            "dia_max": self.dia_max,
            "llista_activitats": [a.to_dict() for a in self.llista_activitats],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Fase":
        acts = [Prova.from_dict(a) for a in data.get("llista_activitats", [])]
        return cls(
            id_fase=data["id_fase"],
            nom_fase=data["nom_fase"],
            id_protocol=data["id_protocol"],
            dia_min=data["dia_min"],
            dia_max=data["dia_max"],
            llista_activitats=acts,
        )


@dataclass
class Protocol:
    id_protocol: str
    llista_fase: List[Fase] = field(default_factory=list)

    def obtenir_prova(self, id_prova: str) -> Optional[Prova]:
        for fase in self.llista_fase:
            for act in fase.llista_activitats:
                if act.id_prova == id_prova:
                    return act
        return None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id_protocol": self.id_protocol,
            "llista_fase": [f.to_dict() for f in self.llista_fase],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Protocol":
        fases = [Fase.from_dict(f) for f in data.get("llista_fase", [])]
        return cls(id_protocol=data["id_protocol"], llista_fase=fases)


@dataclass
class Consultori:
    id_consultori: str
    id_grup_consultoris: str
    dies_setmana_disponibles: List[bool]  # 7 booleans [Dilluns .. Diumenge]
    hora_inicial: str
    hora_final: str
    edifici: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Consultori":
        return cls(**data)


@dataclass
class Pacient:
    id_pacient: str
    id_protocol: str
    d0_min: str
    d0_max: str
    accepta_tau: bool
    elegible_tau: bool
    temps_max_estudi: int  # max_min_actius_dia
    requereix_acompanyant: bool
    restriccions_calendari: List[Bloqueig] = field(default_factory=list)
    dies_setmana_disponibles: List[bool] = field(default_factory=lambda: [False] * 7)  # [Dl .. Dg]
    hora_inicial: Optional[str] = None
    hora_final: Optional[str] = None
    perfil: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id_pacient": self.id_pacient,
            "id_protocol": self.id_protocol,
            "d0_min": self.d0_min,
            "d0_max": self.d0_max,
            "accepta_tau": self.accepta_tau,
            "elegible_tau": self.elegible_tau,
            "temps_max_estudi": self.temps_max_estudi,
            "requereix_acompanyant": self.requereix_acompanyant,
            "dies_setmana_disponibles": self.dies_setmana_disponibles,
            "hora_inicial": self.hora_inicial,
            "hora_final": self.hora_final,
            "perfil": self.perfil,
            "restriccions_calendari": [b.to_dict() for b in self.restriccions_calendari],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Pacient":
        blocs = [Bloqueig.from_dict(b) for b in data.get("restriccions_calendari", [])]
        return cls(
            id_pacient=data["id_pacient"],
            id_protocol=data["id_protocol"],
            d0_min=data["d0_min"],
            d0_max=data["d0_max"],
            accepta_tau=data["accepta_tau"],
            elegible_tau=data["elegible_tau"],
            temps_max_estudi=data["temps_max_estudi"],
            requereix_acompanyant=data["requereix_acompanyant"],
            restriccions_calendari=blocs,
            dies_setmana_disponibles=data.get("dies_setmana_disponibles", [False] * 7),
            hora_inicial=data.get("hora_inicial"),
            hora_final=data.get("hora_final"),
            perfil=data.get("perfil"),
        )


@dataclass
class Estudi:
    """Agregat arrel d'un assaig clínic i font de veritat del calendari."""

    llista_pacients: List[Pacient] = field(default_factory=list)
    llista_consultoris: List[Consultori] = field(default_factory=list)
    llista_protocols: List[Protocol] = field(default_factory=list)
    llista_bloquejos: List[Bloqueig] = field(default_factory=list)
    llista_cites: List[Cita] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "llista_pacients": [p.to_dict() for p in self.llista_pacients],
            "llista_consultoris": [c.to_dict() for c in self.llista_consultoris],
            "llista_protocols": [p.to_dict() for p in self.llista_protocols],
            "llista_bloquejos": [b.to_dict() for b in self.llista_bloquejos],
            "llista_cites": [c.to_dict() for c in self.llista_cites],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Estudi":
        return cls(
            llista_pacients=[Pacient.from_dict(x) for x in data.get("llista_pacients", [])],
            llista_consultoris=[Consultori.from_dict(x) for x in data.get("llista_consultoris", [])],
            llista_protocols=[Protocol.from_dict(x) for x in data.get("llista_protocols", [])],
            llista_bloquejos=[Bloqueig.from_dict(x) for x in data.get("llista_bloquejos", [])],
            llista_cites=[Cita.from_dict(x) for x in data.get("llista_cites", [])],
        )

    def desar(self, ruta: str) -> None:
        with open(ruta, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, indent=2, ensure_ascii=False)

    @classmethod
    def carregar(cls, ruta: str) -> "Estudi":
        with open(ruta, "r", encoding="utf-8") as f:
            return cls.from_dict(json.load(f))

    def planificar_protocol(
        self,
        id_protocol: str,
        temps_limit_segons: float = 300.0,
        perfil_defecte: Optional[str] = None,
        estrategia_ordre: str = "facil_primer",
        mode: str = "sequential",
    ) -> None:
        """Elimina de llista_cites les cites pertanyents al protocol id_protocol i reconstrueix el calendari."""
        from src.scheduler import planificar_protocol

        if not any(p.id_protocol == id_protocol for p in self.llista_protocols):
            return

        ids_pacients = {p.id_pacient for p in self.llista_pacients if p.id_protocol == id_protocol}
        cites_anteriors = list(self.llista_cites)
        preservades = [c for c in cites_anteriors if c.id_pacient not in ids_pacients]

        self.llista_cites = preservades
        try:
            noves = planificar_protocol(
                self,
                id_protocol,
                temps_limit_segons=temps_limit_segons,
                perfil_defecte=perfil_defecte,
                estrategia_ordre=estrategia_ordre,
                mode=mode,
            )
        except Exception:
            self.llista_cites = cites_anteriors
            raise

        if noves is None:
            self.llista_cites = cites_anteriors
            return

        self.llista_cites = preservades + noves

    def cites_de_pacient(self, id_pacient: str) -> List[Cita]:
        """Retorna les cites planificades d'un pacient (font de veritat: llista_cites)."""
        return [c for c in self.llista_cites if c.id_pacient == id_pacient]

    def cites_de_protocol(self, id_protocol: str) -> List[Cita]:
        """Retorna les cites planificades d'un protocol a partir dels seus pacients."""
        ids = {p.id_pacient for p in self.llista_pacients if p.id_protocol == id_protocol}
        return [c for c in self.llista_cites if c.id_pacient in ids]

    def viabilitat_pacient(
        self,
        id_protocol: str,
        pacient: Pacient,
    ) -> Dict[str, Any]:
        """Avalua la dificultat i viabilitat d'incorporar `pacient` a `id_protocol`
        tenint en compte les cites ja planificades a l'estudi, sense modificar-ne l'estat.
        """
        from src.scheduler import avaluar_viabilitat_pacient

        if not any(p.id_protocol == id_protocol for p in self.llista_protocols):
            raise ValueError(f"No s'ha trobat el protocol {id_protocol} a l'estudi.")

        if any(p.id_pacient == pacient.id_pacient for p in self.llista_pacients):
            raise ValueError(f"El pacient {pacient.id_pacient} ja existeix a l'estudi.")

        return avaluar_viabilitat_pacient(self, id_protocol, pacient)

    def afegir_pacient_al_protocol(
        self,
        id_protocol: str,
        pacient: Pacient,
        permetre_moure_existents: bool = True,
        temps_limit_segons: float = 90.0,
        perfil_defecte: Optional[str] = None,
        pes_estabilitat: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Afegeix un nou `Pacient` al protocol i el planifica sobre el calendari existent.

        1. Comprova que el protocol existeixi i que el pacient no estigui duplicat.
        2. Si `pacient.restriccions_calendari` té bloquejos, els incorpora a `llista_bloquejos`.
        3. Intenta encaixar el nou pacient respectant les cites existents; si no cap i
           `permetre_moure_existents=True`, reajusta el mínim de cites possibles.
        4. Si falla, fa rollback complet de pacients, bloquejos i cites.
        """
        from src.scheduler import inserir_pacient_protocol

        if not any(p.id_protocol == id_protocol for p in self.llista_protocols):
            raise ValueError(f"No s'ha trobat el protocol {id_protocol} a l'estudi.")

        if any(p.id_pacient == pacient.id_pacient for p in self.llista_pacients):
            raise ValueError(f"El pacient {pacient.id_pacient} ja existeix a l'estudi.")

        pacient.id_protocol = id_protocol

        pacients_anteriors = list(self.llista_pacients)
        bloquejos_anteriors = list(self.llista_bloquejos)
        cites_anteriors = list(self.llista_cites)

        self.llista_pacients.append(pacient)
        for bloc in pacient.restriccions_calendari:
            if bloc not in self.llista_bloquejos:
                self.llista_bloquejos.append(bloc)

        try:
            resultat = inserir_pacient_protocol(
                estudi=self,
                id_protocol=id_protocol,
                nou_pacient=pacient,
                permetre_moure_existents=permetre_moure_existents,
                temps_limit_segons=temps_limit_segons,
                perfil_defecte=perfil_defecte,
                pes_estabilitat=pes_estabilitat,
            )
        except Exception:
            self.llista_pacients = pacients_anteriors
            self.llista_bloquejos = bloquejos_anteriors
            self.llista_cites = cites_anteriors
            raise

        if resultat is None or resultat.get("estat") not in ("OPTIMAL", "FEASIBLE"):
            self.llista_pacients = pacients_anteriors
            self.llista_bloquejos = bloquejos_anteriors
            self.llista_cites = cites_anteriors
            estat = (resultat or {}).get("estat", "INFEASIBLE")
            return {
                "estat": estat,
                "mode_resolucio": None,
                "cites_noves_pacient": [],
                "num_cites_mogudes": 0,
                "cites_mogudes": [],
            }

        ids_protocol = {p.id_pacient for p in self.llista_pacients if p.id_protocol == id_protocol}
        preservades_altres_protocols = [c for c in cites_anteriors if c.id_pacient not in ids_protocol]
        self.llista_cites = preservades_altres_protocols + resultat["cites_protocol_actualitzades"]

        return {
            "estat": resultat["estat"],
            "mode_resolucio": resultat["mode_resolucio"],
            "cites_noves_pacient": resultat["cites_noves_pacient"],
            "num_cites_mogudes": len(resultat["cites_mogudes"]),
            "cites_mogudes": resultat["cites_mogudes"],
        }
    
    def _obtenir_cita_i_pacient(
        self, id_cita: str, id_pacient: str
    ) -> tuple[Cita, Pacient]:
        cita = next(
            (
                c
                for c in self.llista_cites
                if c.id_cita == id_cita and c.id_pacient == id_pacient
            ),
            None,
        )
        if cita is None:
            raise ValueError(
                f"No s'ha trobat la cita {id_cita} per al pacient {id_pacient}."
            )

        pacient = next(
            (p for p in self.llista_pacients if p.id_pacient == id_pacient), None
        )
        if pacient is None:
            raise ValueError(f"No s'ha trobat el pacient {id_pacient}.")
        return cita, pacient

    def _resultat_reprogramacio_fallida(
        self, estat: str, cita: Cita
    ) -> Dict[str, Any]:
        return {
            "estat": estat,
            "mode_resolucio": None,
            "cita_cancelada": cita,
            "cita_nova": None,
            "num_cites_mogudes": 0,
            "cites_mogudes": [],
        }

    def _aplicar_resultat_reprogramacio(
        self,
        cites_anteriors: List[Cita],
        id_protocol: str,
        resultat: Dict[str, Any],
    ) -> None:
        ids_protocol = {
            p.id_pacient for p in self.llista_pacients if p.id_protocol == id_protocol
        }
        preservades = [
            c for c in cites_anteriors if c.id_pacient not in ids_protocol
        ]
        self.llista_cites = preservades + resultat["cites_protocol_actualitzades"]

    def cancelar_i_reprogramar_cita(
        self,
        id_cita: str,
        id_pacient: str,
        permetre_moure_existents: bool = True,
        temps_limit_segons: float = 90.0,
        pes_estabilitat: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Cancel·la una cita i en busca una de nova dins el mateix protocol.

        La cita s'elimina de `llista_cites`; si la reprogramació no és possible,
        es restaura el calendari anterior. Quan `permetre_moure_existents` és
        cert, el planificador pot moure altres cites amb una penalització
        d'estabilitat interna.
        """
        from src.scheduler import reprogramar_cita_protocol

        cita, pacient = self._obtenir_cita_i_pacient(id_cita, id_pacient)
        id_protocol = pacient.id_protocol
        if not any(p.id_protocol == id_protocol for p in self.llista_protocols):
            raise ValueError(f"No s'ha trobat el protocol {id_protocol} a l'estudi.")

        cites_anteriors = list(self.llista_cites)
        self.llista_cites = [c for c in self.llista_cites if c.id_cita != id_cita]

        try:
            resultat = reprogramar_cita_protocol(
                estudi=self,
                id_protocol=id_protocol,
                id_pacient=id_pacient,
                id_prova=cita.id_prova,
                cita_cancelada=cita,
                permetre_moure_existents=permetre_moure_existents,
                temps_limit_segons=temps_limit_segons,
                pes_estabilitat=pes_estabilitat,
            )
        except Exception:
            self.llista_cites = cites_anteriors
            raise

        if resultat is None or resultat.get("estat") not in ("OPTIMAL", "FEASIBLE"):
            self.llista_cites = cites_anteriors
            return self._resultat_reprogramacio_fallida(
                (resultat or {}).get("estat", "INFEASIBLE"), cita
            )

        self._aplicar_resultat_reprogramacio(cites_anteriors, id_protocol, resultat)
        return {
            "estat": resultat["estat"],
            "mode_resolucio": resultat["mode_resolucio"],
            "cita_cancelada": cita,
            "cita_nova": resultat["cita_nova"],
            "num_cites_mogudes": len(resultat["cites_mogudes"]),
            "cites_mogudes": resultat["cites_mogudes"],
        }

    def exportar_calendari_html(
        self,
        ruta_html: str = "calendari_estudi.html",
        id_protocol: Optional[str] = None,
        resultat_insercio: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Genera un calendari mensual interactiu en HTML amb totes les cites,
        bloquejos base i finestres D0 de l'estudi.
        """
        from src.visualitzador import generar_html_calendari
        from src.utils import resol_ruta

        return generar_html_calendari(
            estudi=self,
            ruta_sortida=resol_ruta(ruta_html),
            id_protocol=id_protocol,
            resultat_insercio=resultat_insercio,
        )

    def exportar_grafic_calendari(
        self,
        ruta_imatge: str = "calendari_estudi.png",
        id_protocol: Optional[str] = None,
        resultat_insercio: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Genera una imatge (PNG/SVG/PDF) de la línia temporal dels pacients,
        mostrant la disponibilitat base i els dies assignats pel planificador.
        """
        from src.visualitzador import generar_grafic_timeline
        from src.utils import resol_ruta

        return generar_grafic_timeline(
            estudi=self,
            ruta_sortida=resol_ruta(ruta_imatge),
            id_protocol=id_protocol,
            resultat_insercio=resultat_insercio,
        )

    def exportar_grafic_protocol(
        self,
        ruta_imatge: str = "protocol.png",
        id_protocol: Optional[str] = None,
    ) -> str:
        """Genera una imatge general del protocol: fases, finestres i activitats per fase."""
        from src.visualitzador import generar_grafic_protocol
        from src.utils import resol_ruta

        protocol = next(
            (p for p in self.llista_protocols if p.id_protocol == id_protocol),
            self.llista_protocols[0] if self.llista_protocols else None,
        )
        if protocol is None:
            raise ValueError("No s'ha trobat cap protocol a l'estudi.")
        return generar_grafic_protocol(protocol, ruta_sortida=resol_ruta(ruta_imatge))