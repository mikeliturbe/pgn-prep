#!/usr/bin/env python3
"""pgn_prep — split and shuffle PGN files for Lichess study import.

Lichess studies cap out at 64 games per study. This splits a PGN into chunks
that fit, and can shuffle the game order so positions aren't hinted by where
they sit in the file.

Usage:
  python pgn_prep.py games.pgn
  python pgn_prep.py games.pgn --chunk-size 32 --output-dir out/
  python pgn_prep.py games.pgn --shuffle --seed 42
  python pgn_prep.py games.pgn --split-at 25,60 --names "Ruy Lopez,Sicilian,Other"
  python pgn_prep.py pgn_folder/
"""

import argparse
import random
import re
import sys
from pathlib import Path
from typing import Iterator


_TAG_RE = re.compile(r'^\s*\[(\w+)\s+"(.*)"\]\s*$')
_RESULT_RE = re.compile(r'(?:1-0|0-1|1/2-1/2|\*)\s*$')


def _is_tag_line(line: str) -> bool:
    return bool(_TAG_RE.match(line))


def iter_games(path: Path, encoding: str) -> Iterator[tuple[dict, list[str]]]:
    """Yield (headers_dict, raw_lines) for every game in path.

    raw_lines is everything that appeared in the file for that game, so
    writing them back out reproduces the original text exactly.
    """
    try:
        text = path.read_text(encoding=encoding, errors="replace")
    except OSError as exc:
        print(f"[ERROR] Cannot read {path}: {exc}", file=sys.stderr)
        return

    lines = text.splitlines(keepends=True)

    current_lines: list[str] = []
    current_headers: dict = {}
    in_movetext = False
    brace_depth = 0
    paren_depth = 0

    def flush(lines: list[str], headers: dict) -> tuple[dict, list[str]] | None:
        # drop leading blank lines, keep the rest
        stripped = []
        started = False
        for ln in lines:
            if not started and ln.strip() == "":
                continue
            started = True
            stripped.append(ln)
        if stripped:
            return headers, stripped
        return None

    for line in lines:
        stripped = line.strip()

        for ch in line:
            if ch == "{":
                brace_depth += 1
            elif ch == "}":
                brace_depth = max(0, brace_depth - 1)
            elif ch == "(" and brace_depth == 0:
                paren_depth += 1
            elif ch == ")" and brace_depth == 0:
                paren_depth = max(0, paren_depth - 1)

        # only treat as a tag pair when we're not inside a comment or variation
        is_tag = _is_tag_line(line) and brace_depth == 0 and paren_depth == 0

        if is_tag:
            if in_movetext:
                result = flush(current_lines, current_headers)
                if result:
                    yield result
                current_lines = []
                current_headers = {}
                in_movetext = False
                brace_depth = 0
                paren_depth = 0

            current_lines.append(line)
            m = _TAG_RE.match(line)
            if m:
                current_headers[m.group(1)] = m.group(2)

        else:
            current_lines.append(line)
            if stripped and not in_movetext and brace_depth == 0:
                in_movetext = True

    result = flush(current_lines, current_headers)
    if result:
        yield result


def shuffle_games(
    games: list[tuple[dict, list[str]]],
    seed: int | None = None,
) -> list[tuple[dict, list[str]]]:
    """Return a shuffled copy of games. Pass seed for reproducible results."""
    rng = random.Random(seed)
    shuffled = list(games)
    rng.shuffle(shuffled)
    return shuffled


def strip_null_moves(raw_lines: list[str]) -> list[str]:
    """Remove null move tokens (--) from a game's raw lines.

    Tokens inside { comments } are left untouched. Orphaned move numbers
    produced by the removal are also cleaned up.
    """
    # Find where movetext begins (first non-blank, non-tag line)
    split_idx = len(raw_lines)
    for i, line in enumerate(raw_lines):
        if line.strip() and not _is_tag_line(line):
            split_idx = i
            break

    if split_idx == len(raw_lines):
        return raw_lines

    movetext = "".join(raw_lines[split_idx:])

    # Walk char-by-char, skipping -- tokens outside { comments }
    out: list[str] = []
    brace_depth = 0
    i = 0
    while i < len(movetext):
        ch = movetext[i]
        if ch == '{':
            brace_depth += 1
            out.append(ch)
            i += 1
        elif ch == '}':
            brace_depth = max(0, brace_depth - 1)
            out.append(ch)
            i += 1
        elif brace_depth == 0 and movetext[i:i+2] == '--':
            i += 2
        else:
            out.append(ch)
            i += 1

    cleaned = "".join(out)
    # Remove move numbers left with no following move
    cleaned = re.sub(
        r'\d+\.{1,3}[ \t]*(?=\d+\.|\s*(?:1-0|0-1|1/2-1/2|\*)\s*|\s*$)',
        '',
        cleaned,
    )
    cleaned = re.sub(r'[ \t]{2,}', ' ', cleaned)
    cleaned = cleaned.strip()

    header_part = raw_lines[:split_idx]
    if not cleaned:
        return header_part
    return header_part + [cleaned + '\n']


def _game_label(headers: dict, index: int) -> str:
    event = headers.get("Event", "?")
    white = headers.get("White", "?")
    black = headers.get("Black", "?")
    return f"#{index:>4}  {event}  |  {white} vs {black}"


def _chunk_filename(stem: str, chunk: int, total_chunks: int, prefix: str, pad: bool) -> str:
    width = len(str(total_chunks)) if pad else 1
    return f"{prefix}{stem}_part{str(chunk).zfill(width)}"


def _chunk_filename_for_range(
    stem: str,
    global_idx: int,
    total_chunks: int,
    seg_idx: int,
    sub_idx: int,
    n_sub: int,
    names: list[str],
    prefix: str,
    pad: bool,
) -> str:
    if names and seg_idx < len(names):
        name = names[seg_idx]
        if n_sub == 1:
            return f"{prefix}{name}"
        width = len(str(n_sub)) if pad else 1
        return f"{prefix}{name}_{str(sub_idx).zfill(width)}"
    return _chunk_filename(stem, global_idx, total_chunks, prefix, pad)


def compute_chunk_ranges(
    total: int,
    chunk_size: int,
    split_at: list[int],
) -> list[tuple[int, int, int]]:
    """Return (start, end, segment_index) triples for all output chunks.

    split_at entries are 1-based game numbers where a new segment must begin.
    If a segment is larger than chunk_size it gets further divided.
    """
    forced = sorted(set(s for s in split_at if 0 < s < total))
    forced.append(total)

    chunks: list[tuple[int, int, int]] = []
    start = 0
    seg_idx = 0
    for boundary in forced:
        while start < boundary:
            end = min(start + chunk_size, boundary)
            chunks.append((start, end, seg_idx))
            start = end
        seg_idx += 1

    return chunks


def split_pgn(
    source: Path,
    chunk_size: int,
    output_dir: Path,
    prefix: str,
    pad_numbers: bool,
    dry_run: bool,
    encoding: str,
    verbose: bool,
    split_at: list[int] | None = None,
    names: list[str] | None = None,
    shuffle: bool = False,
    seed: int | None = None,
    remove_nulls: bool = False,
) -> dict:
    games = list(iter_games(source, encoding))
    total = len(games)

    if total == 0:
        print(f"  [WARN] No games found in {source.name}")
        return {"file": source.name, "games": 0, "chunks": 0}

    if remove_nulls:
        games = [(h, strip_null_moves(lines)) for h, lines in games]

    if shuffle:
        games = shuffle_games(games, seed)

    _split_at = split_at or []
    _names = names or []

    chunk_ranges = compute_chunk_ranges(total, chunk_size, _split_at)
    n_chunks = len(chunk_ranges)
    stem = source.stem

    seg_chunk_counts: dict[int, int] = {}
    for _, _, seg in chunk_ranges:
        seg_chunk_counts[seg] = seg_chunk_counts.get(seg, 0) + 1

    seg_sub_progress: dict[int, int] = {}

    if verbose:
        print(f"\n  Parsed {total} game(s) → {n_chunks} chunk(s)"
              + (" [shuffled]" if shuffle else ""))

    output_dir.mkdir(parents=True, exist_ok=True)

    for global_idx, (start, end, seg_idx) in enumerate(chunk_ranges):
        seg_sub_progress[seg_idx] = seg_sub_progress.get(seg_idx, 0) + 1
        sub_idx = seg_sub_progress[seg_idx]
        n_sub = seg_chunk_counts[seg_idx]

        out_stem = _chunk_filename_for_range(
            stem, global_idx + 1, n_chunks, seg_idx, sub_idx, n_sub,
            _names, prefix, pad_numbers,
        )
        out_path = output_dir / f"{out_stem}.pgn"
        chunk_games = games[start:end]

        if verbose:
            print(f"\n  Chunk {global_idx+1}/{n_chunks}: games {start+1}–{end}  →  {out_path.name}")

        if dry_run:
            for i, (headers, _) in enumerate(chunk_games):
                print(f"    {_game_label(headers, start + i + 1)}")
            continue

        blocks: list[str] = []
        for headers, raw_lines in chunk_games:
            block = "".join(raw_lines).rstrip() + "\n"
            blocks.append(block)
            if verbose:
                print(f"    {_game_label(headers, start + len(blocks))}")

        out_path.write_text("\n\n".join(blocks) + "\n", encoding="utf-8")

    return {"file": source.name, "games": total, "chunks": n_chunks}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="pgn_prep",
        description="Split and shuffle PGN files for Lichess study import.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("inputs", nargs="+", metavar="FILE_OR_DIR")
    p.add_argument("--chunk-size", type=int, default=64, metavar="N")
    p.add_argument("--output-dir", type=Path, default=None, metavar="DIR")
    p.add_argument("--prefix", default="", metavar="STR")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--encoding", default="utf-8-sig", metavar="ENC")
    p.add_argument("--no-number-pad", action="store_true")
    p.add_argument("--verbose", action="store_true")
    p.add_argument("--split-at", default="", metavar="N1,N2,...",
                   help="game numbers after which a new chunk must start (1-based)")
    p.add_argument("--names", default="", metavar="NAME1,NAME2,...",
                   help="names for each segment defined by --split-at")
    p.add_argument("--shuffle", action="store_true",
                   help="randomise game order before splitting")
    p.add_argument("--seed", type=int, default=None, metavar="N",
                   help="random seed for reproducible shuffles (implies --shuffle)")
    p.add_argument("--remove-nulls", action="store_true",
                   help="strip null moves (--) from movetext; Lichess rejects them")
    return p


def collect_inputs(raw_inputs: list[str]) -> list[Path]:
    paths: list[Path] = []
    for inp in raw_inputs:
        p = Path(inp)
        if p.is_dir():
            found = sorted(p.glob("*.pgn"))
            if not found:
                print(f"[WARN] No .pgn files found in directory: {p}", file=sys.stderr)
            paths.extend(found)
        elif p.is_file():
            paths.append(p)
        else:
            print(f"[ERROR] Not a file or directory: {p}", file=sys.stderr)
    return paths


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    if args.chunk_size < 1:
        parser.error("--chunk-size must be ≥ 1")
    if args.chunk_size > 64:
        print(
            f"[WARN] --chunk-size {args.chunk_size} exceeds Lichess's 64-chapter limit. "
            "Imports may fail.",
            file=sys.stderr,
        )

    split_at: list[int] = []
    if args.split_at:
        try:
            split_at = [int(x.strip()) for x in args.split_at.split(",") if x.strip()]
        except ValueError:
            parser.error("--split-at must be a comma-separated list of integers")

    names: list[str] = []
    if args.names:
        names = [x.strip() for x in args.names.split(",") if x.strip()]

    do_shuffle = args.shuffle or (args.seed is not None)

    sources = collect_inputs(args.inputs)
    if not sources:
        print("[ERROR] No valid input files found.", file=sys.stderr)
        sys.exit(1)

    print(f"{'DRY RUN — ' if args.dry_run else ''}Processing {len(sources)} file(s), "
          f"chunk size = {args.chunk_size}"
          + (f", shuffled (seed={args.seed})" if args.seed is not None
             else ", shuffled" if do_shuffle else "") + "\n")

    totals = {"games": 0, "chunks": 0}
    for src in sources:
        out_dir = args.output_dir if args.output_dir else src.parent
        print(f"→ {src}  (output dir: {out_dir})")
        summary = split_pgn(
            source=src,
            chunk_size=args.chunk_size,
            output_dir=out_dir,
            prefix=args.prefix,
            pad_numbers=not args.no_number_pad,
            dry_run=args.dry_run,
            encoding=args.encoding,
            verbose=args.verbose,
            split_at=split_at,
            names=names,
            shuffle=do_shuffle,
            seed=args.seed,
            remove_nulls=args.remove_nulls,
        )
        print(f"  {summary['games']} game(s) → {summary['chunks']} chunk file(s)")
        totals["games"] += summary["games"]
        totals["chunks"] += summary["chunks"]

    print(f"\n{'Would create' if args.dry_run else 'Created'} "
          f"{totals['chunks']} file(s) total from {totals['games']} game(s).")


if __name__ == "__main__":
    main()
