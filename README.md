# GitHub Apps Manager (ghappsmanager)

Install and update macOS apps from GitHub releases. You list the apps in a Markdown file, and the tool tells you what is out of date and installs it after you confirm.

It is one Python script with no third-party packages. It was written for an Intel Mac on macOS 15.

## Why this exists

I first tried [Komi Store](https://github.com/komi-store/komi-store), a friendly-looking project for getting apps from GitHub releases. It was a bit too fiddly for my needs, so I wrote this small command-line tool instead. If you would like a graphical app store, do give it a look.

## One file to keep track

A single Markdown file, `github-apps-manifest.md`, holds what you have installed, what you are considering, and what you used in the past, with notes on why you gave it up. It is plain text, so you can read and edit it in any editor.

## Requirements

- macOS, with `/usr/bin/python3` (comes with the Command Line Tools: `xcode-select --install`)
- [GitHub CLI](https://cli.github.com), logged in (`gh auth login`)

## Quick start

```sh
git clone https://github.com/ramnathk/ghappsmanager.git
cd ghappsmanager
```

Edit `github-apps-manifest.md` to list your own apps under `## Installed` (it ships with the author's list), then:

```sh
./ghappsmanager.py status   # show what would change
./ghappsmanager.py apply    # install and update, asking first
```

## Install

```sh
./build.sh
```

This runs the tests, then copies the script to `~/.local/bin/ghappsmanager`. Your manifest goes to `~/.config/ghappsmanager/`, where `state.json` and `logs/` also live. Finder hides that folder; open it with `open ~/.config/ghappsmanager`. From then on, edit the manifest there: running `build.sh` again updates the script and leaves your manifest alone. The folder is under your own home folder, and `ghappsmanager --help` prints the full path.

```sh
ghappsmanager status   # needs ~/.local/bin on your PATH
```

## Commands

| Command | What it does |
|---|---|
| `status` | Shows each app's state. Installs nothing, but records apps that updated themselves. |
| `apply [name]` | Shows the plan, asks, then applies it. |
| `doctor` | Lists problems and changes nothing. |

With no command it prints the help. `--help` also works after any command. `add owner/repo` (or the repo's GitHub address) writes the line for you and installs the app; if the install does not succeed, the line is taken out again. To remove an app or set options, edit the manifest.

`--dir <folder>` (before the command) uses a manifest kept in another folder.

## Examples

```sh
ghappsmanager status                   # see what would change
ghappsmanager apply                    # install and update, asking first
ghappsmanager apply Thaw               # only one app, by repo name
ghappsmanager apply thaw-app/Thaw      # only one app, by owner/repo
ghappsmanager add rxhanson/Rectangle   # add an app and install it
ghappsmanager add https://github.com/engeldlgado/toshllm
ghappsmanager doctor                   # list problems, change nothing
ghappsmanager --dir ~/myapps status    # use a manifest in another folder
```

Manifest lines, under `## Installed`:

```markdown
- owner/repo @ latest
- owner/repo @ 2.x
- owner/repo @ latest | pre
- owner/repo @ latest | app=Name.app
- owner/repo @ latest | asset=*.dmg
- owner/repo @ latest | tag=desktop-v*
- owner/repo @ latest | dir=/Applications
```

## Manifest

```markdown
## Installed
- rxhanson/Rectangle @ latest
- thaw-app/Thaw @ 2.x | pre | app=Thaw.app

## Archived
- owner/repo @ 1.4 — why it was dropped

## Considering
- owner/repo — why it looks interesting
```

Only `Installed` is acted on. The version is `latest`, `2.x`, `2.1.x` or an exact tag.

| Option | Meaning |
|---|---|
| `pre` | Allow prereleases. |
| `app=Name.app` | Which app, when a repo releases several. Required for `.pkg` downloads. |
| `asset=*.dmg` | Which download to use. |
| `tag=desktop-v*` | Which tags belong to this app. |
| `dir=~/Applications` | Where to install. Default: `~/Applications`. |

## Safety

- Asks before installing or updating. The old app goes to the Trash, and is restored if the update fails.
- Checks GitHub's checksum (when published), the code signature, and that the signer and bundle ID have not changed.
- Checks the macOS version and CPU architecture before replacing an app.
- Asks before installing unsigned or ad-hoc signed apps.
- Leaves App Store copies alone.

These checks do not prove an app is trustworthy. Only list repos you trust.

## Files

`state.json` (what is installed) and `logs/apps.log` are created next to the manifest and are not committed.

## Not included

Scanning for already installed apps, uninstalling, scheduling, private repos and building from source. See [REQUIREMENTS.md](REQUIREMENTS.md).

## Tests

```sh
python3 test_ghappsmanager.py
```
