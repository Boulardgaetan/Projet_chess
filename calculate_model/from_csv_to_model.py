
import os

import numpy as np
import pandas as pd
from scipy.optimize import curve_fit

# ============================================================
# CONFIGURATION
# ============================================================

PROJECT_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..")
)

DATA_DIR = os.path.join(
    PROJECT_ROOT,
    "calculate_model",
    "data",
)

TRAIN_CSV_PATH = os.path.join(DATA_DIR, "dataset_train.csv")
VALIDATION_CSV_PATH = os.path.join(DATA_DIR, "dataset_validation.csv")

MIN_ELO = 1400
MAX_ELO = 2600

BIN_EDGES = [1400, 1600, 1800, 2000, 2200, 2400, 2600]

BIN_LABELS = [
    "1400-1599",
    "1600-1799",
    "1800-1999",
    "2000-2199",
    "2200-2399",
    "2400-2600",
]

ALPHA_STEP = 0.0001
ALPHA_MAX = 0.2

MAX_RMSE_IMPROVEMENT = 15.0


# ============================================================
# MATHEMATICAL MODEL
# ============================================================


def logarithmic_model(x, a, b):
    """Logarithmic model mapping coefficiented loss to Elo."""
    return a * np.log(x) + b


def coefficiented_loss(df, alpha):
    """Calculate the loss corrected by the number of playable moves."""

    denominator = 1 - alpha * df["PlayableMovesCount"]

    if (denominator <= 0).any():
        return None

    return df["WinRateLoss"] / denominator


# ============================================================
# DATASET PREPARATION
# ============================================================


def load_dataset(csv_path):
    """Load and prepare a training or validation dataset."""

    df = pd.read_csv(csv_path)

    required_columns = [
        "PlayerKey",
        "Elo",
        "WinRateLoss",
        "PlayableMovesCount",
    ]

    missing_columns = [
        column for column in required_columns
        if column not in df.columns
    ]

    if missing_columns:
        raise ValueError(
            f"Missing columns in {csv_path}: {missing_columns}"
        )

    # Reject incomplete observations
    df = df.dropna(subset=required_columns).copy()

    # Keep only the desired Elo range
    df = df[
        (df["Elo"] >= MIN_ELO)
        & (df["Elo"] < MAX_ELO)
    ].copy()

    # Reject invalid observations
    if (df["WinRateLoss"] < 0).any():
        raise ValueError("WinRateLoss cannot be negative.")

    if (df["PlayableMovesCount"] < 0).any():
        raise ValueError("PlayableMovesCount cannot be negative.")

    # Assign observations to Elo brackets
    df["Elo_Bin"] = pd.cut(
        df["Elo"],
        bins=BIN_EDGES,
        labels=BIN_LABELS,
        right=False,
    )

    if df["Elo_Bin"].isna().any():
        raise ValueError(
            "Some observations could not be assigned to an Elo bracket."
        )

    return df


def load_datasets():
    """Load both datasets and verify the player separation."""

    df_train = load_dataset(TRAIN_CSV_PATH)
    df_validation = load_dataset(VALIDATION_CSV_PATH)

    # Verify that no player appears in both datasets
    train_players = set(df_train["PlayerKey"])
    validation_players = set(df_validation["PlayerKey"])

    overlap = train_players & validation_players

    if overlap:
        raise ValueError(
            f"Player leakage detected: {len(overlap)} players "
            "appear in both datasets."
        )

    print(f"Training players: {len(train_players)}")
    print(f"Validation players: {len(validation_players)}")

    return df_train, df_validation


# ============================================================
# REGRESSION
# ============================================================


def prepare_grouped_data(df, alpha):
    """
    Calculate coefficiented losses and aggregate observations
    by Elo bracket.
    """

    losses = coefficiented_loss(df, alpha)

    if losses is None:
        return None

    grouped = (
        df.assign(CoefficientedLoss=losses)
        .groupby("Elo_Bin", observed=True)
        .agg(
            CoefficientedLoss=("CoefficientedLoss", "mean"),
            Elo=("Elo", "mean"),
        )
        .dropna()
    )

    # The logarithmic model requires strictly positive values
    grouped = grouped[grouped["CoefficientedLoss"] > 0]

    if len(grouped) < 3:
        return None

    return grouped


def fit_model(df, alpha):
    """Fit the logarithmic regression for a given alpha."""

    grouped = prepare_grouped_data(df, alpha)

    if grouped is None:
        return None

    x_data = grouped["CoefficientedLoss"].to_numpy()
    y_data = grouped["Elo"].to_numpy()

    try:
        coefficients, _ = curve_fit(
            logarithmic_model,
            x_data,
            y_data,
        )

        A, B = coefficients

        # Higher loss must correspond to lower Elo
        if A >= 0:
            return None

        return A, B

    except (RuntimeError, ValueError):
        return None


def calculate_training_rmse(df, alpha, coefficients):
    """Calculate the RMSE on the aggregated training data."""

    grouped = prepare_grouped_data(df, alpha)

    if grouped is None:
        return np.inf

    A, B = coefficients

    x_data = grouped["CoefficientedLoss"].to_numpy()
    y_data = grouped["Elo"].to_numpy()

    predictions = logarithmic_model(
        x_data,
        A,
        B,
    )

    return np.sqrt(np.mean((y_data - predictions) ** 2))


def optimize_alpha(df_train):
    """Find the alpha minimizing training RMSE."""

    alpha_table = np.arange(
        0,
        ALPHA_MAX,
        ALPHA_STEP,
    )

    best_result = None
    best_rmse = np.inf

    for alpha in alpha_table:
        coefficients = fit_model(
            df_train,
            alpha,
        )

        if coefficients is None:
            continue

        rmse = calculate_training_rmse(
            df_train,
            alpha,
            coefficients,
        )

        if rmse < best_rmse:
            best_rmse = rmse

            best_result = {
                "alpha": alpha,
                "coefficients": coefficients,
                "rmse": rmse,
            }

    return best_result


# ============================================================
# VALIDATION
# ============================================================


def evaluate_validation(df_validation, alpha, coefficients):
    """
    Evaluate a fitted model on individual validation observations.

    Observations with zero coefficiented loss are excluded because
    the logarithmic model is undefined at zero.
    """

    A, B = coefficients

    losses = coefficiented_loss(
        df_validation,
        alpha,
    )

    if losses is None:
        return None

    valid_mask = losses > 0

    valid_losses = losses[valid_mask]
    actual_elo = df_validation.loc[valid_mask, "Elo"]

    if len(valid_losses) == 0:
        return None

    predictions = logarithmic_model(
        valid_losses.to_numpy(),
        A,
        B,
    )

    rmse = np.sqrt(
        np.mean((actual_elo.to_numpy() - predictions) ** 2)
    )

    return {
        "rmse": rmse,
        "evaluated": len(valid_losses),
        "excluded": len(df_validation) - len(valid_losses),
    }


# ============================================================
# RESULTS
# ============================================================


def display_results(
    simple_result,
    optimized_result,
    simple_validation,
    optimized_validation,
):
    """Display and compare both models."""

    simple_rmse = simple_validation["rmse"]
    optimized_rmse = optimized_validation["rmse"]

    improvement = (
        (simple_rmse - optimized_rmse) / simple_rmse
    ) * 100

    # Select the simplest model unless the improvement
    # reaches the required threshold.
    if improvement >= MAX_RMSE_IMPROVEMENT:
        selected_result = optimized_result
        selected_validation = optimized_validation
        selected_model = "Optimized model"
    else:
        selected_result = simple_result
        selected_validation = simple_validation
        selected_model = "Simple model"

    print("\n" + "=" * 55)
    print("                 REGRESSION RESULTS")
    print("=" * 55)

    print("\n--- SIMPLE MODEL ---")
    print("Alpha: 0")
    print(f"Coefficients (A, B): {simple_result['coefficients']}")
    print(f"Training RMSE: {simple_result['rmse']:.2f}")
    print(f"Validation RMSE: {simple_rmse:.2f} Elo")

    print("\n--- OPTIMIZED MODEL ---")
    print(f"Best alpha: {optimized_result['alpha']:.4f}")
    print(f"Coefficients (A, B): {optimized_result['coefficients']}")
    print(f"Training RMSE: {optimized_result['rmse']:.2f}")
    print(f"Validation RMSE: {optimized_rmse:.2f} Elo")

    print("\n--- VALIDATION DETAILS ---")
    print(f"Evaluated observations: {simple_validation['evaluated']}")
    print(f"Excluded observations (zero loss): {simple_validation['excluded']}")
    print(f"Relative RMSE improvement: {improvement:.2f}%")
    print(f"Required improvement: {MAX_RMSE_IMPROVEMENT:.2f}%")

    print("\n--- SELECTED MODEL ---")
    print(f"Model: {selected_model}")
    print(f"Alpha: {selected_result['alpha']:.4f}")
    print(f"Coefficients (A, B): {selected_result['coefficients']}")
    print(f"Validation RMSE: {selected_validation['rmse']:.2f} Elo")

    A, B = selected_result["coefficients"]

    print("\nFinal equation:")
    print(f"Elo = {A:.6f} * ln(Lc) + {B:.6f}")

    print("=" * 55)


# ============================================================
# MAIN
# ============================================================


def main():

    # 1. Load the pre-separated datasets
    df_train, df_validation = load_datasets()

    print(f"\nTraining observations: {len(df_train)}")
    print(f"Validation observations: {len(df_validation)}")

    print("\nTraining distribution:")
    print(
        df_train.groupby("Elo_Bin", observed=False).size()
    )

    print("\nValidation distribution:")
    print(
        df_validation.groupby("Elo_Bin", observed=False).size()
    )

    # 2. Fit simple model (alpha = 0)
    simple_coefficients = fit_model(
        df_train,
        alpha=0,
    )

    if simple_coefficients is None:
        raise RuntimeError("Unable to fit the simple model.")

    simple_result = {
        "alpha": 0,
        "coefficients": simple_coefficients,
        "rmse": calculate_training_rmse(
            df_train,
            0,
            simple_coefficients,
        ),
    }

    # 3. Optimize alpha using training data only
    optimized_result = optimize_alpha(df_train)

    if optimized_result is None:
        raise RuntimeError("Unable to find a valid optimized model.")

    # 4. Evaluate both models on validation data
    simple_validation = evaluate_validation(
        df_validation,
        0,
        simple_result["coefficients"],
    )

    optimized_validation = evaluate_validation(
        df_validation,
        optimized_result["alpha"],
        optimized_result["coefficients"],
    )

    if simple_validation is None or optimized_validation is None:
        raise RuntimeError(
            "Unable to evaluate both models on validation data."
        )

    # 5. Compare and display results
    display_results(
        simple_result,
        optimized_result,
        simple_validation,
        optimized_validation,
    )


if __name__ == "__main__":
    main()
