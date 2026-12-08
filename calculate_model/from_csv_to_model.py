"""Train and validate the player-level logarithmic Elo model."""

import json
import os
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.optimize import curve_fit

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "calculate_model" / "data"

TRAIN_CSV_PATH = DATA_DIR / "dataset_train.csv"
VALIDATION_CSV_PATH = DATA_DIR / "dataset_validation.csv"
MODEL_PATH = PROJECT_ROOT / "common_datas" / "model_coeffs.json"

MIN_ELO = 1400
MAX_ELO = 2600

ALPHA_MIN = 0.0
ALPHA_MAX = 0.1
ALPHA_STEP = 0.001

MAX_RMSE_IMPROVEMENT = 15.0
MAX_PLAYABLE_MOVES = 5


# ---------------------------------------------------------------------------
# Mathematical model
# ---------------------------------------------------------------------------


def logarithmic_model(loss, a, b):
    """Map a player's corrected mean loss to an estimated Elo."""
    return a * np.log(loss) + b


def corrected_move_losses(df, alpha):
    """Correct each move loss according to the number of playable moves."""
    denominator = 1.0 - alpha * df["PlayableMovesCount"]

    if (denominator <= 0).any():
        raise ValueError(
            f"Invalid correction denominator for alpha={alpha:.3f}. "
            "Check PlayableMovesCount and the alpha range."
        )

    return df["WinRateLoss"] / denominator


# ---------------------------------------------------------------------------
# Dataset preparation
# ---------------------------------------------------------------------------


def load_dataset(csv_path):
    """Load move-level observations and validate their values."""
    df = pd.read_csv(csv_path)

    required_columns = {
        "PlayerKey",
        "Elo",
        "WinRateLoss",
        "PlayableMovesCount",
    }
    missing_columns = required_columns - set(df.columns)

    if missing_columns:
        raise ValueError(
            f"Missing columns in {csv_path}: {sorted(missing_columns)}"
        )

    df = df.dropna(subset=list(required_columns)).copy()

    if df.empty:
        raise ValueError(f"No usable observations in {csv_path}.")

    df["PlayerKey"] = df["PlayerKey"].astype(str)

    for column in ("Elo", "WinRateLoss", "PlayableMovesCount"):
        df[column] = pd.to_numeric(df[column], errors="raise")

    if not np.isfinite(df[["Elo", "WinRateLoss", "PlayableMovesCount"]]).all().all():
        raise ValueError(f"Non-finite numerical value in {csv_path}.")

    if (df["WinRateLoss"] < 0).any():
        raise ValueError("WinRateLoss cannot be negative.")

    if (df["PlayableMovesCount"] < 0).any():
        raise ValueError("PlayableMovesCount cannot be negative.")

    if (df["PlayableMovesCount"] > MAX_PLAYABLE_MOVES).any():
        raise ValueError(
            f"PlayableMovesCount exceeds {MAX_PLAYABLE_MOVES}. "
            "The extraction definition may have changed."
        )

    if not np.allclose(
        df["PlayableMovesCount"],
        np.round(df["PlayableMovesCount"]),
    ):
        raise ValueError("PlayableMovesCount must contain integer values.")

    # Keep the full selected Elo interval, including 2600.
    df = df[df["Elo"].between(MIN_ELO, MAX_ELO, inclusive="both")].copy()

    if df.empty:
        raise ValueError(f"No observations in the Elo range [{MIN_ELO}, {MAX_ELO}].")

    # A PlayerKey must always refer to one target Elo.
    elo_counts = df.groupby("PlayerKey")["Elo"].nunique()
    inconsistent_players = elo_counts[elo_counts > 1]

    if not inconsistent_players.empty:
        raise ValueError(
            "Some PlayerKeys are associated with multiple Elo values: "
            f"{inconsistent_players.index.tolist()[:10]}"
        )

    return df


def load_datasets():
    """Load both splits and check that players are disjoint."""
    df_train = load_dataset(TRAIN_CSV_PATH)
    df_validation = load_dataset(VALIDATION_CSV_PATH)

    train_players = set(df_train["PlayerKey"])
    validation_players = set(df_validation["PlayerKey"])

    overlap = train_players & validation_players
    if overlap:
        raise ValueError(
            f"Player leakage detected: {len(overlap)} PlayerKeys occur "
            "in both datasets."
        )

    print(f"Training players: {len(train_players)}")
    print(f"Validation players: {len(validation_players)}")

    return df_train, df_validation


def aggregate_players(df, alpha):
    """
    Return one observation per player.

    Every move from every selected game contributes equally to that player's
    corrected mean loss:
        mean(WinRateLoss_i / (1 - alpha * PlayableMovesCount_i))
    """
    corrected_losses = corrected_move_losses(df, alpha)

    player_data = (
        df.assign(CorrectedMoveLoss=corrected_losses)
        .groupby("PlayerKey", as_index=False)
        .agg(
            Elo=("Elo", "first"),
            MeanCorrectedLoss=("CorrectedMoveLoss", "mean"),
            MoveCount=("CorrectedMoveLoss", "size"),
        )
    )

    # The logarithm is defined only for strictly positive mean losses.
    usable_players = player_data["MeanCorrectedLoss"] > 0
    excluded = int((~usable_players).sum())

    return player_data.loc[usable_players].copy(), excluded


# ---------------------------------------------------------------------------
# Regression and alpha optimization
# ---------------------------------------------------------------------------


def fit_model(player_data):
    """Fit the logarithmic regression on one observation per player."""
    if len(player_data) < 3:
        return None

    x_data = player_data["MeanCorrectedLoss"].to_numpy(dtype=float)
    y_data = player_data["Elo"].to_numpy(dtype=float)

    try:
        coefficients, _ = curve_fit(
            logarithmic_model,
            x_data,
            y_data,
            maxfev=10_000,
        )
    except (RuntimeError, ValueError, FloatingPointError):
        return None

    a, b = map(float, coefficients)

    # A higher loss must correspond to a lower estimated Elo.
    if not np.isfinite(a) or not np.isfinite(b) or a >= 0:
        return None

    return a, b


def calculate_rmse(player_data, coefficients):
    """Calculate RMSE with one equally weighted contribution per player."""
    a, b = coefficients

    x_data = player_data["MeanCorrectedLoss"].to_numpy(dtype=float)
    y_data = player_data["Elo"].to_numpy(dtype=float)

    predictions = logarithmic_model(x_data, a, b)
    return float(np.sqrt(np.mean((y_data - predictions) ** 2)))


def evaluate_alpha(df_train, alpha):
    """Fit and score one alpha using training players only."""
    player_data, excluded = aggregate_players(df_train, alpha)
    coefficients = fit_model(player_data)

    if coefficients is None:
        return None

    return {
        "alpha": float(alpha),
        "coefficients": coefficients,
        "rmse": calculate_rmse(player_data, coefficients),
        "players_evaluated": len(player_data),
        "players_excluded_zero_loss": excluded,
    }


def evaluate_validation(df_validation, alpha, coefficients):
    """Evaluate training coefficients on validation players without refitting."""
    player_data, excluded = aggregate_players(df_validation, alpha)

    if player_data.empty:
        return None

    return {
        "alpha": float(alpha),
        "rmse": calculate_rmse(player_data, coefficients),
        "players_evaluated": len(player_data),
        "players_excluded_zero_loss": excluded,
    }


def optimize_alpha(df_train):
    """Find the alpha minimizing training RMSE over the specified grid."""
    alpha_values = np.round(
        np.arange(ALPHA_MIN, ALPHA_MAX + ALPHA_STEP / 2, ALPHA_STEP),
        3,
    )

    best_result = None

    for alpha in alpha_values:
        result = evaluate_alpha(df_train, float(alpha))

        if result is None:
            continue

        if best_result is None or result["rmse"] < best_result["rmse"]:
            best_result = result

    if len(alpha_values) != 101:
        raise RuntimeError(
            f"Expected 101 alpha values, got {len(alpha_values)}."
        )

    return best_result


# ---------------------------------------------------------------------------
# Model export
# ---------------------------------------------------------------------------


def save_model_coefficients(model_data):
    """Write model parameters atomically to common_datas/model_coeffs.json."""
    MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)

    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=MODEL_PATH.parent,
            prefix=f".{MODEL_PATH.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary_file:
            json.dump(model_data, temporary_file, indent=4)
            temporary_file.write("\n")
            temporary_file.flush()
            os.fsync(temporary_file.fileno())
            temporary_path = Path(temporary_file.name)

        os.replace(temporary_path, MODEL_PATH)

    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


# ---------------------------------------------------------------------------
# Main pipeline
# ---------------------------------------------------------------------------


def main():
    df_train, df_validation = load_datasets()

    print("\nMove observations:")
    print(f"  Training: {len(df_train)}")
    print(f"  Validation: {len(df_validation)}")

    # Baseline model: no correction for the number of playable moves.
    simple_result = evaluate_alpha(df_train, alpha=0.0)
    if simple_result is None:
        raise RuntimeError("Unable to fit the baseline model (alpha=0).")

    # Search alpha using training players only.
    optimized_result = optimize_alpha(df_train)
    if optimized_result is None:
        raise RuntimeError("Unable to find a valid model in the alpha grid.")

    # Evaluate both fitted models on the same held-out validation players.
    simple_validation = evaluate_validation(
        df_validation,
        alpha=simple_result["alpha"],
        coefficients=simple_result["coefficients"],
    )

    optimized_validation = evaluate_validation(
        df_validation,
        alpha=optimized_result["alpha"],
        coefficients=optimized_result["coefficients"],
    )

    if simple_validation is None or optimized_validation is None:
        raise RuntimeError("Unable to evaluate both models on validation players.")

    simple_validation_rmse = simple_validation["rmse"]
    optimized_validation_rmse = optimized_validation["rmse"]

    improvement = (
        (simple_validation_rmse - optimized_validation_rmse)
        / simple_validation_rmse
        * 100
        if simple_validation_rmse > 0
        else 0.0
    )

    # Keep the baseline unless alpha improves validation RMSE by at least 15%.
    if improvement >= MAX_RMSE_IMPROVEMENT:
        selected_result = optimized_result
        selected_validation = optimized_validation
        selected_model = "optimized"
    else:
        selected_result = simple_result
        selected_validation = simple_validation
        selected_model = "simple"

    a, b = selected_result["coefficients"]

    model_data = {
        "model": "logarithmic",
        "alpha": selected_result["alpha"],
        "A": a,
        "B": b,
        "elo_min": MIN_ELO,
        "elo_max": MAX_ELO,
        "alpha_search": {
            "min": ALPHA_MIN,
            "max": ALPHA_MAX,
            "step": ALPHA_STEP,
        },
        "selection": {
            "selected": selected_model,
            "minimum_validation_rmse_improvement_percent": MAX_RMSE_IMPROVEMENT,
            "baseline_validation_rmse": simple_validation_rmse,
            "optimized_validation_rmse": optimized_validation_rmse,
            "validation_rmse_improvement_percent": improvement,
        },
        "training": {
            "players_evaluated": selected_result["players_evaluated"],
            "players_excluded_zero_loss": selected_result[
                "players_excluded_zero_loss"
            ],
            "rmse": selected_result["rmse"],
        },
        "validation": {
            "players_evaluated": selected_validation["players_evaluated"],
            "players_excluded_zero_loss": selected_validation[
                "players_excluded_zero_loss"
            ],
            "rmse": selected_validation["rmse"],
        },
    }

    print("\n" + "=" * 58)
    print("PLAYER-LEVEL LOGARITHMIC REGRESSION")
    print("=" * 58)
    print("\nBaseline (alpha = 0):")
    print(f"  A, B: {simple_result['coefficients']}")
    print(f"  Training RMSE: {simple_result['rmse']:.2f} Elo")
    print(f"  Validation RMSE: {simple_validation_rmse:.2f} Elo")
    print("\nBest alpha on training set:")
    print(f"  Alpha: {optimized_result['alpha']:.3f}")
    print(f"  A, B: {optimized_result['coefficients']}")
    print(f"  Training RMSE: {optimized_result['rmse']:.2f} Elo")
    print(f"  Validation RMSE: {optimized_validation_rmse:.2f} Elo")
    print(f"  Validation RMSE improvement: {improvement:.2f}%")
    print("\nSelected model:")
    print(f"  Type: {selected_model}")
    print(f"  Alpha: {selected_result['alpha']:.3f}")
    print(f"  Equation: Elo = {a:.6f} * ln(Lc) + {b:.6f}")
    print(f"  Validation RMSE: {selected_validation['rmse']:.2f} Elo")

    save_model_coefficients(model_data)
    print(f"\nModel parameters saved to: {MODEL_PATH}")


if __name__ == "__main__":
    main()
