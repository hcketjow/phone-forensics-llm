from enum import StrEnum


class Reliability(StrEnum):
    HIGH = "wysoka"
    MEDIUM = "średnia"
    LOW = "niska"


class Stage(StrEnum):
    SELECTION = "selekcja"
    TABLE = "tabela"
    VERIFICATION = "weryfikacja"
    TEXT = "tekst"
    ARTIFACT = "artefakt"


class FoundBy(StrEnum):
    TABLE = "tabela"
    TEXT = "tekst"
    ARTIFACT = "artefakt"
