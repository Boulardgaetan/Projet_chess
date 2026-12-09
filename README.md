# Chess Performance Estimator

## Project Overview

Chess Performance Estimator is an open-source project aiming to estimate a player's playing strength from a single chess game.

The application analyzes a game move by move using the Stockfish chess engine. It extracts indicators related to move quality and decision-making, then uses a statistical model to estimate the player's Elo performance.

The project has two main components:

- **Chess game analysis:** a graphical application that analyzes a PGN game and displays move-by-move information.
- **Dataset preparation:** a pipeline that analyzes a large PGN corpus, selects relevant games, checks data quality, extracts features, and prepares datasets for statistical modeling.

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
│   ├── pgns_analyze_pool.py
│   ├── from_pgn_to_relevant_pgns.py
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

### Install dependencies

Dependencies are managed through `pyproject.toml`.

To install the project and its development dependencies:

```bash
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

This installs the main dependencies as well as the development tools (`pytest` and `ruff`).

To install only the main project dependencies:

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

The dataset preparation pipeline also requires the Polyglot opening book located at:

```text
assets/book_moves/Performance.bin
```

## Running the Application

Launch the graphical application from the project root:

```bash
python run.py
```

The application expects a PGN file named `partie.pgn` in the project root.

## Dataset Preparation Pipeline

The `calculate_model` directory contains five scripts used to prepare the dataset for statistical analysis.

The pipeline progressively transforms a large PGN corpus into a dataset suitable for model training and evaluation.

### 1. Initial PGN corpus analysis

```bash
python calculate_model/pgns_analyze_pool.py
```

Analyzes the initial PGN corpus (`games.pgn`) to assess whether it contains enough suitable games and players.

The script generates:

- `games_pool_report.json`: global analysis report, including filtering statistics and available players.
- `games_pool_players.csv`: player-level information.
- `games_pool_brackets.csv`: statistics grouped by Elo bracket.

### 2. Relevant game extraction

```bash
python calculate_model/from_pgn_to_relevant_pgns.py
```

Selects a subset of relevant games from the initial corpus according to the project's criteria, including Elo ranges, game length, and player distribution.

The selection is reproducible thanks to a fixed random seed.

The script generates:

- `relevant_games.pgn`: the selected games.
- `pgn_extraction_report.json`: extraction statistics and selection report.
- `players_selected.csv`: information about the selected players.
- `games_selected.csv`: information about the selected games.

### 3. Data quality control

```bash
python calculate_model/pgns_control_quality.py
```

Checks the selected PGN corpus and its associated player information.

The script verifies the consistency of the sample, using `players_selected.csv` as the reference for player identities, median Elo ratings, and Elo brackets.

It generates:

- `pgn_quality_report.json`: quality control report.

### 4. Feature extraction

```bash
python run_calculate_model.py
```

Analyzes the selected games using Stockfish and the Polyglot opening book.

For each analyzed move, the script extracts indicators used to build the statistical dataset, including:

- Player identity and Elo rating.
- Win-rate loss associated with the move.
- Number of playable moves in the position.

The script generates:

- `dataset.csv`: the extracted observations.
- `progress.json`: a progress checkpoint used to resume an interrupted extraction.

The extraction uses a checkpoint mechanism to avoid losing completed work if the process is interrupted.

### 5. Dataset splitting

```bash
python calculate_model/split_dataset.py
```

Splits the generated dataset into three subsets:

- Training set: 70%.
- Validation set: 15%.
- Test set: 15%.

The split is performed at the player level, ensuring that a player's observations cannot appear in multiple subsets. It is also stratified by Elo bracket.

The script generates:

- `dataset_train.csv`
- `dataset_validation.csv`
- `dataset_test.csv`
- `players_split.csv`: records the subset assigned to each player.

### Data files

Only `relevant_games.pgn` is included in `calculate_model/data/`.

The initial PGN corpus (`games.pgn`) and the intermediate files generated by the pipeline are not included in the repository. They must be provided or generated locally before running the corresponding scripts.

In particular, the feature extraction and dataset splitting steps require the outputs of the preceding steps.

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
- **scikit-learn** for dataset preparation and statistical modeling.
- **pytest** and **Ruff** for testing and code quality.

## License

This project is distributed under the **GNU Affero General Public License v3.0 (AGPL-3.0)**. See the `LICENSE` file for details.