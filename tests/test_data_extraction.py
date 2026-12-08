import csv
import json
import textwrap
from io import StringIO
from types import SimpleNamespace

import chess
import chess.pgn
import pytest

from calculate_model import from_pgn_to_data as extraction

TEST_PGN_HASH = "a" * 64

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def create_players_csv(tmp_path):
    """Create a small players CSV using the real project schema."""
    path = tmp_path / "players_selected.csv"

    with open(path, "w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(
            [
                "player_key",
                "name",
                "name_variants",
                "fide_id",
                "median_elo",
                "bracket",
                "games_selected",
            ]
        )
        writer.writerow(["fide_1", "Magnus Carlsen", "", "1503014", 2850, "2800+", 2])
        writer.writerow(["fide_2", "Hikaru Nakamura", "", "2016192", 2750, "2600+", 2])
        writer.writerow(["name_1", "John Smith", "", "", 1800, "1800-2000", 1])

    return path


def create_players_index(tmp_path):
    """Load the test players into a PlayerIndex."""
    return extraction.load_players(create_players_csv(tmp_path))


def create_game(pgn_text):
    """Parse a PGN string into a game."""
    return chess.pgn.read_game(StringIO(textwrap.dedent(pgn_text).strip()))


# ---------------------------------------------------------------------------
# Name and FIDE ID normalization
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Magnus Carlsen", "magnus carlsen"),
        ("  MAGNUS   CARLSEN  ", "magnus carlsen"),
        ("José García", "jose garcia"),
        ("ÉTIENNE", "etienne"),
        ("", ""),
    ],
)
def test_normalize_name(name, expected):
    assert extraction.normalize_name(name) == expected


@pytest.mark.parametrize(
    ("fide_id", "expected"),
    [
        ("1503014", "1503014"),
        (" 1503014 ", "1503014"),
        ("", None),
        (" ", None),
        ("?", None),
        (None, None),
    ],
)
def test_normalize_fide_id(fide_id, expected):
    assert extraction.normalize_fide_id(fide_id) == expected


# ---------------------------------------------------------------------------
# CSV loading
# ---------------------------------------------------------------------------


def test_load_players(tmp_path):
    players = create_players_index(tmp_path)

    assert players.by_fide_id["1503014"].name == "Magnus Carlsen"
    assert players.by_fide_id["1503014"].median_elo == 2850

    assert players.by_fide_id["2016192"].name == "Hikaru Nakamura"
    assert players.by_fide_id["2016192"].median_elo == 2750

    assert players.by_name["john smith"].median_elo == 1800


def test_load_players_rejects_missing_columns(tmp_path):
    path = tmp_path / "invalid_players.csv"
    path.write_text("player_key,fide_id\n1,1503014\n", encoding="utf-8")

    with pytest.raises(ValueError, match="player name column"):
        extraction.load_players(path)


def test_load_players_rejects_invalid_elo(tmp_path):
    path = tmp_path / "invalid_elo.csv"
    path.write_text(
        "name,median_elo\nMagnus Carlsen,not_an_elo\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="Invalid median Elo"):
        extraction.load_players(path)


def test_load_players_detects_conflicting_fide_ids(tmp_path):
    path = tmp_path / "conflicting_players.csv"
    path.write_text(
        "name,fide_id,median_elo\nPlayer One,12345,1800\nPlayer Two,12345,1900\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="Conflicting median Elo"):
        extraction.load_players(path)


def test_load_players_detects_ambiguous_names(tmp_path):
    path = tmp_path / "ambiguous_players.csv"
    path.write_text(
        "name,fide_id,median_elo\nJohn Smith,11111,1800\nJohn Smith,22222,1900\n",
        encoding="utf-8",
    )

    players = extraction.load_players(path)

    assert "john smith" in players.ambiguous_names
    assert "john smith" not in players.by_name


# ---------------------------------------------------------------------------
# Player identification from PGN headers
# ---------------------------------------------------------------------------


def test_get_player_elo_uses_accent_normalization(tmp_path):
    csv_path = tmp_path / "players.csv"
    csv_path.write_text(
        "name,fide_id,median_elo\nJosé García,,1800\n",
        encoding="utf-8",
    )
    players = extraction.load_players(csv_path)

    headers = {"White": "Jose Garcia"}

    assert extraction.get_player_elo(headers, chess.WHITE, players) == 1800


def test_get_player_elo_rejects_unknown_fide_id(tmp_path):
    players = create_players_index(tmp_path)
    headers = {
        "White": "John Smith",
        "WhiteFideId": "9999999",
    }

    with pytest.raises(
        extraction.PlayerNotFoundError,
        match="FIDE ID",
    ):
        extraction.get_player_elo(headers, chess.WHITE, players)


def test_get_player_elo_prioritizes_fide_id_over_name(tmp_path):
    players = create_players_index(tmp_path)
    headers = {
        "White": "John Smith",
        "WhiteFideId": "1503014",
    }

    assert extraction.get_player_elo(headers, chess.WHITE, players) == 2850


def test_get_player_elo_uses_fide_id(tmp_path):
    players = create_players_index(tmp_path)

    headers = {
        "White": "Magnus Carlsen",
        "WhiteFideId": "1503014",
    }

    elo = extraction.get_player_elo(headers, chess.WHITE, players)

    assert elo == 2850


def test_get_player_elo_uses_normalized_name(tmp_path):
    players = create_players_index(tmp_path)

    headers = {
        "White": "  JOHN   SMITH ",
    }

    elo = extraction.get_player_elo(headers, chess.WHITE, players)

    assert elo == 1800


def test_get_player_elo_ignores_header_capitalization(tmp_path):
    players = create_players_index(tmp_path)

    headers = {
        "white": "Magnus Carlsen",
        "whitefideid": "1503014",
    }

    elo = extraction.get_player_elo(headers, chess.WHITE, players)

    assert elo == 2850


def test_get_player_elo_rejects_unknown_player(tmp_path):
    players = create_players_index(tmp_path)

    headers = {"White": "Unknown Player"}

    with pytest.raises(extraction.PlayerNotFoundError):
        extraction.get_player_elo(headers, chess.WHITE, players)


def test_get_player_elo_rejects_ambiguous_name(tmp_path):
    path = tmp_path / "ambiguous_players.csv"
    path.write_text(
        "name,fide_id,median_elo\nJohn Smith,11111,1800\nJohn Smith,22222,1900\n",
        encoding="utf-8",
    )
    players = extraction.load_players(path)

    headers = {"White": "John Smith"}

    with pytest.raises(extraction.PlayerNotFoundError, match="Ambiguous"):
        extraction.get_player_elo(headers, chess.WHITE, players)


# ---------------------------------------------------------------------------
# Progress management
# ---------------------------------------------------------------------------


def test_load_progress_when_file_does_not_exist(tmp_path):
    assert extraction.load_progress(tmp_path / "progress.json") == 0


def test_load_progress_returns_last_completed_game(tmp_path):
    path = tmp_path / "progress.json"
    path.write_text(
        json.dumps({"last_completed_game": 125}),
        encoding="utf-8",
    )

    assert extraction.load_progress(path) == 125


def test_load_progress_rejects_negative_index(tmp_path):
    path = tmp_path / "progress.json"
    path.write_text(
        json.dumps({"last_completed_game": -10}),
        encoding="utf-8",
    )

    assert extraction.load_progress(path) == 0


def test_load_progress_handles_invalid_json(tmp_path):
    path = tmp_path / "progress.json"
    path.write_text("{invalid json", encoding="utf-8")

    assert extraction.load_progress(path) == 0


def test_save_progress_writes_expected_data(tmp_path):
    path = tmp_path / "progress.json"

    extraction.save_progress(
        path,
        game_index=125,
        games_analysed=100,
        observations_written=8500,
        csv_offset=12345,
        games_skipped=2,
        pgn_sha256=TEST_PGN_HASH,
    )

    with open(path, encoding="utf-8") as file:
        data = json.load(file)

    assert data == {
        "last_completed_game": 125,
        "games_analysed": 100,
        "games_skipped": 2,
        "observations_written": 8500,
        "csv_offset": 12345,
        "pgn_sha256": TEST_PGN_HASH,
    }


def test_save_progress_replaces_previous_data(tmp_path):
    path = tmp_path / "progress.json"

    extraction.save_progress(path, 10, 8, 500, 10000, pgn_sha256=TEST_PGN_HASH)
    extraction.save_progress(path, 20, 15, 1000, 10001, pgn_sha256=TEST_PGN_HASH)

    with open(path, encoding="utf-8") as file:
        data = json.load(file)

    assert data["last_completed_game"] == 20
    assert data["games_analysed"] == 15
    assert data["observations_written"] == 1000
    assert data["csv_offset"] == 10001

    assert not path.with_suffix(".json.tmp").exists()


# ---------------------------------------------------------------------------
# Move loss calculation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("before", "after", "mover", "expected"),
    [
        (0.8, 0.6, chess.WHITE, 0.2),
        (0.6, 0.8, chess.WHITE, 0.0),
        (0.3, 0.5, chess.BLACK, 0.2),
        (0.5, 0.3, chess.BLACK, 0.0),
        (0.5, 0.5, chess.WHITE, 0.0),
        (0.5, 0.5, chess.BLACK, 0.0),
    ],
)
def test_calculate_move_loss(before, after, mover, expected):
    result = extraction.calculate_move_loss(before, after, mover)

    assert result == pytest.approx(expected)


# ---------------------------------------------------------------------------
# Position analysis
# ---------------------------------------------------------------------------


class FakeScore:
    def __init__(self, value):
        self.value = value

    def white(self):
        return self

    def score(self, mate_score=None):
        return self.value


class FakeEngine:
    def __init__(self, infos):
        self.infos = infos
        self.calls = []

    def analyse(self, board, limit, multipv):
        self.calls.append((board.fen(), limit, multipv))
        return self.infos


def test_is_book_move_returns_true_when_move_is_in_book():
    board = chess.Board()
    move = chess.Move.from_uci("e2e4")

    class FakeBookReader:
        def find_all(self, board):
            return [
                SimpleNamespace(move=move),
            ]

    assert extraction.is_book_move(board, move, FakeBookReader())


def test_analyse_game_invalidates_cache_after_book_move(
    tmp_path,
    monkeypatch,
):
    players = create_players_index(tmp_path)

    game = create_game(
        """
        [Event "Test"]
        [White "John Smith"]
        [Black "Magnus Carlsen"]
        [Result "*"]

        1. e4 e5 2. Nf3 Nc6 *
        """
    )

    monkeypatch.setattr(
        extraction,
        "is_book_move",
        lambda board, move, reader: board.ply() == 1,
    )

    analysed_plies = []

    def fake_analyse_position(board, engine, limit):
        ply = board.ply()
        analysed_plies.append(ply)

        return extraction.PositionAnalysis(
            win_rate=0.5,
            playable_moves_count=ply,
        )

    monkeypatch.setattr(
        extraction,
        "analyse_position",
        fake_analyse_position,
    )

    observations = extraction.analyse_game(
        game,
        engine=None,
        book_reader=None,
        players=players,
        limit=None,
    )

    assert len(observations) == 3
    assert analysed_plies == [0, 1, 2, 3, 4]

    assert [observation[3] for observation in observations] == [0, 2, 3]

    assert [observation[0] for observation in observations] == [
        "name_1",
        "name_1",
        "fide_1",
    ]


def test_is_book_move_returns_false_when_move_is_not_in_book():
    board = chess.Board()
    move = chess.Move.from_uci("e2e4")
    another_move = chess.Move.from_uci("d2d4")

    class FakeBookReader:
        def find_all(self, board):
            return [
                SimpleNamespace(move=another_move),
            ]

    assert not extraction.is_book_move(board, move, FakeBookReader())


def test_analyse_position_counts_playable_moves(monkeypatch):
    engine = FakeEngine(
        [
            {"score": FakeScore(600)},
            {"score": FakeScore(580)},
            {"score": FakeScore(400)},
            {"score": FakeScore(0)},
            {"score": FakeScore(-100)},
        ]
    )

    monkeypatch.setattr(
        extraction,
        "centipoints_to_win_rate",
        lambda score: score / 1000,
    )

    result = extraction.analyse_position(
        chess.Board(),
        engine,
        chess.engine.Limit(depth=14),
    )

    assert result.win_rate == pytest.approx(0.6)
    assert result.playable_moves_count == 2

    assert len(engine.calls) == 1
    assert engine.calls[0][2] == extraction.MULTIPV


def test_analyse_position_accepts_single_engine_result(monkeypatch):
    engine = FakeEngine({"score": FakeScore(600)})

    monkeypatch.setattr(
        extraction,
        "centipoints_to_win_rate",
        lambda score: score / 1000,
    )

    result = extraction.analyse_position(
        chess.Board(),
        engine,
        chess.engine.Limit(depth=14),
    )

    assert result.win_rate == pytest.approx(0.6)
    assert result.playable_moves_count == 1


def test_analyse_position_rejects_empty_engine_result():
    engine = FakeEngine([])

    with pytest.raises(RuntimeError, match="no position evaluations"):
        extraction.analyse_position(
            chess.Board(),
            engine,
            chess.engine.Limit(depth=14),
        )


CHECKMATE_BLACK_WINS = "rnbqkb1r/pppp1ppp/8/4p3/6Pq/5P2/PPPPP2P/RNBQKBNR w KQkq - 1 3"

CHECKMATE_WHITE_WINS = (
    "rnbqkb1r/pppp1Qpp/2n2n2/4p3/2B1P3/8/PPPP1PPP/RNB1K1NR b KQkq - 0 4"
)

STALEMATE_DRAW = "7k/5Q2/6K1/8/8/8/8/8 b - - 0 1"


@pytest.mark.parametrize(
    ("fen", "expected_win_rate", "expected_status"),
    [
        (CHECKMATE_WHITE_WINS, 1.0, "checkmate"),
        (CHECKMATE_BLACK_WINS, 0.0, "checkmate"),
        (STALEMATE_DRAW, 0.5, "stalemate"),
    ],
)
def test_analyse_position_terminal_positions(
    fen,
    expected_win_rate,
    expected_status,
):
    board = chess.Board(fen)
    engine = FakeEngine([])

    assert board.is_game_over(claim_draw=False)

    if expected_status == "checkmate":
        assert board.is_checkmate()
    else:
        assert board.is_stalemate()

    result = extraction.analyse_position(
        board,
        engine,
        chess.engine.Limit(depth=14),
    )

    assert result.win_rate == expected_win_rate
    assert result.playable_moves_count == 0


# ---------------------------------------------------------------------------
# Reprise et intégrité des fichiers
# ---------------------------------------------------------------------------


def write_progress_state(path, **overrides):
    """Write a complete checkpoint, allowing individual fields to be altered."""
    state = {
        "last_completed_game": 1,
        "games_analysed": 1,
        "games_skipped": 0,
        "observations_written": 1,
        "csv_offset": 100,
        "pgn_sha256": TEST_PGN_HASH,
    }
    state.update(overrides)

    path.write_text(
        json.dumps(state),
        encoding="utf-8",
    )


def test_load_progress_state_rejects_corrupted_json(tmp_path):
    path = tmp_path / "progress.json"
    path.write_text("{invalid json", encoding="utf-8")

    with pytest.raises(RuntimeError):
        extraction.load_progress_state(path)


@pytest.mark.parametrize(
    "invalid_value",
    [
        -1,
        True,
        "10",
    ],
)
def test_load_progress_state_rejects_invalid_counters(
    tmp_path,
    invalid_value,
):
    path = tmp_path / "progress.json"

    write_progress_state(
        path,
        games_analysed=invalid_value,
    )

    with pytest.raises(RuntimeError):
        extraction.load_progress_state(path)


@pytest.mark.parametrize(
    "invalid_hash",
    [
        "invalid",
        "A" * 64,
        "a" * 63,
    ],
)
def test_load_progress_state_rejects_invalid_pgn_hash(
    tmp_path,
    invalid_hash,
):
    path = tmp_path / "progress.json"

    write_progress_state(
        path,
        pgn_sha256=invalid_hash,
    )

    with pytest.raises(RuntimeError):
        extraction.load_progress_state(path)


def test_run_rejects_resume_when_dataset_is_missing(
    tmp_path,
):
    players_csv = create_players_csv(tmp_path)
    games_path = create_run_pgn(
        tmp_path / "games.pgn",
        [("John Smith", "Magnus Carlsen")],
    )

    csv_path = tmp_path / "dataset.csv"
    progress_path = tmp_path / "progress.json"

    extraction.save_progress(
        progress_path,
        game_index=1,
        games_analysed=1,
        games_skipped=0,
        observations_written=1,
        csv_offset=100,
        pgn_sha256=extraction.calculate_file_hash(games_path),
    )

    assert not csv_path.exists()

    with pytest.raises(RuntimeError):
        extraction.run(
            games_path,
            players_csv,
            "fake_stockfish",
            "fake_book",
            csv_path,
            progress_path,
        )


def test_run_rejects_dataset_smaller_than_checkpoint(tmp_path):
    players_csv = create_players_csv(tmp_path)
    games_path = create_run_pgn(
        tmp_path / "games.pgn",
        [("John Smith", "Magnus Carlsen")],
    )

    csv_path = tmp_path / "dataset.csv"
    progress_path = tmp_path / "progress.json"

    csv_path.write_text(
        "PlayerKey,Elo,WinRateLoss,PlayableMovesCount\n",
        encoding="utf-8",
    )

    extraction.save_progress(
        progress_path,
        game_index=1,
        games_analysed=1,
        games_skipped=0,
        observations_written=1,
        csv_offset=csv_path.stat().st_size + 100,
        pgn_sha256=extraction.calculate_file_hash(games_path),
    )

    original_csv = csv_path.read_bytes()
    original_progress = progress_path.read_bytes()

    with pytest.raises(RuntimeError):
        extraction.run(
            games_path,
            players_csv,
            "fake_stockfish",
            "fake_book",
            csv_path,
            progress_path,
        )

    assert csv_path.read_bytes() == original_csv
    assert progress_path.read_bytes() == original_progress


def test_run_rejects_nonempty_dataset_without_checkpoint(tmp_path):
    players_csv = create_players_csv(tmp_path)
    games_path = create_run_pgn(
        tmp_path / "games.pgn",
        [("John Smith", "Magnus Carlsen")],
    )

    csv_path = tmp_path / "dataset.csv"
    progress_path = tmp_path / "progress.json"

    csv_path.write_text(
        "PlayerKey,Elo,WinRateLoss,PlayableMovesCount\nname_1,1800,0.1,3\n",
        encoding="utf-8",
    )

    original_csv = csv_path.read_bytes()

    assert not progress_path.exists()

    with pytest.raises(RuntimeError):
        extraction.run(
            games_path,
            players_csv,
            "fake_stockfish",
            "fake_book",
            csv_path,
            progress_path,
        )

    assert csv_path.read_bytes() == original_csv


def test_run_truncates_uncommitted_csv_data_before_resuming(
    tmp_path,
    monkeypatch,
):
    players_csv = create_players_csv(tmp_path)

    games_path = create_run_pgn(
        tmp_path / "games.pgn",
        [
            ("John Smith", "Magnus Carlsen"),
            ("Magnus Carlsen", "John Smith"),
        ],
    )

    csv_path = tmp_path / "dataset.csv"
    progress_path = tmp_path / "progress.json"

    committed_content = (
        b"PlayerKey,Elo,WinRateLoss,PlayableMovesCount\nname_1,1800.0,0.1,3\n"
    )

    csv_path.write_bytes(committed_content + b"partial,uncommitted")

    extraction.save_progress(
        progress_path,
        game_index=1,
        games_analysed=1,
        games_skipped=0,
        observations_written=1,
        csv_offset=len(committed_content),
        pgn_sha256=extraction.calculate_file_hash(games_path),
    )

    patch_external_resources(monkeypatch)

    analysed_games = []

    def fake_analyse_game(game, engine, book_reader, players, limit):
        analysed_games.append(game.headers["White"])
        return [("fide_1", 2750.0, 0.2, 4)]

    monkeypatch.setattr(
        extraction,
        "analyse_game",
        fake_analyse_game,
    )

    extraction.run(
        games_path,
        players_csv,
        "fake_stockfish",
        "fake_book",
        csv_path,
        progress_path,
    )

    assert analysed_games == ["Magnus Carlsen"]

    rows = read_dataset(csv_path)

    assert len(rows) == 2

    assert rows[0] == {
        "PlayerKey": "name_1",
        "Elo": "1800.0",
        "WinRateLoss": "0.1",
        "PlayableMovesCount": "3",
    }

    assert rows[1] == {
        "PlayerKey": "fide_1",
        "Elo": "2750.0",
        "WinRateLoss": "0.2",
        "PlayableMovesCount": "4",
    }

    assert b"partial,uncommitted" not in csv_path.read_bytes()

    with open(progress_path, encoding="utf-8") as file:
        progress = json.load(file)

    assert progress["last_completed_game"] == 2
    assert progress["games_analysed"] == 2
    assert progress["observations_written"] == 2
    assert progress["csv_offset"] == csv_path.stat().st_size


# ---------------------------------------------------------------------------
# Game analysis
# ---------------------------------------------------------------------------


def test_analyse_game_attributes_observations_to_correct_players(
    tmp_path,
    monkeypatch,
):
    players = create_players_index(tmp_path)

    game = create_game(
        """
        [Event "Test"]
        [White "John Smith"]
        [Black "Magnus Carlsen"]
        [Result "*"]

        1. e4 e5 2. Nf3 Nc6 *
        """
    )

    monkeypatch.setattr(
        extraction,
        "is_book_move",
        lambda board, move, reader: board.ply() == 0,
    )

    analyses = {
        1: extraction.PositionAnalysis(0.6, 3),
        2: extraction.PositionAnalysis(0.5, 2),
        3: extraction.PositionAnalysis(0.4, 4),
        4: extraction.PositionAnalysis(0.7, 1),
    }

    monkeypatch.setattr(
        extraction,
        "analyse_position",
        lambda board, engine, limit: analyses[board.ply()],
    )

    observations = extraction.analyse_game(
        game,
        engine=None,
        book_reader=None,
        players=players,
        limit=None,
    )

    assert len(observations) == 3

    assert observations[0] == ("fide_1", 2850, 0.0, 3)
    assert observations[1] == ("name_1", 1800, pytest.approx(0.1), 2)
    assert observations[2][0] == "fide_1"
    assert observations[2][1] == 2850
    assert observations[2][2] == pytest.approx(0.3)
    assert observations[2][3] == 4


def test_analyse_game_rejects_unknown_player(tmp_path):
    players = create_players_index(tmp_path)

    game = create_game(
        """
        [Event "Test"]
        [White "Unknown Player"]
        [Black "Magnus Carlsen"]
        [Result "*"]

        1. e4 *
        """
    )

    with pytest.raises(extraction.PlayerNotFoundError):
        extraction.analyse_game(
            game,
            engine=None,
            book_reader=None,
            players=players,
            limit=None,
        )


# ---------------------------------------------------------------------------
# Dataset generation: run()
# ---------------------------------------------------------------------------


class FakeContextManager:
    """Minimal replacement for Stockfish and the Polyglot reader."""

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False


def patch_external_resources(monkeypatch):
    """Prevent run() from launching Stockfish or opening a real book."""
    monkeypatch.setattr(
        extraction.chess.engine.SimpleEngine,
        "popen_uci",
        staticmethod(lambda path: FakeContextManager()),
    )

    monkeypatch.setattr(
        extraction.chess.polyglot,
        "open_reader",
        lambda path: FakeContextManager(),
    )


def create_run_pgn(path, games):
    """Write several valid PGN games to a file."""
    pgn = ""

    for index, (white, black) in enumerate(games, start=1):
        pgn += (
            f'[Event "Test {index}"]\n'
            f'[White "{white}"]\n'
            f'[Black "{black}"]\n'
            '[Result "*"]\n'
            "\n"
            "1. e4 e5 *\n\n"
        )

    path.write_text(pgn, encoding="utf-8")
    return path


def read_dataset(path):
    """Read the generated CSV as dictionaries."""
    with open(path, encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file))


def test_run_creates_dataset_and_saves_progress(tmp_path, monkeypatch):
    players_csv = create_players_csv(tmp_path)
    games_path = create_run_pgn(
        tmp_path / "games.pgn",
        [
            ("John Smith", "Magnus Carlsen"),
            ("Magnus Carlsen", "John Smith"),
        ],
    )

    csv_path = tmp_path / "output" / "dataset.csv"
    progress_path = tmp_path / "output" / "progress.json"

    patch_external_resources(monkeypatch)

    def fake_analyse_game(game, engine, book_reader, players, limit):
        return [
            ("name_1", 1800.0, 0.1, 3),
            ("fide_1", 2850.0, 0.2, 2),
        ]

    monkeypatch.setattr(
        extraction,
        "analyse_game",
        fake_analyse_game,
    )

    extraction.run(
        games_path,
        players_csv,
        "fake_stockfish",
        "fake_book",
        csv_path,
        progress_path,
    )

    rows = read_dataset(csv_path)

    assert len(rows) == 4

    assert rows[0] == {
        "PlayerKey": "name_1",
        "Elo": "1800.0",
        "WinRateLoss": "0.1",
        "PlayableMovesCount": "3",
    }

    assert rows[1] == {
        "PlayerKey": "fide_1",
        "Elo": "2850.0",
        "WinRateLoss": "0.2",
        "PlayableMovesCount": "2",
    }

    with open(progress_path, encoding="utf-8") as file:
        progress = json.load(file)

    assert progress["last_completed_game"] == 2
    assert progress["games_analysed"] == 2
    assert progress["observations_written"] == 4


def test_run_resumes_without_reprocessing_completed_games(
    tmp_path,
    monkeypatch,
):
    players_csv = create_players_csv(tmp_path)

    games_path = create_run_pgn(
        tmp_path / "games.pgn",
        [
            ("John Smith", "Magnus Carlsen"),
            ("Magnus Carlsen", "John Smith"),
        ],
    )

    csv_path = tmp_path / "dataset.csv"
    progress_path = tmp_path / "progress.json"

    with open(csv_path, "w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(extraction.DATASET_COLUMNS)
        writer.writerow(["name_1", 1800.0, 0.1, 3])

    extraction.save_progress(
        progress_path,
        game_index=1,
        games_analysed=1,
        observations_written=1,
        csv_offset=csv_path.stat().st_size,
        pgn_sha256=extraction.calculate_file_hash(games_path),
    )

    patch_external_resources(monkeypatch)

    analysed_games = []

    def fake_analyse_game(game, engine, book_reader, players, limit):
        analysed_games.append(game.headers["White"])
        return [("fide_1", 2750.0, 0.2, 4)]

    monkeypatch.setattr(
        extraction,
        "analyse_game",
        fake_analyse_game,
    )

    extraction.run(
        games_path,
        players_csv,
        "fake_stockfish",
        "fake_book",
        csv_path,
        progress_path,
    )

    assert analysed_games == ["Magnus Carlsen"]

    rows = read_dataset(csv_path)

    assert len(rows) == 2
    assert rows[0]["PlayerKey"] == "name_1"
    assert rows[0]["Elo"] == "1800.0"
    assert rows[1]["PlayerKey"] == "fide_1"
    assert rows[1]["Elo"] == "2750.0"

    with open(progress_path, encoding="utf-8") as file:
        progress = json.load(file)

    assert progress["last_completed_game"] == 2


def test_run_skips_games_with_unknown_players(
    tmp_path,
    monkeypatch,
):
    players_csv = create_players_csv(tmp_path)

    games_path = create_run_pgn(
        tmp_path / "games.pgn",
        [
            ("Unknown Player", "Magnus Carlsen"),
            ("John Smith", "Magnus Carlsen"),
        ],
    )

    csv_path = tmp_path / "dataset.csv"
    progress_path = tmp_path / "progress.json"

    patch_external_resources(monkeypatch)

    def fake_analyse_game(game, engine, book_reader, players, limit):
        if game.headers["White"] == "Unknown Player":
            raise extraction.PlayerNotFoundError("Unknown player in test.")

        return [("name_1", 1800.0, 0.1, 3)]

    monkeypatch.setattr(
        extraction,
        "analyse_game",
        fake_analyse_game,
    )

    extraction.run(
        games_path,
        players_csv,
        "fake_stockfish",
        "fake_book",
        csv_path,
        progress_path,
    )

    rows = read_dataset(csv_path)

    assert len(rows) == 1
    assert rows[0] == {
        "PlayerKey": "name_1",
        "Elo": "1800.0",
        "WinRateLoss": "0.1",
        "PlayableMovesCount": "3",
    }

    with open(progress_path, encoding="utf-8") as file:
        progress = json.load(file)

    assert progress["last_completed_game"] == 2
    assert progress["games_analysed"] == 1
    assert progress["games_skipped"] == 1
    assert progress["observations_written"] == 1


def test_run_skips_malformed_pgn_and_continues(
    tmp_path,
    monkeypatch,
):
    players_csv = create_players_csv(tmp_path)

    malformed_game = (
        '[Event "Malformed game"]\n'
        '[White "John Smith"]\n'
        '[Black "Magnus Carlsen"]\n'
        '[Result "*"]\n'
        "\n"
        "1. e5 *\n\n"
    )

    valid_game = (
        '[Event "Valid game"]\n'
        '[White "John Smith"]\n'
        '[Black "Magnus Carlsen"]\n'
        '[Result "*"]\n'
        "\n"
        "1. e4 e5 *\n\n"
    )

    games_path = tmp_path / "games.pgn"
    games_path.write_text(
        malformed_game + valid_game,
        encoding="utf-8",
    )

    csv_path = tmp_path / "dataset.csv"
    progress_path = tmp_path / "progress.json"

    patch_external_resources(monkeypatch)

    analysed_games = []

    def fake_analyse_game(game, engine, book_reader, players, limit):
        analysed_games.append(game.headers["Event"])
        return [("name_1", 1800.0, 0.1, 3)]

    monkeypatch.setattr(
        extraction,
        "analyse_game",
        fake_analyse_game,
    )

    original_save_progress = extraction.save_progress
    checkpoints = []

    def tracking_save_progress(*args, **kwargs):
        checkpoints.append(kwargs.copy())
        return original_save_progress(*args, **kwargs)

    monkeypatch.setattr(
        extraction,
        "save_progress",
        tracking_save_progress,
    )

    extraction.run(
        games_path,
        players_csv,
        "fake_stockfish",
        "fake_book",
        csv_path,
        progress_path,
    )

    assert analysed_games == ["Valid game"]

    rows = read_dataset(csv_path)

    assert len(rows) == 1
    assert rows[0]["PlayerKey"] == "name_1"
    assert rows[0]["Elo"] == "1800.0"

    with open(progress_path, encoding="utf-8") as file:
        progress = json.load(file)

    assert progress["last_completed_game"] == 2
    assert progress["games_analysed"] == 1
    assert progress["games_skipped"] == 1
    assert progress["observations_written"] == 1

    assert checkpoints[1]["game_index"] == 1
    assert checkpoints[1]["csv_offset"] == checkpoints[0]["csv_offset"]


def test_run_writes_header_when_no_observations_are_generated(
    tmp_path,
    monkeypatch,
):
    players_csv = create_players_csv(tmp_path)
    games_path = create_run_pgn(
        tmp_path / "games.pgn",
        [("John Smith", "Magnus Carlsen")],
    )

    csv_path = tmp_path / "dataset.csv"
    progress_path = tmp_path / "progress.json"

    patch_external_resources(monkeypatch)

    monkeypatch.setattr(
        extraction,
        "analyse_game",
        lambda *args: [],
    )

    extraction.run(
        games_path,
        players_csv,
        "fake_stockfish",
        "fake_book",
        csv_path,
        progress_path,
    )

    with open(csv_path, encoding="utf-8", newline="") as file:
        rows = list(csv.reader(file))

    assert rows == [extraction.DATASET_COLUMNS]

    with open(progress_path, encoding="utf-8") as file:
        progress = json.load(file)

    assert progress["last_completed_game"] == 1
    assert progress["games_analysed"] == 1
    assert progress["observations_written"] == 0


def test_run_rolls_back_csv_when_progress_save_fails(
    tmp_path,
    monkeypatch,
):
    players_csv = create_players_csv(tmp_path)

    games_path = create_run_pgn(
        tmp_path / "games.pgn",
        [("John Smith", "Magnus Carlsen")],
    )

    csv_path = tmp_path / "dataset.csv"
    progress_path = tmp_path / "progress.json"

    patch_external_resources(monkeypatch)

    monkeypatch.setattr(
        extraction,
        "analyse_game",
        lambda *args: [("name_1", 1800.0, 0.1, 3)],
    )

    original_save_progress = extraction.save_progress
    save_calls = 0

    def failing_save_progress(*args, **kwargs):
        nonlocal save_calls
        save_calls += 1

        if save_calls == 1:
            return original_save_progress(*args, **kwargs)

        raise OSError("Simulated JSON write failure")

    monkeypatch.setattr(
        extraction,
        "save_progress",
        failing_save_progress,
    )

    with pytest.raises(OSError, match="Simulated JSON write failure"):
        extraction.run(
            games_path,
            players_csv,
            "fake_stockfish",
            "fake_book",
            csv_path,
            progress_path,
        )

    with open(csv_path, encoding="utf-8", newline="") as file:
        rows = list(csv.reader(file))

    assert rows == [extraction.DATASET_COLUMNS]

    with open(progress_path, encoding="utf-8") as file:
        progress = json.load(file)

    assert progress["last_completed_game"] == 0
    assert progress["observations_written"] == 0

    monkeypatch.setattr(
        extraction,
        "save_progress",
        original_save_progress,
    )

    extraction.run(
        games_path,
        players_csv,
        "fake_stockfish",
        "fake_book",
        csv_path,
        progress_path,
    )

    rows = read_dataset(csv_path)

    assert len(rows) == 1
    assert rows[0] == {
        "PlayerKey": "name_1",
        "Elo": "1800.0",
        "WinRateLoss": "0.1",
        "PlayableMovesCount": "3",
    }

    with open(progress_path, encoding="utf-8") as file:
        progress = json.load(file)

    assert progress["last_completed_game"] == 1
    assert progress["observations_written"] == 1


def test_calculate_file_hash(tmp_path):
    path = tmp_path / "test.pgn"
    path.write_bytes(b"Test PGN content")

    first_hash = extraction.calculate_file_hash(path)

    assert len(first_hash) == 64
    assert first_hash == extraction.calculate_file_hash(path)

    path.write_bytes(b"Modified PGN content")

    second_hash = extraction.calculate_file_hash(path)

    assert first_hash != second_hash


def test_run_rejects_modified_pgn_without_modifying_dataset(
    tmp_path,
    monkeypatch,
):
    players_csv = create_players_csv(tmp_path)

    games_path = create_run_pgn(
        tmp_path / "games.pgn",
        [("John Smith", "Magnus Carlsen")],
    )

    csv_path = tmp_path / "dataset.csv"
    progress_path = tmp_path / "progress.json"

    original_hash = extraction.calculate_file_hash(games_path)

    with open(csv_path, "w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(extraction.DATASET_COLUMNS)
        writer.writerow(["name_1", 1800.0, 0.1, 3])

    extraction.save_progress(
        progress_path,
        game_index=1,
        games_analysed=1,
        observations_written=1,
        csv_offset=csv_path.stat().st_size,
        pgn_sha256=original_hash,
    )

    original_csv = csv_path.read_bytes()
    original_progress = progress_path.read_bytes()

    with open(games_path, "a", encoding="utf-8") as file:
        file.write("\n")

    patch_external_resources(monkeypatch)

    monkeypatch.setattr(
        extraction,
        "analyse_game",
        lambda *args: pytest.fail("A modified PGN must not be analysed."),
    )

    with pytest.raises(RuntimeError, match="source PGN file has changed"):
        extraction.run(
            games_path,
            players_csv,
            "fake_stockfish",
            "fake_book",
            csv_path,
            progress_path,
        )

    assert csv_path.read_bytes() == original_csv
    assert progress_path.read_bytes() == original_progress


def test_load_progress_state_rejects_checkpoint_without_hash(tmp_path):
    path = tmp_path / "progress.json"

    path.write_text(
        json.dumps(
            {
                "last_completed_game": 1,
                "games_analysed": 1,
                "games_skipped": 0,
                "observations_written": 10,
                "csv_offset": 100,
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(RuntimeError, match="incomplete or incompatible"):
        extraction.load_progress_state(path)
