
from pathlib import Path

import pandas as pd
from sklearn.model_selection import train_test_split

DATA_DIR = Path(__file__).resolve().parent / "data"

PLAYERS_FILE = DATA_DIR / "players_selected.csv"
DATASET_FILE = DATA_DIR / "dataset.csv"

TRAIN_FILE = DATA_DIR / "dataset_train.csv"
VALIDATION_FILE = DATA_DIR / "dataset_validation.csv"
TEST_FILE = DATA_DIR / "dataset_test.csv"
SPLIT_FILE = DATA_DIR / "players_split.csv"

TRAIN_SIZE = 0.70
VALIDATION_SIZE = 0.15
TEST_SIZE = 0.15

RANDOM_STATE = 42


def split_players(
    players: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Sépare les joueurs en ensembles train, validation et test,
    en conservant la stratification par tranche Elo.
    """

    train_players = []
    validation_players = []
    test_players = []

    for bracket, bracket_players in players.groupby("bracket"):
        if len(bracket_players) < 4:
            raise ValueError(
                f"Not enough players in bracket {bracket!r} "
                f"to create three splits: {len(bracket_players)} players."
            )

        # Première séparation : entraînement (70 %) et temporaire (30 %).
        train, temporary = train_test_split(
            bracket_players,
            test_size=VALIDATION_SIZE + TEST_SIZE,
            random_state=RANDOM_STATE,
        )

        # Deuxième séparation : validation (15 %) et test (15 %).
        validation, test = train_test_split(
            temporary,
            test_size=TEST_SIZE / (VALIDATION_SIZE + TEST_SIZE),
            random_state=RANDOM_STATE + 1,
        )

        train_players.append(train)
        validation_players.append(validation)
        test_players.append(test)

    train = pd.concat(train_players).copy()
    validation = pd.concat(validation_players).copy()
    test = pd.concat(test_players).copy()

    train["set"] = "train"
    validation["set"] = "validation"
    test["set"] = "test"

    return train, validation, test


def main():
    """Construit les ensembles d'entraînement, validation et test."""

    # Chargement des fichiers
    players = pd.read_csv(PLAYERS_FILE)
    dataset = pd.read_csv(DATASET_FILE)

    # Vérification des colonnes nécessaires
    required_players = {"player_key", "bracket"}
    required_dataset = {
        "PlayerKey",
        "Elo",
        "WinRateLoss",
        "PlayableMovesCount",
    }

    missing_players = required_players - set(players.columns)
    missing_dataset = required_dataset - set(dataset.columns)

    if missing_players:
        raise ValueError(
            f"Missing columns in players file: {sorted(missing_players)}"
        )

    if missing_dataset:
        raise ValueError(
            f"Missing columns in dataset file: {sorted(missing_dataset)}"
        )

    # Vérification des clés des joueurs
    if players["player_key"].isna().any():
        raise ValueError("Missing player_key in players file.")

    if dataset["PlayerKey"].isna().any():
        raise ValueError("Missing PlayerKey in dataset file.")

    if not players["player_key"].is_unique:
        raise ValueError("player_key must be unique in players file.")

    # Vérification des tranches Elo
    if players["bracket"].isna().any():
        raise ValueError("Missing Elo bracket for some players.")

    # Séparation stratifiée par tranche Elo
    train_players, validation_players, test_players = split_players(players)

    # Récupération des identifiants
    train_keys = set(train_players["player_key"])
    validation_keys = set(validation_players["player_key"])
    test_keys = set(test_players["player_key"])

    # Vérification de l'absence de chevauchement
    if not (
        train_keys.isdisjoint(validation_keys)
        and train_keys.isdisjoint(test_keys)
        and validation_keys.isdisjoint(test_keys)
    ):
        raise RuntimeError("Player leakage detected between datasets.")

    # Vérification de l'affectation de tous les joueurs
    all_keys = train_keys | validation_keys | test_keys

    if all_keys != set(players["player_key"]):
        raise RuntimeError("Some players were not assigned to a dataset.")

    # Affectation des observations aux trois ensembles
    train_dataset = dataset[dataset["PlayerKey"].isin(train_keys)].copy()
    validation_dataset = dataset[
        dataset["PlayerKey"].isin(validation_keys)
    ].copy()
    test_dataset = dataset[dataset["PlayerKey"].isin(test_keys)].copy()

    # Vérification de l'affectation de toutes les observations
    total_observations = (
        len(train_dataset)
        + len(validation_dataset)
        + len(test_dataset)
    )

    if total_observations != len(dataset):
        raise RuntimeError(
            "Some observations were not assigned exactly once."
        )

    # Vérification des joueurs inconnus
    if not set(dataset["PlayerKey"]).issubset(all_keys):
        raise ValueError(
            "Some dataset observations refer to unknown PlayerKeys."
        )

    # Export des résultats
    split_players_df = pd.concat(
        [train_players, validation_players, test_players]
    ).sort_values("player_key")

    split_players_df.to_csv(SPLIT_FILE, index=False)
    train_dataset.to_csv(TRAIN_FILE, index=False)
    validation_dataset.to_csv(VALIDATION_FILE, index=False)
    test_dataset.to_csv(TEST_FILE, index=False)

    # Bilan
    print("Séparation terminée.")

    print("\nRépartition des joueurs :")
    print(f"  Entraînement : {len(train_players)} "
          f"({len(train_players) / len(players) * 100:.1f} %)")
    print(f"  Validation : {len(validation_players)} "
          f"({len(validation_players) / len(players) * 100:.1f} %)")
    print(f"  Test : {len(test_players)} "
          f"({len(test_players) / len(players) * 100:.1f} %)")

    print("\nRépartition des observations :")
    print(f"  Entraînement : {len(train_dataset)}")
    print(f"  Validation : {len(validation_dataset)}")
    print(f"  Test : {len(test_dataset)}")

    print("\nRépartition par tranche Elo :")
    print(
        split_players_df.groupby(["bracket", "set"])
        .size()
        .unstack(fill_value=0)
    )


if __name__ == "__main__":
    main()
