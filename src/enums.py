from enum import StrEnum


class Reliability(StrEnum):
    """Wiarygodność rekordu (kolumny reliability w agent_* i wiarygodnosc w dane_*)."""
    HIGH = "wysoka"
    MEDIUM = "średnia"
    LOW = "niska"


class Stage(StrEnum):
    """Etap pracy agenta zapisywany w agent_decisions.stage."""
    SELECTION = "selekcja"
    TABLE = "tabela"
    VERIFICATION = "weryfikacja"
    TEXT = "tekst"
    ARTIFACT = "artefakt"


class FoundBy(StrEnum):
    """Skąd agent wziął rekord (kolumna found_by w tabelach agent_*)."""
    TABLE = "tabela"
    TEXT = "tekst"
    ARTIFACT = "artefakt"
