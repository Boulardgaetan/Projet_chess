# Chess Performance Estimator

## Project Overview

This project aims to develop an open-source tool that estimates a player's playing strength from a single chess game.

The application analyzes a chess game move by move using the Stockfish chess engine. It extracts indicators related to move quality and decision-making, then uses a statistical model to estimate the player's Elo performance.

The project has two main components:

- **Chess game analysis:** a graphical application that analyzes a PGN game and displays move-by-move information.
- **Dataset preparation:** a pipeline for analyzing a large PGN corpus, selecting relevant games, checking data quality, extracting features, and preparing datasets for statistical modeling.

The Elo estimation model is still experimental. Its predictive accuracy is limited, and the project should not be considered a replacement for an official rating.

## Project Structure

```text
Projet_chess/
│
├── assets/
│   └── book_moves/
│       └── Performance.bin
│
├── calculate_model/
│   ├── data/
│   │   └── relevant_games.pgn
│   │
│   ├── pgn_analyze_pool.py
│   ├── from_pgn_to_relevant_games.py
│   ├── pgns_control_quality.py
│   ├── from_pgn_to_data.py
│   └── split_dataset.py
│
├── src/
│   ├── chess_analyser.py
│   ├── game.py
│   ├── gui.py
│   ├── parser.py
│   └── utils.py
│
├── stockfish/
│   └── stockfish.exe
│
├── tests/
│
├── run.py
├── run_calculate_model.py
├── pyproject.toml
└── README.md
```

## Installation

### Requirements

- Python 3.10 or later
- Git
- A Stockfish executable compatible with your operating system

### Clone the repository

```bash
git clone https://github.com/Boulardgaetan/Projet_chess.git
cd Projet_chess
```

### Create a virtual environment

```bash
python -m venv .venv
```

Activate it:

**Windows (PowerShell):**

```powershell
.venv\Scripts\Activate.ps1
```

**Linux / macOS:**

```bash
source .venv/bin/activate
```

### Install the project and its dependencies

The dependencies are managed through `pyproject.toml`.

To install the project and its development dependencies:

```bash
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

This installs the dependencies declared in `pyproject.toml`, including the development tools (`pytest` and `ruff`).

To install only the main project dependencies, use:

```bash
python -m pip install .
```

### Stockfish setup

The application requires a Stockfish executable.

On Windows, the current configuration expects the executable at:

```text
stockfish/stockfish.exe
```

If you use Linux or macOS, you may need to adapt the engine path in the source code to match your installation.

## Running the Application

The graphical application can be launched from the project root:

```bash
python run.py
```

The application expects a PGN file named `partie.pgn` in the project root.

## Dataset Preparation Pipeline

The `calculate_model` directory contains the public scripts used to prepare the dataset for statistical analysis.

The pipeline is designed to process a large initial PGN corpus and progressively transform it into a dataset suitable for modeling.

### Pipeline steps

1. **`pgn_analyze_pool.py` — Initial PGN corpus analysis**

   Analyzes the large initial PGN file to gather information about the available game pool.

2. **`from_pgn_to_relevant_games.py` — Relevant game selection**

   Selects relevant games from the initial corpus and produces `relevant_games.pgn`.

3. **`pgns_control_quality.py` — Data quality control**

   Checks the selected games and associated player information to assess the quality and consistency of the sample.

4. **`from_pgn_to_data.py` — Feature extraction**

   Analyzes the selected games using Stockfish and extracts indicators used to build the statistical dataset.

5. **`split_dataset.py` — Dataset splitting**

   Splits the resulting dataset into training and validation sets while preserving player separation between the two subsets.

### Data files

Only `relevant_games.pgn` is included in `calculate_model/data/`.

The pipeline also relies on the initial PGN corpus and on intermediate files generated during processing. These files are not all included in the repository and may need to be provided or generated locally before running the corresponding scripts.

## Testing and Code Quality

The project uses `pytest` for automated tests and `ruff` for linting.

Run the test suite:

```bash
python -m pytest
```

Check code quality:

```bash
ruff check .
```

## Technologies

The project mainly uses:

- **Python** for the application and data processing.
- **python-chess** for chess game handling.
- **Stockfish** for chess position analysis.
- **Pygame** for the graphical interface.
- **NumPy, Pandas, SciPy and Matplotlib** for data processing and analysis.
- **pytest** and **Ruff** for testing and code quality.

## License

This project is distributed under the **GNU Affero General Public License v3.0 (AGPL-3.0)**. See the `LICENSE` file for details.