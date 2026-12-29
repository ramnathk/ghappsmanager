#!/usr/bin/python3
"""Install and update macOS apps from GitHub releases, as listed in github-apps-manifest.md."""
import argparse, hashlib, json, logging, logging.handlers, os, platform, plistlib
import re, shutil, subprocess, sys, tempfile, time
from pathlib import Path

log = logging.getLogger("apps")
ARCH = platform.machine()
OS_VERSION = platform.mac_ver()[0]
# APPS_DIRS overrides the install/search folders (for testing).
APP_DIRS = [Path(p) for p in os.environ.get("APPS_DIRS", "/Applications:" + str(Path.home() / "Applications")).split(":")]
LINE = re.compile(r"^- +(?:https://github\.com/)?([\w.-]+/[\w.-]+?)/? +@ +([^\s|]+) *((?:\|[^|]*)*)$")


class Fail(Exception):
    pass


class Incompatible(Fail):
    pass


def say(msg):
    print(msg)
    log.info(msg)


def ask(prompt, default=""):
    try:
        answer = input(prompt).strip().lower()
    except EOFError:  # no terminal: never take a default action
        answer, default = "", ""
        print()
    log.info("prompt %r -> %r", prompt, answer)
    return answer or default


def run(*cmd, check=True):
    cmd = [str(c) for c in cmd]
    log.debug("run: %s", cmd)
    p = subprocess.run(cmd, capture_output=True, text=True, errors="replace", stdin=subprocess.DEVNULL)
    log.debug("exit %s\nstdout: %s\nstderr: %s", p.returncode, p.stdout[-4000:], p.stderr[-4000:])
    if check and p.returncode:
        raise Fail("%s failed: %s" % (cmd[0], (p.stderr or p.stdout).strip()[-500:]))
    return p


# ---------- manifest ----------

class Manifest:
    def __init__(self, path):
        self.path = Path(path).resolve()
        with open(self.path, newline="", encoding="utf-8") as f:
            self.text = f.read()
        self.lines = self.text.splitlines(True)

    def _live(self):
        """(index, line) for every line outside <!-- --> comment blocks."""
        hidden = False
        for n, raw in enumerate(self.lines):
            hidden = hidden or raw.lstrip().startswith("<!--")
            if not hidden:
                yield n, raw
            elif "-->" in raw:
                hidden = False

    def entries(self):
        out, seen, section = [], {}, None
        for n, raw in self._live():
            line = raw.rstrip()
            if line.startswith("## "):
                section = line[3:].strip().lower()
            if section != "installed" or not line.startswith(("- ", "* ")):
                continue
            m = LINE.match(line)
            if not m:
                raise Fail("github-apps-manifest.md line %d is not 'owner/repo @ version': %s" % (n + 1, line))
            opts = {}
            for part in filter(None, (p.strip() for p in m.group(3).split("|"))):
                key, _, value = part.partition("=")
                if key not in ("pre", "app"):
                    raise Fail("github-apps-manifest.md line %d: unknown option %r" % (n + 1, key))
                opts[key] = value or True
            app = opts.get("app")
            key = (m.group(1) + ("|" + app if app else "")).lower()
            if key in seen:
                raise Fail("github-apps-manifest.md lines %d and %d are duplicates" % (seen[key], n + 1))
            seen[key] = n + 1
            out.append({"repo": m.group(1), "spec": m.group(2), "pre": "pre" in opts,
                        "app": app, "key": key, "raw": raw})
        return out

    def _index(self, entry):
        return next(n for n, raw in self._live() if raw == entry["raw"])

    def set_spec(self, entry, spec):
        i = self._index(entry)
        new = re.sub(r"(@ +)[^\s|]+", lambda m: m.group(1) + spec, self.lines[i], count=1)
        self.lines[i] = entry["raw"] = new
        entry["spec"] = spec
        self.save()

    def delete(self, entry):
        del self.lines[self._index(entry)]
        self.save()

    def archive(self, entry):
        line = self.lines.pop(self._index(entry))
        nl = "\r\n" if "\r\n" in self.text else "\n"
        line = line.rstrip("\r\n") + nl
        head = [i for i, l in enumerate(self.lines) if l.strip().lower() == "## archived"]
        if head:
            self.lines.insert(head[0] + 1, line)
        else:
            if self.lines and not self.lines[-1].endswith("\n"):
                self.lines[-1] += nl
            self.lines += [nl, "## Archived" + nl, line]
        self.save()

    def add(self, line):
        head = [i for i, l in enumerate(self.lines) if l.strip().lower() == "## installed"]
        if not head:
            self.lines += ["\n## Installed\n"]
            head = [len(self.lines) - 1]
        i = head[0] + 1
        while i < len(self.lines) and not self.lines[i].startswith("## "):
            i += 1
        while i > head[0] + 1 and not self.lines[i - 1].strip():
            i -= 1
        if not self.lines[i - 1].endswith("\n"):
            self.lines[i - 1] += "\n"
        self.lines.insert(i, line + "\n")
        self.entries()  # validate before writing
        self.save()

    def save(self):
        with open(self.path, newline="", encoding="utf-8") as f:
            if f.read() != self.text:
                raise Fail("github-apps-manifest.md changed while running; nothing written")
        text = "".join(self.lines)
        shutil.copy2(self.path, str(self.path) + ".bak")
        atomic_write(self.path, text)
        log.info("github-apps-manifest.md rewritten:\n%s", text)
        self.text = text


def atomic_write(path, text):
    tmp = str(path) + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


# ---------- versions and releases ----------

def ver(tag):
    """'v2.2.0-rc' -> (2, 2); None if the tag is not a plain version."""
    m = re.match(r"v?(\d+(?:\.\d+)*)", tag or "")
    if not m:
        return None
    parts = [int(x) for x in m.group(1).split(".")]
    while parts and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def is_exact(spec):
    return spec != "latest" and not spec.endswith(".x")


def matching(releases, spec, pre):
    """Releases allowed by spec, best first."""
    releases = [r for r in releases if not r.get("draft")]
    if is_exact(spec):
        return [r for r in releases if r["tag_name"] in (spec, "v" + spec)]
    out = [r for r in releases if (pre or not r["prerelease"]) and ver(r["tag_name"]) is not None]
    if spec != "latest":
        prefix = spec[:-2].lstrip("v").split(".")
        out = [r for r in out if re.match(r"v?(\d+(?:\.\d+)*)", r["tag_name"]).group(1).split(".")[:len(prefix)] == prefix]
    return sorted(out, key=lambda r: (ver(r["tag_name"]), not r["prerelease"]), reverse=True)


def rank_assets(assets, arch=ARCH):
    """Installable assets tied for best; usually exactly one."""
    scored = []
    for a in assets:
        name = a["name"].lower()
        ext = os.path.splitext(name)[1]
        if ext not in (".zip", ".dmg", ".pkg"):
            continue
        if re.search(r"(?<![a-z])(windows|win|win32|win64|linux|dsym|dsyms|symbols|source)(?![a-z])", name):
            continue
        arm = bool(re.search(r"arm64|aarch64|apple.?silicon", name))
        intel = bool(re.search(r"x86_64|x86-64|x64|amd64|intel", name))
        universal = "universal" in name
        if arm and not intel and not universal and arch == "x86_64":
            continue
        native = intel if arch == "x86_64" else arm
        arch_score = 0 if native and not (arm and intel) else 1 if universal or (arm and intel) else 2
        scored.append(((arch_score, [".zip", ".dmg", ".pkg"].index(ext)), a))
    if not scored:
        return []
    best = min(s for s, _ in scored)
    return [a for s, a in scored if s == best]


def fetch_releases(repo, spec):
    if is_exact(spec):
        for tag in (spec, "v" + spec):
            p = run("gh", "api", "repos/%s/releases/tags/%s" % (repo, tag), check=False)
            if not p.returncode:
                return [json.loads(p.stdout)]
            if "404" not in p.stderr:
                raise Fail("gh: " + p.stderr.strip())
        return []
    # shortcut: newest 100 releases only; paginate if a version line is older than that
    return json.loads(run("gh", "api", "repos/%s/releases?per_page=100" % repo).stdout)


# ---------- apps on disk ----------

def app_info(path):
    try:
        with open(Path(path) / "Contents" / "Info.plist", "rb") as f:
            p = plistlib.load(f)
    except (OSError, plistlib.InvalidFileException):
        return None
    return {"path": str(path), "bundle_id": p.get("CFBundleIdentifier"),
            "version": str(p.get("CFBundleShortVersionString") or p.get("CFBundleVersion") or "0"),
            "min_os": str(p.get("LSMinimumSystemVersion", "0")), "exe": p.get("CFBundleExecutable"),
            "mas": (Path(path) / "Contents" / "_MASReceipt").exists()}


def find_app(entry, state):
    """Installed copy of this entry, by bundle id, else by exact file name."""
    bundle = state.get("bundle_id")
    name = (entry["app"] or entry["repo"].split("/")[1] + ".app").lower()
    paths = [state["path"]] if state.get("path") else []
    for d in APP_DIRS:
        paths += sorted(d.glob("*.app")) + sorted(d.glob("*/*.app"))
    for path in paths:
        info = app_info(path)
        if info and (info["bundle_id"] == bundle if bundle else Path(path).name.lower() == name):
            return info
    if bundle and "APPS_DIRS" not in os.environ:
        hits = run("mdfind", "kMDItemCFBundleIdentifier == '%s'" % bundle.replace("'", ""), check=False).stdout.splitlines()
        for path in hits:
            if "/.Trash/" not in path and app_info(path):
                return app_info(path)
    return None


def team_id(path):
    p = run("codesign", "-dv", "--verbose=4", path, check=False)
    m = re.search(r"^TeamIdentifier=(\w+)$", p.stderr, re.M)
    return m.group(1) if m and m.group(1) != "not" else None


def check_compatible(info):
    need = ver(info["min_os"]) or ()
    if need > ver(OS_VERSION):
        raise Incompatible("needs macOS %s, this Mac has %s" % (info["min_os"], OS_VERSION))
    p = run("lipo", "-archs", Path(info["path"]) / "Contents" / "MacOS" / (info["exe"] or ""), check=False)
    archs = p.stdout.split()
    usable = {ARCH, "x86_64"} if ARCH == "arm64" else {ARCH}
    if not p.returncode and not usable & set(archs):  # lipo fails on script launchers
        raise Incompatible("built for %s only" % "/".join(archs))


def check_signature(new, old, state):
    """Refuse tampered apps and changed identity; confirm unsigned ones. Returns team id."""
    p = run("codesign", "--verify", "--deep", "--strict", new["path"], check=False)
    if p.returncode:
        if "not signed at all" not in p.stderr:
            raise Fail("signature check failed: " + p.stderr.strip())
        if ask("  %s is NOT signed. Install anyway? [y/N] " % Path(new["path"]).name) != "y":
            raise Fail("unsigned app declined")
    team = team_id(new["path"])
    known_team = state.get("team") or (team_id(old["path"]) if old else None)
    known_bundle = state.get("bundle_id") or (old["bundle_id"] if old else None)
    if known_bundle and new["bundle_id"] != known_bundle:
        raise Fail("bundle id changed from %s to %s; not installing" % (known_bundle, new["bundle_id"]))
    if known_team and team != known_team:
        raise Fail("signer changed from %s to %s; not installing" % (known_team, team))
    return team


# ---------- install ----------

def download(repo, tag, asset, folder):
    run("gh", "release", "download", tag, "-R", repo, "-p", asset["name"], "-D", folder)
    path = Path(folder) / asset["name"]
    digest = asset.get("digest") or ""
    if digest.startswith("sha256:"):
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        if h.hexdigest() != digest[7:]:
            raise Fail("checksum mismatch for " + asset["name"])
        log.info("checksum ok: %s", digest)
    else:
        log.warning("no checksum published for %s", asset["name"])
    return path


def unpack(archive, work, wanted):
    """Extract a zip or dmg into work/x and return the one app inside it."""
    out = work / "x"
    if archive.suffix.lower() == ".zip":
        run("ditto", "-x", "-k", archive, out)
    else:
        mount = work / "mnt"
        run("hdiutil", "attach", "-readonly", "-nobrowse", "-mountpoint", mount, archive)
        try:
            for app in mount.glob("*.app"):
                run("ditto", app, out / app.name)
        finally:
            run("hdiutil", "detach", mount, check=False)
    apps = sorted(out.glob("*.app")) + sorted(out.glob("*/*.app"))
    if wanted:
        apps = [a for a in apps if a.name.lower() == wanted.lower()]
    if len(apps) != 1:
        raise Fail("expected one app in %s, found %s; set app=Name.app" % (archive.name, [a.name for a in apps]))
    return apps[0]


def running(path):
    return not run("pgrep", "-f", re.escape(str(path) + "/Contents/MacOS/"), check=False).returncode


def swap_in(new, old):
    """Copy new into place; the previous copy goes to the Trash, or back on failure."""
    dest = Path(old["path"]) if old else APP_DIRS[0] / Path(new["path"]).name
    if not old and dest.exists():
        raise Fail("%s already exists and is a different app" % dest)
    if old and running(dest):
        if ask("  %s is running. Quit it and continue? [y/N] " % dest.name) != "y":
            raise Fail("app is running")
        run("osascript", "-e", 'tell application id "%s" to quit' % old["bundle_id"].replace('"', ""), check=False)
        for _ in range(20):
            if not running(dest):
                break
            time.sleep(0.5)
        else:
            raise Fail("app did not quit")
    dest.parent.mkdir(parents=True, exist_ok=True)
    staged = dest.parent / ("." + dest.name + ".new")
    backup = dest.parent / ("." + dest.name + ".old")
    if backup.exists():
        raise Fail("leftover backup %s; restore or delete it first" % backup)
    shutil.rmtree(staged, ignore_errors=True)
    try:
        run("ditto", new["path"], staged)
        if old:
            os.rename(dest, backup)
        try:
            os.rename(staged, dest)
        except OSError:
            if old:
                os.rename(backup, dest)
            raise
    finally:
        shutil.rmtree(staged, ignore_errors=True)
    if old:
        trashed = Path.home() / ".Trash" / ("%s %s.app" % (dest.stem, time.strftime("%Y-%m-%d %H.%M.%S")))
        if run("ditto", backup, trashed, check=False).returncode:
            say("  could not copy the old version to the Trash; kept at %s" % backup)
        else:
            shutil.rmtree(backup)
    return str(dest)


def install(entry, state, release, old):
    repo, tag = entry["repo"], release["tag_name"]
    assets = rank_assets(release["assets"])
    if not assets:
        raise Incompatible("no macOS %s download" % ARCH)
    asset = assets[0]
    if len(assets) > 1:
        for i, a in enumerate(assets, 1):
            print("   %d) %s" % (i, a["name"]))
        pick = ask("  which download? ")
        if not (pick.isdigit() and 0 < int(pick) <= len(assets)):
            raise Fail("no download chosen")
        asset = assets[int(pick) - 1]
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        say("  downloading %s %s" % (asset["name"], tag))
        archive = download(repo, tag, asset, work)
        if archive.suffix.lower() == ".pkg":
            if not entry["app"]:
                raise Fail("pkg downloads need app=Name.app on the line")
            print(run("pkgutil", "--check-signature", archive, check=False).stdout)
            if ask("  open this package in Apple's Installer? [y/N] ") != "y":
                raise Fail("package declined")
            run("open", "-W", archive)
            new = find_app(entry, state)
            if not new or (old and new["version"] == old["version"]):
                raise Fail("the installer did not change the app")
            return dict(tag=tag, bundle_id=new["bundle_id"], version=new["version"],
                        path=new["path"], team=team_id(new["path"]))
        new = app_info(unpack(archive, work, entry["app"]))
        if not new:
            raise Fail("downloaded app has no readable Info.plist")
        check_compatible(new)
        # the download may reveal an installed copy under a different file name
        old = old or find_app(entry, {"bundle_id": new["bundle_id"]})
        if old and old["mas"]:
            raise Fail("installed copy is from the App Store; leaving it alone")
        team = check_signature(new, old, state)
        path = swap_in(new, old)
    say("  installed %s %s at %s" % (repo, new["version"], path))
    return dict(tag=tag, bundle_id=new["bundle_id"], version=new["version"], path=path, team=team)


# ---------- planning ----------

def decide(spec, target_tag, state, disk_version):
    """One of: new, removed, adopt, current, update, newer."""
    if disk_version is None:
        return "removed" if state.get("tag") else "new"
    have = state.get("tag") or disk_version
    if state.get("tag") == target_tag:
        return "current"
    if ver(target_tag) is None or ver(have) is None:
        return "update"
    if not state.get("tag") and ver(have) == ver(target_tag):
        return "adopt"
    if ver(target_tag) < ver(have) and not is_exact(spec):
        return "newer"
    return "update"


def record_drift(manifest, entry, state, info):
    """The app changed version since we last saw it: record what is on disk."""
    if not (info and state.get("version") and info["version"] != state["version"]):
        return
    say("%s changed outside this tool: %s -> %s (recorded)" % (entry["repo"], state["version"], info["version"]))
    spec = entry["spec"]
    pinned_to_old = is_exact(spec) and spec.lstrip("v") == state["tag"].lstrip("v")
    state.update(tag=info["version"], version=info["version"])
    if pinned_to_old:  # a pin the user has since edited is left alone
        manifest.set_spec(entry, info["version"])


def save_state(path, data):
    atomic_write(path, json.dumps(data, indent=2, sort_keys=True))


def process(folder, sync, only):
    manifest = Manifest(folder / "github-apps-manifest.md")
    state_path = folder / "state.json"
    data = json.loads(state_path.read_text()) if state_path.exists() else {}
    states = data.setdefault("apps", {})
    bad = data.setdefault("incompatible", {})
    entries = manifest.entries()
    if only:
        entries = [e for e in entries if only.lower() in (e["repo"].lower(), e["repo"].split("/")[1].lower())]
        if not entries:
            raise Fail("%s is not in github-apps-manifest.md" % only)
    plan, failed = [], 0
    for e in entries:
        try:
            state = states.get(e["key"], {})
            info = find_app(e, state)
            record_drift(manifest, e, state, info)
            found = matching(fetch_releases(e["repo"], e["spec"]), e["spec"], e["pre"])
            # incompatibility is remembered per macOS version
            known = lambda r: "%s@%s@%s@%s" % (e["repo"], r["tag_name"], OS_VERSION, ARCH)
            usable = [r for r in found if known(r) not in bad and rank_assets(r["assets"])]
            if not usable:
                why = [bad[known(r)] for r in found if known(r) in bad]
                hint = "" if e["pre"] or is_exact(e["spec"]) else "; add '| pre' to allow prereleases"
                raise Fail("no compatible release for '@ %s'%s%s" % (e["spec"], " (%s)" % why[0] if why else "", hint))
            tag = usable[0]["tag_name"]
            action = decide(e["spec"], tag, state, info["version"] if info else None)
            if info and info["mas"]:
                action = "appstore"
            have = info["version"] if info else "-"
            say("%-9s %-32s installed %-12s wanted %s -> %s" % (action, e["repo"], have, e["spec"], tag))
            if action == "newer":
                say("  installed version is newer; pin an exact version to downgrade")
            if info and not state:
                log.info("found manual install: %s", info)
            if action in ("new", "removed", "adopt", "update"):
                plan.append((e, action, usable, info, known))
        except Fail as err:
            failed += 1
            say("ERROR     %s: %s" % (e["repo"], err))
        finally:
            save_state(state_path, data)

    if not sync:
        if plan:
            say("run 'ghappsmanager.py sync' to apply (compatibility is checked after download)")
        return failed

    for e, action, usable, info, known in plan:
        say("\n%s: %s" % (e["repo"], action))
        try:
            if action == "removed":
                choice = ask("  was installed, now missing. [a]rchive / [r]einstall / [d]elete line / [s]kip (a): ", "a")
                if choice in ("a", "d"):
                    (manifest.archive if choice == "a" else manifest.delete)(e)
                    states.pop(e["key"], None)
                    say("  %s" % ("archived" if choice == "a" else "removed from github-apps-manifest.md"))
                if choice != "r":
                    continue
            elif action == "adopt":
                if ask("  already installed by hand. Track it? [y/N] ") == "y":
                    states[e["key"]] = dict(tag=usable[0]["tag_name"], bundle_id=info["bundle_id"],
                                            version=info["version"], path=info["path"], team=team_id(info["path"]))
                continue
            elif ask("  %s %s? [y/N] " % ("install" if action == "new" else "change to", usable[0]["tag_name"])) != "y":
                continue
            # shortcut: tries 5 releases per run; rejected ones are remembered, so the next run goes further
            for release in usable[:5]:
                # never fall back below what is installed, unless pinned
                if info and decide(e["spec"], release["tag_name"], states.get(e["key"], {}), info["version"]) == "newer":
                    raise Fail("no compatible release newer than the installed one")
                try:
                    states[e["key"]] = install(e, states.get(e["key"], {}), release, info)
                    break
                except Incompatible as err:
                    bad[known(release)] = str(err)
                    say("  %s skipped: %s" % (release["tag_name"], err))
            else:
                raise Fail("no compatible release found for '@ %s'" % e["spec"])
        except (Fail, OSError) as err:
            failed += 1
            log.debug("failure", exc_info=True)
            say("  FAILED: %s" % err)
        finally:
            save_state(state_path, data)
    return failed


def setup_logging(folder):
    (folder / "logs").mkdir(exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(folder / "logs" / "apps.log", maxBytes=2_000_000, backupCount=5)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.DEBUG)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dir", type=Path, default=Path(__file__).resolve().parent, help="folder with github-apps-manifest.md")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("status", help="show what would change (default)")
    sub.add_parser("sync", help="install and update, asking first").add_argument("name", nargs="?")
    add = sub.add_parser("add", help="add a repo to github-apps-manifest.md")
    add.add_argument("url")
    add.add_argument("spec", nargs="?", default="latest")
    args = ap.parse_args()
    setup_logging(args.dir)
    log.info("=== %s | macOS %s %s", sys.argv[1:], OS_VERSION, ARCH)
    try:
        if args.cmd == "add":
            line = "- %s @ %s" % (args.url, args.spec)
            if not LINE.match(line):
                raise Fail("not a GitHub repo URL or owner/repo: " + args.url)
            Manifest(args.dir / "github-apps-manifest.md").add(line)
            say("added: " + line)
            return 0
        return 1 if process(args.dir, args.cmd == "sync", getattr(args, "name", None)) else 0
    except Fail as err:
        say("ERROR: %s" % err)
        return 1
    except KeyboardInterrupt:
        say("interrupted")
        return 130
    except Exception:
        log.exception("unexpected error")
        print("unexpected error, see logs/apps.log", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
