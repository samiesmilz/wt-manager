"""The space report: nothing counted twice, nothing guessed, nothing deleted."""

import ast
import contextlib
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import wsspace as S


def write(path: Path, kb: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(os.urandom(1024) * kb)


def far() -> float:
    return time.monotonic() + 60


class Tree(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(os.path.realpath(tmp.name)) / "home"
        write(self.home / "Library/Caches/Homebrew/bottle", 400)
        write(self.home / "Library/Caches/SomeApp/blob", 300)
        write(self.home / "Library/Application Support/SomeApp/data", 200)
        write(self.home / "Library/Mail/box", 100)
        write(self.home / "Documents/Codex/2026-01-01/task/out", 500)
        write(self.home / "Documents/letter", 80)
        write(self.home / "code/site/app/main.js", 120)
        write(self.home / ".sometool/model", 160)

    def plan(self, slow=()):
        plan = S.Plan(str(self.home), S.areas_for(str(self.home), env={}), slow)
        plan.add(str(self.home))
        return plan

    def measured(self, slow=()):
        plan = self.plan(slow)
        S.measure(plan, far(), 4, {})
        return plan

    def sizes(self, plan):
        return {a.name: a.bytes for a in plan.areas if a.bytes}


class Counting(Tree):
    def test_each_folder_counts_once_under_its_most_specific_name(self):
        got = self.sizes(self.measured())
        kb = {k: round(v / 1024, -1) for k, v in got.items()}
        self.assertEqual(kb["Homebrew"], 400)
        self.assertEqual(kb["App caches"], 300, "Homebrew's cache was counted again in its parent")
        self.assertEqual(kb["Codex folders in Documents"], 500)
        self.assertEqual(kb["Documents"], 80, "Codex was counted again in Documents")
        self.assertEqual(kb["Rest of your Library"], 100)
        self.assertEqual(kb["~/code"], 120)
        self.assertEqual(kb["~/.sometool"], 160)

    def test_the_rows_add_up_to_what_du_says_of_the_whole(self):
        whole = int(subprocess.run(["du", "-sk", str(self.home)], stdout=subprocess.PIPE).stdout.split()[0])
        self.assertEqual(sum(self.sizes(self.measured()).values()) // 1024, whole)

    def test_hard_links_are_not_counted_twice_because_a_folder_was_slow(self):
        write(self.home / ".sometool/pkgs/lib", 900)
        (self.home / ".sometool/envs").mkdir()
        os.link(self.home / ".sometool/pkgs/lib", self.home / ".sometool/envs/lib")
        before = self.sizes(self.measured())
        self.assertEqual(self.sizes(self.measured([str(self.home / ".sometool")])), before)

    def test_a_slow_folder_marked_as_shared_is_split_and_still_all_counted(self):
        site = str(self.home / "code/site/app")
        write(self.home / "code/site/app/lib/a", 40)
        plan = self.measured([site])
        self.assertEqual(plan.opened, {"~/code": [site]})
        self.assertIn(site + "/lib", [u.key for u in plan.units])
        self.assertEqual(self.sizes(plan), self.sizes(self.measured()))

    def test_many_children_are_batched_and_all_counted(self):
        for i in range(S.MAX_SEPARATE + 20):
            write(self.home / f"Library/Caches/app{i}/blob", 4)
        plan = self.measured()
        batches = [u for u in plan.units if len(u.paths) > 1]
        self.assertTrue(batches)
        area = next(a for a in plan.areas if a.name == "App caches")
        self.assertEqual(len([p for p in area.parts if p.startswith("app")]), S.MAX_SEPARATE + 20)

    def test_a_link_to_a_folder_is_not_followed(self):
        before = self.sizes(self.measured())
        os.symlink(self.home / "code", self.home / "shortcut")
        self.assertEqual(self.sizes(self.measured()), before)

    def test_a_folder_nobody_may_read_is_reported(self):
        locked = self.home / "code/site/locked"
        locked.mkdir()
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o700)
        plan = self.measured()
        self.assertEqual(next(a for a in plan.areas if a.name == "~/code").unreadable, 1)


class OutOfTime(Tree):
    def test_a_folder_with_no_size_is_named_not_guessed(self):
        plan = self.plan()
        S.measure(plan, time.monotonic(), 4, {})
        tool = next(a for a in plan.areas if a.name == "~/.sometool")
        self.assertEqual(tool.unfinished, [str(self.home / ".sometool")])
        self.assertEqual(tool.bytes, 0)

    def test_an_earlier_size_is_used_and_marked_as_older(self):
        key = str(self.home / ".sometool")
        plan = self.plan()
        S.measure(plan, time.monotonic(), 4, {key: {"bytes": 7777, "seconds": 1, "at": 5}}, 5)
        tool = next(a for a in plan.areas if a.name == "~/.sometool")
        self.assertEqual((tool.bytes, tool.older, tool.unfinished), (7777, [key], []))

    def test_what_was_missed_goes_first_then_most_bytes_per_second(self):
        area = S.Area("a", S.LOOK, "", [])
        units = [S.Unit([p], area) for p in ("/slow", "/big", "/missed", "/new")]
        known = {"/slow": {"bytes": 10, "seconds": 50, "at": 9}, "/big": {"bytes": 10 ** 9, "seconds": 1, "at": 9},
                 "/missed": {"bytes": 10, "seconds": 50, "at": 3}}
        order = [u.key for u in S.queue_order(units, known, last_run=9)]
        self.assertEqual(order, ["/missed", "/new", "/big", "/slow"])


class Growth(unittest.TestCase):
    def area(self, gb, complete=True, **parts):
        return {"bytes": int(gb * 1e9), "complete": complete, "parts": {k: int(v * 1e9) for k, v in parts.items()}}

    def test_growth_is_named_down_to_the_part(self):
        old = {"areas": {"Downloads": self.area(2, a=1, b=1), "Swap": self.area(5), "Trash": self.area(1)}}
        new = {"areas": {"Downloads": self.area(5, a=1, b=4), "Swap": self.area(2), "Trash": self.area(1.1)}}
        self.assertEqual(S.changes(old, new), [(3 * 10 ** 9, "Downloads", [(3 * 10 ** 9, "b")]),
                                               (-3 * 10 ** 9, "Swap", [])])

    def test_half_a_number_is_not_growth(self):
        whole, half = {"areas": {"Downloads": self.area(9)}}, {"areas": {"Downloads": self.area(2, False)}}
        self.assertEqual(S.changes(whole, half), [])
        self.assertEqual(S.changes(half, whole), [])

    def test_a_folder_measured_another_way_is_not_growth(self):
        old, new = ({"areas": {"~/code": {**self.area(gb), "split": split}}} for gb, split in ((2, []), (5, ["/x"])))
        self.assertEqual(S.changes(old, new), [])

    def test_folders_macos_starts_or_stops_refusing_are_not_growth(self):
        def run(gb, refused): return {"areas": {"App data": {**self.area(gb), "unreadable": refused}}}
        self.assertEqual(S.changes(run(2, 3), run(9, 0)), [])
        self.assertEqual(S.changes({"areas": {"App data": self.area(2)}}, run(9, 3)), [])      # from before this was noted
        self.assertEqual([c[0] for c in S.changes(run(2, 3), run(9, 3))], [7 * 10 ** 9])

    def test_a_size_from_an_earlier_run_is_saved_as_incomplete(self):
        def old(plan, *_):
            for a in plan.areas:
                a.bytes = 10 ** 9
            plan.areas[0].older.append("/x")
        none = mock.Mock(return_value=(1, "", ""))
        with mock.patch.object(S, "measure", old), mock.patch.object(S.ws, "sh", none), mock.patch.object(S, "ROOTS", ()), \
                mock.patch.object(S.wsclear, "survey", lambda *a: []), mock.patch.object(S.wsclear, "find_old", lambda h: ([], [])), \
                tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"HOME": home, "XDG_STATE_HOME": home}):
            areas = S.build_report(5, 1, None, {"at": 0, "folders": {}, "slow": []})[1]["areas"].values()
        self.assertEqual([a["complete"] for a in areas].count(False), 1)

    def test_history_survives_a_line_cut_off_mid_write(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "deep" / "history.jsonl"
            self.assertIsNone(S.last_snapshot(path))
            S.save_snapshot(path, {"at": 1, "areas": {}})
            S.save_snapshot(path, {"at": 2, "areas": {}})
            with open(path, "a") as f:
                f.write('{"at": 3, "are')
            self.assertEqual(S.last_snapshot(path)["at"], 2)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_damaged_memory_reads_as_none(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "m.json"
            for text in ("", "[]", '{"folders": 1, "slow": []}'):
                path.write_text(text)
                self.assertEqual(S.load_memory(path)["folders"], {})


class Reading(unittest.TestCase):
    def test_docker(self):
        text = ('{"Reclaimable":"20.96GB","Size":"23.45GB","Type":"Build Cache"}\n'
                '{"Reclaimable":"1.905MB (89%)","Size":"2.134MB","Type":"Containers"}\nnoise')
        self.assertEqual(S.parse_docker(text), {"Build Cache": (23450000000, 20960000000),
                                                "Containers": (2134000, 1905000)})

    def test_df_and_swap(self):
        text = ("Filesystem 1024-blocks Used Available Capacity iused ifree %iused Mounted on\n"
                "/dev/disk3s5 1000 600 300 67% 12 34 1% /System/Volumes/Data\n"
                "map auto_home 0 0 0 100% 0 0 - /System/Volumes/Data/home\n")
        self.assertEqual(S.parse_df(text), {"/System/Volumes/Data": {"size": 1024000, "used": 614400, "free": 307200}})
        self.assertEqual(S.parse_swap("total = 1024.00M  used = 5.00M  free = 1019.00M"), 1024 ** 3)
        self.assertEqual(S.parse_swap(""), -1)

    def test_sizes_are_the_ones_finder_shows(self):
        self.assertEqual([S.size(n) for n in (994_662_584_320, 1_200_000_000, 999_600_000, 45_000_000)],
                         ["995 GB", "1.2 GB", "1.0 GB", "45 MB"])

    def test_random_suffixes_become_one_line(self):
        parts = {"build.x7Kq2mP": 5, "build.p0Zr9tQ": 6, "node-compile-cache": 1}
        self.assertEqual(S.group_parts(parts), [("2 × build.*", 11), ("node-compile-cache", 1)])

    def test_simulators_with_one_name_stay_two(self):
        names = {"AAAA-1": "iPhone", "BBBB-2": "iPhone"}
        self.assertEqual(S._renamed({"AAAA-1": 1, "BBBB-2": 2}, names), {"iPhone": 1, "iPhone (BBBB)": 2})


class Saying(unittest.TestCase):
    def row(self, name, gb, kind=S.LOOK, **more):
        return {"name": name, "bytes": int(gb * 1e9), "kind": kind, "note": "a note", "how": "", "shared": False,
                "unfinished": [], "older": [], "unreadable": 0, "parts": {}, "shown_parts": [], "paths": [], **more}

    def report(self, rows, **more):
        return {"when": "now", "seconds": 1, "disk": {"size": 10 ** 12, "used": 0, "free": 10 ** 11}, "rows": rows,
                "inside": [], "problems": [], "previous": None,
                "sum": {"measured": 1, "swap": 1, "system": 1, "gap": -5 * 10 ** 9}, **more}

    def test_shared_and_short_sizes_are_marked(self):
        text = S.render(self.report([self.row("Copies", 9, shared=True), self.row("Half", 8, unfinished=["/x"])]))
        self.assertIn("9.0 GB* Copies", text)
        self.assertIn("≥8.0 GB  Half", text)
        self.assertIn("too low or missing (folders): Half (1)", text)
        self.assertIn("counted too often", text)

    def test_no_total_is_offered_as_space_to_win(self):
        text = S.render(self.report([self.row("Cache A", 9, S.CLEAR), self.row("Cache B", 8, S.CLEAR)]))
        self.assertNotIn("17 GB", text)
        self.assertNotIn("reclaim", text.lower())
        self.assertIn("No size here is a promise", text)

    def test_what_needs_a_look_is_never_called_safe(self):
        kinds = {a.name: a.kind for a in S.areas_for("/h", "/t", "/c", {})}
        for name in ("Docker", "Codex folders in Documents", "Downloads", "Claude history and settings",
                     "iPhone simulators", "Android emulators", "App data", "Archives", "Your temporary folder"):
            self.assertEqual(kinds[name], S.LOOK, name)


class OnlyAReport(Tree):
    def listing(self):
        return sorted((str(p), p.lstat().st_mtime_ns) for p in self.home.rglob("*"))

    def test_measuring_leaves_every_file_as_it_was(self):
        before = self.listing()
        self.measured()
        self.assertEqual(self.listing(), before)

    def test_the_source_has_no_way_to_delete(self):
        tree = ast.parse(Path(S.__file__).read_text())
        called = {n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
                  for n in ast.walk(tree) if isinstance(n, ast.Call)}
        self.assertFalse(called & {"remove", "unlink", "rmdir", "rmtree", "removedirs", "rename", "replace",
                                   "truncate", "system", "popen", "Popen"})
        commands = {n.elts[0].value for n in ast.walk(tree) if isinstance(n, ast.List) and n.elts
                    and isinstance(n.elts[0], ast.Constant) and n.elts[0].value in
                    {"rm", "du", "df", "docker", "xcrun", "sysctl", "getconf", "trash", "sh", "bash"}}
        self.assertEqual(commands, {"du", "df", "docker", "xcrun", "sysctl", "getconf"})

    def test_there_is_no_option_to_delete(self):
        for flag in ("--delete", "--clean", "--yes", "--clear"):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                S.main([flag])

    def test_a_whole_run_writes_only_its_own_three_files(self):
        state = self.home.parent / "state"
        out = io.StringIO()
        roots = mock.patch.object(S, "ROOTS", ())
        with mock.patch.dict(os.environ, {"HOME": str(self.home), "XDG_STATE_HOME": str(state)}), roots, \
                mock.patch.object(S.os, "nice"), contextlib.redirect_stdout(out):
            before = self.listing()
            self.assertEqual(S.main(["--seconds", "20", "--json"]), 0)
            self.assertEqual(S.main(["--seconds", "20", "--all"]), 0)
            self.assertEqual(self.listing(), before)
            again = io.StringIO()
            with contextlib.redirect_stdout(again), mock.patch.object(S, "build_report", side_effect=AssertionError):
                self.assertEqual(S.main(["--last", "--json"]), 0)
        self.assertEqual(sorted(p.name for p in state.rglob("*") if p.is_file()),
                         ["space-folders.json", "space-history.jsonl", "space-last.json"])
        shown = json.loads(again.getvalue())
        self.assertEqual(set(shown["previous"]), {"when", "age", "free_change", "changes"})
        self.assertTrue(all({"name", "bytes"} == set(p) for r in shown["rows"] for p in r["shown_parts"]))
        self.assertIn("First run", out.getvalue().replace('"previous": null', "First run"))
        self.assertIn("Since ", out.getvalue())


class LastReport(unittest.TestCase):
    def test_no_report_yet_is_said_and_nothing_is_measured(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"XDG_STATE_HOME": d}), \
                mock.patch.object(S, "build_report", side_effect=AssertionError):
            for flags, want in (([], "No report yet"), (["--json"], "null")):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(S.main(["--last", *flags]), 0)
                self.assertIn(want, out.getvalue())

    def test_changes_get_names_for_the_app(self):
        report = {"rows": [], "previous": {"when": "", "age": 1, "free_change": 0,
                                           "changes": [[5, "Docker", [[4, "images"]]]]}}
        self.assertEqual(S.for_clients(report)["previous"]["changes"],
                         [{"name": "Docker", "bytes": 5, "parts": [{"name": "images", "bytes": 4}]}])


if __name__ == "__main__":
    unittest.main()
