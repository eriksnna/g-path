"""modo de usinagem: trabalho é o corte com a ferramenta, com processo (spindle) ligado."""
from __future__ import annotations

import numpy as np

from core.i18n import tr

from core.lexer import WARNING, Issue
from core.modes.base import ModeCard, ProcessMode
from core.parser import Move
from core.toolpath import Toolpath

PLUNGE_TOLERANCE = 1e-3  # mm


def _rapid_plunges(moves: list[Move]) -> list[int]:
    """linhas com G0 descendo abaixo de Z0 em material ainda não cortado naquele X/Y.
    voltar em rápido para dentro de um furo já aberto (bicadas do G73/G83) não conta."""
    deepest: dict[tuple[float, float], float] = {}
    lines: set[int] = set()
    for move in moves:
        x, y, z = move.end
        key = (round(x, 3), round(y, 3))
        if move.rapid:
            if z < min(move.start[2], 0.0) and z < deepest.get(key, 0.0) - PLUNGE_TOLERANCE:
                lines.add(move.line)
        elif z < deepest.get(key, 0.0):
            deepest[key] = z
    return sorted(lines)

class MachiningMode(ProcessMode):
    key = "usinagem"
    name = "Usinagem"

    def is_work(self, move: Move) -> bool:
        return not move.rapid and move.dwell == 0

    def validate(self, moves: list[Move]) -> list[Issue]:
        # um único aviso basta: se o spindle nunca liga, todos os cortes seriam repetidos
        issues: list[Issue] = []
        for move in moves:
            if move.is_cut and not move.active:
                issues.append(Issue(move.line, WARNING, tr("issue_machining_no_process")))
                break
        issues += [Issue(line, WARNING, tr("issue_machining_rapid_plunge")) for line in _rapid_plunges(moves)]
        return issues

    def cards(self, toolpath: Toolpath) -> list[ModeCard]:
        cut = toolpath.is_cut
        cut_time = float(toolpath.durations[cut].sum())
        if cut_time <= 0:
            return []
        lengths = np.linalg.norm(toolpath.ends - toolpath.starts, axis=1)
        feed = float(lengths[cut].sum()) / cut_time * 60.0
        return [ModeCard(tr("card_avg_feed"), f"{feed:.0f} mm/min", tr("card_avg_feed_detail"))]