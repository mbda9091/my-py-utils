from __future__ import annotations

import argparse
import os
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .filters import compile_filters
from .models import normalize

if TYPE_CHECKING:
    from pathlib import Path

    from .filters import Filters


@dataclass(frozen=True)
class Query:
    action: str
    source: str
    codex_home: Path | None
    dsh_root: Path | None
    filters: Filters


def parse(argv: list[str] | None) -> Query:
    root = argparse.ArgumentParser(description="Query local Codex and DSH sessions as JSON.")
    actions = root.add_subparsers(dest="action", required=True)
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--source", choices=("all", "codex", "dsh"), default="all")
    parser.add_argument("--codex-home")
    parser.add_argument("--dsh-root")
    parser.add_argument("--directory", action="append", default=[])
    parser.add_argument("--exact-directory", action="store_true")
    parser.add_argument("--since", help="Inclusive event time; date or timezone-aware ISO 8601")
    parser.add_argument("--until", help="Inclusive date, or exclusive timezone-aware ISO 8601 time")
    actions.add_parser("scan", parents=[parser], help="Find session files by message time")
    actions.add_parser(
        "usage",
        parents=[parser],
        help="Report per-call output tokens and length distributions",
        description="Output distributions, usage metrics and trends by project and local date.",
    )
    args = root.parse_args(argv)
    try:
        filters = compile_filters(
            args.directory, exact=args.exact_directory, since=args.since, until=args.until
        )
        for name in ("codex_home", "dsh_root"):
            value: str | None = getattr(args, name)
            if value is not None and (not value.strip() or not normalize(value).is_dir()):
                root.error(f"--{name.replace('_', '-')} must be an existing directory")
        codex_home = normalize(args.codex_home or os.environ.get("CODEX_HOME") or "~/.codex")
        dsh_root = normalize(args.dsh_root or "~/.dsh/sessions")
    except (OSError, RuntimeError, ValueError) as error:
        root.error(str(error))
    return Query(
        args.action,
        args.source,
        codex_home if args.source != "dsh" else None,
        dsh_root if args.source != "codex" else None,
        filters,
    )
