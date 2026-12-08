# Projet Chess - Chess game analysis and performance modeling tool.
# Copyright (C) 2026  Gaëtan

import calculate_model.from_pgn_to_data
from src.utils import get_path

GAMES_PATH = get_path("calculate_model", "data", "relevant_games.pgn")

PLAYERS_CSV_PATH = get_path("calculate_model", "data", "players_selected.csv")

STOCKFISH_PATH = get_path("stockfish", "stockfish.exe")

BOOKMOVES_PATH = get_path("assets", "book_moves", "Performance.bin")

CSV_PATH = get_path("calculate_model", "data", "dataset.csv")

PROGRESS_PATH = get_path("calculate_model", "data", "progress.json")


calculate_model.from_pgn_to_data.run(
    GAMES_PATH,
    PLAYERS_CSV_PATH,
    STOCKFISH_PATH,
    BOOKMOVES_PATH,
    CSV_PATH,
    PROGRESS_PATH,
)
