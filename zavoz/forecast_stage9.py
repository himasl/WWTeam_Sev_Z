"""Daily, point-in-time evaluation for the Yana shadow pilot."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from math import isfinite, sqrt
from statistics import mean

from .domain import InvalidInput
from .forecast import DAY, Level
from .forecast_stage5 import GaugeSeries, fit_ridge, predict

START = date(2024, 1, 1)
VALIDATION = date(2025, 1, 1)
TEST = date(2026, 1, 1)
END = date(2026, 12, 5)
HORIZONS = (1, 2, 3)
GAUGES = {
    "yana-nizhneyansk": "Нижнеянск", "yana-severny": "Северный",
    "yana-ust-kuyga": "Усть-Куйга",
}
HYDRO_MODELS = ("persistence", "local_drift", "ridge_ar", "hist_gradient_boosting")
ICE_MODELS = ("ice_persistence", "logistic_regression", "hist_gradient_boosting_classifier")


@dataclass(frozen=True)
class DailyIce:
    station: str
    observed: date
    published: date
    state: str
    hazardous: bool
    source: str


@dataclass(frozen=True)
class DailyWeather:
    observed: date
    published: date
    air_c: float
    snowfall_cm: float
    precipitation_mm: float
    wind_kmh: float
    source: str


class WeatherHistory:
    """Issued daily features. Reanalysis rows without a publication date cannot enter."""
    def __init__(self, rows):
        self.rows = {}
        for row in rows:
            if (row.observed > row.published or not row.source or row.observed in self.rows
                    or not all(isfinite(value) for value in (row.air_c, row.snowfall_cm,
                                                             row.precipitation_mm, row.wind_kmh))
                    or min(row.snowfall_cm, row.precipitation_mm, row.wind_kmh) < 0):
                raise InvalidInput("invalid or ambiguous weather publication")
            self.rows[row.observed] = row

    def features(self, cut):
        window = [self.rows.get(cut - offset * DAY) for offset in range(7)]
        if any(row is None or row.published > cut for row in window):
            return None
        now = window[0]
        thaw = sum(max(0, row.air_c) for row in window)
        freeze = sum(max(0, -row.air_c) for row in window)
        return (now.air_c, now.snowfall_cm, now.precipitation_mm, now.wind_kmh, thaw, freeze)


def _historical_pairs(gauge, horizon, weather, *, train_before=VALIDATION):
    result = []
    for available, issue, features, label in gauge.training_pairs(horizon):
        if START <= issue and issue + horizon * DAY < train_before and available < train_before:
            extra = weather.features(issue) if weather else ()
            if extra is not None:
                result.append((available, issue, (*features, *extra), label))
    return sorted(result)


def _water_models(gauge, horizon, weather, *, train_before=VALIDATION):
    pairs = _historical_pairs(gauge, horizon, weather, train_before=train_before)
    ridge = fit_ridge(pairs)
    if len(pairs) < 40:
        return ridge, None
    try:
        from sklearn.ensemble import HistGradientBoostingRegressor
    except ModuleNotFoundError as error:
        if error.name != "sklearn":
            raise
        return ridge, None
    boost = HistGradientBoostingRegressor(max_iter=60, max_leaf_nodes=7, random_state=9,
                                         early_stopping=False)
    return ridge, boost.fit([row[2] for row in pairs], [row[3] for row in pairs])


def _water_predictions(gauge, issue, day, models, *, depth=False, weather=None):
    ridge, boost = models
    level, features = gauge.features(issue)
    available = predict(level, features, day, None)
    extra = weather.features(issue) if weather else ()
    if features is not None and extra is not None:
        learned = (*features, *extra)
        if ridge is not None:
            available["ridge_ar"] = float(level + ridge["offset"] + sum(
                x * w for x, w in zip(learned, ridge["slope"], strict=True)))
        if boost is not None:
            available[HYDRO_MODELS[-1]] = float(level + boost.predict([learned])[0])
    return {key: value for key, value in available.items() if isfinite(value) and (not depth or value >= 0)}


def regression_metrics(pairs):
    if not pairs:
        return {"status": "unavailable", "n": 0}
    errors = [predicted - observed for observed, predicted in pairs]
    return {"status": "evaluated", "n": len(errors), "mae": mean(map(abs, errors)),
            "rmse": sqrt(mean(error**2 for error in errors)), "bias": mean(errors)}


def _phase_backtest(gauge, horizon, models, start, end, *, depth, weather):
    rows = []
    for issue in gauge.origins:
        target = issue + DAY * horizon
        labels = gauge.revisions.get(target)
        if not (start <= issue <= target <= end and labels and labels[0].published <= END):
            continue
        values = _water_predictions(gauge, issue, horizon, models, depth=depth, weather=weather)
        if values:
            rows.append((labels[0].value, values))
    individual = {model: regression_metrics([(actual, values[model]) for actual, values in rows
                                             if model in values]) for model in HYDRO_MODELS}
    active = [model for model, values in individual.items() if values["n"]]
    common = [(actual, values) for actual, values in rows if all(model in values for model in active)]
    return {"individual": individual, "common": {model: regression_metrics(
        [(actual, values[model]) for actual, values in common]) for model in active}}


def water_backtest(gauge, *, depth=False, weather=None):
    result = {}
    for h in HORIZONS:
        models = _water_models(gauge, h, weather)
        result[str(h)] = {
            "training_pairs": len(_historical_pairs(gauge, h, weather)),
            "validation_2025": _phase_backtest(gauge, h, models, VALIDATION, TEST - DAY, depth=depth, weather=weather),
            "archive_2026": _phase_backtest(gauge, h, models, TEST, END, depth=depth, weather=weather),
        }
    return result


def water_trajectory(gauge, issue, horizon, *, depth=False, weather=None, train_before=VALIDATION):
    if type(horizon) is not int or horizon not in HORIZONS or not START <= issue <= END:
        raise InvalidInput("stage 9 requires a cut in 2024–2026 and horizon 1–3")
    points = []
    for h in range(1, horizon + 1):
        models = (_water_models(gauge, h, weather, train_before=train_before)
                  if gauge is not None and issue >= train_before else (None, None))
        found = _water_predictions(gauge, issue, h, models, depth=depth, weather=weather) if gauge is not None else {}
        points.append({"horizon_days": h, "target_date": (issue + h * DAY).isoformat(),
                       "models": {model: {"status": "available", "point_cm": found[model]}
                                  if model in found else {"status": "unavailable", "point_cm": None}
                                  for model in HYDRO_MODELS}})
    return points


def _ice_examples(rows, horizon):
    by_day = defaultdict(list)
    for row in rows:
        if row.observed > row.published or not row.source or type(row.hazardous) is not bool or not row.state:
            raise InvalidInput("invalid daily ice observation")
        by_day[row.observed].append(row)
    if len({row.station for row in rows}) > 1:
        raise InvalidInput("ice series must contain one gauge or reach")
    for items in by_day.values():
        items.sort(key=lambda row: row.published)
        if len({row.published for row in items}) != len(items):
            raise InvalidInput("duplicate daily ice publication")
    for issue in sorted(by_day):
        target = issue + DAY * horizon
        if target not in by_day:
            continue
        current = next((row for row in reversed(by_day[issue]) if row.published <= issue), None)
        if current is not None:
            yield issue, current, by_day[target][0]


def _ice_metrics(actual, states, probabilities):
    if not actual:
        return {"status": "unavailable", "n": 0}
    predicted = [p >= 0.5 for p in probabilities]
    tn, fp, fn, tp = (sum((a, b) == pair for a, b in zip(actual, predicted))
                      for pair in ((False, False), (False, True), (True, False), (True, True)))
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    pr_auc = None
    if 0 < sum(actual) < len(actual):
        ranked = sorted(set(probabilities), reverse=True)
        by_score = {score: [0, 0] for score in ranked}
        for label, score in zip(actual, probabilities):
            by_score[score][0] += int(label)
            by_score[score][1] += 1
        hits = retrieved = 0
        last_recall, last_precision, pr_auc = 0, 1, 0.0
        for score in ranked:
            positive, total = by_score[score]
            hits += positive
            retrieved += total
            cur_recall, cur_precision = hits / sum(actual), hits / retrieved
            pr_auc += (cur_recall - last_recall) * (cur_precision + last_precision) / 2
            last_recall, last_precision = cur_recall, cur_precision
    return {"status": "evaluated", "n": len(actual), "precision": precision, "recall": recall,
            "f1": 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None,
            "confusion_matrix": [[tn, fp], [fn, tp]], "pr_auc": pr_auc,
            "brier": mean((float(a) - p)**2 for a, p in zip(actual, probabilities)),
            "state_accuracy": mean(states)}


def _ice_model_predictions(training, records, *, weather, gauge):
    result = {}
    if len(training) < 40 or not records:
        return result
    from sklearn.compose import ColumnTransformer
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import OneHotEncoder

    def features(day, row):
        meteorology = weather.features(day) if weather else ()
        if meteorology is None:
            return None
        level, changes = gauge.features(day) if gauge else (None, None)
        if gauge and changes is None:
            return None
        return [row.state, int(row.hazardous), *meteorology, *([level, *changes] if gauge else [])]

    examples = [(x, target) for day, current, target in training if (x := features(day, current)) is not None]
    if len(examples) < 40:
        return result
    x = [row for row, _ in examples]
    targets = [[target.state for _, target in examples], [target.hazardous for _, target in examples]]
    if any(len(set(values)) < 2 for values in targets):
        return result
    indices, evidence = [], []
    for index, (day, current) in enumerate(records):
        if (row := features(day, current)) is not None:
            indices.append(index)
            evidence.append(row)
    if not evidence:
        return result
    for model, factory in (
        ("logistic_regression", lambda: LogisticRegression(max_iter=500, random_state=9)),
        ("hist_gradient_boosting_classifier", lambda: HistGradientBoostingClassifier(
            max_iter=60, max_leaf_nodes=7, early_stopping=False, random_state=9)),
    ):
        def train(values):
            transform = ColumnTransformer([
                ("state", OneHotEncoder(handle_unknown="ignore", sparse_output=False), [0]),
                ("hazard", OneHotEncoder(handle_unknown="ignore", sparse_output=False), [1]),
            ], remainder="passthrough")
            return make_pipeline(transform, factory()).fit(x, values)

        state = train(targets[0]).predict(evidence)
        hazard = train(targets[1]).predict_proba(evidence)[:, 1]
        result[model] = dict(zip(indices, ((s, float(p)) for s, p in zip(state, hazard)), strict=True))
    return result


def ice_trajectory(rows, issue, horizon, *, weather=None, gauge=None):
    """Forecast state and danger from explicit daily readings, never from event bounds."""
    if type(horizon) is not int or horizon not in HORIZONS or not START <= issue <= END:
        raise InvalidInput("stage 9 requires a cut in 2024–2026 and horizon 1–3")
    visible = tuple(row for row in rows if row.published <= issue)
    current = max((row for row in visible if row.observed == issue),
                  key=lambda row: row.published, default=None)
    result = []
    for h in range(1, horizon + 1):
        training = [pair for pair in _ice_examples(visible, h)
                    if issue >= VALIDATION and START <= pair[0] and pair[2].published < VALIDATION]
        predicted = _ice_model_predictions(training, [(issue, current)], weather=weather, gauge=gauge) if current else {}
        if current:
            predicted["ice_persistence"] = {0: (current.state, float(current.hazardous))}
        models = {}
        for name in ICE_MODELS:
            state, probability = predicted.get(name, {}).get(0, (None, None))
            models[name] = {"status": "available" if state is not None else "unavailable",
                            "ice_state": state, "hazardous_ice_probability": probability}
        result.append({"horizon_days": h, "target_date": str(issue + h * DAY), "models": models})
    return result


def ice_backtest(rows, *, weather=None, gauge=None):
    rows = tuple(rows)
    result = {}
    for h in HORIZONS:
        pairs = list(_ice_examples(rows, h))
        training = [pair for pair in pairs if START <= pair[0] and pair[2].published < VALIDATION]
        result[str(h)] = {"training_pairs": len(training)}
        for phase, start, stop in (("validation_2025", VALIDATION, TEST - DAY), ("archive_2026", TEST, END)):
            records = [pair for pair in pairs if start <= pair[0] and pair[2].observed <= stop and pair[2].published <= END]
            values = _ice_model_predictions(training, [(day, current) for day, current, _ in records],
                                            weather=weather, gauge=gauge)
            values["ice_persistence"] = {i: (current.state, float(current.hazardous))
                                         for i, (_, current, _) in enumerate(records)}
            selections = {"all": list(range(len(records))), "transition": [
                i for i, (_, current, target) in enumerate(records) if current.state != target.state]}
            report = {}
            for subset, indices in selections.items():
                cohort = {}
                for model in ICE_MODELS:
                    available = values.get(model, {})
                    paired = [i for i in indices if i in available]
                    cohort[model] = _ice_metrics([records[i][2].hazardous for i in paired],
                                                 [available[i][0] == records[i][2].state for i in paired],
                                                 [available[i][1] for i in paired])
                report[subset] = cohort
            result[str(h)][phase] = report
    return result
