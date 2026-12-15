"""Replay outputs mirror project-relative paths under an independent staging root."""
from argparse import ArgumentTypeError
from pathlib import Path

from .io import ROOT


def independent_root(value):
    path = Path(value).resolve()
    # macOS can resolve different spellings of a project path to the same directory.
    target, project = Path(str(path).casefold()), Path(str(ROOT).casefold())
    if target.is_relative_to(project):
        parts = target.relative_to(project).parts
        if not parts or parts[0].startswith(".") or parts[0] in {
            "app", "archive", "configs", "data", "databases", "docs", "environments",
            "ontology", "results", "scripts", "src", "tests",
        }:
            raise ArgumentTypeError(f"Cannot stage inside a protected project directory: {path}")
    return path


def staging_root(value):
    path = independent_root(value)
    if path.exists() and (not path.is_dir() or any(path.iterdir())):
        raise ArgumentTypeError(f"Replay requires a new or empty staging directory: {path}")
    return path


def parse_replay_args(parser):
    parser.add_argument("--out", "--out-dir", required=True, type=staging_root, metavar="DIR",
                        help="New or empty staging root for project-relative outputs")
    return parser.parse_args()
