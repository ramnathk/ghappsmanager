"""Run: /usr/bin/python3 -m unittest -v"""
import tempfile, unittest
from pathlib import Path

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
        self.assertEqual(d("1.0", "1.0", {"tag": "2.0"}, "2.0"), "update")

    def test_self_update_moves_exact_pin_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "github-apps-manifest.md"
            path.write_text("## Installed\n- a/b @ 1.0\n- c/d @ 1.x\n")
            m = ghappsmanager.Manifest(path)
            for e in m.entries():
                state = {"tag": "1.0", "version": "1.0"}
                ghappsmanager.record_drift(m, e, state, {"version": "1.5"})
                self.assertEqual(state["tag"], "1.5")
            self.assertEqual(path.read_text(), "## Installed\n- a/b @ 1.5\n- c/d @ 1.x\n")


if __name__ == "__main__":
    unittest.main()
