from __future__ import annotations

import json

from .arguments import parse
from .discovery import discover
from .scan.service import select_files
from .usage.service import report


def main(argv: list[str] | None = None) -> int:
    args = parse(argv)
    filters = args.filters
    try:
        if args.action == "usage":
            code, data = report(args)
            print(json.dumps(data, ensure_ascii=False))
            return code
        found = discover(codex_home=args.codex_home, dsh_root=args.dsh_root)
        entries, summary, errors = select_files(found, filters)
        code = 2 if not found.available_roots else int(bool(errors))
        print(
            json.dumps(
                {
                    "schema_version": 1,
                    "status": "completed"
                    if code == 0
                    else "partial_failure"
                    if code == 1
                    else "invalid_source",
                    "filters": {"source": args.source, **filters.as_json()},
                    "results": entries,
                    "summary": summary,
                    "warnings": [issue.as_json() for issue in found.warnings],
                    "errors": [issue.as_json() for issue in errors],
                },
                ensure_ascii=False,
            )
        )
    except KeyboardInterrupt:
        return 130
    except OSError:
        return 1
    return code
