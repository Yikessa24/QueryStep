"""Case-level estimands with paired, cluster-resampled uncertainty.

All rows belonging to a sampled cluster travel together, including every
mutation, profile, repeat and matched arm. Ratios are ratios of totals (micro),
not averages of ratios. Resample labels must represent the dependence structure.
"""

from math import ceil, expm1, log1p
from statistics import NormalDist

import numpy as np


def planning(margins=(.05, .03, .02), confidence=.95, event_bounds=(.05, .01, .005)):
    """Planning illustrations under iid Bernoulli sampling, not evaluation gates."""
    if not 0 < confidence < 1 or not all(0 < x < 1 for x in (*margins, *event_bounds)):
        raise ValueError("Confidence, margins and upper bounds must be strictly between 0 and 1.")
    z = NormalDist().inv_cdf((1+confidence)/2)
    return {"confidence": confidence,
            "worst_case_normal_approximation": {str(e): ceil(.25*(z/e)**2) for e in margins},
            "zero_events_exact_one_sided": {str(p): ceil(log1p(-confidence)/log1p(-p)) for p in event_bounds},
            "zero_events_upper_bound_examples": {
                str(n): -expm1(log1p(-confidence)/n) for n in (12, 28, 40, 100, 299)},
            "assumption": "Independent Bernoulli trials. Repeats, related questions and mutations do not qualify."}


def summarize_values(values):
    values = list(values)
    valid = np.asarray([v for v in values if v is not None], dtype=float)
    if not np.isfinite(valid).all():
        raise ValueError("A metric must be finite or null.")
    keys = ("mean", "p50", "p95", "p99")
    amounts = [np.mean(valid), *np.percentile(valid, [50, 95, 99])] if len(valid) else []
    return {"n": len(valid), "missing": len(values)-len(valid),
            **{k: round(float(v), 4) if v is not None else None
               for k, v in zip(keys, amounts or [None]*4, strict=True)}}


class Grouped:
    """Percentile bootstrap with uniform draws over observed clusters."""

    def __init__(self, labels, *, draws=5000, seed=3407):
        self.labels = list(labels)
        if not self.labels or any(key is None for key in self.labels) or draws < 100:
            raise ValueError("Provide cluster labels and at least 100 draws.")
        ids = {}
        self._indices = np.array([ids.setdefault(k, len(ids)) for k in self.labels])
        self.clusters = len(ids)
        self.draws = draws
        self.seed = seed

    def _array(self, values):
        arr = np.asarray(list(values), dtype=float)
        if arr.shape != (len(self.labels),) or not np.isfinite(arr).all():
            raise ValueError("One finite observation per row is required.")
        return arr

    def _weights(self):
        # Bounded memory even when an outcome file contains thousands of learners.
        rng = np.random.default_rng(self.seed)
        count = self.clusters
        size = max(1, min(512, 1_000_000 // count))
        prob = np.full(count, 1.0/count)
        for i in range(0, self.draws, size):
            yield rng.multinomial(count, prob, size=min(size, self.draws-i))

    def _result(self, point, samples, support):
        valid = samples[np.isfinite(samples)]
        usable = point is not None and support >= 2 and len(valid) >= .95*self.draws
        degenerate = usable and bool(np.ptp(valid) < 1e-12)
        ci = [round(float(x), 7) for x in np.percentile(valid, [2.5, 97.5])] if usable else None
        if point is None:
            status = "undefined"
        elif support < 2:
            status = "one_cluster"
        elif not usable:
            status = "sparse_denominator"
        elif degenerate:
            status = "degenerate"
        elif support < 10:
            status = "few_clusters"
        else:
            status = "descriptive"
        return {"value": round(float(point), 7) if point is not None else None,
                "ci95": ci, "support_clusters": int(support), "status": status,
                "valid_draws": len(valid)}

    def ratio(self, numerators, denominators=None):
        x = self._array(numerators)
        y = self._array(denominators) if denominators is not None else np.ones_like(x)
        if np.any(y < 0) or np.any((y == 0) & (x != 0)):
            raise ValueError("Invalid denominator or nonzero numerator outside support.")
        num = np.bincount(self._indices, weights=x)
        den = np.bincount(self._indices, weights=y)
        total = float(den.sum())
        point = float(num.sum()) / total if total else None
        samples = []
        for counts in self._weights():
            bottom = np.sum(counts*den, axis=1)
            top = np.sum(counts*num, axis=1)
            samples.append(np.divide(top, bottom, where=bottom != 0, out=np.full(len(counts), np.nan)))
        result = self._result(point, np.concatenate(samples), np.count_nonzero(den))
        return {**result, "numerator": round(float(num.sum()), 7), "denominator": total}

    def difference(self, treatment, control):
        """Paired mean difference. Reject missing values unless callers form explicit pairs."""
        x, y = self._array(treatment), self._array(control)
        delta = x-y
        return {**self.ratio(delta), "larger": int(np.sum(delta > 0)), "smaller": int(np.sum(delta < 0)),
                "same": int(np.sum(delta == 0))}

    def quantile_difference(self, treatment, control, p):
        """Difference of marginal quantiles, resampling *paired* clusters, with linear interpolation."""
        if not 0 <= p <= 1:
            raise ValueError("Invalid quantile.")
        arrays = self._array(treatment), self._array(control)
        orders = [np.argsort(x) for x in arrays]

        def estimates(weights, x, order):
            cumulative = np.cumsum(weights[:, self._indices[order]], axis=1)
            position = (cumulative[:, -1]-1)*p
            lo = np.sum(cumulative <= np.floor(position)[:, None], axis=1)
            hi = np.sum(cumulative <= np.ceil(position)[:, None], axis=1)
            fraction = position - np.floor(position)
            return x[order[lo]]*(1-fraction)+x[order[hi]]*fraction

        deltas = [estimates(w, arrays[0], orders[0])-estimates(w, arrays[1], orders[1]) for w in self._weights()]
        point = np.quantile(arrays[0], p)-np.quantile(arrays[1], p)
        return self._result(point, np.concatenate(deltas), self.clusters)
