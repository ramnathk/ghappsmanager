# apps: requirements

A macOS-only CLI that installs and updates apps from GitHub releases, driven by a Markdown manifest.
One Python 3.9 script (standard library only) using `gh` and macOS tools.
First target: Intel x86_64, macOS 15.

## Manifest (`github-apps-manifest.md`)

```
## Installed
- thaw-app/Thaw @ 2.x | pre | app=Thaw.app
- rxhanson/Rectangle @ latest

## Archived
- owner/repo @ 1.4 | app=Foo.app — why it was dropped

## Considering
- owner/repo — why it looks interesting
```

- `Archived` and `Considering` are ignored by the tool; each bullet can carry a free-form note, continued on indented lines.
- Lines inside `<!-- -->` blocks are ignored.
- One bullet per app. Full GitHub URLs are accepted.
- Options, separated by `|`:
  - `pre`: allow prereleases.
  - `app=Name.app`: only when a repo is ambiguous (Thaw's repo also releases Punkto).
  - `asset=<pattern>`: which download to use, e.g. `asset=*.dmg`.
  - `tag=<pattern>`: which tags belong to this app, e.g. `tag=desktop-v*`.
  - `dir=<folder>`: where to install, and which copy to manage. Default for new apps is `~/Applications`.
- Indented lines belong to the bullet above, and are archived or deleted with it.
- Rewrites change only the affected line, keep a `.bak`, are atomic, and stop if the file changed during the run.
- Malformed or duplicate lines: report the line number, change nothing.

## Behaviour

- **State:** `state.json`, local to each Mac, records tag, version, bundle ID, path and Team ID.
- **New** (not on disk, no state): offer to install.
- **Removed** (not on disk, has state): reinstall, archive (default), delete the line, or skip. Never automatic. Lost state means "new".
- **Archived** entries are ignored. Archiving never uninstalls.
- **Pinned tag:** install exactly that, prereleases included. If incompatible, refuse and suggest alternatives.
- **`latest`:** newest compatible stable release, checking up to five, then ask for a pin. Remember incompatible ones.
- **Compatibility:** check `LSMinimumSystemVersion` and `lipo -archs` before touching the installed app.
- **Downgrade:** only for an exact pin, with a warning. `latest` never downgrades.
- **Finding apps:** bundle ID in `/Applications` and `~/Applications`, then Spotlight. No fuzzy name matching.
- **Already installed by hand:** offer to adopt. Flag App Store copies and leave them alone.
- **Self-updated past a pin:** record the installed version; an exact pin follows it.
- **Install:** DMG and zip automatically; PKG opens Apple's Installer. Old app goes to Trash; restore it on failure.
- **Security:** verify GitHub's digest and the code signature, stop if the Team ID or bundle ID changes, confirm unsigned apps.

## Releases and downloads

- Tags may start with `v` or `V`. A `tag=` pattern's literal start is ignored when comparing versions.
- Within one version: stable, then rc, beta, alpha, then by number.
- A tag that is not a version (`nightly`) is updated when its file digest changes.
- If a download holds no app, try the next one.
- Builds marked `noavx2`: rank them last if the CPU has AVX2, first if it does not. The log records AVX2 next to the macOS version and arch. `asset=` overrides this.
- Never reinstall the installed version because a newer release is incompatible.

## Safety

- Two copies of an app: report both and change neither, until one is deleted or `dir=` picks one.
- Ad-hoc signed apps are confirmed like unsigned ones.
- PKG payloads get the compatibility and signer checks before Apple's Installer opens.
- A running app that the tool quits is reopened after success or rollback.
- Failing to remove the old copy does not fail a completed install.
- One broken app, plist or repo does not stop the rest.

## Commands

- `ghappsmanager`: show `--help`
- `ghappsmanager status`: new, current, update, drift, removed, incompatible
- `ghappsmanager apply [name]`: show plan, confirm, apply; one failure does not stop the rest
- `ghappsmanager add <repo>`: add one app and install it (see Add). Removing is still done by editing the manifest
- `ghappsmanager doctor`: list problems and change nothing: `gh` missing or logged out, bad manifest or state file, apps with two copies, leftover update backups, tracked apps missing from disk, App Store copies, a repo in two sections, state without a manifest line

## Help and output

- `ghappsmanager --help` (or `-h`) lists the commands and `--dir`, with examples and the full paths of the manifest and log file (in the default folder, worked out from the current user's home at run time).
- `ghappsmanager <command> --help` describes that command and its arguments.
- Help exits 0 and needs no manifest, network or `gh`; it writes nothing.
- `status` prints one plain-English line per app, then either the command to run next or "Nothing to do."

## Install (`build.sh`)

- Runs the tests, and installs nothing if they fail.
- Copies `ghappsmanager.py` to `~/.local/bin/ghappsmanager`, replacing the previous copy.
- Copies the manifest and `state.json` to `~/.config/ghappsmanager` only if they are not there yet. It never overwrites them.
- The script uses the manifest next to it if there is one (a repo checkout), else `~/.config/ghappsmanager`. `--dir` overrides both.

## Add

`ghappsmanager add https://github.com/engeldlgado/toshllm` adds the app to the manifest and installs it. `owner/repo` is accepted too.

- Uses the same manifest as the other commands (`~/.config/ghappsmanager` when installed; `--dir` overrides).
- Writes `- owner/repo @ latest` at the end of `## Installed`, then installs that app only.
- Running `add` is the consent to install: no extra "install?" question. All other questions still apply (which download, unsigned or ad-hoc app, quit a running app, Apple's Installer).
- **Tracked** means installed successfully and recorded in `state.json`. Only then does the line stay.
- On any failure, decline or Ctrl-C, the manifest is put back as it was, nothing is recorded, and the exit code is not 0. If the process is killed, the line may remain; `status` then shows it as not installed.
- Already installed by hand: offer to adopt it. Adopting counts as success; declining does not.
- Already under `Installed`: change no line, say so, and name `apply <name>`.
- Listed under `Considering` or `Archived`: on success, move it to `Installed` with its notes. On failure, leave it where it was.
- A URL that is not a GitHub repo, or a repo with no usable release: say why and change nothing.
- No options: for `pre`, `app=`, `asset=` or `dir=` (a PKG download needs `app=`), edit the manifest and run `apply`.

## Scan (not implemented yet)

`ghappsmanager scan [dir]` finds installed apps that come from GitHub and adds them to `Installed`.

- Scans `~/Applications` by default.
- Identifies the repo from local evidence only: the `SUFeedURL` in `Info.plist` (`github.com`, `raw.githubusercontent.com` or `owner.github.io`), then the recorded download URL (`kMDItemWhereFroms`).
- A candidate must have GitHub releases with an installable asset. `github.io` addresses need extra care: the path is not always the app's repo.
- No guessing by name. Apps with no identified repo are listed in the output, and not written.
- Skips App Store copies and repos already anywhere in the manifest.
- For an unidentified app the user may type `owner/repo`; accept it only if the bundle ID matches.
- Shows the proposed lines and asks before writing `owner/repo @ latest | app=Name.app`.

## Out of scope

`--yes`, scheduling, uninstall, private repos, building from source, kexts/OpenCore/EFI.

## Test required

Manifest rewriting leaves unrelated text byte-for-byte unchanged.

## Decided

1. Version rule is per app: `latest`, `2.x`, `2.1.x` or an exact tag.
2. Stable releases only, unless the line has `| pre`.
3. An app that updated itself is recorded on the next run (including `status`); an exact pin follows it.
4. One Mac; there is one manifest per Mac.
5. Detailed logs in `logs/apps.log`.
