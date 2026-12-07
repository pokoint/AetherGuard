import math
import statistics


def _dynamic_sensitivity(price: float) -> float:
    if price < 5.0:
        return 0.015
    if price < 50.0:
        return 0.008
    return 0.004


def calculate_trend_robust(
    prices,
    trend_sensitivity: float = 0.005,
    min_abs_slope: float = 0.005,
    use_dynamic_sensitivity: bool = False,
):
    data = [float(p) for p in (prices or [])]
    if len(data) < 3:
        return 0
    median = statistics.median(data)
    if not math.isfinite(median) or median <= 0:
        y = data
    else:
        filtered_data = [v for v in data if abs(v - median) / median < 0.3]
        y = data if len(filtered_data) < 3 else filtered_data
    n = len(y)
    if n < 3:
        return 0
    mx = (n - 1) / 2.0
    my = sum(y) / n
    denom = sum((i - mx) ** 2 for i in range(n))
    slope = sum((i - mx) * (v - my) for i, v in enumerate(y)) / denom if denom > 0 else 0.0
    intercept = my - slope * mx
    base_price = intercept if intercept > 0 else my
    if base_price <= 0 or not math.isfinite(base_price):
        return 0
    if use_dynamic_sensitivity:
        trend_sensitivity = _dynamic_sensitivity(base_price)
    relative_slope = slope / base_price
    if relative_slope > trend_sensitivity and slope > min_abs_slope:
        return 1
    if relative_slope < -trend_sensitivity and slope < -min_abs_slope:
        return -1
    return 0
