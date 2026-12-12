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
    id_cita: str = field(default_factory=lambda: uuid4().hex)  # Identificador únic de la cita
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
    # Restriccions que son regles (R06, R08)
    descans_posterior_min: int = 0      # R08: descans minim despres d'aquesta prova
    opcional: bool = False              # R06: nomes si el pacient compleix la condicio (p.ex. tau)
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
        )


@dataclass
class Estudi:
    """Agregat arrel d'un assaig clínic i font de veritat del calendari.

    Només conté l'estat i les operacions de domini. La resolució
    computacional (disponibilitats, validacions i planificació) viu a
    `src.scheduler`, que és qui modifica `llista_cites`.
    """

    llista_pacients: List[Pacient] = field(default_factory=list)
    llista_consultoris: List[Consultori] = field(default_factory=list)
    llista_protocols: List[Protocol] = field(default_factory=list)
    llista_bloquejos: List[Bloqueig] = field(default_factory=list)
    llista_cites: List[Cita] = field(default_factory=list)

    # ------------------------------------------------------------------
    # Serialització
    # ------------------------------------------------------------------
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

    # ------------------------------------------------------------------
    # Operacions de domini
    # ------------------------------------------------------------------

    def cites_de_pacient(self, id_pacient: str) -> List[Cita]:
        """Retorna les cites planificades d'un pacient (font de veritat: llista_cites)."""
        return [c for c in self.llista_cites if c.id_pacient == id_pacient]

    def cites_de_protocol(self, id_protocol: str) -> List[Cita]:
        """Retorna les cites planificades d'un protocol a partir dels seus pacients."""
        ids = {p.id_pacient for p in self.llista_pacients if p.id_protocol == id_protocol}
        return [c for c in self.llista_cites if c.id_pacient in ids]

    def planificar_protocol(self, id_protocol: str) -> None:
        """Elimina de llista_cites les cites pertanyents al protocol id_protocol i construeix el calendari per al protocol."""
        from src.scheduler import planificar_protocol

        if not any(p.id_protocol == id_protocol for p in self.llista_protocols):
            return

        ids_pacients = {
            p.id_pacient for p in self.llista_pacients if p.id_protocol == id_protocol
        }
        cites_anteriors = list(self.llista_cites)
        preservades = [
            c for c in cites_anteriors if c.id_pacient not in ids_pacients
        ]

        # eliminacio cites relatives al protocol
        self.llista_cites = preservades

        try:
            noves = planificar_protocol(self, id_protocol)
        except Exception:
            self.llista_cites = cites_anteriors
            raise

        if noves is None:
            self.llista_cites = cites_anteriors
            return

        self.llista_cites = preservades + noves


def desar_json(llista_objectes: List[Any], ruta_fitxer: str) -> None:
    """Serialitza una llista d'instàncies de les classes a un fitxer JSON."""
    dades = [obj.to_dict() for obj in llista_objectes]
    with open(ruta_fitxer, "w", encoding="utf-8") as f:
        json.dump(dades, f, indent=2, ensure_ascii=False)


def carregar_json(classe, ruta_fitxer: str) -> List[Any]:
    """Llegeix un fitxer JSON i reconstrueix la llista d'instàncies de la classe indicada."""
    with open(ruta_fitxer, "r", encoding="utf-8") as f:
        dades = json.load(f)
    return [classe.from_dict(item) for item in dades]
