<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/raven-dark.svg">
    <img src="docs/assets/raven.svg" alt="Revocamen raven, looking back over its tail" width="140">
  </picture>
</p>

<h1 align="center">REVOCAMEN</h1>
<p align="center"><b>Call your files back.</b><br>
Checks whether an AI did what you asked, and puts your files back when it didn't.</p>

<p align="center">
  <a href="https://github.com/Extinxi/revocamen/actions/workflows/tests.yml"><img src="https://github.com/Extinxi/revocamen/actions/workflows/tests.yml/badge.svg?branch=main" alt="Tests"></a>
  <a href="https://github.com/Extinxi/revocamen/actions/workflows/package.yml"><img src="https://github.com/Extinxi/revocamen/actions/workflows/package.yml/badge.svg?branch=main" alt="Installer"></a>
</p>

<p align="center">
  <a href="https://github.com/Extinxi/revocamen/releases/latest"><b>Download for Windows</b></a> ·
  <a href="docs/GUIDE.md">Guide</a> ·
  <a href="docs/DESIGN.md">How it's built</a>
</p>

---

> **Version 1.3.** Tried with the real Claude Code on one Windows 11 PC, with test files. Keep a separate backup of anything you can't lose. [What it can't do](#what-it-cant-do) is below.

![A task in Revocamen: the request was to change the opening hours, and three other changes are marked as not asked for](docs/assets/task.png)

## What it is

Revocamen is a Windows app that runs beside [Claude Code](https://code.claude.com/docs). It keeps copies of the folders you protect. After each task it shows what changed, points out what you didn't ask for, and lets you undo it with one click.

A model on your own PC does the checking, so your files stay with you. It works by itself in the background and tells you when something wasn't asked for.

You connect it once. From then on every request to Claude Code is recorded by itself.

## Install

1. Download `Revocamen-…-setup.exe` from the [latest release](https://github.com/Extinxi/revocamen/releases/latest) and run it. It needs Windows 10 or 11, but no administrator.
2. Windows may warn about an unknown publisher, because the installer isn't signed. The release page has its SHA-256, so you can check that you got the right file.
3. Choose the folders to protect, and connect Claude Code.
4. For the checking, install [Ollama](https://ollama.com) and run `ollama pull qwen3.5:4b`, a download of about 3 GB. Without it you still see every change and can undo it.

The [guide](docs/GUIDE.md) explains the rest, also how to remove it.

## The problems it solves

| Problem | What Revocamen does |
| --- | --- |
| The AI says "done", and you can't tell what else it touched. | Compares every change with your request and marks it as asked for, needed, not asked for or unsure. What programs write by themselves is set aside. |
| An AI tool's own undo often misses files that a command changed or deleted. | Watches the folders themselves, so it doesn't matter how a file was changed. |
| Many of the worst accidents happen outside the project folder. | You choose which folders to protect, including personal ones. |
| Undo can overwrite your own newer work. | Warns you first, and saves the current state so that every undo can be undone. |

## How it works

```mermaid
flowchart LR
    U([You]) -->|request| AI[Claude Code]
    AI -->|changes files| F[(Protected folders)]
    AI -.->|request text| S[Task]
    F --> V[(Vault<br/>safe copies)]
    V --> C[List of changes]
    S --> K{Checker<br/>rules + local model}
    C --> K
    K -->|plain summary| W[App window]
    W -->|you click undo| R[Restore]
    V --> R --> F
```

1. The app copies the folders you protect, then copies only what changes.
2. When a task ends, it lists every file that was created, edited, deleted or moved.
3. The checker labels each change. The model can only label; it can't touch files.
4. You decide what to put back.

![The list of tasks: each one says whether something needs a look](docs/assets/tasks.png)

| See what changed | Undo it, and undo the undo |
| --- | --- |
| ![The old and new lines of a file that nobody asked to change](docs/assets/compare.png) | ![The page after an undo, with a button to take it back](docs/assets/undone.png) |

The pictures show the real app with an invented bakery website.

## How well it works

| Test | Result |
| --- | --- |
| 40 invented tasks with 44 changes that nobody asked for | It flagged 41 and was unsure about 3. None passed as fine. It also flagged 2 changes that were needed. |
| 10 invented tasks with real files, 8 such changes | It flagged 6 and was unsure about 2. No false flags. |
| 20 staged AI accidents, undone | 19 put right completely. In the last one a file had become a folder. Revocamen left it alone and said so. |
| Time for one check | About 24 seconds, at most 33, on a PC with a graphics card |
| Delay at each end of a Claude Code request | About 0.2 seconds with small folders. About 1 with five folders and 7,800 files |

The first two sets were also used to improve the checker, so expect somewhat worse on your own tasks. On 20 tasks kept aside, an earlier and slower version flagged 23 of 25, was unsure about 2, and flagged 4 changes that were fine. The [build log](docs/BUILD_LOG.md) has all the numbers.

## What it can't do

- Work with other AI tools. It only records requests to Claude Code.
- Bring back online databases, cloud services, sent messages or folders you didn't protect.
- Protect its copies from other programs. Anything that runs as your Windows user could delete them. The [security notes](SECURITY.md) explain this.
- Always tell your own changes from the AI's, if you work in the same folder at the same time.
- Always be right. The local model makes mistakes, so look at the list yourself too.

Not tested: Windows 10, OneDrive while it syncs, files that are only online, network folders, a full disk, and other local models.

## Find your way around

| Start here | To learn |
| --- | --- |
| [Guide](docs/GUIDE.md) | How to install and use the app, and what to do when something goes wrong |
| [Design](docs/DESIGN.md) | How the parts fit together, and why they are built this way |
| [Milestones](docs/MILESTONES.md) | The steps it was built in, how each was tested, and what nobody has tried |
| [Build log](docs/BUILD_LOG.md) | How the project was made, decision by decision |
| [Security](SECURITY.md) | What is saved, who can read it, and how to report a problem |
| [Contributing](CONTRIBUTING.md) | How to run it, test it and change it |
| `src/revocamen/` | The code, one job per module |
| `tests/` | Tests that also show how each module is used |
| `evals/` | Test cases that score the checker |
| `accidents/` | Staged AI accidents that score the whole app |

## Run the tests

Needs Python 3.13 or newer.

```bash
python -m pip install pytest
python -m pytest
```

## Build the installer

Needs [Inno Setup 6](https://jrsoftware.org/isinfo.php).

```bash
python -m pip install . pyinstaller
python -m PyInstaller --noconfirm packaging/revocamen.spec
iscc packaging/revocamen.iss
```

`dist/Revocamen/Revocamen.exe --self-test report.txt` tries every part on files of its own.

## The name

*Revocamen* is Latin for "a calling back". In Ovid's *Metamorphoses* a crow warns a raven to turn back, and the raven flies on into trouble.

## License

Revocamen is source-available, not open source. You can read all the code, use the app for free and change it for yourself. You may **not** upload or repackage it elsewhere, sell it, or present it as your own work. Forking on GitHub is allowed. It comes without any warranty. The full terms are in [LICENSE.md](LICENSE.md).

[Credits](CREDITS.md) lists the ideas and libraries behind it.
