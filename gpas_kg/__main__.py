import argparse
import json
from itertools import chain
from pathlib import Path

from . import build_graph, extract, read_chunks


def read_records(path):
    with path.open(encoding="utf-8") as file:
        for line_no, line in enumerate(file, 1):
            if line.strip():
                try:
                    yield json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ValueError(f"{path.name}:{line_no}: {exc}") from exc


def main():
    parser = argparse.ArgumentParser(description="Build an evidence-linked GPAS graph.")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--articles", nargs="+", type=Path, help="Markdown articles")
    source.add_argument("--replay", type=Path, help="extraction records in JSONL")
    parser.add_argument("--records", type=Path, help="write intermediate records as JSONL")
    parser.add_argument("--output", type=Path, default=Path("outputs/graph.json"))
    args = parser.parse_args()
    examples = Path(__file__).resolve().parents[1] / "examples"
    inputs = [args.replay] if args.replay else args.articles or sorted(examples.glob("*.md"))
    outputs = [path for path in (args.output, args.records) if path]
    if len({p.resolve() for p in inputs + outputs}) != len(inputs + outputs):
        parser.error("Use distinct input and output paths.")
    try:
        if args.replay:
            rows = list(read_records(args.replay))
        else:
            rows = [extract(c) for c in chain.from_iterable(map(read_chunks, inputs))]
        graph = build_graph(rows)
        for path in outputs:
            path.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(graph, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        if args.records:
            args.records.write_text(
                "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
            )
    except (ValueError, TypeError, OSError) as exc:
        parser.error(str(exc))
    print(" ".join(f"{key}={len(value)}" for key, value in graph.items()))


if __name__ == "__main__":
    main()
