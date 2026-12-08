from pathlib import Path

import pandas as pd
from sklearn.model_selection import train_test_split

DATA_DIR = Path(__file__).resolve().parent / "data"

PLAYERS_FILE = DATA_DIR / "players_selected.csv"
DATASET_FILE = DATA_DIR / "dataset.csv"

TRAIN_FILE = DATA_DIR / "dataset_train.csv"
VALIDATION_FILE = DATA_DIR / "dataset_validation.csv"
SPLIT_FILE = DATA_DIR / "players_split.csv"

VALIDATION_SIZE = 0.20
RANDOM_STATE = 42


def split_players(
    players: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Sépare les joueurs en ensembles d'entraînement et de validation."""

    train_players = []
    validation_players = []

    for _, bracket_players in players.groupby("bracket"):
        train, validation = train_test_split(
            bracket_players,
            test_size=VALIDATION_SIZE,
            random_state=RANDOM_STATE,
        )

        train_players.append(train)
        validation_players.append(validation)

    train = pd.concat(train_players).copy()
    validation = pd.concat(validation_players).copy()

    train["set"] = "train"
    validation["set"] = "validation"

    return train, validation


def main():
    """Construit les ensembles d'entraînement et de validation."""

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

    assert required_players.issubset(players.columns)
    assert required_dataset.issubset(dataset.columns)

    # Vérification de l'unicité des joueurs
    assert players["player_key"].is_unique

    # Séparation stratifiée par tranche Elo
    train_players, validation_players = split_players(players)

    # Vérification de l'absence de chevauchement
    train_keys = set(train_players["player_key"])
    validation_keys = set(validation_players["player_key"])

    assert train_keys.isdisjoint(validation_keys)
    assert train_keys | validation_keys == set(players["player_key"])

    # Affectation des observations aux deux ensembles
    train_dataset = dataset[dataset["PlayerKey"].isin(train_keys)].copy()

    validation_dataset = dataset[dataset["PlayerKey"].isin(validation_keys)].copy()

    # Vérification de l'affectation de toutes les observations
    assert len(train_dataset) + len(validation_dataset) == len(dataset)

    # Vérification des joueurs inconnus
    known_keys = train_keys | validation_keys
    assert set(dataset["PlayerKey"]).issubset(known_keys)

    # Export des résultats
    split_players_df = pd.concat([train_players, validation_players]).sort_values(
        "player_key"
    )

    split_players_df.to_csv(SPLIT_FILE, index=False)
    train_dataset.to_csv(TRAIN_FILE, index=False)
    validation_dataset.to_csv(VALIDATION_FILE, index=False)

    # Bilan
    print("Séparation terminée.")
    print(f"Joueurs d'entraînement : {len(train_players)}")
    print(f"Joueurs de validation : {len(validation_players)}")
    print(f"Observations d'entraînement : {len(train_dataset)}")
    print(f"Observations de validation : {len(validation_dataset)}")

    print("\nRépartition par tranche Elo :")
    print(split_players_df.groupby(["bracket", "set"]).size().unstack(fill_value=0))


if __name__ == "__main__":
    main()
