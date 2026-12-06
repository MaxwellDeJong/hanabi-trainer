"""Agreement adjusted for the situation: a logistic regression of agreement (label vs recorded move) on the
player and on facts about the position, with standard errors clustered by game.

Raw per-player rates mix the player with the positions their labels come from: one player's labels may come
mostly from 2-player games, or from more lost games ending in a misplay run. The model is

    logit P(agree) = intercept + player + moves from the end + final misplay run + won + players + clue tokens
                     + strikes

fitted by maximum likelihood (IRLS, with a tiny ridge so a level that always or never agrees stays finite).
The recorded move's type is left out on purpose: which kind of move a player picks is part of their style,
the thing being measured.

- **Adjusted rate** of a player: the mean predicted agreement over *all* labels, as if each had been that
  player's move (marginal standardisation). Differences between adjusted rates compare players on the same
  mix of positions.
- **Intervals and tests** use the game-clustered sandwich covariance (labels from one game are not
  independent), the delta method for rates and their differences, and a Wald test that a set of players
  agree equally (chi-squared, players − 1 degrees of freedom).
"""
from __future__ import annotations

import math
from collections import Counter
from typing import Dict, Hashable, List, Optional, Sequence

import numpy as np

Z95 = 1.959964


def situation(row: dict) -> Dict[str, str]:
    """The position facts the model adjusts for, each as a level name."""
    m, b = row["meta"], row.get("board") or {}
    tte, clues, n = m.get("turns_to_end"), b.get("clues"), len(m["players"])
    return {
        "moves from the end": "last" if tte == 0 else "2-3" if tte is not None and tte <= 2 else "earlier",
        "final misplay run": "yes" if m.get("misplay_run_to_end") else "no",
        "game": "won" if m.get("won") else "lost",
        "players": "2" if n == 2 else "3" if n == 3 else "4-5",
        "clue tokens": ("?" if clues is None else "0" if clues == 0 else "1-3" if clues <= 3 else
                        "4-7" if clues <= 7 else "8"),
        "strikes": str(b.get("strikes", "?")),
    }


class Design:
    """Dummy coding: an intercept, then one column per non-reference level of each factor. The reference level
    is the most common one (ties: the first in sorted order)."""

    def __init__(self, factors: Sequence[Dict[str, Hashable]]):
        self.names = list(factors[0]) if factors else []
        self.levels, self.ref = {}, {}
        for f in self.names:
            counts = Counter(x[f] for x in factors)
            self.levels[f] = sorted(counts, key=str)
            self.ref[f] = max(self.levels[f], key=lambda v: (counts[v], -self.levels[f].index(v)))
        self.columns = [("intercept", None)] + [(f, v) for f in self.names for v in self.levels[f]
                                                 if v != self.ref[f]]
        self.index = {c: i for i, c in enumerate(self.columns)}

    def matrix(self, factors: Sequence[Dict[str, Hashable]]) -> np.ndarray:
        X = np.zeros((len(factors), len(self.columns)))
        X[:, 0] = 1
        for i, x in enumerate(factors):
            for f in self.names:
                j = self.index.get((f, x[f]))
                if j is not None:
                    X[i, j] = 1
        return X


def _sigmoid(z: np.ndarray) -> np.ndarray:
    return 1 / (1 + np.exp(-z))


def fit_logistic(X: np.ndarray, y: np.ndarray, ridge: float = 1e-4, iters: int = 100) -> np.ndarray:
    """Maximum-likelihood logistic regression by Newton steps (IRLS); `ridge` keeps separated levels finite
    and is too small to move anything else."""
    beta = np.zeros(X.shape[1])
    penalty = ridge * np.eye(X.shape[1])
    penalty[0, 0] = 0
    for _ in range(iters):
        p = _sigmoid(X @ beta)
        H = X.T @ (X * (p * (1 - p))[:, None]) + penalty
        step = np.linalg.solve(H, X.T @ (y - p) - penalty @ beta)
        beta += step
        if np.max(np.abs(step)) < 1e-10:
            break
    return beta


def cluster_covariance(X: np.ndarray, y: np.ndarray, beta: np.ndarray, clusters: Sequence[Hashable],
                       ridge: float = 1e-4) -> np.ndarray:
    """The sandwich covariance of `beta` with scores summed within clusters, times G / (G − 1)."""
    p = _sigmoid(X @ beta)
    penalty = ridge * np.eye(X.shape[1])
    penalty[0, 0] = 0
    bread = np.linalg.inv(X.T @ (X * (p * (1 - p))[:, None]) + penalty)
    ids = {c: i for i, c in enumerate(dict.fromkeys(clusters))}
    scores = np.zeros((len(ids), X.shape[1]))
    np.add.at(scores, [ids[c] for c in clusters], X * (y - p)[:, None])
    g = len(ids)
    return g / max(g - 1, 1) * bread @ (scores.T @ scores) @ bread


def chi2_sf(x: float, df: int) -> float:
    """P(chi-squared with `df` degrees of freedom > x), closed form for integer df."""
    if x <= 0:
        return 1.0
    h = x / 2
    if df % 2 == 0:
        term, total = 1.0, 1.0
        for i in range(1, df // 2):
            term *= h / i
            total += term
        return math.exp(-h) * total
    total, term = math.erfc(math.sqrt(h)), math.sqrt(x) * math.exp(-h) * math.sqrt(2 / math.pi)
    for i in range(1, (df - 1) // 2 + 1):
        total += term
        term *= x / (2 * i + 1)
    return min(1.0, total)


class AdjustedAgreement:
    """The fitted model. `players`, `factors` (dicts of level names), `hits` and `games` are per label."""

    def __init__(self, players: Sequence[str], factors: Sequence[Dict[str, Hashable]], hits: Sequence[bool],
                 games: Sequence[Hashable]):
        self.players = sorted(set(players))
        self.raw = {p: float(np.mean([h for q, h in zip(players, hits) if q == p])) for p in self.players}
        self.n = Counter(players)
        self.factors = [{"player": p, **f} for p, f in zip(players, factors)]
        self.design = Design(self.factors)
        self.X = self.design.matrix(self.factors)
        self.y = np.asarray(hits, float)
        self.beta = fit_logistic(self.X, self.y)
        self.cov = cluster_covariance(self.X, self.y, self.beta, list(games))

    def _as_player(self, player: str) -> np.ndarray:
        return self.design.matrix([{**f, "player": player} for f in self.factors])

    def _rate_and_gradient(self, player: str) -> tuple:
        X = self._as_player(player)
        p = _sigmoid(X @ self.beta)
        return float(p.mean()), (X * (p * (1 - p))[:, None]).mean(axis=0)

    def adjusted(self, player: str) -> tuple:
        """(rate, low, high): the player's adjusted rate and its 95% interval."""
        r, g = self._rate_and_gradient(player)
        se = math.sqrt(g @ self.cov @ g)
        return r, max(0.0, r - Z95 * se), min(1.0, r + Z95 * se)

    def difference(self, a: str, b: str) -> tuple:
        """(difference a − b of adjusted rates, low, high, two-sided p)."""
        ra, ga = self._rate_and_gradient(a)
        rb, gb = self._rate_and_gradient(b)
        g = ga - gb
        se = math.sqrt(g @ self.cov @ g)
        d = ra - rb
        return d, d - Z95 * se, d + Z95 * se, chi2_sf((d / se) ** 2, 1) if se > 0 else 1.0

    def equal_test(self, players: Sequence[str]) -> tuple:
        """Wald test that `players` agree equally once the situation is adjusted for: (chi2, df, p)."""
        players = sorted(players)
        col = lambda p: self.design.index.get(("player", p))  # None: the reference player
        C = []
        for p in players[1:]:
            row = np.zeros(len(self.beta))
            if col(p) is not None:
                row[col(p)] += 1
            if col(players[0]) is not None:
                row[col(players[0])] -= 1
            C.append(row)
        C = np.array(C)
        c = C @ self.beta
        w = float(c @ np.linalg.solve(C @ self.cov @ C.T, c))
        return w, len(players) - 1, chi2_sf(w, len(players) - 1)

    def odds_ratios(self) -> List[tuple]:
        """(factor, level, reference level, odds ratio, low, high, labels at that level) per non-player column."""
        out = []
        counts = Counter((f, x[f]) for x in self.factors for f in self.design.names)
        for j, (f, v) in enumerate(self.design.columns):
            if f in ("intercept", "player"):
                continue
            se = math.sqrt(self.cov[j, j])
            b = self.beta[j]
            out.append((f, v, self.design.ref[f], math.exp(b), math.exp(b - Z95 * se), math.exp(b + Z95 * se),
                        counts[(f, v)]))
        return out


def _pct(x: float) -> str:
    return f"{100 * x:.0f}%"


def adjusted_report(rows: List[dict], hits: Sequence[bool], level: str = "exact",
                    self_player: Optional[str] = None) -> List[str]:
    """The model's section of the agreement report. `self_player`: the labeler's own account; with it, the
    test of equal agreement is also run on the other players alone."""
    players = [r["player"] for r in rows]
    if len(set(players)) < 2 or len(set(hits)) < 2:  # nothing to compare, or no variation to model
        return []
    m = AdjustedAgreement(players, [situation(r) for r in rows], hits, [r["game_id"] for r in rows])
    order = sorted(m.players, key=lambda p: -m.adjusted(p)[0])
    lines = ["", f"Adjusted for the situation ({level} agreement; logistic regression on player, moves from the "
                 "end, final misplay run, won, players, clue tokens, strikes; 95% intervals clustered by game)",
             f"  {'':<28}{'labels':>7}{'raw':>7}{'adjusted':>10}{'interval':>15}"]
    for p in order:
        r, lo, hi = m.adjusted(p)
        lines.append(f"  {p[:28]:<28}{m.n[p]:>7}{_pct(m.raw[p]):>7}{_pct(r):>10}{_pct(lo) + '–' + _pct(hi):>15}")
    lines += ["", "  Differences of adjusted rates (row − column, points; * : 95% interval excludes 0)"]
    lines.append("  " + " " * 28 + "".join(f"{p[:13]:>15}" for p in order[1:]))
    for i, a in enumerate(order[:-1]):
        cells = []
        for j, b in enumerate(order[1:], 1):
            if j <= i:
                cells.append("")
                continue
            d, lo, hi, _ = m.difference(a, b)
            star = "*" if lo > 0 or hi < 0 else " "
            cells.append(f"{100 * d:+.0f} ({100 * lo:+.0f},{100 * hi:+.0f}){star}")
        lines.append(f"  {a[:28]:<28}" + "".join(f"{c:>15}" for c in cells))
    tests = [("all players", m.players)]
    if self_player in m.players and len(m.players) > 2:
        tests.append((f"all but {self_player}", [p for p in m.players if p != self_player]))
    lines.append("")
    for name, group in tests:
        w, df, p = m.equal_test(group)
        lines.append(f"  Equal agreement, {name}: chi2 = {w:.1f}, df = {df}, p = {p:.2g}")
    lines += ["", f"  Situation effects (odds ratio of agreeing vs the reference level, 95% interval)",
              f"  {'':<38}{'labels':>7}{'odds ratio':>12}{'interval':>15}"]
    for f, v, ref, o, lo, hi, n in m.odds_ratios():
        lines.append(f"  {f'{f}: {v} (vs {ref})'[:38]:<38}{n:>7}{o:>12.2f}{f'{lo:.2f}–{hi:.2f}':>15}")
    lines.append("  The won-game and misplay-run terms partly reflect how the players played, so the adjusted "
                 "rates are a sensitivity check, not a clean causal comparison.")
    return lines
