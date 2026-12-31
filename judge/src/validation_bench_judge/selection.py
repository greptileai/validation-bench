"""Which reviewer wins for every possible completion of the missing precision verdicts?"""

from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path


@dataclass
class Candidate:
    job: Path
    reviewer: str
    hits: int
    issues: int
    comments: int
    credited: int
    pending: Counter[str]  # claim ID -> occurrences across all attempts

    def score(self, extra: int) -> Fraction:
        """Pooled P0/P1 F1 if exactly this many more comment occurrences earn credit."""
        positives = self.credited + extra
        if not self.issues or not self.comments or not (self.hits or positives):
            raise ValueError(f"{self.job}/{self.reviewer}: F1 can be undefined")
        return Fraction(2 * self.hits * positives, self.hits * self.comments + self.issues * positives)

    @property
    def lower(self) -> Fraction:
        return self.score(0)

    @property
    def upper(self) -> Fraction:
        return self.score(self.pending.total())


def margin(a: Candidate, b: Candidate) -> Fraction:
    """Smallest possible F1(a) - F1(b). A shared claim gets one verdict within a job."""
    shared = a.pending.keys() & b.pending.keys() if a.job == b.job else set()
    if not shared:
        return a.lower - b.upper

    # Reject a's private claims and accept b's. For each attainable shared credit
    # for a, keep only the largest credit for b, since F1 is monotone in credit.
    private = b.pending.total() - sum(b.pending[k] for k in shared)
    best = {0: private}
    # Most claims have the same multiplicities (1, 1). Split each group
    # into blocks 1, 2, 4, ..., remainder, preserving every possible count.
    weights = Counter((a.pending[k], b.pending[k]) for k in shared)
    for (x, y), count in weights.items():
        size = 1
        while count:
            take = min(size, count)
            for left, right in list(best.items()):
                credit = left + x * take
                best[credit] = max(best.get(credit, 0), right + y * take)
            count -= take
            size *= 2
    return min(a.score(left) - b.score(right) for left, right in best.items())


def decide(candidates: list[Candidate]) -> tuple[Candidate | None, Path | None]:
    """Return a certified winner, the next whole job to judge, or (None, None) for a tie."""
    if len(candidates) < 2:
        raise ValueError("need at least two reviewers")
    # Rejecting every pending claim is a possible completion. Only its leader
    # can be strictly first under *every* completion.
    leader = max(candidates, key=lambda c: c.lower)
    rivals = [c for c in candidates if c is not leader and c.upper >= leader.lower and margin(leader, c) <= 0]
    if not rivals:
        return leader, None
    unsettled = [c for c in [leader, *rivals] if c.lower < c.upper]
    if not unsettled:
        return None, None
    return None, max(unsettled, key=lambda c: c.upper).job
