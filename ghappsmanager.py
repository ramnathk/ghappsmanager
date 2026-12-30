#!/usr/bin/python3
"""Install and update macOS apps from GitHub releases, as listed in github-apps-manifest.md."""
import argparse, hashlib, json, logging, logging.handlers, os, platform, plistlib
import fnmatch, re, shutil, subprocess, sys, tempfile, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

log = logging.getLogger("apps")
ARCH = platform.machine()
OS_VERSION = platform.mac_ver()[0]
# Search folders; new apps go in the first. APPS_DIRS overrides them (for testing).
APP_DIRS = [Path(p) for p in os.environ.get("APPS_DIRS", str(Path.home() / "Applications") + ":/Applications").split(":")]
LINE = re.compile(r"^- +(?:https://github\.com/)?([\w.-]+/[\w.-]+?)/? +@ +([^\s|]+) *((?:\|[^|]*)*)$")
LOOSE = re.compile(r"^\s*[-*]\s*[^\s@|]+/[^\s@|]+\s*@")


class Fail(Exception):
    pass


class Incompatible(Fail):
    pass


class NoApp(Fail):
    """The download holds no app; another download may."""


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
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, errors="replace", stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        hint = " (install it: https://cli.github.com, then 'gh auth login')" if cmd[0] == "gh" else ""
        raise Fail("%s is not installed%s" % (cmd[0], hint))
    log.debug("exit %s\nstdout: %s\nstderr: %s", p.returncode, p.stdout[-4000:], p.stderr[-4000:])
    if check and p.returncode:
        raise Fail("%s failed: %s" % (cmd[0], (p.stderr or p.stdout).strip()[-500:]))
    return p


# builds marked 'noavx2' are for older Intel CPUs; only x86_64 needs asking
AVX2 = ARCH != "x86_64" or "AVX2" in run("sysctl", "-n", "machdep.cpu.leaf7_features", check=False).stdout.split()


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
            # indented lines are notes, unless they look like a mistyped entry
            if section != "installed" or not (line.startswith(("- ", "* ")) or LOOSE.match(line)):
                continue
            m = LINE.match(line)
            if not m:
                raise Fail("github-apps-manifest.md line %d is not 'owner/repo @ version': %s" % (n + 1, line))
            opts = {}
            for part in filter(None, (p.strip() for p in m.group(3).split("|"))):
                key, _, value = part.partition("=")
                if key not in ("pre", "app", "asset", "dir", "tag"):
                    raise Fail("github-apps-manifest.md line %d: unknown option %r" % (n + 1, key))
                if key != "pre" and not value:
                    raise Fail("github-apps-manifest.md line %d: %s= needs a value" % (n + 1, key))
                if key == "dir" and not value.startswith(("/", "~/")):
                    raise Fail("github-apps-manifest.md line %d: dir= must start with / or ~/" % (n + 1))
                opts[key] = value or True
            app = opts.get("app")
            key = "|".join(filter(None, (m.group(1), app, opts.get("tag")))).lower()
            if key in seen:
                raise Fail("github-apps-manifest.md lines %d and %d are duplicates" % (seen[key], n + 1))
            seen[key] = n + 1
            out.append({"repo": m.group(1), "spec": m.group(2), "pre": "pre" in opts,
                        "app": app, "asset": opts.get("asset"), "dir": opts.get("dir"), "tag": opts.get("tag"),
                        "key": key, "raw": raw})
        return out

    def _index(self, entry):
        return next(n for n, raw in self._live() if raw == entry["raw"])

    def set_spec(self, entry, spec):
        i = self._index(entry)
        new = re.sub(r"(@ +)[^\s|]+", lambda m: m.group(1) + spec, self.lines[i], count=1)
        self.lines[i] = entry["raw"] = new
        entry["spec"] = spec
        self.save()

    def _take(self, entry):
        """Remove the entry's line and the indented notes under it, and return them."""
        i = self._index(entry)
        j = i + 1
        while j < len(self.lines) and self.lines[j][:1] in (" ", "\t") and self.lines[j].strip():
            j += 1
        block = self.lines[i:j]
        del self.lines[i:j]
        return block

    def _heading(self, title):
        return next((i for i, l in self._live() if l.strip().lower() == title), None)

    def add(self, repo):
        """Put 'repo @ latest' at the end of Installed, moving a Considering or Archived bullet there."""
        nl = "\r\n" if "\r\n" in self.text else "\n"
        section, options, notes = None, "", []
        for n, raw in self._live():
            if raw.startswith("## "):
                section = raw[3:].strip().lower()
            m = re.match(r"- +(?:https://github\.com/)?%s/?(?=\s|$)(.*)" % re.escape(repo), raw.rstrip(), re.I)
            if m and section in ("considering", "archived"):
                head, *note = re.split(r" +(?:\u2014|\u2013|-) +", m.group(1), maxsplit=1)
                options = head[head.index("|"):].rstrip() if "|" in head else ""
                block = self._take({"raw": raw})
                notes = ["  " + x + nl for x in note] + [l.rstrip("\r\n") + nl for l in block[1:]]
                break
        new = ["- %s @ latest%s%s" % (repo, " " + options if options else "", nl)] + notes
        head = self._heading("## installed")
        if self.lines and not self.lines[-1].endswith("\n"):
            self.lines[-1] += nl
        if head is None:
            self.lines += [nl, "## Installed" + nl] + new
        else:
            end = next((i for i, l in self._live() if i > head and l.startswith("## ")), len(self.lines))
            while not self.lines[end - 1].strip():
                end -= 1
            self.lines[end:end] = new
        self.save()

    def delete(self, entry):
        self._take(entry)
        self.save()

    def archive(self, entry):
        nl = "\r\n" if "\r\n" in self.text else "\n"
        block = [l.rstrip("\r\n") + nl for l in self._take(entry)]
        head = self._heading("## archived")
        if head is None:
            if self.lines and not self.lines[-1].endswith("\n"):
                self.lines[-1] += nl
            self.lines += [nl, "## Archived" + nl] + block
        else:
            self.lines[head + 1:head + 1] = block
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
    m = re.match(r"[vV]?(\d+(?:\.\d+)*)", tag or "")
    if not m:
        return None
    parts = [int(x) for x in m.group(1).split(".")]
    while parts and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def bare(tag, pattern=None):
    """Drop the literal start of a tag= pattern: 'desktop-v1.2' -> '1.2' for 'desktop-v*'."""
    prefix = re.split(r"[*?\[]", pattern or "")[0]
    return tag[len(prefix):] if tag.startswith(prefix) else tag


def order(tag, pre=False):
    """Sort key: version, then stable > rc > beta > alpha > other prerelease, then suffix numbers."""
    suffix = re.sub(r"^[vV]?\d+(?:\.\d+)*", "", tag).lower()
    word = re.search(r"(?<![a-z])(alpha|beta|rc)(?![a-z])", suffix)
    rank = {"alpha": 1, "beta": 2, "rc": 3}[word.group(1)] if word else 0 if pre else 4
    return (ver(tag), rank, tuple(int(n) for n in re.findall(r"\d+", suffix)))


def is_exact(spec):
    return spec != "latest" and not spec.endswith(".x")


def matching(releases, spec, pre, pattern=None):
    """Releases allowed by spec, best first."""
    releases = [r for r in releases if not r.get("draft")]
    if pattern:
        releases = [r for r in releases if fnmatch.fnmatchcase(r["tag_name"], pattern)]
    name = lambda r: bare(r["tag_name"], pattern)
    if is_exact(spec):
        wanted = (spec, "v" + spec, "V" + spec)
        return [r for r in releases if r["tag_name"] in wanted or name(r) in wanted]
    out = [r for r in releases if (pre or not r["prerelease"]) and ver(name(r)) is not None]
    if spec != "latest":
        prefix = spec[:-2].lstrip("vV").split(".")
        out = [r for r in out if name(r).lstrip("vV").split("-")[0].split(".")[:len(prefix)] == prefix]
    return sorted(out, key=lambda r: order(name(r), r["prerelease"]), reverse=True)


def asset_groups(assets, arch=ARCH, pattern=None, avx2=AVX2):
    """Installable assets grouped by preference, best group first. pattern (asset=) overrides the name filters."""
    scored = []
    for a in assets:
        name = a["name"].lower()
        ext = os.path.splitext(name)[1]
        if ext not in (".zip", ".dmg", ".pkg") or (pattern and not fnmatch.fnmatchcase(name, pattern.lower())):
            continue
        if not pattern and re.search(r"(?<![a-z])(windows|win|win32|win64|linux|dsym|dsyms|symbols|source)(?![a-z])", name):
            continue
        arm = bool(re.search(r"arm64|aarch64|apple.?silicon", name))
        intel = bool(re.search(r"x86_64|x86-64|x64|amd64|intel", name))
        universal = "universal" in name
        if not pattern and arm and not intel and not universal and arch == "x86_64":
            continue
        native = intel if arch == "x86_64" else arm
        arch_score = 0 if native and not (arm and intel) else 1 if universal or (arm and intel) else 2
        cpu = 0 if pattern or ("noavx2" in name) != avx2 else 1
        scored.append(((arch_score, cpu, [".zip", ".dmg", ".pkg"].index(ext)), a))
    return [[a for s, a in scored if s == score] for score in sorted({s for s, _ in scored})]


def rank_assets(assets, arch=ARCH, pattern=None, avx2=AVX2):
    """Installable assets tied for best; usually exactly one."""
    groups = asset_groups(assets, arch, pattern, avx2)
    return groups[0] if groups else []


def fetch_releases(repo, spec, pattern=None):
    if is_exact(spec) and not pattern:
        for tag in (spec, "v" + spec, "V" + spec):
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
        return {"path": str(path), "bundle_id": p.get("CFBundleIdentifier"),
                "version": str(p.get("CFBundleShortVersionString") or p.get("CFBundleVersion") or "0"),
                "min_os": str(p.get("LSMinimumSystemVersion", "0")), "exe": p.get("CFBundleExecutable"),
                "mas": (Path(path) / "Contents" / "_MASReceipt").exists()}
    except Exception:  # a broken plist in some unrelated app must not stop the run
        log.debug("unreadable app %s", path, exc_info=True)
        return None


def find_app(entry, state):
    """Installed copy of this entry, by bundle id, else by exact file name. Two copies is an error."""
    bundle = state.get("bundle_id")
    name = (entry["app"] or entry["repo"].split("/")[1] + ".app").lower()
    chosen = Path(entry["dir"]).expanduser() if entry.get("dir") else None
    paths = [state["path"]] if state.get("path") else []
    for d in APP_DIRS + ([chosen] if chosen else []):
        paths += sorted(d.glob("*.app")) + sorted(d.glob("*/*.app"))
    copies = {}
    for path in paths:
        info = app_info(path)
        if info and (info["bundle_id"] == bundle if bundle else Path(path).name.lower() == name):
            copies.setdefault(os.path.realpath(path), info)
    if chosen:
        inside = [i for p, i in copies.items() if p.startswith(os.path.realpath(chosen) + os.sep)]
        if inside:
            copies = {i["path"]: i for i in inside}
    if len(copies) > 1:
        raise Fail("%d copies: %s; delete one or set dir=" % (len(copies), ", ".join(i["path"] for i in copies.values())))
    if copies:
        return next(iter(copies.values()))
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
    if not team and not p.returncode:
        if ask("  %s is ad-hoc signed (no developer identity). Install anyway? [y/N] " % Path(new["path"]).name) != "y":
            raise Fail("ad-hoc signed app declined")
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


def pick_app(apps, wanted, source):
    if wanted:
        apps = [a for a in apps if a.name.lower() == wanted.lower()]
    if not apps:
        raise NoApp("no %s in %s" % (wanted or "app", source))
    if len(apps) != 1:
        raise Fail("several apps in %s: %s; set app=Name.app" % (source, [a.name for a in apps]))
    return apps[0]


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
            if run("hdiutil", "detach", mount, check=False).returncode:
                run("hdiutil", "detach", "-force", mount, check=False)
    return pick_app(sorted(out.glob("*.app")) + sorted(out.glob("*/*.app")), wanted, archive.name)


def running(path):
    return not run("pgrep", "-f", re.escape(str(path) + "/Contents/MacOS/"), check=False).returncode


def swap_in(new, old, folder=None):
    """Copy new into place; the previous copy goes to the Trash, or back on failure."""
    dest = Path(old["path"]) if old else (Path(folder).expanduser() if folder else APP_DIRS[0]) / Path(new["path"]).name
    if not old and dest.exists():
        raise Fail("%s already exists and is a different app" % dest)
    quit_it = bool(old) and running(dest)
    if quit_it:
        if ask("  %s is running. Quit it and continue? [y/N] " % dest.name) != "y":
            raise Fail("app is running")
        run("osascript", "-e", 'tell application id "%s" to quit' % old["bundle_id"].replace('"', ""), check=False)
        for _ in range(20):
            if not running(dest):
                break
            time.sleep(0.5)
        else:
            raise Fail("app did not quit")
    try:
        replace_app(Path(new["path"]), dest, bool(old))
    finally:
        if quit_it:  # reopen whether the update worked or was rolled back
            run("open", dest, check=False)
    return str(dest)


def replace_app(source, dest, exists):
    dest.parent.mkdir(parents=True, exist_ok=True)
    staged = dest.parent / ("." + dest.name + ".new")
    backup = dest.parent / ("." + dest.name + ".old")
    stamp = time.strftime("%Y-%m-%d %H.%M.%S")
    if backup.exists():
        if not dest.exists():
            raise Fail("leftover backup %s; restore it first" % backup)
        backup = dest.parent / ("." + dest.name + ".old " + stamp)
    shutil.rmtree(staged, ignore_errors=True)
    try:
        run("ditto", source, staged)
        if exists:
            os.rename(dest, backup)
        try:
            os.rename(staged, dest)
        except OSError:
            if exists:
                os.rename(backup, dest)
            raise
    finally:
        shutil.rmtree(staged, ignore_errors=True)
    if exists:  # the new app is in place: nothing from here on may fail the install
        trashed = Path.home() / ".Trash" / ("%s %s.app" % (dest.stem, stamp))
        try:
            run("ditto", backup, trashed)
            shutil.rmtree(backup)
        except (Fail, OSError) as err:
            log.debug("backup cleanup", exc_info=True)
            say("  new version installed, but the old copy could not be fully removed: %s (%s)" % (backup, err))


def install(entry, state, release, old):
    groups = asset_groups(release["assets"], pattern=entry.get("asset"))
    if not groups:
        raise Incompatible("no macOS %s download" % ARCH)
    for n, assets in enumerate(groups, 1):
        asset = assets[0]
        if len(assets) > 1:
            for i, a in enumerate(assets, 1):
                print("   %d) %s" % (i, a["name"]))
            pick = ask("  which download? ")
            if not (pick.isdigit() and 0 < int(pick) <= len(assets)):
                raise Fail("no download chosen")
            asset = assets[int(pick) - 1]
        try:
            return install_asset(entry, state, release["tag_name"], asset, old)
        except NoApp as err:
            if n == len(groups):
                raise
            say("  %s; trying the next download" % err)


def check_package(archive, work, entry, state, old):
    """Run the app checks on a pkg's payload before Apple's Installer sees it."""
    out = work / "pkg"
    run("pkgutil", "--expand-full", archive, out, check=False)
    found = [a for a in out.rglob("*.app") if ".app/" not in str(a.relative_to(out))]
    try:
        new = app_info(pick_app(found, entry["app"], archive.name))
    except NoApp:
        new = None
    if not new:
        if ask("  cannot check compatibility or signer of this package. Continue? [y/N] ") != "y":
            raise Fail("package declined")
        return
    check_compatible(new)
    check_signature(new, old, state)


def install_asset(entry, state, tag, asset, old):
    repo = entry["repo"]
    tmp = tempfile.mkdtemp()
    try:
        work = Path(tmp)
        say("  downloading %s %s" % (asset["name"], tag))
        archive = download(repo, tag, asset, work)
        digest = asset.get("digest")
        if archive.suffix.lower() == ".pkg":
            if not entry["app"]:
                raise Fail("pkg downloads need app=Name.app on the line")
            print(run("pkgutil", "--check-signature", archive, check=False).stdout)
            check_package(archive, work, entry, state, old)
            if ask("  open this package in Apple's Installer? [y/N] ") != "y":
                raise Fail("package declined")
            run("open", "-W", archive)
            new = find_app(entry, state)
            if not new or (old and new["version"] == old["version"] and tag != state.get("tag")):
                raise Fail("the installer did not change the app")
            return dict(tag=tag, bundle_id=new["bundle_id"], version=new["version"],
                        path=new["path"], team=team_id(new["path"]), digest=digest)
        new = app_info(unpack(archive, work, entry["app"]))
        if not new:
            raise Fail("downloaded app has no readable Info.plist")
        check_compatible(new)
        # the download may reveal an installed copy under a different file name
        old = old or find_app(entry, {"bundle_id": new["bundle_id"]})
        if old and old["mas"]:
            raise Fail("installed copy is from the App Store; leaving it alone")
        team = check_signature(new, old, state)
        path = swap_in(new, old, entry.get("dir"))
        say("  installed %s %s at %s" % (repo, new["version"], path))
        return dict(tag=tag, bundle_id=new["bundle_id"], version=new["version"], path=path, team=team, digest=digest)
    finally:  # a volume that would not detach must not turn a good install into a failure
        shutil.rmtree(tmp, ignore_errors=True)


# ---------- planning ----------

def decide(spec, target_tag, state, disk_version, pattern=None):
    """One of: new, removed, adopt, current, update, downgrade, newer."""
    if disk_version is None:
        return "removed" if state.get("tag") else "new"
    tracked = state.get("tag")
    if tracked == target_tag:
        return "current"
    have, want = bare(tracked or disk_version, pattern), bare(target_tag, pattern)
    if ver(want) is None or ver(have) is None:
        return "update"
    if not tracked:  # installed by hand
        if ver(have) == ver(want) or (ver(want) < ver(have) and not is_exact(spec)):
            return "adopt"
    if order(want) == order(have):
        return "current"
    if order(want) < order(have):
        return "downgrade" if is_exact(spec) else "newer"
    return "update"


def rolled(state, release, pattern=None):
    """A tag like 'nightly' was republished: the file we installed is no longer in it."""
    if ver(bare(release["tag_name"], pattern)) is not None or not state.get("digest"):
        return False
    return state["digest"] not in [a.get("digest") for a in release["assets"]]


def tag_for(entry, version):
    """The release tag that carries this app version, or None."""
    for r in matching(fetch_releases(entry["repo"], "latest"), "latest", True, entry.get("tag")):
        if ver(bare(r["tag_name"], entry.get("tag"))) == ver(version):
            return r["tag_name"]


def record_drift(manifest, entry, state, info):
    """The app changed version since we last saw it: record what is on disk."""
    if not (info and state.get("version") and info["version"] != state["version"]):
        return
    say("%s changed outside this tool: %s -> %s (recorded)" % (entry["repo"], state["version"], info["version"]))
    spec = entry["spec"]
    pinned_to_old = is_exact(spec) and spec.lstrip("vV") in (state["tag"].lstrip("vV"), bare(state["tag"], entry.get("tag")))
    tag = tag_for(entry, info["version"])
    state.update(tag=tag or info["version"], version=info["version"])
    state.pop("digest", None)
    if pinned_to_old:  # a pin the user has since edited is left alone
        if tag:
            manifest.set_spec(entry, tag)
        else:
            say("  no release matches %s; pin left at %s" % (info["version"], spec))


def carry_state(states, entry, entries):
    """Adding app= or tag= to a line changes its key; keep the state that belonged to it."""
    if entry["key"] in states:
        return
    repo = entry["repo"].lower()
    taken = {e["key"] for e in entries}
    old = [k for k in states if k.split("|")[0] == repo and k not in taken]
    if len(old) == 1 and sum(e["repo"].lower() == repo for e in entries) == 1:
        states[entry["key"]] = states.pop(old[0])


def alternatives(entry, known, bad):
    tags = [r["tag_name"] for r in matching(fetch_releases(entry["repo"], "latest"), "latest", entry["pre"], entry.get("tag"))
            if known(r) not in bad and r["tag_name"] != entry["spec"]]
    return "; try " + ", ".join(tags[:3]) if tags else ""


def app_name(entry):
    return Path(entry["app"]).stem if entry["app"] else entry["repo"].split("/")[1]


def describe(action, have, tag, pattern=None):
    """One plain-English line for what status found."""
    want = bare(tag, pattern).lstrip("vV")
    return {
        "new": "not installed, %s is available" % want,
        "removed": "was installed, now missing",
        "adopt": "%s is installed but not tracked yet" % have,
        "current": "up to date (%s)" % have,
        "update": "update available: %s -> %s" % (have, want) if have != want else "%s has a new build" % want,
        "downgrade": "WARNING: your line asks for %s, older than the installed %s" % (want, have),
        "newer": "%s is installed, newer than %s; pin an exact version to downgrade" % (have, want),
        "appstore": "%s is from the App Store, left alone" % have,
    }[action]


def save_state(path, data):
    atomic_write(path, json.dumps(data, indent=2, sort_keys=True))


def process(folder, apply, only, adding=False):
    manifest = Manifest(folder / "github-apps-manifest.md")
    state_path = folder / "state.json"
    data = json.loads(state_path.read_text()) if state_path.exists() else {}
    states = data.setdefault("apps", {})
    bad = data.setdefault("incompatible", {})
    entries = manifest.entries()
    for e in entries:
        carry_state(states, e, entries)
    if only:
        entries = [e for e in entries if only.lower() in (e["repo"].lower(), e["repo"].split("/")[1].lower())]
        if not entries:
            raise Fail("%s is not in github-apps-manifest.md" % only)
    plan, failed = [], 0
    width = max((len(app_name(e)) for e in entries), default=0)

    def report(entry, text):
        say("%-*s  %s" % (width, app_name(entry), text))

    # ask GitHub about every app at once; errors surface at .result(), on that app's line
    with ThreadPoolExecutor(8) as pool:
        fetched = {(e["repo"], e["spec"], e["tag"]): pool.submit(fetch_releases, e["repo"], e["spec"], e["tag"])
                   for e in entries}

    for e in entries:
        try:
            state = states.get(e["key"], {})
            info = find_app(e, state)
            record_drift(manifest, e, state, info)
            pattern = e["tag"]
            key = (e["repo"], e["spec"], pattern)  # record_drift may have moved a pin since the prefetch
            releases = fetched[key].result() if key in fetched else fetch_releases(*key)
            found = matching(releases, e["spec"], e["pre"], pattern)

            # incompatibility is remembered per macOS version, and per file for tags like 'nightly'
            def known(r, e=e):
                extra = "" if ver(bare(r["tag_name"], e["tag"])) is not None else str([a.get("digest") for a in r["assets"]])
                return "%s@%s@%s@%s%s" % (e["repo"], r["tag_name"], OS_VERSION, ARCH, extra)

            usable = [r for r in found if known(r) not in bad and rank_assets(r["assets"], pattern=e["asset"])]
            if not usable:
                why = [bad[known(r)] for r in found if known(r) in bad]
                if why:
                    failed += 1
                    report(e, "cannot run on this Mac (@ %s): %s%s" % (e["spec"], why[0],
                           alternatives(e, known, bad) if is_exact(e["spec"]) else ""))
                    continue
                hint = "" if e["pre"] or is_exact(e["spec"]) else "; add '| pre' to allow prereleases"
                raise Fail("no compatible release for '@ %s'%s" % (e["spec"], hint))
            tag = usable[0]["tag_name"]
            action = decide(e["spec"], tag, state, info["version"] if info else None, pattern)
            if action == "current" and rolled(state, usable[0], pattern):
                action = "update"
            if info and info["mas"]:
                action = "appstore"
            report(e, describe(action, info["version"] if info else "-", tag, pattern))
            if info and not state:
                log.info("found manual install: %s", info)
            if action in ("new", "removed", "adopt", "update", "downgrade"):
                plan.append((e, action, usable, info, known))
        except Exception as err:
            failed += 1
            log.debug("failure", exc_info=True)
            report(e, "ERROR: %s" % err)
        finally:
            save_state(state_path, data)

    if not apply:
        if plan:
            say("\nTo act on this, run: ghappsmanager apply (it asks before each change)")
        elif not failed:
            say("\nNothing to do.")
        return failed

    for e, action, usable, info, known in plan:
        say("\n%s (%s)" % (app_name(e), e["repo"]))
        try:
            if action == "removed" and not adding:
                choice = ask("  was installed, now missing. [a]rchive / [r]einstall / [d]elete line / [s]kip (a): ", "a")
                if choice in ("a", "d"):
                    (manifest.archive if choice == "a" else manifest.delete)(e)
                    states.pop(e["key"], None)
                    say("  %s" % ("archived" if choice == "a" else "removed from github-apps-manifest.md"))
                if choice != "r":
                    continue
            elif action == "adopt":
                if ask("  track the installed copy? Nothing is downloaded. [y/N] ") == "y":
                    tag = usable[0]["tag_name"]
                    if ver(bare(tag, e["tag"])) != ver(info["version"]):
                        tag = tag_for(e, info["version"]) or info["version"]
                    states[e["key"]] = dict(tag=tag, bundle_id=info["bundle_id"],
                                            version=info["version"], path=info["path"], team=team_id(info["path"]))
                continue
            elif not adding:  # typing 'add' is the consent to install
                verb = {"new": "install", "downgrade": "DOWNGRADE to"}.get(action, "change to")
                if ask("  %s %s? [y/N] " % (verb, usable[0]["tag_name"])) != "y":
                    continue
            # shortcut: tries 5 releases per run; rejected ones are remembered, so the next run goes further
            for release in usable[:5]:
                state = states.get(e["key"], {})
                if info:
                    step = decide(e["spec"], release["tag_name"], state, info["version"], e["tag"])
                    # never fall back below what is installed, unless pinned
                    if step == "newer":
                        raise Fail("no compatible release newer than the installed one")
                    if step == "current" and not rolled(state, release, e["tag"]):
                        say("  already on the newest compatible release")
                        break
                try:
                    states[e["key"]] = install(e, state, release, info)
                    break
                except Incompatible as err:
                    bad[known(release)] = str(err)
                    say("  %s skipped: %s" % (release["tag_name"], err))
            else:
                hint = alternatives(e, known, bad) if is_exact(e["spec"]) else ""
                raise Fail("no compatible release found for '@ %s'%s" % (e["spec"], hint))
        except Exception as err:
            failed += 1
            log.debug("failure", exc_info=True)
            say("  FAILED: %s" % err)
        finally:
            save_state(state_path, data)
    return failed


# ---------- add ----------

def add(folder, url):
    """Write the line, install, and take the line back out unless the app ends up tracked."""
    m = re.match(r"(?:https://github\.com/)?([\w.-]+/[\w.-]+?)(?:\.git)?/?$", url)
    if not m:
        raise Fail("%s is not a GitHub repository: use owner/repo or https://github.com/owner/repo" % url)
    repo = m.group(1)
    manifest = Manifest(folder / "github-apps-manifest.md")
    have = [e for e in manifest.entries() if e["repo"].lower() == repo.lower()]
    if have:
        say("%s is already under Installed; run: ghappsmanager apply %s" % (have[0]["repo"], have[0]["repo"]))
        return 0
    original = manifest.text
    manifest.add(repo)
    written, tracked = manifest.text, False
    try:
        key = next(e["key"] for e in manifest.entries() if e["repo"] == repo)
        failed = process(folder, True, repo, adding=True)
        state_path = folder / "state.json"
        tracked = not failed and key in json.loads(state_path.read_text())["apps"]
    finally:
        if not tracked:
            if Manifest(manifest.path).text == written:
                atomic_write(manifest.path, original)
                say("%s was not added; the manifest is unchanged" % repo)
            else:
                say("%s was not installed, but the manifest changed during the run: remove its line yourself" % repo)
    return 0 if tracked else 1


# ---------- doctor ----------

def doctor(folder):
    """Read-only health check. Returns the list of problems found."""
    problems = []
    try:
        if run("gh", "auth", "status", check=False).returncode:
            problems.append("gh is not logged in; run 'gh auth login'")
    except Fail as err:
        problems.append(str(err))

    entries, shelved, states = [], set(), None
    try:
        manifest = Manifest(folder / "github-apps-manifest.md")
        entries = manifest.entries()
        section = None
        for _, raw in manifest._live():
            if raw.startswith("## "):
                section = raw[3:].strip().lower()
            m = re.match(r"- +(?:https://github\.com/)?([\w.-]+/[\w.-]+)", raw)
            if m and section in ("archived", "considering"):
                shelved.add(m.group(1).lower())
    except (Fail, OSError) as err:
        problems.append("manifest: %s" % err)
    try:
        path = folder / "state.json"
        states = json.loads(path.read_text()).get("apps", {}) if path.exists() else {}
    except (ValueError, OSError) as err:
        problems.append("state.json is unreadable: %s" % err)

    dirs = APP_DIRS + [Path(e["dir"]).expanduser() for e in entries if e["dir"]]
    copies, seen = {}, set()
    for d in dirs:
        for path in sorted(d.glob("*.app")) + sorted(d.glob("*/*.app")):
            info = app_info(path)
            if info and info["bundle_id"] and os.path.realpath(path) not in seen:
                seen.add(os.path.realpath(path))
                copies.setdefault(info["bundle_id"], []).append(info)
        for left in sorted(d.glob(".*.app.old*")) + sorted(d.glob(".*.app.new")):
            problems.append("leftover from an update: %s" % left)
    for found in copies.values():
        if len(found) > 1:
            problems.append("%d copies of %s: %s" % (len(found), Path(found[0]["path"]).stem,
                            ", ".join("%s (%s)" % (i["path"], i["version"]) for i in found)))

    for e in entries:
        if e["repo"].lower() in shelved:
            problems.append("%s is under Installed and also under Archived or Considering" % e["repo"])
        try:
            state = (states or {}).get(e["key"], {})
            info = find_app(e, state)
        except Fail:
            continue  # two copies: already listed above
        if state and not info:
            problems.append("%s is tracked but not on disk; run apply" % e["repo"])
        if info and info["mas"]:
            problems.append("%s is an App Store copy, so it will not be updated" % e["repo"])
    keys = {e["key"] for e in entries}
    for key in sorted(set(states or {}) - keys) if entries else []:
        problems.append("state.json still tracks %s, which is no longer under Installed" % key)
    return problems


def setup_logging(folder):
    (folder / "logs").mkdir(exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(folder / "logs" / "apps.log", maxBytes=2_000_000, backupCount=5)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.DEBUG)


def default_dir(here=Path(__file__).resolve().parent):
    """The script's folder if it holds a manifest (a checkout), else ~/.config/ghappsmanager (installed)."""
    return here if (here / "github-apps-manifest.md").exists() else Path.home() / ".config" / "ghappsmanager"


HELP_EPILOG = """\
examples:
  ghappsmanager status                  see what would change
  ghappsmanager apply                   install and update, asking first
  ghappsmanager apply Thaw              only one app, by repo name
  ghappsmanager apply thaw-app/Thaw     only one app, by owner/repo
  ghappsmanager add rxhanson/Rectangle  add an app and install it
  ghappsmanager add https://github.com/engeldlgado/toshllm
  ghappsmanager doctor                  list problems, change nothing
  ghappsmanager --dir ~/myapps status   use a manifest in another folder

files (--dir changes the folder):
  manifest  %(manifest)s
  log       %(log)s

note: to remove an app or set options, edit the manifest. Under '## Installed', one line per app:
  - owner/repo @ latest                        newest stable release
  - owner/repo @ 2.x                           stay on version 2 (or 2.1.x, or an exact tag)
  - owner/repo @ latest | pre                  allow prereleases
  - owner/repo @ latest | app=Name.app         which app, if the repo releases several
  - owner/repo @ latest | asset=*.dmg          which download
  - owner/repo @ latest | tag=desktop-v*       which tags
  - owner/repo @ latest | dir=/Applications    where to install (default ~/Applications)

'ghappsmanager <command> --help' describes one command."""


def parser():
    folder = default_dir()
    epilog = HELP_EPILOG % {"manifest": folder / "github-apps-manifest.md", "log": folder / "logs" / "apps.log"}
    ap = argparse.ArgumentParser(prog="ghappsmanager", epilog=epilog,
                                 description="Install and update macOS apps from GitHub releases.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", type=Path, default=folder,
                    help="folder with the manifest (goes before the command)")
    sub = ap.add_subparsers(dest="cmd", title="commands", metavar="<command>")

    def command(name, text):
        return sub.add_parser(name, help=text, description=text[0].upper() + text[1:] + ".")

    command("status", "show what would change")
    command("apply", "install and update, asking first").add_argument(
        "name", nargs="?", help="only this app: repo name or owner/repo")
    command("add", "add an app to the manifest and install it").add_argument(
        "repo", help="owner/repo or its https://github.com/ address")
    command("doctor", "look for problems, changing nothing")
    return ap


def main():
    ap = parser()
    args = ap.parse_args()
    if not args.cmd:
        ap.print_help()
        return 0
    setup_logging(args.dir)
    log.info("=== %s | macOS %s %s | AVX2 %s", sys.argv[1:], OS_VERSION, ARCH, "yes" if AVX2 else "no")
    try:
        if args.cmd == "doctor":
            problems = doctor(args.dir)
            for p in problems:
                say("- " + p)
            say("%d problem(s) found" % len(problems))
            return 1 if problems else 0
        if args.cmd == "add":
            return add(args.dir, args.repo)
        return 1 if process(args.dir, args.cmd == "apply", getattr(args, "name", None)) else 0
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
