"""contrato dos modos de processo: o que é trabalho e como validar."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, replace

from core.lexer import Issue
from core.parser import Move
from core.toolpath import Toolpath


@dataclass(frozen=True)
class ModeCard:
    """cartão extra do painel de estatísticas, específico de um modo."""
    title: str
    value: str
    detail: str = ""


class ProcessMode(ABC):
    key: str
    name: str

    # chaves i18n dos cartões de tempo e trajeto do resumo, que mudam de nome conforme o processo
    summary_labels = {
        "cut_time": "card_cut_time",
        "rapid_time": "card_rapid_time",
        "cut_length": "card_cut_length",
        "rapid_length": "card_rapid_length",
    }

    @abstractmethod
    def is_work(self, move: Move) -> bool:
        """true se o movimento produz trabalho (corte ou depósito)."""

    def validate(self, moves: list[Move]) -> list[Issue]:
        """problemas específicos do modo. recebe os movimentos já marcados por apply_mode."""
        return []

    def validate_toolpath(self, toolpath: Toolpath) -> list[Issue]:
        """problemas que dependem do tempo de cada movimento, só conhecido depois do Toolpath."""
        return []

    def cards(self, toolpath: Toolpath) -> list[ModeCard]:
        return []


def apply_mode(moves: list[Move], mode: ProcessMode) -> list[Move]:
    """marca em is_cut os movimentos de trabalho. o restante do pipeline não muda."""
    return [replace(move, is_cut=mode.is_work(move)) for move in moves]