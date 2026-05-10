import re
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
from pgn_prep import (
    _chunk_filename,
    collect_inputs,
    compute_chunk_ranges,
    iter_games,
    shuffle_games,
    split_pgn,
    strip_null_moves,
)


def make_game(white="Kasparov, G", black="Karpov, A", result="1-0",
              movetext="1. e4 e5 2. Nf3 Nc6", event="Test Event", **kw):
    headers = {"Event": event, "Site": "?", "Date": "2024.01.01",
               "Round": "1", "White": white, "Black": black, "Result": result}
    headers.update(kw)
    tags = "\n".join(f'[{k} "{v}"]' for k, v in headers.items())
    return f"{tags}\n\n{movetext} {result}\n"


def write_pgn(tmp_path, name, content):
    p = tmp_path / name
    p.write_text(content, encoding="utf-8")
    return p


def multi_game_pgn(n):
    games = [make_game(white=f"Player {i}", event=f"Game {i}") for i in range(1, n + 1)]
    return "\n\n".join(games) + "\n"


def count_events(text):
    return text.count("[Event ")


SCRIPT = str(Path(__file__).parent.parent / "pgn_prep.py")


class TestIterGames:
    def test_single_game(self, tmp_path):
        p = write_pgn(tmp_path, "g.pgn", make_game(white="Fischer, R", black="Spassky, B"))
        games = list(iter_games(p, "utf-8"))
        assert len(games) == 1
        assert games[0][0]["White"] == "Fischer, R"
        assert games[0][0]["Black"] == "Spassky, B"

    def test_two_games_in_order(self, tmp_path):
        content = make_game(white="First") + "\n\n" + make_game(white="Second")
        p = write_pgn(tmp_path, "g.pgn", content)
        games = list(iter_games(p, "utf-8"))
        assert len(games) == 2
        assert games[0][0]["White"] == "First"
        assert games[1][0]["White"] == "Second"

    def test_empty_file(self, tmp_path):
        p = write_pgn(tmp_path, "g.pgn", "")
        assert list(iter_games(p, "utf-8")) == []

    def test_tag_in_comment_not_a_boundary(self, tmp_path):
        # this is the main correctness concern — a tag-like string inside { }
        # must not be mistaken for the start of a new game
        content = (
            '[Event "Real"]\n[White "A"]\n[Black "B"]\n[Result "1-0"]\n\n'
            '1. e4 { [White "Fake"] just a note } 1... e5 1-0\n'
        )
        p = write_pgn(tmp_path, "g.pgn", content)
        games = list(iter_games(p, "utf-8"))
        assert len(games) == 1
        assert games[0][0]["White"] == "A"

    def test_tag_in_variation_not_a_boundary(self, tmp_path):
        content = (
            '[Event "Real"]\n[White "A"]\n[Black "B"]\n[Result "1-0"]\n\n'
            '1. e4 ( [White "Fake"] 1. d4 ) 1... e5 1-0\n'
        )
        p = write_pgn(tmp_path, "g.pgn", content)
        assert len(list(iter_games(p, "utf-8"))) == 1

    def test_multiline_movetext(self, tmp_path):
        content = (
            '[Event "E"]\n[White "A"]\n[Black "B"]\n[Result "1/2-1/2"]\n\n'
            "1. e4 e5\n2. Nf3 Nc6\n3. Bb5 a6\n1/2-1/2\n"
        )
        p = write_pgn(tmp_path, "g.pgn", content)
        games = list(iter_games(p, "utf-8"))
        assert len(games) == 1
        assert "3. Bb5 a6" in "".join(games[0][1])

    def test_annotations_in_raw_lines(self, tmp_path):
        mt = "1. e4 $1 { Strong! } ( 1. d4 $6 ) 1... e5 1-0"
        p = write_pgn(tmp_path, "g.pgn", make_game(movetext=mt))
        _, raw = list(iter_games(p, "utf-8"))[0]
        full = "".join(raw)
        assert "$1" in full
        assert "{ Strong! }" in full
        assert "( 1. d4 $6 )" in full

    def test_unicode(self, tmp_path):
        content = (
            '[Event "Torneo São Paulo"]\n[White "Müller, G"]\n'
            '[Black "Иванов"]\n[Result "*"]\n\n1. e4 { ♟ } *\n'
        )
        p = write_pgn(tmp_path, "g.pgn", content)
        games = list(iter_games(p, "utf-8"))
        assert games[0][0]["White"] == "Müller, G"
        assert "♟" in "".join(games[0][1])

    def test_bom_file(self, tmp_path):
        content = make_game(event="BOM Test")
        p = tmp_path / "bom.pgn"
        p.write_bytes(b"\xef\xbb\xbf" + content.encode("utf-8"))
        games = list(iter_games(p, "utf-8-sig"))
        assert len(games) == 1
        assert games[0][0]["Event"] == "BOM Test"

    def test_no_trailing_newline(self, tmp_path):
        p = write_pgn(tmp_path, "g.pgn", make_game().rstrip("\n"))
        assert len(list(iter_games(p, "utf-8"))) == 1

    def test_extra_blank_lines_between_games(self, tmp_path):
        content = make_game(white="A") + "\n\n\n\n" + make_game(white="B")
        p = write_pgn(tmp_path, "g.pgn", content)
        games = list(iter_games(p, "utf-8"))
        assert len(games) == 2


class TestShuffleGames:
    def _fake_games(self, n):
        return [({"White": f"P{i}"}, [f"[White \"P{i}\"]\n"]) for i in range(n)]

    def test_seed_reproducible(self):
        games = self._fake_games(20)
        r1 = [g[0]["White"] for g in shuffle_games(games, seed=42)]
        r2 = [g[0]["White"] for g in shuffle_games(games, seed=42)]
        assert r1 == r2

    def test_different_seeds_differ(self):
        games = self._fake_games(20)
        r1 = [g[0]["White"] for g in shuffle_games(games, seed=1)]
        r2 = [g[0]["White"] for g in shuffle_games(games, seed=2)]
        assert r1 != r2

    def test_does_not_mutate_input(self):
        games = self._fake_games(10)
        before = [g[0]["White"] for g in games]
        shuffle_games(games, seed=5)
        assert [g[0]["White"] for g in games] == before

    def test_no_seed_works(self):
        games = self._fake_games(10)
        result = shuffle_games(games)
        assert len(result) == 10
        assert {g[0]["White"] for g in result} == {g[0]["White"] for g in games}


class TestStripNullMoves:
    def _raw(self, tmp_path, movetext, result="*"):
        p = write_pgn(tmp_path, "g.pgn", make_game(movetext=movetext, result=result))
        return list(iter_games(p, "utf-8"))[0][1]

    def test_null_only_game(self, tmp_path):
        cleaned = strip_null_moves(self._raw(tmp_path, "1. --"))
        text = "".join(cleaned)
        assert "--" not in text
        assert "*" in text

    def test_null_in_comment_preserved(self, tmp_path):
        raw = self._raw(tmp_path, '1. e4 { -- is just a comment } e5')
        text = "".join(strip_null_moves(raw))
        assert "-- is just a comment" in text

    def test_null_mixed_with_real_moves(self, tmp_path):
        raw = self._raw(tmp_path, "1. e4 -- 2. d4 Nf6", result="1-0")
        text = "".join(strip_null_moves(raw))
        assert "--" not in text
        assert "1. e4" in text
        assert "d4 Nf6" in text

    def test_no_nulls_unchanged(self, tmp_path):
        raw = self._raw(tmp_path, "1. e4 e5 2. Nf3 Nc6", result="1-0")
        text = "".join(strip_null_moves(raw))
        assert "1. e4 e5" in text
        assert "2. Nf3 Nc6" in text

    def test_headers_preserved(self, tmp_path):
        raw = self._raw(tmp_path, "1. --")
        text = "".join(strip_null_moves(raw))
        assert '[White "Kasparov, G"]' in text


class TestSplitPgn:
    def test_splits_130_games_correctly(self, tmp_path):
        src = write_pgn(tmp_path, "games.pgn", multi_game_pgn(130))
        out = tmp_path / "out"
        result = split_pgn(src, 64, out, "", True, False, "utf-8", False)
        assert result["chunks"] == 3
        assert result["games"] == 130
        files = sorted(out.glob("*.pgn"))
        assert count_events(files[0].read_text()) == 64
        assert count_events(files[1].read_text()) == 64
        assert count_events(files[2].read_text()) == 2

    def test_chunk_size_1(self, tmp_path):
        src = write_pgn(tmp_path, "games.pgn", multi_game_pgn(4))
        out = tmp_path / "out"
        result = split_pgn(src, 1, out, "", True, False, "utf-8", False)
        assert result["chunks"] == 4
        for f in out.glob("*.pgn"):
            assert count_events(f.read_text()) == 1

    def test_filename_pattern_and_padding(self, tmp_path):
        src = write_pgn(tmp_path, "mygames.pgn", multi_game_pgn(100))
        out = tmp_path / "out"
        split_pgn(src, 10, out, "", True, False, "utf-8", False)
        files = sorted(out.glob("*.pgn"))
        assert files[0].name == "mygames_part01.pgn"
        assert files[9].name == "mygames_part10.pgn"

    def test_no_pad(self, tmp_path):
        src = write_pgn(tmp_path, "games.pgn", multi_game_pgn(20))
        out = tmp_path / "out"
        split_pgn(src, 10, out, "", False, False, "utf-8", False)
        names = {f.name for f in out.glob("*.pgn")}
        assert "games_part1.pgn" in names
        assert "games_part2.pgn" in names

    def test_custom_prefix(self, tmp_path):
        src = write_pgn(tmp_path, "games.pgn", multi_game_pgn(2))
        out = tmp_path / "out"
        split_pgn(src, 64, out, "study_", True, False, "utf-8", False)
        assert list(out.glob("*.pgn"))[0].name.startswith("study_")

    def test_annotation_roundtrip(self, tmp_path):
        game = make_game(movetext='1. e4 $1 { Great! } ( 1. d4 $6 ) 1... e5 1-0')
        src = write_pgn(tmp_path, "ann.pgn", game)
        out = tmp_path / "out"
        split_pgn(src, 64, out, "", True, False, "utf-8", False)
        text = list(out.glob("*.pgn"))[0].read_text()
        assert "$1" in text
        assert "{ Great! }" in text
        assert "( 1. d4 $6 )" in text

    def test_output_is_utf8(self, tmp_path):
        game = '[Event "Café"]\n[White "Müller"]\n[Black "X"]\n[Result "1-0"]\n\n1. e4 1-0\n'
        src = write_pgn(tmp_path, "u.pgn", game)
        out = tmp_path / "out"
        split_pgn(src, 64, out, "", True, False, "utf-8", False)
        text = list(out.glob("*.pgn"))[0].read_bytes().decode("utf-8")
        assert "Müller" in text

    def test_separator_normalised(self, tmp_path):
        src = write_pgn(tmp_path, "s.pgn", make_game(white="A") + "\n\n\n\n" + make_game(white="B"))
        out = tmp_path / "out"
        split_pgn(src, 64, out, "", True, False, "utf-8", False)
        assert "\n\n\n\n" not in list(out.glob("*.pgn"))[0].read_text()

    def test_dry_run(self, tmp_path):
        src = write_pgn(tmp_path, "games.pgn", multi_game_pgn(5))
        out = tmp_path / "out"
        result = split_pgn(src, 64, out, "", True, True, "utf-8", False)
        assert result["games"] == 5
        assert not out.exists() or not any(out.glob("*.pgn"))

    def test_empty_file(self, tmp_path):
        src = write_pgn(tmp_path, "empty.pgn", "")
        out = tmp_path / "out"
        result = split_pgn(src, 64, out, "", True, False, "utf-8", False)
        assert result["games"] == 0
        assert result["chunks"] == 0

    def test_remove_nulls(self, tmp_path):
        null_game = make_game(white="Ghost", movetext="1. --", result="*")
        real_game = make_game(white="Fischer, R", movetext="1. e4 e5 2. Nf3")
        src = write_pgn(tmp_path, "games.pgn", null_game + "\n\n" + real_game)
        out = tmp_path / "out"
        split_pgn(src, 64, out, "", True, False, "utf-8", False, remove_nulls=True)
        text = list(out.glob("*.pgn"))[0].read_text()
        assert "--" not in text
        assert "Fischer, R" in text


class TestSplitPgnShuffle:
    def test_all_games_present_after_shuffle(self, tmp_path):
        games = [make_game(white=f"Player {i}") for i in range(1, 21)]
        src = write_pgn(tmp_path, "games.pgn", "\n\n".join(games) + "\n")
        out = tmp_path / "out"
        split_pgn(src, 64, out, "", True, False, "utf-8", False, shuffle=True, seed=7)
        text = "".join(f.read_text() for f in out.glob("*.pgn"))
        for i in range(1, 21):
            assert f'"Player {i}"' in text

    def test_seed_gives_same_output(self, tmp_path):
        src = write_pgn(tmp_path, "games.pgn", multi_game_pgn(20))
        out1, out2 = tmp_path / "out1", tmp_path / "out2"
        split_pgn(src, 64, out1, "", True, False, "utf-8", False, shuffle=True, seed=42)
        split_pgn(src, 64, out2, "", True, False, "utf-8", False, shuffle=True, seed=42)
        f1 = sorted(out1.glob("*.pgn"))[0]
        f2 = sorted(out2.glob("*.pgn"))[0]
        assert f1.read_text() == f2.read_text()

    def test_order_differs_from_original(self, tmp_path):
        games = [make_game(white=f"Player {i}") for i in range(1, 21)]
        src = write_pgn(tmp_path, "games.pgn", "\n\n".join(games) + "\n")
        out = tmp_path / "out"
        split_pgn(src, 64, out, "", True, False, "utf-8", False, shuffle=True, seed=3)
        result = re.findall(r'\[White "([^"]+)"\]', list(out.glob("*.pgn"))[0].read_text())
        assert result != [f"Player {i}" for i in range(1, 21)]

    def test_no_duplicates_across_chunks(self, tmp_path):
        games = [make_game(white=f"Player {i}") for i in range(1, 33)]
        src = write_pgn(tmp_path, "games.pgn", "\n\n".join(games) + "\n")
        out = tmp_path / "out"
        split_pgn(src, 16, out, "", True, False, "utf-8", False, shuffle=True, seed=9)
        all_whites = []
        for f in out.glob("*.pgn"):
            all_whites.extend(re.findall(r'\[White "([^"]+)"\]', f.read_text()))
        assert len(all_whites) == len(set(all_whites))

    def test_annotations_survive_shuffle(self, tmp_path):
        annotated = make_game(movetext='1. e4 $1 { Nice } ( 1. d4 ) 1... e5 1-0')
        src = write_pgn(tmp_path, "g.pgn", annotated + "\n\n" + make_game(white="Other"))
        out = tmp_path / "out"
        split_pgn(src, 64, out, "", True, False, "utf-8", False, shuffle=True, seed=0)
        text = list(out.glob("*.pgn"))[0].read_text()
        assert "$1" in text
        assert "{ Nice }" in text


class TestCollectInputs:
    def test_single_file(self, tmp_path):
        p = write_pgn(tmp_path, "a.pgn", make_game())
        assert collect_inputs([str(p)]) == [p]

    def test_directory(self, tmp_path):
        d = tmp_path / "games"
        d.mkdir()
        write_pgn(d, "a.pgn", make_game())
        write_pgn(d, "b.pgn", make_game())
        result = collect_inputs([str(d)])
        assert len(result) == 2
        assert result == sorted(result)

    def test_empty_directory_warns(self, tmp_path, capsys):
        d = tmp_path / "empty"
        d.mkdir()
        assert collect_inputs([str(d)]) == []
        assert "WARN" in capsys.readouterr().err

    def test_nonexistent_path(self, tmp_path, capsys):
        assert collect_inputs([str(tmp_path / "nope.pgn")]) == []
        assert "ERROR" in capsys.readouterr().err


class TestChunkFilename:
    def test_padding(self):
        assert _chunk_filename("g", 1, 9, "", True) == "g_part1"
        assert _chunk_filename("g", 1, 10, "", True) == "g_part01"
        assert _chunk_filename("g", 1, 100, "", True) == "g_part001"

    def test_no_pad(self):
        assert _chunk_filename("g", 5, 100, "", False) == "g_part5"

    def test_prefix(self):
        assert _chunk_filename("games", 1, 1, "study_", True) == "study_games_part1"


class TestComputeChunkRanges:
    def test_no_forced_splits(self):
        ranges = compute_chunk_ranges(130, 64, [])
        assert [(s, e) for s, e, _ in ranges] == [(0, 64), (64, 128), (128, 130)]
        assert all(seg == 0 for _, _, seg in ranges)

    def test_forced_boundary(self):
        assert compute_chunk_ranges(30, 64, [20]) == [(0, 20, 0), (20, 30, 1)]

    def test_forced_boundary_with_sub_chunks(self):
        # segment 0 is 20 games but chunk_size is 15, so it splits
        assert compute_chunk_ranges(30, 15, [20]) == [(0, 15, 0), (15, 20, 0), (20, 30, 1)]

    def test_split_at_beyond_total_ignored(self):
        assert compute_chunk_ranges(30, 64, [200]) == [(0, 30, 0)]
        assert compute_chunk_ranges(30, 64, [30]) == [(0, 30, 0)]

    def test_multiple_boundaries(self):
        ranges = compute_chunk_ranges(60, 64, [20, 40])
        assert [(s, e) for s, e, _ in ranges] == [(0, 20), (20, 40), (40, 60)]
        assert [seg for _, _, seg in ranges] == [0, 1, 2]


class TestSplitPgnChapters:
    def test_split_at_forces_boundary(self, tmp_path):
        src = write_pgn(tmp_path, "games.pgn", multi_game_pgn(30))
        out = tmp_path / "out"
        result = split_pgn(src, 64, out, "", True, False, "utf-8", False, split_at=[15])
        assert result["chunks"] == 2
        files = sorted(out.glob("*.pgn"))
        assert count_events(files[0].read_text()) == 15
        assert count_events(files[1].read_text()) == 15

    def test_named_chapters(self, tmp_path):
        src = write_pgn(tmp_path, "games.pgn", multi_game_pgn(30))
        out = tmp_path / "out"
        split_pgn(src, 64, out, "", True, False, "utf-8", False,
                  split_at=[10, 20], names=["Opening", "Tactics", "Endgame"])
        assert {f.name for f in out.glob("*.pgn")} == {"Opening.pgn", "Tactics.pgn", "Endgame.pgn"}

    def test_segment_larger_than_chunk_size(self, tmp_path):
        # 20-game segment with chunk_size=15 should produce two sub-files
        src = write_pgn(tmp_path, "games.pgn", multi_game_pgn(30))
        out = tmp_path / "out"
        split_pgn(src, 15, out, "", True, False, "utf-8", False,
                  split_at=[20], names=["Opening", "Endgame"])
        names = {f.name for f in out.glob("*.pgn")}
        assert "Opening_1.pgn" in names
        assert "Opening_2.pgn" in names
        assert "Endgame.pgn" in names

    def test_names_without_split_at(self, tmp_path):
        src = write_pgn(tmp_path, "games.pgn", multi_game_pgn(5))
        out = tmp_path / "out"
        split_pgn(src, 64, out, "", True, False, "utf-8", False, names=["MyStudy"])
        assert (out / "MyStudy.pgn").exists()


class TestCli:
    def test_basic(self, tmp_path):
        src = write_pgn(tmp_path, "games.pgn", multi_game_pgn(3))
        out = tmp_path / "out"
        proc = subprocess.run(
            [sys.executable, SCRIPT, str(src), "--output-dir", str(out)],
            capture_output=True, text=True,
        )
        assert proc.returncode == 0
        assert any(out.glob("*.pgn"))

    def test_dry_run(self, tmp_path):
        src = write_pgn(tmp_path, "games.pgn", make_game(white="Tal, M", black="Petrosian, T"))
        out = tmp_path / "out"
        proc = subprocess.run(
            [sys.executable, SCRIPT, str(src), "--output-dir", str(out), "--dry-run"],
            capture_output=True, text=True,
        )
        assert proc.returncode == 0
        assert not out.exists() or not any(out.glob("*.pgn"))
        assert "Tal, M" in proc.stdout

    def test_chunk_size_over_64_warns(self, tmp_path):
        src = write_pgn(tmp_path, "games.pgn", multi_game_pgn(2))
        out = tmp_path / "out"
        proc = subprocess.run(
            [sys.executable, SCRIPT, str(src), "--output-dir", str(out), "--chunk-size", "100"],
            capture_output=True, text=True,
        )
        assert proc.returncode == 0
        assert "WARN" in proc.stderr

    def test_invalid_chunk_size(self, tmp_path):
        src = write_pgn(tmp_path, "games.pgn", make_game())
        proc = subprocess.run(
            [sys.executable, SCRIPT, str(src), "--chunk-size", "0"],
            capture_output=True, text=True,
        )
        assert proc.returncode != 0

    def test_split_at_with_names(self, tmp_path):
        src = write_pgn(tmp_path, "games.pgn", multi_game_pgn(30))
        out = tmp_path / "out"
        proc = subprocess.run(
            [sys.executable, SCRIPT, str(src), "--output-dir", str(out),
             "--split-at", "10,20", "--names", "Opening,Tactics,Endgame"],
            capture_output=True, text=True,
        )
        assert proc.returncode == 0
        assert {f.name for f in out.glob("*.pgn")} == {"Opening.pgn", "Tactics.pgn", "Endgame.pgn"}

    def test_shuffle(self, tmp_path):
        src = write_pgn(tmp_path, "games.pgn", multi_game_pgn(10))
        out = tmp_path / "out"
        proc = subprocess.run(
            [sys.executable, SCRIPT, str(src), "--output-dir", str(out), "--shuffle"],
            capture_output=True, text=True,
        )
        assert proc.returncode == 0
        assert count_events(list(out.glob("*.pgn"))[0].read_text()) == 10

    def test_seed_reproducible(self, tmp_path):
        src = write_pgn(tmp_path, "games.pgn", multi_game_pgn(20))
        out1, out2 = tmp_path / "out1", tmp_path / "out2"
        for out in (out1, out2):
            subprocess.run(
                [sys.executable, SCRIPT, str(src), "--output-dir", str(out), "--seed", "77"],
                capture_output=True,
            )
        f1 = sorted(out1.glob("*.pgn"))[0]
        f2 = sorted(out2.glob("*.pgn"))[0]
        assert f1.read_text() == f2.read_text()

    def test_seed_implies_shuffle(self, tmp_path):
        src = write_pgn(tmp_path, "games.pgn", multi_game_pgn(10))
        out = tmp_path / "out"
        proc = subprocess.run(
            [sys.executable, SCRIPT, str(src), "--output-dir", str(out), "--seed", "1"],
            capture_output=True, text=True,
        )
        assert proc.returncode == 0
        assert "shuffled" in proc.stdout

    def test_remove_nulls_cli(self, tmp_path):
        null_game = make_game(white="Ghost", movetext="1. --", result="*")
        src = write_pgn(tmp_path, "g.pgn", null_game)
        out = tmp_path / "out"
        proc = subprocess.run(
            [sys.executable, SCRIPT, str(src), "--output-dir", str(out), "--remove-nulls"],
            capture_output=True, text=True,
        )
        assert proc.returncode == 0
        assert "--" not in list(out.glob("*.pgn"))[0].read_text()
