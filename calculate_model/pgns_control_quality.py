"""
pgns_control_quality.py

Contrôle la qualité d'un échantillon PGN avant l'analyse Stockfish.

Dépendances :
    pip install python-chess

Entrées :
    calculate_model/data/relevant_games.pgn
    calculate_model/data/players_selected.csv

Sortie :
    calculate_model/data/pgn_quality_report.json

Le script ne modifie jamais les fichiers sources.

IMPORTANT :
    players_selected.csv est la référence pour :
    - l'identité des joueurs ;
    - leur Elo médian ;
    - leur tranche Elo.

Le script ne recalcule donc pas les tranches à partir des seules
parties sélectionnées.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import statistics
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

import chess
import chess.pgn

# ================================================================
# CONFIGURATION
# ================================================================

DATA_DIR = Path(__file__).resolve().parent / "data"

INPUT_PGN = DATA_DIR / "relevant_games.pgn"
INPUT_PLAYERS_CSV = DATA_DIR / "players_selected.csv"
REPORT_JSON = DATA_DIR / "pgn_quality_report.json"

MIN_ELO = 1400
MAX_ELO = 2600

MIN_GAME_PLIES = 25
MAX_ELO_DIFFERENCE = 100
MAX_MEDIAN_DIFFERENCE = 150

MIN_EXPECTED_GAMES = 300
TARGET_PLAYERS_PER_BRACKET = 100
EXPECTED_TOTAL_PLAYERS = 600

MAX_GAMES_PER_PLAYER = 3

# Bornes inclusives à gauche, exclusives à droite.
BRACKETS = [
    (1400, 1600),
    (1600, 1800),
    (1800, 2000),
    (2000, 2200),
    (2200, 2400),
    (2400, 2601),
]


# ================================================================
# OUTILS GÉNÉRAUX
# ================================================================


def normalize_name(name: str) -> str:
    """Normalise un nom sans tenir compte de la casse ni des accents."""

    name = unicodedata.normalize("NFKD", name)

    name = "".join(char for char in name if not unicodedata.combining(char))

    name = name.casefold()
    name = re.sub(r"\s+", " ", name.strip())

    return name


def normalize_column(name: str) -> str:
    """Normalise un nom de colonne CSV."""

    return re.sub(
        r"[^a-z0-9]",
        "",
        name.casefold(),
    )


def parse_integer(value: str | None) -> int | None:
    if value is None:
        return None

    value = str(value).strip()

    if not value or value in {"?", "-"}:
        return None

    try:
        return int(float(value))
    except (ValueError, TypeError):
        return None


def parse_float(value: str | None) -> float | None:
    if value is None:
        return None

    value = str(value).strip().replace(",", ".")

    if not value or value in {"?", "-"}:
        return None

    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def elo_bracket(elo: float | int | None) -> str | None:
    if elo is None:
        return None

    for low, high in BRACKETS:
        if low <= elo < high:
            return f"{low}-{high - 1}"

    return None


def safe_date_year(date_value: str | None) -> int | None:
    if not date_value or len(date_value) < 4:
        return None

    try:
        return int(date_value[:4])
    except (ValueError, TypeError):
        return None


def get_fide_id(headers, color: str) -> str | None:
    """Récupère un identifiant FIDE dans les en-têtes PGN."""

    possible_keys = {
        f"{color}fideid",
        f"{color}fide_id",
        f"{color}fide",
    }

    for key, value in headers.items():
        if key.casefold() in possible_keys:
            value = value.strip()

            if value and value not in {"?", "-"}:
                return value

    return None


def get_player_name(headers, color: str) -> str:
    return headers.get(color, "").strip()


# ================================================================
# LECTURE DU CSV DES JOUEURS
# ================================================================


def find_column(
    columns: list[str],
    aliases: list[str],
    required: bool = True,
) -> str | None:
    """
    Recherche une colonne parmi plusieurs noms possibles.
    La comparaison ignore les majuscules et caractères spéciaux.
    """

    normalized = {normalize_column(column): column for column in columns}

    for alias in aliases:
        key = normalize_column(alias)

        if key in normalized:
            return normalized[key]

    if required:
        raise ValueError(
            "Colonne CSV introuvable. "
            f"Noms recherchés : {aliases}. "
            f"Colonnes disponibles : {columns}"
        )

    return None


def load_selected_players() -> dict:
    """
    Charge players_selected.csv.

    L'Elo médian et la tranche proviennent directement du CSV.
    """

    if not INPUT_PLAYERS_CSV.exists():
        raise FileNotFoundError(f"Fichier joueurs introuvable : {INPUT_PLAYERS_CSV}")

    with INPUT_PLAYERS_CSV.open(
        "r",
        encoding="utf-8-sig",
        newline="",
    ) as csv_file:
        reader = csv.DictReader(csv_file)

        if not reader.fieldnames:
            raise ValueError(
                "Le fichier players_selected.csv ne contient pas d'en-tête."
            )

        columns = reader.fieldnames

        name_col = find_column(
            columns,
            [
                "player_name",
                "name",
                "player",
                "nom",
                "nom_joueur",
            ],
        )

        fide_col = find_column(
            columns,
            [
                "fide_id",
                "fideid",
                "player_fide_id",
                "fide",
            ],
            required=False,
        )

        key_col = find_column(
            columns,
            [
                "player_key",
                "identity",
                "player_id",
                "key",
            ],
            required=False,
        )

        elo_col = find_column(
            columns,
            [
                "median_elo",
                "elo_median",
                "median_rating",
                "elo",
                "rating",
            ],
        )

        bracket_col = find_column(
            columns,
            [
                "bracket",
                "elo_bracket",
                "elo_range",
                "tranche",
            ],
            required=False,
        )

        games_col = find_column(
            columns,
            [
                "games_selected",
                "selected_games",
                "game_count",
                "games_count",
                "nb_games",
                "nombre_parties",
            ],
            required=False,
        )

        players = {}

        for row_number, row in enumerate(reader, start=2):
            name = (row.get(name_col) or "").strip()

            if not name:
                raise ValueError(f"Nom de joueur absent à la ligne {row_number}.")

            fide_id = (row.get(fide_col) or "").strip() if fide_col else ""

            median_elo = parse_float(row.get(elo_col))

            if median_elo is None:
                raise ValueError(f"Elo médian invalide à la ligne {row_number}.")

            expected_bracket = elo_bracket(median_elo)

            if expected_bracket is None:
                raise ValueError(
                    f"Elo médian hors limites à la ligne {row_number} : {median_elo}"
                )

            declared_bracket = (
                (row.get(bracket_col) or "").strip() if bracket_col else ""
            )

            if declared_bracket:
                # Vérification de cohérence entre la tranche CSV
                # et la tranche correspondant à l'Elo médian.
                normalized_declared = re.sub(
                    r"\s+",
                    "",
                    declared_bracket,
                )

                normalized_expected = expected_bracket.replace(
                    " ",
                    "",
                )

                if normalized_declared != normalized_expected:
                    raise ValueError(
                        f"Incohérence de tranche pour {name} : "
                        f"Elo médian = {median_elo}, "
                        f"tranche CSV = {declared_bracket}, "
                        f"tranche attendue = {expected_bracket}."
                    )

            player_key = (row.get(key_col) or "").strip() if key_col else ""

            if not player_key:
                player_key = (
                    f"fide:{fide_id}" if fide_id else f"name:{normalize_name(name)}"
                )

            if player_key in players:
                raise ValueError(
                    f"Identité dupliquée dans players_selected.csv : {player_key}"
                )

            selected_games = parse_integer(row.get(games_col)) if games_col else None

            players[player_key] = {
                "key": player_key,
                "name": name,
                "normalized_name": normalize_name(name),
                "fide_id": fide_id or None,
                "median_elo": median_elo,
                "bracket": expected_bracket,
                "selected_games_csv": selected_games,
            }

    return players


# ================================================================
# RÉSOLUTION DES IDENTITÉS
# ================================================================


def build_identity_indexes(players: dict) -> tuple[dict, dict]:
    """Construit les index FIDE et nom normalisé."""

    fide_index = {}
    name_index = defaultdict(set)

    for key, player in players.items():
        if player["fide_id"]:
            fide_index[player["fide_id"]] = key

        name_index[player["normalized_name"]].add(key)

    return fide_index, name_index


def resolve_player(
    fide_id: str | None,
    name: str,
    fide_index: dict,
    name_index: dict,
) -> str | None:
    """
    Associe un joueur PGN à une identité du CSV.

    Priorité :
    1. Identifiant FIDE.
    2. Nom normalisé unique.
    """

    if fide_id and fide_id in fide_index:
        return fide_index[fide_id]

    normalized = normalize_name(name)
    matches = name_index.get(normalized, set())

    if len(matches) == 1:
        return next(iter(matches))

    return None


# ================================================================
# VALIDATION DES PARTIES
# ================================================================


def validate_mainline(
    game: chess.pgn.Game,
) -> tuple[bool, str | None]:

    board = game.board()

    try:
        for move in game.mainline_moves():
            if move not in board.legal_moves:
                return False, "coup illégal"

            board.push(move)

    except Exception as exc:
        return False, str(exc)

    if not board.is_valid():
        return False, "position finale invalide"

    return True, None


def get_fingerprint(
    game: chess.pgn.Game,
    white_key: str,
    black_key: str,
) -> str:
    """
    Empreinte de partie.

    Elle prend en compte les joueurs, la date, le résultat
    et la séquence de coups.
    """

    moves = " ".join(move.uci() for move in game.mainline_moves())

    payload = "|".join(
        [
            game.headers.get("Variant", "Standard"),
            game.headers.get("Date", ""),
            white_key,
            black_key,
            game.headers.get("Result", ""),
            moves,
        ]
    )

    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def analyze_games(
    players: dict,
    fide_index: dict,
    name_index: dict,
) -> tuple[list[dict], Counter, list]:

    accepted_records = []
    rejected = Counter()
    duplicate_samples = []
    fingerprints = set()

    games_read = 0

    with INPUT_PGN.open(
        "r",
        encoding="utf-8",
        errors="replace",
    ) as pgn_file:
        while True:
            game = chess.pgn.read_game(pgn_file)

            if game is None:
                break

            games_read += 1

            if game.errors:
                rejected["erreurs_pgn"] += 1
                continue

            if game.headers.get("Variant", "Standard") != "Standard":
                rejected["variante_non_standard"] += 1
                continue

            white_name = get_player_name(game.headers, "White")
            black_name = get_player_name(game.headers, "Black")

            if not white_name or not black_name:
                rejected["nom_joueur_absent"] += 1
                continue

            white_elo = parse_integer(game.headers.get("WhiteElo"))

            black_elo = parse_integer(game.headers.get("BlackElo"))

            if white_elo is None or black_elo is None:
                rejected["elo_absent_ou_invalide"] += 1
                continue

            if not MIN_ELO <= white_elo <= MAX_ELO:
                rejected["elo_blanc_hors_limites"] += 1
                continue

            if not MIN_ELO <= black_elo <= MAX_ELO:
                rejected["elo_noir_hors_limites"] += 1
                continue

            result = game.headers.get("Result")

            if result not in {"1-0", "0-1", "1/2-1/2"}:
                rejected["resultat_invalide"] += 1
                continue

            plies = sum(1 for _ in game.mainline_moves())

            if plies < MIN_GAME_PLIES:
                rejected["partie_trop_courte"] += 1
                continue

            valid, _ = validate_mainline(game)

            if not valid:
                rejected["partie_invalide"] += 1
                continue

            white_fide = get_fide_id(game.headers, "White")
            black_fide = get_fide_id(game.headers, "Black")

            white_key = resolve_player(
                white_fide,
                white_name,
                fide_index,
                name_index,
            )

            black_key = resolve_player(
                black_fide,
                black_name,
                fide_index,
                name_index,
            )

            if white_key is None:
                rejected["joueur_blanc_non_reconnu"] += 1
                continue

            if black_key is None:
                rejected["joueur_noir_non_reconnu"] += 1
                continue

            if white_key == black_key:
                rejected["meme_joueur_des_deux_cotes"] += 1
                continue

            elo_gap = abs(white_elo - black_elo)

            if elo_gap > MAX_ELO_DIFFERENCE:
                rejected["ecart_elo_trop_important"] += 1
                continue

            fingerprint = get_fingerprint(
                game,
                white_key,
                black_key,
            )

            if fingerprint in fingerprints:
                rejected["doublons"] += 1

                if len(duplicate_samples) < 10:
                    duplicate_samples.append(
                        {
                            "white": white_name,
                            "black": black_name,
                            "date": game.headers.get("Date"),
                            "event": game.headers.get("Event"),
                            "round": game.headers.get("Round"),
                        }
                    )

                continue

            fingerprints.add(fingerprint)

            white_player = players[white_key]
            black_player = players[black_key]

            median_gap = abs(white_player["median_elo"] - black_player["median_elo"])

            accepted_records.append(
                {
                    "white_key": white_key,
                    "black_key": black_key,
                    "white_name": white_name,
                    "black_name": black_name,
                    "white_elo": white_elo,
                    "black_elo": black_elo,
                    "white_median_elo": white_player["median_elo"],
                    "black_median_elo": black_player["median_elo"],
                    "white_bracket": white_player["bracket"],
                    "black_bracket": black_player["bracket"],
                    "elo_gap": elo_gap,
                    "median_elo_gap": median_gap,
                    "result": result,
                    "plies": plies,
                    "year": safe_date_year(game.headers.get("Date")),
                    "event": game.headers.get("Event", ""),
                }
            )

    return accepted_records, rejected, duplicate_samples


# ================================================================
# STATISTIQUES
# ================================================================


def build_report(
    players: dict,
    records: list[dict],
    rejected: Counter,
    duplicate_samples: list,
) -> dict:

    player_games = Counter()
    bracket_games = Counter()
    bracket_games_between = Counter()

    results = Counter()
    years = Counter()

    raw_elo_gaps = []
    median_elo_gaps = []

    plies_values = []

    player_names = defaultdict(set)

    for record in records:
        white_key = record["white_key"]
        black_key = record["black_key"]

        player_games[white_key] += 1
        player_games[black_key] += 1

        player_names[white_key].add(record["white_name"])
        player_names[black_key].add(record["black_name"])

        white_bracket = record["white_bracket"]
        black_bracket = record["black_bracket"]

        # Nombre de parties avec au moins un joueur de la tranche.
        bracket_games[white_bracket] += 1

        if black_bracket != white_bracket:
            bracket_games[black_bracket] += 1

        # Nombre de parties entre joueurs d'une même tranche.
        if white_bracket == black_bracket:
            bracket_games_between[white_bracket] += 1

        results[record["result"]] += 1

        if record["year"] is not None:
            years[str(record["year"])] += 1

        raw_elo_gaps.append(record["elo_gap"])
        median_elo_gaps.append(record["median_elo_gap"])

        plies_values.append(record["plies"])

    # ------------------------------------------------------------
    # Parties présentant les plus grands écarts d'Elo médian
    # ------------------------------------------------------------

    largest_median_gaps = []

    for record in records:
        white = players[record["white_key"]]
        black = players[record["black_key"]]

        largest_median_gaps.append(
            {
                "white": white["name"],
                "white_fide_id": white["fide_id"],
                "white_median_elo": white["median_elo"],
                "white_game_elo": record["white_elo"],
                "black": black["name"],
                "black_fide_id": black["fide_id"],
                "black_median_elo": black["median_elo"],
                "black_game_elo": record["black_elo"],
                "median_elo_gap": record["median_elo_gap"],
                "game_elo_gap": record["elo_gap"],
                "event": record["event"],
                "year": record["year"],
            }
        )

    largest_median_gaps.sort(
        key=lambda item: item["median_elo_gap"],
        reverse=True,
    )

    # ------------------------------------------------------------
    # Statistiques par tranche
    # ------------------------------------------------------------

    brackets_report = {}

    for low, _ in BRACKETS:
        bracket = elo_bracket(low)

        bracket_players = {
            key for key, player in players.items() if player["bracket"] == bracket
        }

        counts = [player_games[key] for key in bracket_players]

        brackets_report[bracket] = {
            "unique_players": len(bracket_players),
            "target_players": TARGET_PLAYERS_PER_BRACKET,
            "quota_reached": (len(bracket_players) == TARGET_PLAYERS_PER_BRACKET),
            "player_appearances": sum(counts),
            "games_involving_bracket": bracket_games[bracket],
            "games_between_players_of_same_bracket": (bracket_games_between[bracket]),
            "median_elo_mean": (
                round(
                    statistics.mean(
                        players[key]["median_elo"] for key in bracket_players
                    ),
                    1,
                )
                if bracket_players
                else None
            ),
            "median_elo_min": (
                min(players[key]["median_elo"] for key in bracket_players)
                if bracket_players
                else None
            ),
            "median_elo_max": (
                max(players[key]["median_elo"] for key in bracket_players)
                if bracket_players
                else None
            ),
        }

    # ------------------------------------------------------------
    # Joueurs manquants ou supplémentaires
    # ------------------------------------------------------------

    observed_players = set(player_games)
    expected_players = set(players)

    missing_players = sorted(expected_players - observed_players)

    unexpected_players = sorted(observed_players - expected_players)

    # ------------------------------------------------------------
    # Plafond de parties
    # ------------------------------------------------------------

    distribution = Counter(player_games.values())

    players_over_cap = {
        key: count
        for key, count in player_games.items()
        if count > MAX_GAMES_PER_PLAYER
    }

    most_common_player, max_player_games = (
        player_games.most_common(1)[0] if player_games else ("", 0)
    )

    total_appearances = sum(player_games.values())

    most_common_share = max_player_games / total_appearances if total_appearances else 0

    # ------------------------------------------------------------
    # Comparaison des comptes CSV / PGN
    # ------------------------------------------------------------

    csv_count_mismatches = []

    for key, player in players.items():
        expected_count = player["selected_games_csv"]

        if expected_count is None:
            continue

        actual_count = player_games[key]

        if expected_count != actual_count:
            csv_count_mismatches.append(
                {
                    "player": player["name"],
                    "expected": expected_count,
                    "actual": actual_count,
                }
            )

    # ------------------------------------------------------------
    # Alertes
    # ------------------------------------------------------------

    warnings = []

    if len(records) <= MIN_EXPECTED_GAMES:
        warnings.append(
            f"Nombre de parties incorrect : {len(records)}, "
            f"objectif : {MIN_EXPECTED_GAMES}."
        )

    if len(players) != EXPECTED_TOTAL_PLAYERS:
        warnings.append(
            f"Nombre de joueurs dans le CSV : {len(players)}, "
            f"objectif : {EXPECTED_TOTAL_PLAYERS}."
        )

    if missing_players:
        warnings.append(
            f"{len(missing_players)} joueurs du CSV "
            "n'apparaissent dans aucune partie du PGN."
        )

    if unexpected_players:
        warnings.append(
            f"{len(unexpected_players)} joueurs du PGN ne figurent pas dans le CSV."
        )

    if players_over_cap:
        warnings.append(
            f"{len(players_over_cap)} joueurs dépassent "
            f"le plafond de {MAX_GAMES_PER_PLAYER} parties."
        )

    if csv_count_mismatches:
        warnings.append(
            f"{len(csv_count_mismatches)} nombres de parties "
            "diffèrent entre le CSV et le PGN."
        )

    for bracket, data in brackets_report.items():
        if not data["quota_reached"]:
            warnings.append(
                f"Tranche {bracket} : "
                f"{data['unique_players']}/"
                f"{TARGET_PLAYERS_PER_BRACKET} joueurs."
            )

    if raw_elo_gaps and max(raw_elo_gaps) > MAX_ELO_DIFFERENCE:
        warnings.append(
            "Au moins une partie dépasse l'écart Elo maximal "
            "autorisé dans les en-têtes PGN."
        )

    if median_elo_gaps and max(median_elo_gaps) > MAX_MEDIAN_DIFFERENCE:
        warnings.append(
            "Au moins une partie dépasse l'écart Elo maximal "
            "lorsque l'on compare les Elo médians des joueurs."
        )

    if most_common_share > 0.10:
        warnings.append("Un joueur représente plus de 10 % des participations.")

    if any(len(names) > 1 for names in player_names.values()):
        warnings.append(
            "Certaines identités présentent plusieurs variantes de nom dans le PGN."
        )

    status = "VALIDÉ" if not warnings else "À SURVEILLER"

    if not records:
        status = "REJETÉ"

    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "source_pgn": str(INPUT_PGN),
        "source_players_csv": str(INPUT_PLAYERS_CSV),
        "status": status,
        "configuration": {
            "min_elo": MIN_ELO,
            "max_elo": MAX_ELO,
            "max_player_to_median_difference": MAX_MEDIAN_DIFFERENCE,
            "max_elo_difference": MAX_ELO_DIFFERENCE,
            "minimum_game_length_plies": MIN_GAME_PLIES,
            "min_expected_games": MIN_EXPECTED_GAMES,
            "target_players_per_bracket": (TARGET_PLAYERS_PER_BRACKET),
            "max_games_per_player": MAX_GAMES_PER_PLAYER,
        },
        "games": {
            "games_read": (len(records) + sum(rejected.values())),
            "games_accepted": len(records),
            "games_rejected": sum(rejected.values()),
            "minimum_games_reached": len(records) >= MIN_EXPECTED_GAMES,
            "rejection_reasons": dict(rejected),
            "duplicate_samples": duplicate_samples,
        },
        "players": {
            "players_in_csv": len(players),
            "players_in_pgn": len(observed_players),
            "players_missing_from_pgn": len(missing_players),
            "players_unknown_to_csv": len(unexpected_players),
            "missing_player_keys": missing_players,
            "unexpected_player_keys": unexpected_players,
            "csv_count_mismatches": csv_count_mismatches,
        },
        "brackets": brackets_report,
        "player_diversity": {
            "unique_players_total": len(observed_players),
            "total_player_appearances": total_appearances,
            "max_games_for_one_player": max_player_games,
            "most_represented_player": (
                players[most_common_player]["name"] if most_common_player else None
            ),
            "most_represented_player_share": round(
                most_common_share,
                4,
            ),
            "players_over_game_cap": len(players_over_cap),
            "games_per_player_distribution": {
                "counts": {
                    str(count): number for count, number in sorted(distribution.items())
                },
                "minimum": min(player_games.values()) if player_games else None,
                "maximum": max(player_games.values()) if player_games else None,
                "median": (
                    statistics.median(player_games.values()) if player_games else None
                ),
                "mean": (
                    round(
                        statistics.mean(player_games.values()),
                        2,
                    )
                    if player_games
                    else None
                ),
            },
        },
        "elo_gaps": {
            "raw_game_elo": {
                "maximum": max(raw_elo_gaps) if raw_elo_gaps else None,
                "mean": round(
                    statistics.mean(raw_elo_gaps),
                    2,
                )
                if raw_elo_gaps
                else None,
            },
            "player_median_elo": {
                "maximum": max(median_elo_gaps) if median_elo_gaps else None,
                "mean": round(
                    statistics.mean(median_elo_gaps),
                    2,
                )
                if median_elo_gaps
                else None,
            },
        },
        "results": dict(results),
        "years": dict(sorted(years.items())),
        "game_length_plies": {
            "minimum": min(plies_values) if plies_values else None,
            "median": (statistics.median(plies_values) if plies_values else None),
            "mean": (round(statistics.mean(plies_values), 2) if plies_values else None),
            "maximum": max(plies_values) if plies_values else None,
        },
        "largest_median_elo_gaps": largest_median_gaps[:10],
        "warnings": warnings,
        "notes": [
            "Les identités et les Elo médians proviennent de players_selected.csv.",
            "Les tranches Elo ne sont pas recalculées à partir "
            "des seules parties sélectionnées.",
            "Les participations comptent une occurrence de joueur dans une partie.",
            "Les parties impliquant une tranche sont comptées "
            "une seule fois par tranche.",
            "Les écarts Elo sont contrôlés à la fois avec les "
            "Elo des en-têtes PGN et les Elo médians du CSV.",
            "Les noms normalisés ne garantissent pas une "
            "identification parfaite des joueurs.",
            "Ce rapport mesure la qualité structurelle du corpus "
            "et ne prouve pas sa représentativité statistique.",
        ],
    }


# ================================================================
# AFFICHAGE
# ================================================================


def print_report(report: dict) -> None:

    print("\n" + "=" * 68)
    print("CONTRÔLE QUALITÉ DE L'ÉCHANTILLON PGN")
    print("=" * 68)

    print(f"Statut                  : {report['status']}")

    games = report["games"]

    print(f"Parties lues            : {games['games_read']}")
    print(f"Parties retenues        : {games['games_accepted']}")
    print(f"Parties rejetées        : {games['games_rejected']}")

    print("\nRépartition par tranche Elo :")

    for bracket, data in report["brackets"].items():
        print(
            f"  {bracket:10} : "
            f"{data['unique_players']:>3} joueurs "
            f"(objectif {data['target_players']}), "
            f"{data['player_appearances']:>3} participations"
        )

    diversity = report["player_diversity"]

    print("\nDiversité des joueurs :")

    print(f"  Joueurs uniques       : {diversity['unique_players_total']}")

    print(f"  Participations        : {diversity['total_player_appearances']}")

    print(f"  Maximum parties/joueur: {diversity['max_games_for_one_player']}")

    print(
        f"  Moyenne parties/joueur: "
        f"{diversity['games_per_player_distribution']['mean']}"
    )

    print("\nÉcarts Elo :")

    for label, data in report["elo_gaps"].items():
        print(f"  {label:22} : maximum {data['maximum']}, moyenne {data['mean']}")

    print("\nRésultats :")

    for result, count in report["results"].items():
        print(f"  {result}: {count}")

    print("\nMotifs de rejet :")

    for reason, count in report["games"]["rejection_reasons"].items():
        print(f"  {reason}: {count}")

    print("\nAlertes :")

    if report["warnings"]:
        for warning in report["warnings"]:
            print(f"  - {warning}")
    else:
        print("  Aucune")

    print("=" * 68)


# ================================================================
# PROGRAMME PRINCIPAL
# ================================================================


def main() -> None:

    try:
        if not INPUT_PGN.exists():
            raise FileNotFoundError(f"PGN introuvable : {INPUT_PGN}")

        players = load_selected_players()

        fide_index, name_index = build_identity_indexes(players)

        records, rejected, duplicate_samples = analyze_games(
            players,
            fide_index,
            name_index,
        )

        report = build_report(
            players,
            records,
            rejected,
            duplicate_samples,
        )

        DATA_DIR.mkdir(
            parents=True,
            exist_ok=True,
        )

        REPORT_JSON.write_text(
            json.dumps(
                report,
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        print_report(report)

        print(f"\nRapport JSON enregistré dans : {REPORT_JSON}")

    except (OSError, ValueError, KeyError) as exc:
        print(f"\nERREUR : {exc}")


if __name__ == "__main__":
    main()
