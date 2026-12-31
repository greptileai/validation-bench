"""Sensitivity of pooled F1 to changes across the P1/P2 boundary.

All tasks, matches and precision credits stay fixed. Counts alone constrain how
often each reviewer could have found a particular bug. They cannot identify it.
"""

from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
from itertools import combinations


@dataclass(frozen=True)
class Reviewer:
    name: str
    attempts: int  # per task
    hits: int  # pooled P0 + P1
    precision: tuple[Fraction, Fraction]  # inclusive, equal endpoints for exact counts
    unjudged: int
    by_issue: dict[str, int] | None = None  # includes P2

    def f1(self, severe: int, delta: int = 0, *, upper: bool = False) -> Fraction:
        p = self.precision[1 if upper else 0]
        h = self.hits + delta
        return Fraction(2 * h * p, h + severe * self.attempts * p)


def _minimum(n: int, x: int, y: int, hits_a: int, hits_b: int, cutoff: list[int]) -> int:
    """Minimum number of labels satisfying j < cutoff[i] given both hit totals.

    Each label gets i hits by A (0..x) and j by B (0..y). For k labels to be
    safe, dp[s] is the fewest B hits needed to keep them safe with s A hits.
    The other n-k labels can absorb at most (n-k)*x A hits. Since cutoff is
    nondecreasing, the smallest feasible s is cheapest. Spare B hits can
    always be placed without making any safe label unsafe.
    """
    if cutoff[-1] == 0:
        return 0
    if cutoff[0] > y:
        return n
    dp = [0]
    for k in range(1, n + 1):
        costs = [hits_b + 1] * (k * x + 1)
        for i, need in enumerate(cutoff):
            if need > y:
                break
            for s, cost in enumerate(dp):
                costs[s + i] = min(costs[s + i], cost + need)
        if costs[max(0, hits_a - (n - k) * x)] > hits_b:
            return n - k + 1  # any larger safe set would have a safe k-subset
        dp = costs
    return 0


def demotion_bounds(a: Reviewer, b: Reviewer, n: int, p0: int) -> tuple[int, int]:
    """Bounds on the number of P1s whose individual demotion makes B beat A."""
    x, y = a.attempts, b.attempts

    def cutoffs(favor_a: bool) -> list[int]:
        # A reversal is monotone in i and antitone in j. Extend the table
        # monotonically at impossible hit counts. The DP enforces the totals.
        left = [a.f1(n - 1, -min(i, a.hits), upper=favor_a) for i in range(x + 1)]
        right = [b.f1(n - 1, -min(j, b.hits), upper=not favor_a) for j in range(y + 1)]
        return [sum(score < rival for rival in right) for score in left]

    lower = _minimum(n, x, y, a.hits, b.hits, cutoffs(True))
    # Count non-reversals on the complementary hit grid (x-i, y-j).
    complement = [y + 1 - c for c in reversed(cutoffs(False))]
    upper = n - _minimum(n, x, y, n * x - a.hits, n * y - b.hits, complement)
    # With no per-ID hits the P0s may occupy any of the severe slots.
    return max(0, lower - p0), min(n - p0, upper)


def _pair(a: Reviewer, b: Reviewer, labels: dict[str, str], n: int, p0: int) -> dict:
    pair = {"a": a.name, "b": b.name}
    if a.f1(n) <= b.f1(n, upper=True):
        return {**pair, "status": "unresolved"}  # a tie or overlapping rounding intervals
    if a.by_issue is None:
        low, high = demotion_bounds(a, b, n, p0)
    else:
        # Job data fixes the joint hit table. No assumption of independent attempts.
        demotions, promotions = [], []
        for issue, severity in labels.items():
            if severity == "P0":
                continue
            sign = -1 if severity == "P1" else 1
            if a.f1(n + sign, sign * a.by_issue[issue]) < b.f1(n + sign, sign * b.by_issue[issue]):
                (demotions if sign < 0 else promotions).append(issue)
        pair.update(demotions=sorted(demotions), promotions=sorted(promotions))
        low = high = len(demotions)
    status = "guaranteed" if low else "possible" if high else "impossible"
    return {**pair, "status": status, "min_p1": low, "max_p1": high}


def _leader(rows: list[Reviewer], n: int, p1: int, p2: int, budget: int) -> list[dict]:
    """Conservative lower margin over all rivals and all mixes of exactly k edits."""
    a = rows[0]
    margins = []
    for k in range(min(budget, p1 + p2) + 1):
        worst, rival = None, None
        for d in range(max(0, k - p2), min(k, p1) + 1):
            u = k - d
            size = n - d + u
            if not size:
                return margins  # no severe bugs left, so recall is undefined
            # A loses as many hits as possible. B loses as few as possible
            # and finds every promoted bug. Relax the per-ID constraints even for jobs.
            score = a.f1(size, -min(a.hits, d * a.attempts))
            for b in rows[1:]:
                most = min(b.hits, (n - d) * b.attempts) + u * b.attempts
                gap = score - b.f1(size, most - b.hits, upper=True)
                if worst is None or gap < worst:
                    worst, rival = gap, b.name
        margins.append({"edits": k, "rival": rival, "gap_pp": float(100 * worst), "certified": worst > 0})
        if worst <= 0:
            break
    return margins


def report(labels: dict[str, str], reviewers: list[Reviewer], budget: int = 5) -> dict:
    """Compare one complete panel. Only strict changes of order count."""
    counts = Counter(labels.values())
    n = counts["P0"] + counts["P1"]
    if set(counts) - {"P0", "P1", "P2"}:
        raise ValueError("unexpected severity")
    if n < 2 or budget < 0:
        raise ValueError("need at least two severe labels and a nonnegative edit budget")
    if len(reviewers) < 2 or len({r.name for r in reviewers}) != len(reviewers):
        raise ValueError("expected two or more distinct configurations")
    jobs = reviewers[0].by_issue is not None
    for r in reviewers:
        if not 0 < r.precision[0] <= r.precision[1] <= 1 or r.attempts < 1 or not 0 <= r.hits <= n * r.attempts:
            raise ValueError(f"{r.name}: need positive precision and valid pooled hit counts")
        if (r.by_issue is not None) != jobs:
            raise ValueError("cannot mix aggregate and per-issue inputs")
        if r.by_issue is not None:
            if r.precision[0] != r.precision[1] or r.by_issue.keys() != labels.keys():
                raise ValueError(f"{r.name}: expected exact precision and hits for every label")
            if any(type(h) is not int or not 0 <= h <= r.attempts for h in r.by_issue.values()):
                raise ValueError(f"{r.name}: invalid per-issue counts")
            if sum(r.by_issue[i] for i, s in labels.items() if s != "P2") != r.hits:
                raise ValueError(f"{r.name}: pooled and per-issue hits disagree")
    rows = sorted(reviewers, key=lambda r: (-r.f1(n), r.name))
    pairs = [_pair(a, b, labels, n, counts["P0"]) for a, b in combinations(rows, 2)]
    margins = _leader(rows, n, counts["P1"], counts["P2"], budget)
    return {
        "severe": n,
        "labels": dict(counts),
        "reviewers": [
            {
                "name": r.name,
                "attempts": r.attempts,
                "hits": r.hits,
                "precision": [str(p) for p in r.precision],
                "unjudged": r.unjudged,
            }
            for r in rows
        ],
        "summary": dict(Counter(p["status"] for p in pairs)),
        "pairs": pairs,
        "leader": rows[0].name if margins[0]["certified"] else None,
        "margins": margins if margins[0]["certified"] else [],
    }
