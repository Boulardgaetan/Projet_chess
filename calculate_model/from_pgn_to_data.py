# Projet Chess - Chess game analysis and performance modeling tool.
# Copyright (C) 2026  Gaëtan
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published
# by the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

import csv
import hashlib
import io
import json
import os
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path

import chess
import chess.engine
import chess.pgn
import chess.polyglot

from src.utils import centipoints_to_win_rate

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

ENGINE_DEPTH = 14
MULTIPV = 5
PLAYABLE_MOVE_THRESHOLD = 0.05

DATASET_COLUMNS = [
    "PlayerKey",
    "Elo",
    "WinRateLoss",
    "PlayableMovesCount",
]


# ---------------------------------------------------------------------------
# Player data
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Player:
    name: str
    median_elo: float
    fide_id: str | None
    player_key: str | None = None


@dataclass
class PlayerIndex:
    """Indexes players by FIDE ID and normalized name."""

    by_fide_id: dict[str, Player]
    by_name: dict[str, Player]
    ambiguous_names: set[str]


class PlayerNotFoundError(ValueError):
    """Raised when a PGN player cannot be matched to the players CSV."""


def normalize_name(name: str) -> str:
    """Normalize a player name to facilitate identity matching."""
    normalized = unicodedata.normalize("NFKD", name)
    normalized = "".join(
        character for character in normalized if not unicodedata.combining(character)
    )
    return " ".join(normalized.casefold().split())


def normalize_fide_id(fide_id: str | None) -> str | None:
    """Normalize a FIDE ID read from a CSV or PGN header."""
    if not fide_id:
        return None

    fide_id = fide_id.strip()

    if not fide_id or fide_id == "?":
        return None

    return fide_id


def find_column(
    fieldnames: list[str],
    aliases: tuple[str, ...],
) -> str | None:
    """Find a CSV column using case-insensitive aliases."""
    normalized_fields = {
        field.casefold().replace("_", "").replace(" ", ""): field
        for field in fieldnames
    }

    for alias in aliases:
        key = alias.casefold().replace("_", "").replace(" ", "")
        if key in normalized_fields:
            return normalized_fields[key]

    return None


def load_players(players_csv_path: str | Path) -> PlayerIndex:
    """
    Load player identities and median Elo ratings from players_selected.csv.

    Players are indexed by FIDE ID whenever possible. A normalized name is
    used as a fallback only when it identifies a single player.
    """
    with open(players_csv_path, encoding="utf-8-sig", newline="") as csv_file:
        reader = csv.DictReader(csv_file)
        fieldnames = reader.fieldnames or []

        player_key_column = find_column(
            fieldnames,
            ("player_key", "playerkey"),
        )
        name_column = find_column(
            fieldnames,
            ("name", "player_name", "pgn_name", "normalized_name"),
        )
        fide_column = find_column(
            fieldnames,
            ("fide_id", "fideid", "player_fide_id", "fide"),
        )
        elo_column = find_column(
            fieldnames,
            ("median_elo", "elo_median", "medianelo", "elo"),
        )

        if name_column is None or elo_column is None:
            raise ValueError(
                "players_selected.csv must contain a player name column "
                "and a median Elo column."
            )

        players_by_fide_id: dict[str, Player] = {}
        players_by_name_candidates: dict[str, list[Player]] = {}

        for row in reader:
            name = row[name_column].strip()

            if not name:
                continue

            player_key = (
                row[player_key_column].strip() or None
                if player_key_column is not None
                else None
            )

            try:
                median_elo = float(row[elo_column])
            except (TypeError, ValueError):
                raise ValueError(f"Invalid median Elo for player {name!r}.") from None

            fide_id = (
                normalize_fide_id(row[fide_column]) if fide_column is not None else None
            )

            player = Player(
                name=name,
                median_elo=median_elo,
                fide_id=fide_id,
                player_key=player_key,
            )

            if fide_id is not None:
                existing_player = players_by_fide_id.get(fide_id)

                if (
                    existing_player is not None
                    and existing_player.median_elo != median_elo
                ):
                    raise ValueError(
                        f"Conflicting median Elo values for FIDE ID {fide_id}."
                    )

                players_by_fide_id[fide_id] = player

            normalized_name = normalize_name(name)
            players_by_name_candidates.setdefault(normalized_name, []).append(player)

    players_by_name: dict[str, Player] = {}
    ambiguous_names: set[str] = set()

    for normalized_name, candidates in players_by_name_candidates.items():
        identities = {
            candidate.fide_id if candidate.fide_id is not None else candidate.name
            for candidate in candidates
        }

        if len(identities) == 1:
            players_by_name[normalized_name] = candidates[0]
        else:
            ambiguous_names.add(normalized_name)

    return PlayerIndex(
        by_fide_id=players_by_fide_id,
        by_name=players_by_name,
        ambiguous_names=ambiguous_names,
    )


def get_header_value(headers, key: str) -> str | None:
    """Retrieve a PGN header without depending on its capitalization."""
    key = key.casefold()

    for header, value in headers.items():
        if header.casefold() == key:
            return value

    return None


def get_player_elo(
    headers,
    color: chess.Color,
    players: PlayerIndex,
) -> float:
    """Return the median Elo of a player identified from PGN headers."""
    return get_player(headers, color, players).median_elo


def get_player(
    headers,
    color: chess.Color,
    players: PlayerIndex,
) -> Player:
    """Identify a player from PGN headers and return their full data."""
    prefix = "White" if color == chess.WHITE else "Black"

    fide_id = normalize_fide_id(get_header_value(headers, f"{prefix}FideId"))

    # A supplied and normalized FIDE ID takes precedence over the name.
    if fide_id is not None:
        player = players.by_fide_id.get(fide_id)

        if player is None:
            raise PlayerNotFoundError(
                f"FIDE ID {fide_id!r} was not found in players_selected.csv."
            )

        return player

    # Fall back to the name only when no FIDE ID is available.
    name = get_header_value(headers, prefix)

    if not name:
        raise PlayerNotFoundError(f"Missing {prefix} player name in PGN headers.")

    normalized_name = normalize_name(name)

    if normalized_name in players.ambiguous_names:
        raise PlayerNotFoundError(f"Ambiguous player name in PGN: {name!r}.")

    player = players.by_name.get(normalized_name)

    if player is None:
        raise PlayerNotFoundError(
            f"Player {name!r} was not found in players_selected.csv."
        )

    return player


# ---------------------------------------------------------------------------
# Progress saves
# ---------------------------------------------------------------------------


def load_progress(progress_path: str | Path) -> int:
    """Return the index of the last completely processed game."""
    progress_path = Path(progress_path)

    if not progress_path.exists():
        return 0

    try:
        with open(progress_path, encoding="utf-8") as file:
            data = json.load(file)

        return max(0, int(data.get("last_completed_game", 0)))

    except (json.JSONDecodeError, ValueError, TypeError):
        print("Invalid progress file. Restarting from game #0.")
        return 0


def load_progress_state(progress_path: str | Path) -> dict:
    """Load the complete, validated extraction checkpoint."""
    progress_path = Path(progress_path)

    if not progress_path.exists():
        return {
            "last_completed_game": 0,
            "games_analysed": 0,
            "games_skipped": 0,
            "observations_written": 0,
            "csv_offset": 0,
            "pgn_sha256": None,
        }

    try:
        with open(progress_path, encoding="utf-8") as file:
            data = json.load(file)
    except (json.JSONDecodeError, OSError) as error:
        raise RuntimeError(
            "Progress file is unreadable. Restore it or restart "
            "the extraction after backing up the dataset."
        ) from error

    required_keys = {
        "last_completed_game",
        "games_analysed",
        "games_skipped",
        "observations_written",
        "csv_offset",
        "pgn_sha256",
    }

    if not isinstance(data, dict) or not required_keys.issubset(data):
        raise RuntimeError(
            "Progress file is incomplete or incompatible with the "
            "transactional checkpoint system."
        )

    for key in required_keys - {"pgn_sha256"}:
        value = data[key]

        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise RuntimeError(f"Invalid value for {key!r} in progress file.")

    pgn_sha256 = data["pgn_sha256"]

    if (
        not isinstance(pgn_sha256, str)
        or len(pgn_sha256) != 64
        or any(c not in "0123456789abcdef" for c in pgn_sha256)
    ):
        raise RuntimeError("Invalid PGN SHA-256 hash in progress file.")

    return data


def save_progress(
    progress_path: str | Path,
    game_index: int,
    games_analysed: int,
    observations_written: int,
    csv_offset: int,
    pgn_sha256: str,
    games_skipped: int = 0,
) -> None:
    """Atomically save a complete extraction checkpoint."""
    progress_path = Path(progress_path)
    progress_path.parent.mkdir(parents=True, exist_ok=True)

    data = {
        "last_completed_game": game_index,
        "games_analysed": games_analysed,
        "games_skipped": games_skipped,
        "observations_written": observations_written,
        "csv_offset": csv_offset,
        "pgn_sha256": pgn_sha256,
    }

    temporary_path = progress_path.with_suffix(progress_path.suffix + ".tmp")

    with open(temporary_path, "w", encoding="utf-8") as file:
        json.dump(data, file, indent=4)
        file.flush()
        os.fsync(file.fileno())

    os.replace(temporary_path, progress_path)


def calculate_file_hash(file_path: str | Path) -> str:
    """Calculate the SHA-256 hash of a file."""
    sha256 = hashlib.sha256()

    with open(file_path, "rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            sha256.update(chunk)

    return sha256.hexdigest()


# ---------------------------------------------------------------------------
# Position analysis
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PositionAnalysis:
    """Evaluation and playable-move information for one position."""

    win_rate: float
    playable_moves_count: int


def analyse_position(
    board: chess.Board,
    engine: chess.engine.SimpleEngine,
    limit: chess.engine.Limit,
) -> PositionAnalysis:
    """
    Analyse a position and calculate its white win probability.

    PlayableMovesCount retains the previous definition: among the five
    Stockfish principal variations, count the moves whose estimated win
    probability is within 0.05 of the best variation.
    """
    if board.is_game_over(claim_draw=False):
        outcome = board.outcome(claim_draw=False)

        if outcome is None or outcome.winner is None:
            win_rate = 0.5
        else:
            win_rate = 1.0 if outcome.winner == chess.WHITE else 0.0

        return PositionAnalysis(
            win_rate=win_rate,
            playable_moves_count=0,
        )

    start = time.perf_counter()

    infos = engine.analyse(board, limit, multipv=MULTIPV)

    elapsed = time.perf_counter() - start

    if elapsed > 3:
        print(
            f"Analyse lente : {elapsed:.2f}s | "
            f"Coup {board.fullmove_number} | "
            f"Trait : {'Blancs' if board.turn else 'Noirs'} | "
            f"FEN : {board.fen()}"
        )

    # python-chess may return a single dictionary instead of a list.
    if isinstance(infos, dict):
        infos = [infos]

    win_rates = []

    for info in infos:
        score = info["score"].white().score(mate_score=100000)
        win_rates.append(centipoints_to_win_rate(score))

    if not win_rates:
        raise RuntimeError("Stockfish returned no position evaluations.")

    best_win_rate = win_rates[0]

    playable_moves_count = sum(
        abs(win_rate - best_win_rate) <= PLAYABLE_MOVE_THRESHOLD
        for win_rate in win_rates
    )

    return PositionAnalysis(
        win_rate=best_win_rate,
        playable_moves_count=playable_moves_count,
    )


def calculate_move_loss(
    win_rate_before: float,
    win_rate_after: float,
    mover: chess.Color,
) -> float:
    """
    Calculate the win-rate loss from the perspective of the player who moved.

    Evaluations are expressed from White's perspective.
    """
    if mover == chess.WHITE:
        return max(0.0, win_rate_before - win_rate_after)

    return max(0.0, win_rate_after - win_rate_before)


def is_book_move(
    board: chess.Board,
    move: chess.Move,
    book_reader: chess.polyglot.MemoryMappedReader,
) -> bool:
    """Check whether a move belongs to the Polyglot opening book."""
    return any(entry.move == move for entry in book_reader.find_all(board))


# ---------------------------------------------------------------------------
# Game analysis
# ---------------------------------------------------------------------------


def analyse_game(
    game: chess.pgn.Game,
    engine: chess.engine.SimpleEngine,
    book_reader: chess.polyglot.MemoryMappedReader,
    players: PlayerIndex,
    limit: chess.engine.Limit,
) -> list[tuple[float, float, int]]:
    """
    Analyse one game and return its dataset observations.

    Each non-book move produces one observation:
        (player median Elo, win-rate loss, playable moves count)

    The evaluation after a move is reused as the evaluation before the next
    move, unless an opening-book move occurs in between.
    """
    white_player = get_player(game.headers, chess.WHITE, players)
    black_player = get_player(game.headers, chess.BLACK, players)

    board = game.board()
    observations = []

    current_analysis: PositionAnalysis | None = None

    for move in game.mainline_moves():
        if is_book_move(board, move, book_reader):
            board.push(move)

            # The next non-book move starts from a different position.
            current_analysis = None
            continue

        mover = board.turn

        if current_analysis is None:
            current_analysis = analyse_position(board, engine, limit)

        analysis_before = current_analysis

        board.push(move)

        analysis_after = analyse_position(board, engine, limit)

        loss = calculate_move_loss(
            analysis_before.win_rate,
            analysis_after.win_rate,
            mover,
        )

        player = white_player if mover == chess.WHITE else black_player

        observations.append(
            (
                player.player_key,
                player.median_elo,
                loss,
                analysis_before.playable_moves_count,
            )
        )

        current_analysis = analysis_after

    return observations


# ---------------------------------------------------------------------------
# Dataset generation
# ---------------------------------------------------------------------------


def save_dataset_header(writer: csv.writer) -> None:
    """Write the dataset column names."""
    writer.writerow(DATASET_COLUMNS)


def run(
    games_path: str | Path,
    players_csv_path: str | Path,
    stockfish_path: str | Path,
    bookmoves_path: str | Path,
    csv_path: str | Path,
    progress_path: str | Path,
) -> None:
    """
    Analyse the selected PGN corpus and generate the training dataset.

    Each completed game is committed transactionally:
    - observations are flushed to the CSV;
    - the CSV byte offset and cumulative counters are saved atomically;
    - if checkpoint saving fails, the CSV is rolled back.

    On restart, uncommitted CSV data is automatically truncated.
    """
    players = load_players(players_csv_path)
    limit = chess.engine.Limit(depth=ENGINE_DEPTH, time=20)

    output_path = Path(csv_path)
    progress_path = Path(progress_path)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    progress_path.parent.mkdir(parents=True, exist_ok=True)

    # Identify the exact source corpus used for this extraction.
    pgn_sha256 = calculate_file_hash(games_path)

    has_checkpoint = progress_path.exists()
    state = load_progress_state(progress_path)

    if has_checkpoint and state["pgn_sha256"] != pgn_sha256:
        raise RuntimeError(
            "The source PGN file has changed since the last checkpoint. "
            "Resume is not possible with a different source corpus. "
            "Restore the original PGN or start a new extraction."
        )

    last_completed_game = state["last_completed_game"]
    games_analysed = state["games_analysed"]
    games_skipped = state["games_skipped"]
    observations_written = state["observations_written"]
    csv_offset = state["csv_offset"]

    resuming = has_checkpoint

    if resuming:
        if not output_path.exists():
            raise RuntimeError("Cannot resume: the dataset CSV is missing.")

        if output_path.stat().st_size < csv_offset:
            raise RuntimeError(
                "Cannot resume: the dataset CSV is shorter than "
                "the last committed checkpoint."
            )

        raw_mode = "r+b"

    else:
        if output_path.exists() and output_path.stat().st_size > 0:
            raise RuntimeError(
                "A dataset already exists but no valid progress "
                "checkpoint was found. Back it up or remove it "
                "together with the progress file before restarting."
            )

        raw_mode = "w+b"

    games_read = 0

    print(
        f"{'Resuming after' if resuming else 'Starting from'} "
        f"game #{last_completed_game}..."
    )

    with (
        open(games_path, encoding="utf-8", errors="replace") as pgn_file,
        open(output_path, raw_mode) as raw_csv_file,
    ):
        # Restore the CSV to the last committed position.
        if resuming:
            raw_csv_file.truncate(csv_offset)
            raw_csv_file.seek(csv_offset)

        csv_file = io.TextIOWrapper(
            raw_csv_file,
            encoding="utf-8",
            newline="",
        )

        try:
            writer = csv.writer(csv_file)

            if not resuming:
                save_dataset_header(writer)

                csv_file.flush()
                os.fsync(raw_csv_file.fileno())

                csv_offset = raw_csv_file.tell()

                # Commit the initial CSV header.
                save_progress(
                    progress_path,
                    game_index=0,
                    games_analysed=0,
                    observations_written=0,
                    csv_offset=csv_offset,
                    pgn_sha256=pgn_sha256,
                    games_skipped=0,
                )

            with (
                chess.engine.SimpleEngine.popen_uci(stockfish_path) as engine,
                chess.polyglot.open_reader(bookmoves_path) as book_reader,
            ):
                while True:
                    game = chess.pgn.read_game(pgn_file)

                    if game is None:
                        print("End of PGN file reached.")
                        break

                    games_read += 1

                    # Skip games already committed.
                    if games_read <= last_completed_game:
                        continue

                    # Keep the corpus checks lightweight.
                    if game.errors:
                        print(f"[SKIP] Game {games_read}: PGN parsing errors.")

                        games_skipped += 1

                        save_progress(
                            progress_path,
                            game_index=games_read,
                            games_analysed=games_analysed,
                            observations_written=observations_written,
                            csv_offset=csv_offset,
                            pgn_sha256=pgn_sha256,
                            games_skipped=games_skipped,
                        )
                        last_completed_game = games_read
                        continue

                    try:
                        observations = analyse_game(
                            game,
                            engine,
                            book_reader,
                            players,
                            limit,
                        )

                    except PlayerNotFoundError as error:
                        print(f"[SKIP] Game {games_read}: {error}")

                        games_skipped += 1

                        save_progress(
                            progress_path,
                            game_index=games_read,
                            games_analysed=games_analysed,
                            observations_written=observations_written,
                            csv_offset=csv_offset,
                            pgn_sha256=pgn_sha256,
                            games_skipped=games_skipped,
                        )
                        last_completed_game = games_read
                        continue

                    # Save the state before writing this game's data.
                    previous_offset = csv_offset
                    previous_analysed = games_analysed
                    previous_observations = observations_written

                    try:
                        writer.writerows(observations)

                        # Ensure the CSV data reaches disk first.
                        csv_file.flush()
                        os.fsync(raw_csv_file.fileno())

                        new_offset = raw_csv_file.tell()

                        # Update cumulative counters.
                        games_analysed += 1
                        observations_written += len(observations)

                        # Commit the new checkpoint.
                        save_progress(
                            progress_path,
                            game_index=games_read,
                            games_analysed=games_analysed,
                            observations_written=observations_written,
                            csv_offset=new_offset,
                            pgn_sha256=pgn_sha256,
                            games_skipped=games_skipped,
                        )

                        csv_offset = new_offset
                        last_completed_game = games_read

                    except Exception:
                        # The JSON checkpoint was not successfully
                        # committed: restore the previous CSV state.
                        csv_file.flush()

                        raw_csv_file.seek(previous_offset)
                        raw_csv_file.truncate(previous_offset)
                        raw_csv_file.flush()
                        os.fsync(raw_csv_file.fileno())

                        games_analysed = previous_analysed
                        observations_written = previous_observations

                        raise

                    if games_read % 10 == 0:
                        print(
                            f"{games_read} games read | "
                            f"{games_analysed} analysed | "
                            f"{games_skipped} skipped | "
                            f"{observations_written} observations"
                        )

        finally:
            # Flush pending text data and detach the wrapper.
            # The binary file is closed by its own context manager.
            csv_file.flush()
            csv_file.detach()

    read = max(last_completed_game, games_read)

    print("\nExtraction completed.")
    print(f"Games read in source file: {games_read}")
    print(f"Games analysed (cumulative): {games_analysed}")
    print(f"Games skipped (cumulative): {games_skipped}")
    print(f"Observations written (cumulative): {observations_written}")
    print(f"Last completed game: {last_completed_game if games_read == 0 else read}")
    print(f"Dataset: {output_path}")
