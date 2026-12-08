#!/usr/bin/env python3
"""
Audit d'un réservoir PGN TWIC pour le projet Projet_chess.

Le script vérifie la disponibilité de parties répondant aux critères du corpus
visé. Il ne modifie jamais le PGN source et ne lance pas Stockfish.

Critères contrôlés :
- deux joueurs identifiés, avec un Elo compris entre 1400 et 2600 inclus ;
- au moins 25 demi-coups ;
- résultat valide, date valide à partir du 01/03/2024 ;
- PGN et échiquier valides, parties standard, absence de doublons ;
- cadence classique (temps initial d'au moins 3600 secondes) ou non renseignée ;
- écart Elo entre les deux joueurs inférieur ou égal à 100 ou 200 points.

Pour chaque seuil d'écart Elo, le rapport donne le nombre de parties candidates
et le nombre de joueurs distincts disponibles dans chaque tranche de 200 Elo.
Un joueur est affecté à une seule tranche selon la médiane de ses Elo observés
dans les parties candidates du scénario concerné.

Dépendance : python-chess (import chess).
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import statistics
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

import chess
import chess.pgn

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent if SCRIPT_DIR.name == "calculate_model" else SCRIPT_DIR
DEFAULT_INPUT = PROJECT_ROOT / "calculate_model" / "data" / "games.pgn"
DEFAULT_REPORT = PROJECT_ROOT / "calculate_model" / "data" / "games_pool_report.json"
DEFAULT_PLAYERS_CSV = (
    PROJECT_ROOT / "calculate_model" / "data" / "games_pool_players.csv"
)
DEFAULT_BRACKETS_CSV = (
    PROJECT_ROOT / "calculate_model" / "data" / "games_pool_brackets.csv"
)

REFORM_DATE = "2024-03-01"
MIN_ELO = 1400
MAX_ELO = 2600  # Inclus
MIN_GAME_PLIES = 25
BRACKET_WIDTH = 200
TARGET_PLAYERS_PER_BRACKET = 100
MAX_ELO_GAPS = (100, 200)
CLASSICAL_MIN_BASE_SECONDS = 3600
VALID_RESULTS = {"1-0", "0-1", "1/2-1/2"}
lower_1 = MAX_ELO - BRACKET_WIDTH
BRACKETS = tuple(
    f"{lower}-{MAX_ELO if lower == lower_1 else lower + BRACKET_WIDTH - 1}"
    for lower in range(MIN_ELO, MAX_ELO, BRACKET_WIDTH)
)


def normalize_player_name(name: str) -> str:
    """Normalise un nom PGN ; ne garantit pas l'identité réelle d'une personne."""
    value = unicodedata.normalize("NFKC", name or "").strip().casefold()
    return re.sub(r"\s+", " ", value)


def parse_elo(raw: str | None) -> int | None:
    if raw is None:
        return None
    value = raw.strip()
    if not value or value in {"-", "?", "0"}:
        return None
    try:
        elo = int(value)
    except ValueError:
        return None
    return elo if MIN_ELO <= elo <= MAX_ELO else None


def parse_date(raw: str | None) -> str | None:
    """Retourne YYYY-MM-DD ; ignore les dates PGN incomplètes ou fictives."""
    if not raw:
        return None
    value = raw.strip()
    if not re.fullmatch(r"\d{4}\.\d{2}\.\d{2}", value):
        return None
    try:
        return datetime.strptime(value, "%Y.%m.%d").date().isoformat()
    except ValueError:
        return None


def bracket_for(elo: int) -> str:
    # La borne haute 2600 est incluse et rattachée à la dernière tranche.
    if elo == MAX_ELO:
        lower = MAX_ELO - BRACKET_WIDTH
    else:
        lower = MIN_ELO + ((elo - MIN_ELO) // BRACKET_WIDTH) * BRACKET_WIDTH
    upper = MAX_ELO if lower == MAX_ELO - BRACKET_WIDTH else lower + BRACKET_WIDTH - 1
    return f"{lower}-{upper}"


def game_fingerprint(game: chess.pgn.Game) -> str:
    """Empreinte de la position initiale, de la variante et de la ligne principale."""
    board = game.board()
    initial_fen = board.fen()
    variant = game.headers.get("Variant", "Standard").strip().casefold()
    uci_moves: list[str] = []
    for move in game.mainline_moves():
        uci_moves.append(board.uci(move))
        board.push(move)
    payload = "|".join((variant, initial_fen, " ".join(uci_moves)))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def classify_time_control(raw: str | None) -> tuple[str, int | None]:
    """
    Classe la cadence en 'unknown', 'classical' ou 'non_classical'.

    Convention volontairement explicite : une cadence renseignée est retenue
    comme classique si le temps de base de sa première phase est >= 3600 s.
    Les formats PGN usuels '5400+30' et '40/7200:3600' sont pris en charge.
    """
    value = (raw or "").strip()
    if not value or value.casefold() in {"?", "-", "unknown"}:
        return "unknown", None

    first_stage = value.split(":", maxsplit=1)[0]
    match = re.search(r"(?:\d+/)?(\d+)(?:\+\d+)?$", first_stage)
    if not match:
        return "unparseable", None

    base_seconds = int(match.group(1))
    category = (
        "classical" if base_seconds >= CLASSICAL_MIN_BASE_SECONDS else "non_classical"
    )
    return category, base_seconds


def validate_board(game: chess.pgn.Game) -> str | None:
    """Vérifie la légalité de la ligne principale et la validité des positions."""
    try:
        board = game.board()
        if not board.is_valid():
            return "position_initiale_invalide"
        for move in game.mainline_moves():
            if move not in board.legal_moves:
                return "coup_illegal"
            board.push(move)
        if not board.is_valid():
            return "position_finale_invalide"
    except (ValueError, AssertionError):
        return "erreur_validation_echiquier"
    return None


def safe_mean(values: list[int | float]) -> float | None:
    return round(statistics.mean(values), 2) if values else None


def safe_median(values: list[int | float]) -> float | None:
    return round(statistics.median(values), 2) if values else None


def new_scenario() -> dict[str, Any]:
    return {
        "games": 0,
        "players": defaultdict(lambda: {"name": "", "elos": [], "games": 0}),
        "results": Counter(),
        "game_elo_gaps": [],
    }


def summarize_scenario(
    data: dict[str, Any], max_gap: int
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Construit les statistiques par joueurs et par tranche pour un scénario."""
    player_rows: list[dict[str, Any]] = []
    bracket_players: dict[str, set[str]] = {bracket: set() for bracket in BRACKETS}
    bracket_appearances: Counter[str] = Counter()
    Counter()

    for player_id, player in data["players"].items():
        median_elo = round(statistics.median(player["elos"]), 1)
        representative_elo = int(round(median_elo))
        bracket = bracket_for(representative_elo)
        bracket_players[bracket].add(player_id)
        bracket_appearances[bracket] += player["games"]
        row = {
            "player_id_normalized": player_id,
            "player_name_example": player["name"],
            "games_in_eligible_pool": player["games"],
            "elo_min_in_pool": min(player["elos"]),
            "elo_max_in_pool": max(player["elos"]),
            "elo_median_in_pool": median_elo,
            "assigned_bracket": bracket,
        }
        player_rows.append(row)

    player_rows.sort(
        key=lambda row: (
            row["assigned_bracket"],
            -row["games_in_eligible_pool"],
            row["player_id_normalized"],
        )
    )

    bracket_rows: list[dict[str, Any]] = []
    for bracket in BRACKETS:
        lower, upper = (int(part) for part in bracket.split("-"))
        count = len(bracket_players[bracket])
        bracket_rows.append(
            {
                "max_elo_gap": max_gap,
                "bracket": bracket,
                "distinct_players": count,
                "target_players": TARGET_PLAYERS_PER_BRACKET,
                "target_reached": count >= TARGET_PLAYERS_PER_BRACKET,
                "player_appearances": bracket_appearances[bracket],
                "games_with_at_least_one_player_in_bracket": None,
            }
        )

    summary = {
        "max_elo_gap": max_gap,
        "eligible_games": data["games"],
        "distinct_players": len(data["players"]),
        "games_by_result": dict(data["results"]),
        "elo_gap_distribution": {
            "min": min(data["game_elo_gaps"]) if data["game_elo_gaps"] else None,
            "median": safe_median(data["game_elo_gaps"]),
            "mean": safe_mean(data["game_elo_gaps"]),
            "max": max(data["game_elo_gaps"]) if data["game_elo_gaps"] else None,
        },
        "players_per_bracket": {
            row["bracket"]: {
                "available": row["distinct_players"],
                "target": TARGET_PLAYERS_PER_BRACKET,
                "sufficient": row["target_reached"],
            }
            for row in bracket_rows
        },
        "all_bracket_targets_reached": all(
            row["target_reached"] for row in bracket_rows
        ),
    }
    return summary, player_rows, bracket_rows


def audit(
    input_path: Path,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    if not input_path.is_file():
        raise FileNotFoundError(
            f"Fichier PGN introuvable : {input_path}\nIndique son chemin avec --input."
        )

    stats: Counter[str] = Counter()
    rejection_reasons: Counter[str] = Counter()
    time_controls: Counter[str] = Counter()
    variants: Counter[str] = Counter()
    years: Counter[str] = Counter()
    results_all: Counter[str] = Counter()
    fingerprints: set[str] = set()
    duplicate_count = 0
    all_plies: list[int] = []
    date_min: str | None = None
    date_max: str | None = None
    scenarios = {gap: new_scenario() for gap in MAX_ELO_GAPS}
    time_control_categories: Counter[str] = Counter()
    core_candidate_games = 0
    eligible_time_control_games = 0

    with input_path.open("r", encoding="utf-8-sig", errors="replace") as pgn_file:
        while True:
            game = chess.pgn.read_game(pgn_file)
            if game is None:
                break

            stats["games_read"] += 1
            headers = game.headers
            white_name = headers.get("White", "").strip()
            black_name = headers.get("Black", "").strip()
            white_id = normalize_player_name(white_name)
            black_id = normalize_player_name(black_name)
            white_elo = parse_elo(headers.get("WhiteElo"))
            black_elo = parse_elo(headers.get("BlackElo"))
            game_date = parse_date(headers.get("Date"))
            result = headers.get("Result", "").strip()
            plies = sum(1 for _ in game.mainline_moves())
            all_plies.append(plies)

            raw_tc = headers.get("TimeControl", "")
            tc_category, tc_base_seconds = classify_time_control(raw_tc)
            time_controls[raw_tc.strip() or "unknown"] += 1
            time_control_categories[tc_category] += 1

            variant = headers.get("Variant", "Standard").strip() or "unknown"
            variants[variant] += 1
            if result in VALID_RESULTS:
                results_all[result] += 1

            if game_date:
                years[game_date[:4]] += 1
                date_min = min(date_min, game_date) if date_min else game_date
                date_max = max(date_max, game_date) if date_max else game_date

            reasons: list[str] = []
            if white_elo is None or black_elo is None:
                reasons.append("elo_absent_ou_hors_1400_2600")
            if (
                not white_name
                or not black_name
                or white_id in {"?", "unknown"}
                or black_id in {"?", "unknown"}
            ):
                reasons.append("nom_joueur_manquant")
            if plies < MIN_GAME_PLIES:
                reasons.append("partie_trop_courte")
            if result not in VALID_RESULTS:
                reasons.append("resultat_invalide_ou_manquant")
            if not game_date:
                reasons.append("date_invalide_ou_manquante")
            elif game_date < REFORM_DATE:
                reasons.append("avant_reforme_elo_2024")
            if game.errors:
                reasons.append("erreurs_de_parsing_pgn")
            if variant.casefold() not in {"standard", "chess"}:
                reasons.append("variante_non_standard")
            board_error = validate_board(game)
            if board_error:
                reasons.append(board_error)

            # Les doublons sont identifiés par la ligne principale, indépendamment
            # du formatage PGN, des commentaires et des variations.
            fingerprint = game_fingerprint(game)
            if fingerprint in fingerprints:
                duplicate_count += 1
                reasons.append("doublon")
            else:
                fingerprints.add(fingerprint)

            if reasons:
                for reason in set(reasons):
                    rejection_reasons[reason] += 1
                continue

            core_candidate_games += 1

            if tc_category == "unparseable":
                rejection_reasons["cadence_renseignee_non_interpretable"] += 1
                continue
            if tc_category == "non_classical":
                rejection_reasons["cadence_connue_non_classique"] += 1
                continue

            eligible_time_control_games += 1
            elo_gap = abs(white_elo - black_elo)  # type: ignore[operator]
            for max_gap, data in scenarios.items():
                if elo_gap > max_gap:
                    continue

                data["games"] += 1
                data["results"][result] += 1
                data["game_elo_gaps"].append(elo_gap)

                for player_id, player_name, elo in (
                    (white_id, white_name, white_elo),
                    (black_id, black_name, black_elo),
                ):
                    player = data["players"][player_id]
                    if not player["name"]:
                        player["name"] = player_name
                    player["elos"].append(elo)
                    player["games"] += 1

    scenario_summaries: dict[str, Any] = {}
    all_player_rows: list[dict[str, Any]] = []
    all_bracket_rows: list[dict[str, Any]] = []

    for max_gap, data in scenarios.items():
        summary, player_rows, bracket_rows = summarize_scenario(data, max_gap)
        scenario_summaries[str(max_gap)] = summary
        for row in player_rows:
            all_player_rows.append({"scenario_max_elo_gap": max_gap, **row})
        all_bracket_rows.extend(bracket_rows)

    report: dict[str, Any] = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "source_file": str(input_path),
        "selection_criteria": {
            "elo_min_inclusive": MIN_ELO,
            "elo_max_inclusive": MAX_ELO,
            "min_game_plies": MIN_GAME_PLIES,
            "minimum_date": REFORM_DATE,
            "valid_result_required": True,
            "both_player_names_required": True,
            "standard_chess_only": True,
            "pgn_errors_rejected": True,
            "duplicate_mainlines_rejected": True,
            "time_control_policy": (
                "Cadences classiques avec un temps de base initial >= "
                f"{CLASSICAL_MIN_BASE_SECONDS} secondes, ou cadence absente/"
                "inconnue. Les cadences connues plus rapides sont exclues."
            ),
            "target_distinct_players_per_bracket": TARGET_PLAYERS_PER_BRACKET,
            "elo_bracket_width": BRACKET_WIDTH,
            "elo_gap_scenarios": list(MAX_ELO_GAPS),
            "player_bracket_assignment": (
                "Chaque nom PGN normalisé est compté une seule fois par scénario ; "
                "il est affecté à la tranche correspondant à la médiane de ses Elo "
                "dans les parties candidates de ce scénario."
            ),
        },
        "global": {
            "games_read": stats["games_read"],
            "duplicate_games_detected": duplicate_count,
            "date_min": date_min,
            "date_max": date_max,
            "games_by_year": dict(sorted(years.items())),
            "results_all_games": dict(results_all),
            "variants_all_games": dict(variants),
            "time_controls_top_20": dict(time_controls.most_common(20)),
            "time_control_categories": dict(time_control_categories),
            "all_games_plies": {
                "min": min(all_plies) if all_plies else None,
                "median": safe_median(all_plies),
                "mean": safe_mean(all_plies),
                "max": max(all_plies) if all_plies else None,
            },
            "games_passing_non_time_and_non_gap_filters": core_candidate_games,
            "games_passing_time_control_filter": eligible_time_control_games,
        },
        "scenarios_by_max_elo_gap": scenario_summaries,
        "rejection_reasons": dict(rejection_reasons),
        "interpretation_notes": [
            """Les joueurs distincts sont des noms PGN normalisés,
             pas des identités FIDE garanties.""",
            """Un joueur peut avoir plusieurs Elo dans le corpus ; il est affecté
             à une seule tranche selon la médiane de ses Elo dans les parties
             candidates du scénario.""",
            """Les parties sans cadence renseignée sont incluses conformément à la 
            convention
             demandée ; cela ne prouve pas qu'elles étaient réellement classiques.""",
            """La classification des cadences connues utilise le temps de base de 
            la première
             phase ; le seuil est configurable dans le script.""",
            """Le rapport vérifie la disponibilité d'un échantillon, mais ne 
            sélectionne ni
            ne plafonne encore les parties par joueur.""",
            """Les quotas de 100 concernent des joueurs distincts par tranche,
             et non 100 participations de joueurs.""",
            "Le seuil d'écart Elo est calculé entre les deux joueurs de chaque partie.",
        ],
    }
    return report, all_player_rows, all_bracket_rows


def write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Audite un réservoir PGN selon les critères du corpus."
    )
    parser.add_argument(
        "--input", type=Path, default=DEFAULT_INPUT, help="Fichier PGN source."
    )
    parser.add_argument(
        "--report", type=Path, default=DEFAULT_REPORT, help="Rapport JSON."
    )
    parser.add_argument("--players-csv", type=Path, default=DEFAULT_PLAYERS_CSV)
    parser.add_argument("--brackets-csv", type=Path, default=DEFAULT_BRACKETS_CSV)
    args = parser.parse_args()

    report, player_rows, bracket_rows = audit(args.input)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    write_csv(args.players_csv, player_rows)
    write_csv(args.brackets_csv, bracket_rows)

    global_data = report["global"]
    print("\n=== AUDIT DU RÉSERVOIR PGN ===")
    print(f"Parties lues : {global_data['games_read']:,}")
    print(f"Doublons détectés : {global_data['duplicate_games_detected']:,}")
    games_passing_filter = global_data["games_passing_non_time_and_non_gap_filters"]
    print(f"Parties passant les filtres hors cadence/écart : {games_passing_filter:,}")
    passing_time = global_data["games_passing_time_control_filter"]
    print(f"Parties passant le filtre de cadence : {passing_time:,}")
    print("\nCadences :")
    for category, count in sorted(global_data["time_control_categories"].items()):
        print(f"  {category:<16}: {count:,}")

    for gap, scenario in report["scenarios_by_max_elo_gap"].items():
        print(f"\n=== ÉCART ELO MAXIMAL : {gap} ===")
        print(f"Parties candidates : {scenario['eligible_games']:,}")
        print(f"Joueurs distincts  : {scenario['distinct_players']:,}")
        print("Joueurs distincts par tranche :")
        for bracket, values in scenario["players_per_bracket"].items():
            status = "OK" if values["sufficient"] else "INSUFFISANT"
            print(
                f"  {bracket:>9} : {values['available']:>5}/{values['target']} "
                f"[{status}]"
            )
        print(
            "Toutes les tranches atteignent le quota : "
            f"{'oui' if scenario['all_bracket_targets_reached'] else 'non'}"
        )

    print("\nMotifs de rejet (comptage non exclusif) :")
    for reason, count in sorted(
        report["rejection_reasons"].items(), key=lambda item: -item[1]
    ):
        print(f"  {reason:<38}: {count:,}")

    print("\nFichiers générés :")
    print(f"  JSON    : {args.report}")
    print(f"  Joueurs : {args.players_csv}")
    print(f"  Tranches: {args.brackets_csv}")


if __name__ == "__main__":
    main()
