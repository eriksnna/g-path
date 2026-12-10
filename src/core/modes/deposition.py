"""modo de deposição (WAAM): trabalho é o material depositado com o processo ligado."""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from config import MIN_INTERLAYER_PAUSE
from core.i18n import tr
from core.layers import depth_levels, layer_indices
from core.lexer import ERROR, WARNING, Issue
from core.modes.base import ModeCard, ProcessMode
from core.parser import Move
from core.stats import format_duration
from core.toolpath import Toolpath

HEIGHT_TOLERANCE = 0.2   # mm: diferença aceita entre o passo de camada e a altura do cordão
MM3_PER_CM3 = 1000.0


@dataclass(frozen=True)
class BeadSpec:
    width: float     # mm; em depósito por pontos, é o diâmetro de cada ponto
    height: float    # mm, altura do cordão por camada
    density: float   # g/cm³ do material depositado

def arc_starts(active: np.ndarray) -> int:
    """quantas vezes o arco acende: cada trecho contínuo com o processo ligado conta uma vez."""
    return int(active[0]) + int(np.count_nonzero(active[1:] & ~active[:-1])) if active.size else 0


def layer_changes(toolpath: Toolpath, levels: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """índices do último depósito de cada camada e do primeiro depósito da camada seguinte."""
    work = np.flatnonzero(toolpath.is_cut)
    if levels.size < 2 or work.size < 2:
        empty = np.empty(0, dtype=int)
        return empty, empty
    layer = layer_indices(toolpath, levels)[work]
    change = np.flatnonzero(np.diff(layer) != 0)
    return work[change], work[change + 1]

def interlayer_gaps(toolpath: Toolpath, levels: np.ndarray) -> np.ndarray:
    """tempo, em s, entre o último depósito de uma camada e o primeiro da camada seguinte."""
    last, first = layer_changes(toolpath, levels)
    return toolpath.cum_start[first] - toolpath.cum_end[last]

class DepositionMode(ProcessMode):
    key = "deposicao"
    name = "Deposição (WAAM)"

    summary_labels = {
        "cut_time": "card_arc_time",
        "rapid_time": "card_idle_time",
        "cut_length": "card_arc_path",
        "rapid_length": "card_idle_path",
    }

    def __init__(self, bead: BeadSpec) -> None:
        self.bead = bead

    def is_work(self, move: Move) -> bool:
        # deposita sempre que o processo está ligado, inclusive em esperas com arco aceso
        return move.active and not move.rapid

    def validate(self, moves: list[Move]) -> list[Issue]:
        if moves and not any(m.active for m in moves):
            return [Issue(moves[0].line, WARNING, tr("issue_deposition_no_deposit"))]
        issues = self._rapid_with_process_on(moves)
        layer_issue = self._layer_height_issue(moves)
        if layer_issue is not None:
            issues.append(layer_issue)
        return issues

    def validate_toolpath(self, toolpath: Toolpath) -> list[Issue]:
        last, first = layer_changes(toolpath, depth_levels(toolpath))
        short = toolpath.cum_start[first] - toolpath.cum_end[last] < MIN_INTERLAYER_PAUSE
        if not short.any():
            return []
        gaps = toolpath.cum_start[first[short]] - toolpath.cum_end[last[short]]
        return [Issue(
            int(toolpath.lines[first[short][0]]), WARNING,
            tr("issue_deposition_short_pause").format(
                count=int(short.sum()), shortest=format_duration(float(gaps.min())),
                minimum=format_duration(MIN_INTERLAYER_PAUSE),
            ),
        )]

    def cards(self, toolpath: Toolpath) -> list[ModeCard]:
        work = toolpath.is_cut
        if not work.any():
            return []

        lengths = np.linalg.norm(toolpath.ends - toolpath.starts, axis=1)
        bead_length = float(lengths[work].sum())
        dots = int((work & toolpath.is_dwell).sum())
        volume = self.deposited_volume(bead_length, dots)
        mass_kg = volume * self.bead.density / 1e6  # mm³ → cm³ → g → kg

        arc_time = float(toolpath.durations[toolpath.active].sum())
        rate = mass_kg / (arc_time / 3600) if arc_time > 0 else 0.0

        cards = [
            ModeCard(tr("card_deposited_material"), f"{mass_kg:.3f} kg",
                     f"{volume / MM3_PER_CM3:.1f} cm³"),
            ModeCard(tr("card_deposition_rate"), f"{rate:.2f} kg/h",
                     tr("detail_arc_time").format(time=format_duration(arc_time))),
        ]
        if dots:
            cards.append(ModeCard(tr("card_dots"), str(dots)))

        if bead_length:
            # em depósito só por pontos, cada ponto é um acendimento: o cartão "Pontos" já diz isso
            starts = arc_starts(toolpath.active)
            cards.append(ModeCard(
                tr("card_arc_starts"), str(starts),
                tr("detail_avg_bead").format(length=f"{bead_length / starts:.1f}"),
            ))

        levels = depth_levels(toolpath)
        gaps = interlayer_gaps(toolpath, levels)
        if gaps.size:
            cards.append(ModeCard(
                tr("card_interlayer"), format_duration(float(gaps.min())),
                tr("detail_interlayer").format(
                    avg=format_duration(float(gaps.mean())),
                    arc=format_duration(arc_time / levels.size),
                ),
            ))
        return cards

    def deposited_volume(self, bead_length: float, dots: int) -> float:
        """volume em mm³. Cordão: comprimento × largura × altura. Ponto: cilindro de diâmetro = largura."""
        w, h = self.bead.width, self.bead.height
        return bead_length * w * h + dots * math.pi / 4 * w * w * h

    # --- validação ---

    @staticmethod
    def _rapid_with_process_on(moves: list[Move]) -> list[Issue]:
        lines = sorted({m.line for m in moves if m.rapid and m.active})
        return [Issue(line, ERROR, tr("issue_deposition_rapid_on")) for line in lines]

    def _layer_height_issue(self, moves: list[Move]) -> Issue | None:
        work = [m for m in moves if m.is_cut]
        levels = sorted({round(m.end[2], 3) for m in work})
        if len(levels) < 2:
            return None
        step = float(np.median(np.diff(levels)))
        if abs(step - self.bead.height) <= HEIGHT_TOLERANCE:
            return None
        return Issue(
            work[0].line, WARNING,
            tr("issue_deposition_layer_height").format(
                step=f"{step:.2f}", height=f"{self.bead.height:.2f}",
            ),
        )