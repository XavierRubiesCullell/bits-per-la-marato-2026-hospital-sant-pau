from __future__ import annotations
from dataclasses import dataclass, field, asdict
from typing import List, Optional, Dict, Any
import json


@dataclass
class Bloqueig:
    entitat: str  # "Pacient" o "Consultori"
    id: Optional[str]  # ID del pacient/consultori, o None si és tancament general
    dia: str  # YYYY-MM-DD
    hora_inici: Optional[str] = None  # HH:MM o None (tot el dia)
    hora_fi: Optional[str] = None     # HH:MM o None (tot el dia)
    motiu: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Bloqueig":
        return cls(**data)


@dataclass
class Cita:
    id_consultori: str  # Pot contenir diversos IDs separats per ";" (ex. "NEU01;CON01")
    id_pacient: str
    id_activitat: str
    dia: str  # YYYY-MM-DD
    hora_inici: str  # HH:MM
    hora_fi: str     # HH:MM
    observacions: str = ""
    id_cita: Optional[str] = None
    id_fase: Optional[str] = None
    estat: str = "CONFIRMED"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Cita":
        return cls(**data)


@dataclass
class Activitat:
    id_activitat: str
    nom_activitat: str
    id_fase: Optional[str]  # None al catàleg base; assignat quan s'instancia dins una Fase
    minuts_durada: int
    grups_consultoris_simultanis: List[str]
    servei: str
    restriccio_implicada: str
    obligatoria: bool = True  # True ('X') o False ('O' opcional)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Activitat":
        return cls(**data)


@dataclass
class Fase:
    id_fase: str
    nom_fase: str
    id_protocol: str
    dia_min: int
    dia_max: int
    llista_activitats: List[Activitat] = field(default_factory=list)
    ancora: str = "D0"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id_fase": self.id_fase,
            "nom_fase": self.nom_fase,
            "id_protocol": self.id_protocol,
            "dia_min": self.dia_min,
            "dia_max": self.dia_max,
            "ancora": self.ancora,
            "llista_activitats": [a.to_dict() for a in self.llista_activitats],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Fase":
        acts = [Activitat.from_dict(a) for a in data.get("llista_activitats", [])]
        return cls(
            id_fase=data["id_fase"],
            nom_fase=data["nom_fase"],
            id_protocol=data["id_protocol"],
            dia_min=data["dia_min"],
            dia_max=data["dia_max"],
            llista_activitats=acts,
            ancora=data.get("ancora", "D0"),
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
    dates_tancament: List[str] = field(default_factory=list)
    nom: str = ""
    edifici: str = ""
    capacitat: int = 1

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Consultori":
        return cls(**data)


@dataclass
class Pacient:
    id_pacient: str
    id_assaig: str
    d0_min: str
    d0_max: str
    accepta_tau: bool
    elegible_tau: bool
    temps_max_estudi: int  # max_min_actius_dia
    requereix_acompanyant: bool
    llista_proves_programades: List[Cita] = field(default_factory=list)
    restriccions_calendari: List[Bloqueig] = field(default_factory=list)
    dies_setmana_disponibles: List[bool] = field(default_factory=lambda: [False] * 7)  # [Dl .. Dg]
    hora_inicial: Optional[str] = None
    hora_final: Optional[str] = None
    d0_preferit: Optional[str] = None
    estat: str = "SCREENING_PENDING"
    preferencia: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id_pacient": self.id_pacient,
            "id_assaig": self.id_assaig,
            "d0_preferit": self.d0_preferit,
            "d0_min": self.d0_min,
            "d0_max": self.d0_max,
            "accepta_tau": self.accepta_tau,
            "elegible_tau": self.elegible_tau,
            "temps_max_estudi": self.temps_max_estudi,
            "requereix_acompanyant": self.requereix_acompanyant,
            "estat": self.estat,
            "preferencia": self.preferencia,
            "dies_setmana_disponibles": self.dies_setmana_disponibles,
            "hora_inicial": self.hora_inicial,
            "hora_final": self.hora_final,
            "llista_proves_programades": [c.to_dict() for c in self.llista_proves_programades],
            "restriccions_calendari": [b.to_dict() for b in self.restriccions_calendari],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Pacient":
        cites = [Cita.from_dict(c) for c in data.get("llista_proves_programades", [])]
        blocs = [Bloqueig.from_dict(b) for b in data.get("restriccions_calendari", [])]
        return cls(
            id_pacient=data["id_pacient"],
            id_assaig=data["id_assaig"],
            d0_min=data["d0_min"],
            d0_max=data["d0_max"],
            accepta_tau=data["accepta_tau"],
            elegible_tau=data["elegible_tau"],
            temps_max_estudi=data["temps_max_estudi"],
            requereix_acompanyant=data["requereix_acompanyant"],
            llista_proves_programades=cites,
            restriccions_calendari=blocs,
            dies_setmana_disponibles=data.get("dies_setmana_disponibles", [False] * 7),
            hora_inicial=data.get("hora_inicial"),
            hora_final=data.get("hora_final"),
            d0_preferit=data.get("d0_preferit"),
            estat=data.get("estat", "SCREENING_PENDING"),
            preferencia=data.get("preferencia", ""),
        )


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
