"""Run: /usr/bin/python3 -m unittest -v"""
import plistlib, tempfile, unittest
from pathlib import Path
from unittest import mock

import ghappsmanager


def rel(tag, pre=False):
    return {"tag_name": tag, "prerelease": pre, "assets": []}


class Tests(unittest.TestCase):
    def test_manifest_rewrite_keeps_other_bytes(self):
        text = "# Mine\r\n\r\nnotes  \r\n## Installed\r\n- a/b @ 1.0 | app=B.app\r\n- c/d @ latest\r\n\r\ntail"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "github-apps-manifest.md"
            path.write_bytes(text.encode())
            m = ghappsmanager.Manifest(path)
            first, second = m.entries()
            m.set_spec(first, "1.1")
            self.assertEqual(path.read_bytes(), text.replace("@ 1.0", "@ 1.1").encode())
            m.archive(second)
            out = path.read_bytes().decode()
            self.assertEqual(out, text.replace("@ 1.0", "@ 1.1").replace("- c/d @ latest\r\n", "")
                             + "\r\n\r\n## Archived\r\n- c/d @ latest\r\n")
            self.assertEqual([e["repo"] for e in ghappsmanager.Manifest(path).entries()], ["a/b"])

    def test_manifest_rejects_bad_and_duplicate_lines(self):
        for body in ("- nonsense", "- a/b @ 1\n- A/B @ 2", "- a/b @ 1 | prerelease"):
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "github-apps-manifest.md"
                path.write_text("## Installed\n" + body + "\n")
                with self.assertRaises(ghappsmanager.Fail):
                    ghappsmanager.Manifest(path).entries()

    def test_manifest_ignores_comments(self):
        example = "<!--\n- a/b @ 1.0\n-->\n"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "github-apps-manifest.md"
            path.write_text("## Installed\n" + example + "- a/b @ 1.0\n")
            m = ghappsmanager.Manifest(path)
            [entry] = m.entries()
            m.set_spec(entry, "1.1")
            self.assertEqual(path.read_text(), "## Installed\n" + example + "- a/b @ 1.1\n")

    def test_matching(self):
        rs = [rel("3.0.2"), rel("punkto-0.2.1"), rel("2.2.0-rc", True), rel("2.1.0"), rel("20.0"), rel("v1.2.0")]
        tags = lambda spec, pre=False: [r["tag_name"] for r in ghappsmanager.matching(rs, spec, pre)]
        self.assertEqual(tags("latest"), ["20.0", "3.0.2", "2.1.0", "v1.2.0"])
        self.assertEqual(tags("2.x"), ["2.1.0"])
        self.assertEqual(tags("2.x", True), ["2.2.0-rc", "2.1.0"])
        self.assertEqual(tags("1.2.0"), ["v1.2.0"])
        self.assertEqual(tags("2.2.0-rc"), ["2.2.0-rc"])

    def test_rank_assets(self):
        pick = lambda *names: [a["name"] for a in ghappsmanager.rank_assets([{"name": n} for n in names], "x86_64")]
        self.assertEqual(pick("A-arm64.dmg", "A-x64.dmg", "A-universal.zip", "A-win-x64.zip"), ["A-x64.dmg"])
        self.assertEqual(pick("A.dmg", "A.zip", "A.zip.sha256", "A1.delta"), ["A.zip"])
        self.assertEqual(pick("A-darwin.zip"), ["A-darwin.zip"])
        self.assertEqual(pick("A-arm64.dmg", "A-linux.zip"), [])

    def test_decide(self):
        d = ghappsmanager.decide
        self.assertEqual(d("latest", "2.0", {}, None), "new")
        self.assertEqual(d("latest", "2.0", {"tag": "2.0"}, None), "removed")
        self.assertEqual(d("latest", "2.0", {}, "2.0.0"), "adopt")
        self.assertEqual(d("latest", "2.0", {"tag": "1.0"}, "1.0"), "update")
        self.assertEqual(d("2.x", "2.1", {"tag": "3.0"}, "3.0"), "newer")
        self.assertEqual(d("1.0", "1.0", {"tag": "2.0"}, "2.0"), "downgrade")
        self.assertEqual(d("latest", "2.0", {}, "3.0"), "adopt")
        self.assertEqual(d("latest", "v1.5", {"tag": "1.5"}, "1.5"), "current")

    def test_self_update_moves_exact_pin_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "github-apps-manifest.md"
            path.write_text("## Installed\n- a/b @ 1.0\n- c/d @ 1.x\n")
            m = ghappsmanager.Manifest(path)
            with mock.patch.object(ghappsmanager, "fetch_releases", return_value=[rel("v1.5")]):
                for e in m.entries():
                    state = {"tag": "1.0", "version": "1.0"}
                    ghappsmanager.record_drift(m, e, state, {"version": "1.5"})
                    self.assertEqual(state["tag"], "v1.5")
            self.assertEqual(path.read_text(), "## Installed\n- a/b @ v1.5\n- c/d @ 1.x\n")

    def test_prefix_tags_and_prerelease_order(self):
        rs = [rel("desktop-v2.0"), rel("web-v9.0"), rel("desktop-v10.0")]
        self.assertEqual([r["tag_name"] for r in ghappsmanager.matching(rs, "latest", False, "desktop-v*")],
                         ["desktop-v10.0", "desktop-v2.0"])
        rs = [rel("V3.0.0-alpha.17", True), rel("V3.0.0-beta.7", True), rel("V3.0.0-rc.1", True)]
        self.assertEqual([r["tag_name"] for r in ghappsmanager.matching(rs, "3.x", True)],
                         ["V3.0.0-rc.1", "V3.0.0-beta.7", "V3.0.0-alpha.17"])
        self.assertTrue(ghappsmanager.rolled({"digest": "a"}, {"tag_name": "nightly", "assets": [{"digest": "b"}]}))

    def test_download_without_app_falls_back(self):
        release = {"tag_name": "1", "assets": [{"name": "V-portable.zip"}, {"name": "V.dmg"}]}
        tried = []
        def fake(entry, state, tag, asset, old):
            tried.append(asset["name"])
            if asset["name"].endswith(".zip"):
                raise ghappsmanager.NoApp("no app")
            return "ok"
        with mock.patch.object(ghappsmanager, "install_asset", fake):
            self.assertEqual(ghappsmanager.install({}, {}, release, None), "ok")
        self.assertEqual(tried, ["V-portable.zip", "V.dmg"])

    def test_notes_move_with_entry_and_mistyped_lines_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "apps.md"
            path.write_text("## Installed\n- a/b @ 1\n  note\n- c/d @ 1\n## Archived\n")
            m = ghappsmanager.Manifest(path)
            m.archive(m.entries()[0])
            self.assertEqual(path.read_text(), "## Installed\n- c/d @ 1\n## Archived\n- a/b @ 1\n  note\n")
            for bad in ("-a/b @ latest", "  - a/b @ latest"):
                path.write_text("## Installed\n" + bad + "\n")
                with self.assertRaises(ghappsmanager.Fail):
                    ghappsmanager.Manifest(path).entries()

    def test_two_copies_and_dir_choice(self):
        with tempfile.TemporaryDirectory() as tmp:
            dirs = [Path(tmp) / "one", Path(tmp) / "two"]
            for d in dirs:
                (d / "B.app" / "Contents").mkdir(parents=True)
                (d / "B.app" / "Contents" / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "x.b"}))
            entry = {"app": None, "repo": "a/B", "dir": None}
            with mock.patch.object(ghappsmanager, "APP_DIRS", dirs):
                with self.assertRaises(ghappsmanager.Fail):
                    ghappsmanager.find_app(entry, {})
                found = ghappsmanager.find_app(dict(entry, dir=str(dirs[1])), {})
                self.assertEqual(found["path"], str(dirs[1] / "B.app"))

    def test_undeletable_old_copy_does_not_fail_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            new, dest = Path(tmp) / "new" / "B.app", Path(tmp) / "B.app"
            (new).mkdir(parents=True)
            (new / "v2").touch()
            dest.mkdir()
            real = ghappsmanager.shutil.rmtree
            def rmtree(path, **kw):
                if ".old" in str(path):
                    raise PermissionError("locked")
                real(path, **kw)
            with mock.patch.object(ghappsmanager.shutil, "rmtree", rmtree), \
                 mock.patch.object(ghappsmanager.Path, "home", return_value=Path(tmp)):
                ghappsmanager.replace_app(new, dest, True)
                ghappsmanager.replace_app(new, dest, True)  # the leftover does not block the next update
            self.assertTrue((dest / "v2").exists())

    def test_doctor(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dirs = [root / "one", root / "two"]
            for d in dirs:
                (d / "B.app" / "Contents").mkdir(parents=True)
                (d / "B.app" / "Contents" / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "x.b"}))
            (dirs[0] / ".C.app.old").mkdir()
            (root / "github-apps-manifest.md").write_text("## Installed\n- a/C @ 1\n## Archived\n- a/C @ 1\n")
            (root / "state.json").write_text('{"apps": {"a/c": {"tag": "1"}, "z/gone": {}}}')
            done = mock.Mock(returncode=0)
            with mock.patch.object(ghappsmanager, "APP_DIRS", dirs), \
                 mock.patch.object(ghappsmanager, "run", return_value=done):
                out = "\n".join(ghappsmanager.doctor(root))
            for text in ("2 copies of B", ".C.app.old", "also under Archived", "not on disk", "z/gone"):
                self.assertIn(text, out)

    def test_help_and_plain_status(self):
        with mock.patch.object(ghappsmanager, "setup_logging") as writes:
            for argv in (["--help"], ["apply", "--help"], ["doctor", "-h"]):
                with mock.patch("sys.argv", ["x"] + argv), self.assertRaises(SystemExit) as end:
                    ghappsmanager.main()
                self.assertEqual(end.exception.code, 0)
            with mock.patch("sys.argv", ["x"]), mock.patch("sys.stdout"):
                self.assertEqual(ghappsmanager.main(), 0)  # no command: help only
        writes.assert_not_called()
        for name in ("github-apps-manifest.md", "apps.log"):
            self.assertRegex(ghappsmanager.parser().format_help(), "/.*" + name)
        d = ghappsmanager.describe
        self.assertEqual(d("adopt", "2.0", "v2.0"), "2.0 is installed but not tracked yet")
        self.assertEqual(d("update", "1.0", "v1.1"), "update available: 1.0 -> 1.1")
        self.assertEqual(d("update", "nightly", "nightly"), "nightly has a new build")

    def test_add_keeps_the_line_only_after_success(self):
        text = "## Installed\n- a/b @ 1\n\n## Considering\n- c/d \u2014 nice\n  more\n"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "github-apps-manifest.md"
            path.write_text(text)
            release = dict(rel("v1"), assets=[{"name": "D.zip"}])
            with mock.patch.object(ghappsmanager, "fetch_releases", return_value=[release]), \
                 mock.patch.object(ghappsmanager, "find_app", return_value=None), \
                 mock.patch.object(ghappsmanager, "ask", side_effect=AssertionError("add must not ask")):
                for error in (ghappsmanager.Fail("boom"), KeyboardInterrupt()):
                    with mock.patch.object(ghappsmanager, "install", side_effect=error):
                        try:
                            self.assertEqual(ghappsmanager.add(root, "https://github.com/c/d"), 1)
                        except KeyboardInterrupt:
                            pass
                    self.assertEqual(path.read_text(), text)
                with mock.patch.object(ghappsmanager, "install", return_value={"tag": "v1"}):
                    self.assertEqual(ghappsmanager.add(root, "c/d.git"), 0)
            self.assertEqual(path.read_text(),
                             "## Installed\n- a/b @ 1\n- c/d @ latest\n  nice\n  more\n\n## Considering\n")
            with self.assertRaises(ghappsmanager.Fail):
                ghappsmanager.add(root, "https://example.com/c/d")

    def test_noavx2_build_follows_the_cpu(self):
        assets = [{"name": "T-noavx2.dmg"}, {"name": "T.dmg"}]
        pick = lambda avx2: [a["name"] for a in ghappsmanager.rank_assets(assets, "x86_64", avx2=avx2)]
        self.assertEqual(pick(True), ["T.dmg"])
        self.assertEqual(pick(False), ["T-noavx2.dmg"])

    def test_default_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            here = Path(tmp)
            self.assertEqual(ghappsmanager.default_dir(here), Path.home() / ".config" / "ghappsmanager")
            (here / "github-apps-manifest.md").write_text("")
            self.assertEqual(ghappsmanager.default_dir(here), here)


if __name__ == "__main__":
    unittest.main(buffer=True)  # show script output only for failing tests
