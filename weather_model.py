"""
Probability that a day's reported high lands in a market's range, such as "56° to 57°".

Highs are reported in whole degrees, so "56 to 57" means the true high was between 55.5 and
57.5. Two ways to estimate it:

  bucket_prob_normal(mean, sd, lo, hi)      forecast high +/- typical forecast error (a bell curve)
  bucket_prob_ensemble(values, lo, hi)      many model runs, each smoothed into a small bell curve

Both accept floor=: the highest temperature already reported today. The high can't end below
it, so the chance is worked out only over highs at or above the floor.

Compare the result with the market: a YES price of 12¢ means the market says 12%.
"""

import math


def normal_cdf(x, mean, sd):
    return 0.5 * (1 + math.erf((x - mean) / (sd * math.sqrt(2))))


def _interval(lo, hi):
    """Reported whole degrees lo..hi -> true-temperature interval [lo-0.5, hi+0.5).
    None means open-ended ('90° or above', 'below 40°')."""
    a = -math.inf if lo is None else lo - 0.5
    b = math.inf if hi is None else hi + 0.5
    return a, b


def bucket_prob_normal(mean, sd, lo, hi, floor=None):
    """P(reported high in lo..hi) if the true high ~ Normal(mean, sd), given high >= floor."""
    if sd <= 0:
        raise ValueError("sd must be positive")
    a, b = _interval(lo, hi)
    cdf = lambda x: 0.0 if x == -math.inf else 1.0 if x == math.inf else normal_cdf(x, mean, sd)
    if floor is None:
        return max(0.0, cdf(b) - cdf(a))
    f = floor - 0.5                                  # reported floor of 57 means the true max >= 56.5
    if b <= f:
        return 0.0
    above = 1 - cdf(f)
    if above <= 1e-12:                               # forecast far below what's already happened
        return 1.0 if a <= f < b else 0.0
    return max(0.0, cdf(b) - cdf(max(a, f))) / above


def bucket_prob_ensemble(values, lo, hi, floor=None, smooth_sd=1.5, bias=0.0):
    """Average of small bell curves around each ensemble member (plus any known bias).
    smooth_sd covers both model error and the gap between grid and airport temperatures;
    tune it from logged forecasts versus actual highs."""
    vals = [v + bias for v in values if v is not None]
    if not vals:
        raise ValueError("no ensemble values")
    if floor is None:
        return sum(bucket_prob_normal(v, smooth_sd, lo, hi) for v in vals) / len(vals)
    f = floor - 0.5
    a, b = _interval(lo, hi)
    if b <= f:
        return 0.0
    num = den = 0.0
    for v in vals:
        above = 1 - normal_cdf(f, v, smooth_sd)
        num += max(0.0, normal_cdf(b, v, smooth_sd) - normal_cdf(max(a, f), v, smooth_sd)) if b != math.inf \
            else 1 - normal_cdf(max(a, f), v, smooth_sd)
        den += above
    if den <= 1e-12:
        return 1.0 if a <= f < b else 0.0
    return num / den


def brier(probs, outcomes):
    """Mean squared error of probability forecasts against what happened (1 or 0). Lower is better;
    compare your model's score with the market's prices on the same questions."""
    pairs = list(zip(probs, outcomes))
    return sum((p - o) ** 2 for p, o in pairs) / len(pairs)
