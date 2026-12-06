"""The situation-adjusted agreement model (hanabi_data/agreement_model.py), on simulated labels."""
import random

import numpy as np
import pytest

from hanabi_data.agreement_model import AdjustedAgreement, Design, adjusted_report, chi2_sf, fit_logistic, situation


def simulate(n_games, player_effect, hard_share, seed=0, per_game=10):
    """Labels from games of one player each. A 'hard' position halves the odds of agreeing; `hard_share`
    gives each player's share of hard positions, `player_effect` their log-odds shift. Games add noise."""
    rng = random.Random(seed)
    players, factors, hits, games = [], [], [], []
    for g in range(n_games):
        p = sorted(player_effect)[g % len(player_effect)]
        game_shift = rng.gauss(0, 0.3)
        for _ in range(per_game):
            hard = rng.random() < hard_share[p]
            logit = 0.8 + player_effect[p] - 1.5 * hard + game_shift
            players.append(p)
            factors.append({"position": "hard" if hard else "easy"})
            hits.append(rng.random() < 1 / (1 + np.exp(-logit)))
            games.append(g)
    return players, factors, hits, games


def test_chi2_sf_matches_known_critical_values():
    for x, df in ((3.841, 1), (5.991, 2), (7.815, 3), (9.488, 4), (11.070, 5)):
        assert chi2_sf(x, df) == pytest.approx(0.05, abs=2e-4)
    assert chi2_sf(0, 3) == 1.0 and chi2_sf(50, 2) < 1e-10


def test_logistic_recovers_coefficients():
    rng = np.random.default_rng(0)
    X = np.column_stack([np.ones(20000), rng.integers(0, 2, 20000), rng.integers(0, 2, 20000)])
    y = (rng.random(20000) < 1 / (1 + np.exp(-(X @ [0.5, -1.0, 0.7])))).astype(float)
    assert fit_logistic(X, y) == pytest.approx([0.5, -1.0, 0.7], abs=0.08)


def test_reference_level_is_the_most_common():
    d = Design([{"f": "a"}, {"f": "b"}, {"f": "b"}, {"f": "c"}])
    assert d.ref["f"] == "b" and d.columns == [("intercept", None), ("f", "a"), ("f", "c")]
    assert d.matrix([{"f": "b"}, {"f": "c"}]).tolist() == [[1, 0, 0], [1, 0, 1]]


def test_situation_explains_a_raw_difference():
    """Equal players, but A gets mostly hard positions: the raw rates differ, the adjusted ones don't."""
    sim = simulate(300, {"A": 0.0, "B": 0.0}, {"A": 0.8, "B": 0.2})
    m = AdjustedAgreement(*sim)
    assert m.raw["B"] - m.raw["A"] > 0.15
    d, lo, hi, p = m.difference("B", "A")
    assert lo < 0 < hi and abs(d) < 0.06
    assert m.equal_test(["A", "B"])[2] > 0.05


def test_a_real_player_difference_survives_adjustment():
    sim = simulate(300, {"A": 0.0, "B": 0.0, "C": 1.0}, {"A": 0.5, "B": 0.5, "C": 0.5})
    m = AdjustedAgreement(*sim)
    d, lo, hi, p = m.difference("C", "A")
    assert lo > 0 and p < 0.001
    assert m.equal_test(["A", "B", "C"])[2] < 0.001
    assert m.equal_test(["A", "B"])[2] > 0.05


def test_interval_covers_the_truth_and_clustering_widens_it():
    players, factors, hits, games = simulate(200, {"A": 0.0, "B": 0.0}, {"A": 0.5, "B": 0.5}, seed=3, per_game=20)
    clustered = AdjustedAgreement(players, factors, hits, games)
    naive = AdjustedAgreement(players, factors, hits, list(range(len(hits))))
    width = lambda m: m.adjusted("A")[2] - m.adjusted("A")[1]
    assert width(clustered) > width(naive)
    d, lo, hi, _ = clustered.difference("A", "B")
    assert lo < 0 < hi


def row(player, game, tte=10, clues=4, n=3):
    return {"player": player, "game_id": game, "board": {"clues": clues, "strikes": 0},
            "meta": {"players": ["x"] * n, "turns_to_end": tte, "misplay_run_to_end": False, "won": False}}


def test_situation_levels():
    assert situation(row("a", 1, tte=0, clues=0, n=2)) == {
        "moves from the end": "last", "final misplay run": "no", "game": "lost", "players": "2",
        "clue tokens": "0", "strikes": "0"}
    assert situation(row("a", 1, tte=2, clues=8, n=5))["moves from the end"] == "2-3"
    assert situation(row("a", 1, tte=2, clues=8, n=5))["players"] == "4-5"


def test_report_section():
    rng = random.Random(0)
    rows = [row(p, g * 2 + (p == "b"), tte=rng.randint(0, 20), clues=rng.randint(0, 8))
            for g in range(30) for p in ("a", "b", "c") for _ in range(5)]
    hits = [rng.random() < 0.6 for _ in rows]
    lines = adjusted_report(rows, hits, self_player="a")
    assert any(l.startswith("  Equal agreement, all players") for l in lines)
    assert any(l.startswith("  Equal agreement, all but a") for l in lines)
    assert adjusted_report(rows, [True] * len(rows)) == []
    assert adjusted_report([r for r in rows if r["player"] == "a"], hits[:1] * 150) == []
