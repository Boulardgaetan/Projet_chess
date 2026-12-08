# Projet Chess - Chess game analysis and performance modeling tool.
# Copyright (C) 2026 Gaëtan
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published
# by the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

import csv
import hashlib
import json
import random
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from statistics import median

import chess
import chess.pgn

# ============================================================================
# Configuration
# ============================================================================

DATA_DIR = Path(__file__).resolve().parent / "data"

INPUT_PGN = DATA_DIR / "games.pgn"
OUTPUT_PGN = DATA_DIR / "relevant_games.pgn"
REPORT_JSON = DATA_DIR / "pgn_extraction_report.json"
PLAYERS_CSV = DATA_DIR / "players_selected.csv"
GAMES_CSV = DATA_DIR / "games_selected.csv"

MIN_ELO = 1400
MAX_ELO = 2600
MAX_ELO_DIFF = 100
MIN_GAME_LENGTH = 25
MAX_PER_BRACKET = 100
MAX_PLAYER_MEDIAN_ELO_DIFF = 150

# Plafonds cumulatifs : 1 partie, puis 2, puis 3 par joueur.
ROUND_PLAYER_CAPS = (1, 2, 3)

# Graine fixe pour rendre la sélection reproductible.
RANDOM_SEED = 42

BRACKETS = (
    "1400-1599",
    "1600-1799",
    "1800-1999",
    "2000-2199",
    "2200-2399",
    "2400-2600",
)

VALID_RESULTS = {"1-0", "0-1", "1/2-1/2"}


# ============================================================================
# Data structures
# ============================================================================


@dataclass
class GameRecord:
    game: chess.pgn.Game
    white_name: str
    black_name: str
    white_fide_id: str | None
    black_fide_id: str | None
    white_elo: int
    black_elo: int
    white_key: str = ""
    black_key: str = ""
    white_bracket: str = ""
    black_bracket: str = ""
    fingerprint: str = ""

    @property
    def result(self) -> str:
        return self.game.headers.get("Result", "*")

    @property
    def plies(self) -> int:
        return sum(1 for _ in self.game.mainline_moves())


# ============================================================================
# Player identity
# ============================================================================


def normalize_name(name: str) -> str:
    """Normalizes a player name for identity matching."""

    name = unicodedata.normalize("NFKD", name)
    name = "".join(char for char in name if not unicodedata.combining(char))
    name = name.casefold()
    name = re.sub(r"\s+", " ", name)
    return name.strip()


def get_fide_id(game: chess.pgn.Game, color: str) -> str | None:
    """Reads a FIDE ID from PGN headers when available."""

    possible_keys = {
        f"{color}FideId".casefold(),
        f"{color}FIDEId".casefold(),
        f"{color}FIDEID".casefold(),
    }

    for header, value in game.headers.items():
        if header.casefold() in possible_keys:
            value = value.strip()
            if value and value != "?":
                return value

    return None


def get_player_key(
    name: str,
    fide_id: str | None,
    name_to_fide_ids: dict[str, set[str]],
) -> str:
    """
    Uses FIDE ID whenever possible.

    If an ID is absent, a unique name-to-FIDE mapping is used.
    Otherwise, the normalized name is the fallback identity.
    """

    if fide_id:
        return f"fide:{fide_id}"

    normalized = normalize_name(name)
    known_ids = name_to_fide_ids.get(normalized, set())

    if len(known_ids) == 1:
        return f"fide:{next(iter(known_ids))}"

    return f"name:{normalized}"


# ============================================================================
# Elo brackets
# ============================================================================


def get_elo_bracket(elo: float) -> str | None:
    """Returns the unique bracket for an Elo between 1400 and 2600."""

    if elo < MIN_ELO or elo > MAX_ELO:
        return None

    if elo < 1600:
        return "1400-1599"
    if elo < 1800:
        return "1600-1799"
    if elo < 2000:
        return "1800-1999"
    if elo < 2200:
        return "2000-2199"
    if elo < 2400:
        return "2200-2399"

    return "2400-2600"


def parse_elo(game: chess.pgn.Game, color: str) -> int | None:
    """Returns a valid integer Elo, or None."""

    try:
        elo = int(game.headers[f"{color}Elo"])
    except (KeyError, ValueError, TypeError):
        return None

    return elo if elo > 0 else None


# ============================================================================
# Game validation
# ============================================================================


def validate_game(game: chess.pgn.Game) -> str | None:
    """Returns a rejection reason, or None if the game is admissible."""

    if game.errors:
        return "pgn_errors"

    if game.headers.get("Variant", "Standard").casefold() != "standard":
        return "non_standard_variant"

    white_name = game.headers.get("White", "").strip()
    black_name = game.headers.get("Black", "").strip()

    if not white_name or not black_name:
        return "missing_player_name"

    if white_name == "?" or black_name == "?":
        return "missing_player_name"

    if normalize_name(white_name) == normalize_name(black_name):
        return "same_player_both_sides"

    if game.headers.get("Result") not in VALID_RESULTS:
        return "invalid_result"

    white_elo = parse_elo(game, "White")
    black_elo = parse_elo(game, "Black")

    if white_elo is None or black_elo is None:
        return "missing_or_invalid_elo"

    if white_elo < MIN_ELO or black_elo < MIN_ELO:
        return "elo_too_low"

    if white_elo > MAX_ELO or black_elo > MAX_ELO:
        return "elo_above_max"

    if abs(white_elo - black_elo) > MAX_ELO_DIFF:
        return "elo_diff_too_large"

    moves = list(game.mainline_moves())

    if len(moves) < MIN_GAME_LENGTH:
        return "too_short"

    # Vérification explicite de la légalité de la ligne principale.
    board = game.board()

    try:
        for move in moves:
            if not board.is_legal(move):
                return "illegal_move"
            board.push(move)
    except (ValueError, AssertionError):
        return "illegal_move"

    return None


# ============================================================================
# Duplicate detection
# ============================================================================


def get_game_fingerprint(
    game: chess.pgn.Game,
    white_key: str,
    black_key: str,
) -> str:
    """
    Generates a fingerprint using player identities, metadata and moves.

    Comments, variations and PGN formatting are ignored.
    """

    exporter = chess.pgn.StringExporter(
        headers=False,
        variations=False,
        comments=False,
    )

    moves = game.accept(exporter)

    headers = (
        game.headers.get("Date", ""),
        game.headers.get("Event", ""),
        game.headers.get("Round", ""),
        game.headers.get("Site", ""),
        white_key,
        black_key,
        game.headers.get("WhiteElo", ""),
        game.headers.get("BlackElo", ""),
        game.headers.get("Result", ""),
    )

    content = "|".join(headers) + "|" + moves

    return hashlib.sha256(content.encode("utf-8")).hexdigest()


# ============================================================================
# Loading and preparing candidate games
# ============================================================================


def load_candidate_games():
    """
    Reads the source PGN once and returns validated candidate records.

    Player Elo medians and identities are calculated afterwards so that
    each player receives one stable bracket throughout the selection.
    """

    records = []
    rejection_counts = Counter()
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

            reason = validate_game(game)

            if reason is not None:
                rejection_counts[reason] += 1
                continue

            white_name = game.headers["White"].strip()
            black_name = game.headers["Black"].strip()

            records.append(
                GameRecord(
                    game=game,
                    white_name=white_name,
                    black_name=black_name,
                    white_fide_id=get_fide_id(game, "White"),
                    black_fide_id=get_fide_id(game, "Black"),
                    white_elo=parse_elo(game, "White"),
                    black_elo=parse_elo(game, "Black"),
                )
            )

    return records, rejection_counts, games_read


def assign_player_identities(records):
    """Resolves player identities consistently across all candidate games."""

    name_to_fide_ids = defaultdict(set)

    for record in records:
        if record.white_fide_id:
            name_to_fide_ids[normalize_name(record.white_name)].add(
                record.white_fide_id
            )

        if record.black_fide_id:
            name_to_fide_ids[normalize_name(record.black_name)].add(
                record.black_fide_id
            )

    for record in records:
        record.white_key = get_player_key(
            record.white_name,
            record.white_fide_id,
            name_to_fide_ids,
        )

        record.black_key = get_player_key(
            record.black_name,
            record.black_fide_id,
            name_to_fide_ids,
        )

    # Reject games where both sides resolve to the same player.
    records[:] = [record for record in records if record.white_key != record.black_key]

    return name_to_fide_ids


def calculate_player_medians(records):
    """
    Calculates each player's median Elo across all unique candidate games.
    """

    player_elos = defaultdict(list)

    for record in records:
        player_elos[record.white_key].append(record.white_elo)
        player_elos[record.black_key].append(record.black_elo)

    return {player: median(elos) for player, elos in player_elos.items()}


def filter_player_elo_consistency(records, player_medians):
    """
    Rejects games where either player's game Elo differs from
    their fixed median Elo by more than the configured threshold.
    """

    filtered_records = []
    rejection_counts = Counter()

    for record in records:
        white_diff = abs(record.white_elo - player_medians[record.white_key])

        black_diff = abs(record.black_elo - player_medians[record.black_key])

        white_invalid = white_diff > MAX_PLAYER_MEDIAN_ELO_DIFF
        black_invalid = black_diff > MAX_PLAYER_MEDIAN_ELO_DIFF

        if white_invalid:
            rejection_counts["white_player_elo_median_diff"] += 1

        if black_invalid:
            rejection_counts["black_player_elo_median_diff"] += 1

        if white_invalid or black_invalid:
            rejection_counts["games_rejected_player_elo_median_diff"] += 1
            continue

        filtered_records.append(record)

    return filtered_records, rejection_counts


def assign_player_brackets(records, player_medians):
    """
    Assigns each player to one stable bracket using their fixed median Elo.
    """

    player_brackets = {
        player: get_elo_bracket(elo) for player, elo in player_medians.items()
    }

    for record in records:
        record.white_bracket = player_brackets[record.white_key]
        record.black_bracket = player_brackets[record.black_key]

    return player_brackets


def remove_duplicate_games(records):
    """Removes duplicate games while preserving the first occurrence."""

    unique_records = []
    seen = set()
    duplicate_count = 0

    for record in records:
        record.fingerprint = get_game_fingerprint(
            record.game,
            record.white_key,
            record.black_key,
        )

        if record.fingerprint in seen:
            duplicate_count += 1
            continue

        seen.add(record.fingerprint)
        unique_records.append(record)

    return unique_records, duplicate_count


# ============================================================================
# Selection
# ============================================================================


def all_quotas_reached(selected_players) -> bool:
    return all(
        len(selected_players[bracket]) >= MAX_PER_BRACKET for bracket in BRACKETS
    )


def can_add_game(
    record: GameRecord,
    selected_players: dict[str, set[str]],
    player_game_counts: Counter,
    current_player_cap: int,
) -> bool:
    """Checks player caps and unique-player quotas before adding a game."""

    players = (
        (record.white_key, record.white_bracket),
        (record.black_key, record.black_bracket),
    )

    # A player must not exceed the cumulative cap for this pass.
    for player, _ in players:
        if player_game_counts[player] >= current_player_cap:
            return False

    # Count only players not already selected.
    new_players = set(players)

    additions = Counter()

    for player, bracket in new_players:
        if player not in selected_players[bracket]:
            additions[bracket] += 1

    # No bracket may exceed its unique-player quota.
    for bracket, count in additions.items():
        if len(selected_players[bracket]) + count > MAX_PER_BRACKET:
            return False

    return True


def select_games(records):
    """Selects games in randomized passes with cumulative player caps."""

    rng = random.Random(RANDOM_SEED)

    selected_players = {bracket: set() for bracket in BRACKETS}

    player_game_counts = Counter()
    selected_records = []
    selected_fingerprints = set()

    selection_rejections = Counter()
    rounds_executed = 0

    for round_idx, current_player_cap in enumerate(
        ROUND_PLAYER_CAPS,
        start=1,
    ):
        if all_quotas_reached(selected_players):
            break

        rounds_executed = round_idx

        shuffled_records = records.copy()
        rng.shuffle(shuffled_records)

        print(
            f"\nPass {round_idx}/{len(ROUND_PLAYER_CAPS)} "
            f"(maximum {current_player_cap} game(s) per player)"
        )

        for record in shuffled_records:
            if all_quotas_reached(selected_players):
                break

            if record.fingerprint in selected_fingerprints:
                continue

            if not can_add_game(
                record,
                selected_players,
                player_game_counts,
                current_player_cap,
            ):
                selection_rejections["cap_or_quota_reached"] += 1
                continue

            # Add the players to their brackets only if they are new.
            selected_players[record.white_bracket].add(record.white_key)
            selected_players[record.black_bracket].add(record.black_key)

            player_game_counts[record.white_key] += 1
            player_game_counts[record.black_key] += 1

            selected_fingerprints.add(record.fingerprint)
            selected_records.append(record)

        print(
            "Players selected: "
            + ", ".join(
                f"{bracket}: {len(selected_players[bracket])}" for bracket in BRACKETS
            )
        )

    return (
        selected_records,
        selected_players,
        player_game_counts,
        selection_rejections,
        rounds_executed,
    )


# ============================================================================
# CSV exports
# ============================================================================


def export_selected_games(records):
    """Writes one row per selected game."""

    fields = [
        "game_number",
        "date",
        "event",
        "round",
        "white",
        "black",
        "white_fide_id",
        "black_fide_id",
        "white_elo",
        "black_elo",
        "white_bracket",
        "black_bracket",
        "result",
        "plies",
        "fingerprint",
    ]

    with GAMES_CSV.open(
        "w",
        newline="",
        encoding="utf-8-sig",
    ) as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=fields)
        writer.writeheader()

        for index, record in enumerate(records, start=1):
            headers = record.game.headers

            writer.writerow(
                {
                    "game_number": index,
                    "date": headers.get("Date", ""),
                    "event": headers.get("Event", ""),
                    "round": headers.get("Round", ""),
                    "white": record.white_name,
                    "black": record.black_name,
                    "white_fide_id": record.white_fide_id or "",
                    "black_fide_id": record.black_fide_id or "",
                    "white_elo": record.white_elo,
                    "black_elo": record.black_elo,
                    "white_bracket": record.white_bracket,
                    "black_bracket": record.black_bracket,
                    "result": record.result,
                    "plies": record.plies,
                    "fingerprint": record.fingerprint,
                }
            )


def export_selected_players(
    records,
    selected_players,
    player_game_counts,
    player_medians,
):
    """Writes one row per unique selected player."""

    player_data = {}

    for record in records:
        for player, name, fide_id, elo in (
            (
                record.white_key,
                record.white_name,
                record.white_fide_id,
                record.white_elo,
            ),
            (
                record.black_key,
                record.black_name,
                record.black_fide_id,
                record.black_elo,
            ),
        ):
            if player not in player_data:
                player_data[player] = {
                    "names": set(),
                    "fide_ids": set(),
                    "bracket": get_elo_bracket(player_medians[player]),
                }

            player_data[player]["names"].add(name)

            if fide_id:
                player_data[player]["fide_ids"].add(fide_id)

    fields = [
        "player_key",
        "name",
        "name_variants",
        "fide_id",
        "median_elo",
        "bracket",
        "games_selected",
    ]

    with PLAYERS_CSV.open(
        "w",
        newline="",
        encoding="utf-8-sig",
    ) as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=fields)
        writer.writeheader()

        for bracket in BRACKETS:
            for player in sorted(selected_players[bracket]):
                data = player_data[player]

                writer.writerow(
                    {
                        "player_key": player,
                        "name": sorted(data["names"])[0],
                        "name_variants": " ; ".join(sorted(data["names"])),
                        "fide_id": (
                            next(iter(data["fide_ids"]))
                            if len(data["fide_ids"]) == 1
                            else ""
                        ),
                        "median_elo": round(player_medians[player], 1),
                        "bracket": bracket,
                        "games_selected": player_game_counts[player],
                    }
                )


# ============================================================================
# PGN export
# ============================================================================


def export_selected_pgn(records):
    """Writes exactly the selected games to the output PGN."""

    with OUTPUT_PGN.open("w", encoding="utf-8") as pgn_file:
        for record in records:
            exporter = chess.pgn.StringExporter(
                columns=80,
                headers=True,
                variations=True,
                comments=True,
            )

            pgn_file.write(record.game.accept(exporter))
            pgn_file.write("\n\n")


# ============================================================================
# Report
# ============================================================================


def create_report(
    games_read,
    validated_games,
    unique_candidates,
    eligible_candidates,
    duplicate_count,
    selected_records,
    selected_players,
    player_game_counts,
    player_medians,
    rejection_counts,
    consistency_rejections,
    selection_rejections,
    rounds_executed,
):
    """Builds the extraction report."""

    bracket_report = {}

    for bracket in BRACKETS:
        players = selected_players[bracket]
        elos = [player_medians[player] for player in players]

        bracket_report[bracket] = {
            "unique_players": len(players),
            "target_players": MAX_PER_BRACKET,
            "quota_reached": len(players) == MAX_PER_BRACKET,
            "median_elo": round(median(elos), 1) if elos else None,
            "minimum_elo": min(elos) if elos else None,
            "maximum_elo": max(elos) if elos else None,
        }

    all_selected_players = set().union(*selected_players.values())

    selected_game_counts = [
        player_game_counts[player] for player in all_selected_players
    ]

    elo_gaps = [abs(record.white_elo - record.black_elo) for record in selected_records]

    return {
        "input_file": str(INPUT_PGN.resolve()),
        "output_file": str(OUTPUT_PGN.resolve()),
        "random_seed": RANDOM_SEED,
        "configuration": {
            "min_elo": MIN_ELO,
            "max_elo": MAX_ELO,
            "max_elo_difference": MAX_ELO_DIFF,
            "minimum_game_length_plies": MIN_GAME_LENGTH,
            "players_per_bracket": MAX_PER_BRACKET,
            "round_player_caps": list(ROUND_PLAYER_CAPS),
            "max_player_median_elo_difference": MAX_PLAYER_MEDIAN_ELO_DIFF,
        },
        "statistics": {
            "source_games_read": games_read,
            "games_passing_validation": validated_games,
            "unique_candidate_games": unique_candidates,
            "duplicate_games": duplicate_count,
            "selected_games": len(selected_records),
            "unique_selected_players": len(all_selected_players),
            "rounds_executed": rounds_executed,
            "games_after_player_elo_consistency": eligible_candidates,
        },
        "brackets": bracket_report,
        "all_quotas_reached": all(
            len(selected_players[b]) == MAX_PER_BRACKET for b in BRACKETS
        ),
        "player_game_distribution": {
            "minimum": min(selected_game_counts) if selected_game_counts else 0,
            "maximum": max(selected_game_counts) if selected_game_counts else 0,
            "mean": (
                round(sum(selected_game_counts) / len(selected_game_counts), 3)
                if selected_game_counts
                else 0
            ),
            "players_over_cap": sum(
                count > max(ROUND_PLAYER_CAPS) for count in selected_game_counts
            ),
        },
        "elo_gap": {
            "maximum": max(elo_gaps) if elo_gaps else None,
            "mean": round(sum(elo_gaps) / len(elo_gaps), 2) if elo_gaps else None,
        },
        "rejection_reasons": dict(rejection_counts),
        "player_elo_consistency_rejections": dict(consistency_rejections),
        "selection_rejections": dict(selection_rejections),
        "unselected_candidate_games": eligible_candidates - len(selected_records),
    }


# ============================================================================
# Main
# ============================================================================


def run():
    """Runs the complete extraction pipeline."""

    if not INPUT_PGN.exists():
        raise FileNotFoundError(f"Input PGN not found: {INPUT_PGN}")

    if INPUT_PGN.resolve() == OUTPUT_PGN.resolve():
        raise ValueError("Input and output PGN files must be different.")

    DATA_DIR.mkdir(parents=True, exist_ok=True)

    print("=" * 65)
    print("CHESS PGN EXTRACTION")
    print("=" * 65)
    print(f"Input: {INPUT_PGN.resolve()}")
    print(f"Elo range: {MIN_ELO}-{MAX_ELO}")
    print(f"Maximum opponent Elo gap: {MAX_ELO_DIFF}")
    print(f"Target: {MAX_PER_BRACKET} unique players per bracket")
    print(f"Random seed: {RANDOM_SEED}")
    print(f"Maximum player-to-median Elo difference: {MAX_PLAYER_MEDIAN_ELO_DIFF}")

    # 1. Read and validate source games once.
    records, rejection_counts, games_read = load_candidate_games()

    validated_games = len(records)

    print(f"\nSource games read: {games_read:,}")
    print(f"Games passing validation: {len(records):,}")

    # 2. Resolve player identities.
    assign_player_identities(records)

    # 3. Remove duplicate games before calculating player medians.
    records, duplicate_count = remove_duplicate_games(records)

    rejection_counts["duplicates"] += duplicate_count

    unique_candidates = len(records)

    print(f"Unique candidate games: {unique_candidates:,}")
    print(f"Duplicate games removed: {duplicate_count:,}")

    # 4. Calculate fixed player median Elos.
    player_medians = calculate_player_medians(records)

    # 5. Filter games based on individual player Elo consistency.
    records, consistency_rejections = filter_player_elo_consistency(
        records,
        player_medians,
    )

    eligible_candidates = len(records)

    print(
        "Games rejected for player Elo inconsistency: "
        f"{consistency_rejections['games_rejected_player_elo_median_diff']:,}"
    )
    print(f"Games remaining after consistency filter: {eligible_candidates:,}")

    # 6. Assign stable player brackets using the original medians.
    assign_player_brackets(records, player_medians)

    # 5. Select games.
    (
        selected_records,
        selected_players,
        player_game_counts,
        selection_rejections,
        rounds_executed,
    ) = select_games(records)

    # 6. Export outputs.
    export_selected_pgn(selected_records)

    export_selected_games(selected_records)

    export_selected_players(
        selected_records,
        selected_players,
        player_game_counts,
        player_medians,
    )

    # 7. Generate report.
    report = create_report(
        games_read=games_read,
        validated_games=validated_games,
        duplicate_count=duplicate_count,
        selected_records=selected_records,
        selected_players=selected_players,
        player_game_counts=player_game_counts,
        player_medians=player_medians,
        rejection_counts=rejection_counts,
        selection_rejections=selection_rejections,
        rounds_executed=rounds_executed,
        unique_candidates=unique_candidates,
        eligible_candidates=eligible_candidates,
        consistency_rejections=consistency_rejections,
    )

    with REPORT_JSON.open("w", encoding="utf-8") as report_file:
        json.dump(
            report,
            report_file,
            indent=4,
            ensure_ascii=False,
        )

    # 8. Display summary.
    print("\n" + "=" * 65)
    print("EXTRACTION SUMMARY")
    print("=" * 65)

    print(f"Source games read: {games_read:,}")
    print(f"Unique candidate games: {len(records):,}")
    print(f"Selected games: {len(selected_records):,}")
    print(
        "Unique selected players: "
        f"{sum(len(players) for players in selected_players.values()):,}"
    )

    print("\nPlayers per bracket:")

    for bracket in BRACKETS:
        count = len(selected_players[bracket])
        status = "OK" if count == MAX_PER_BRACKET else "INCOMPLETE"

        print(f"  {bracket:>10}: {count:>3}/{MAX_PER_BRACKET} [{status}]")

    print("\nAll quotas reached:", report["all_quotas_reached"])

    print("\nOutput files:")
    print(f"  PGN:     {OUTPUT_PGN}")
    print(f"  Players: {PLAYERS_CSV}")
    print(f"  Games:   {GAMES_CSV}")
    print(f"  Report:  {REPORT_JSON}")

    print("=" * 65)

    return report


if __name__ == "__main__":
    run()
