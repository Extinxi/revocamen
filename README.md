<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/raven-dark.svg">
    <img src="docs/assets/raven.svg" alt="Revocamen raven, looking back over its tail" width="140">
  </picture>
</p>

<h1 align="center">REVOCAMEN</h1>
<p align="center"><b>Call your files back.</b><br>
Checks whether an AI did what you asked, and puts your files back when it didn't.</p>

---

> **Status: first complete version.** It has only been tried on test files, so don't rely on it for real ones yet. The [milestones](docs/MILESTONES.md) show what works.

## What it is

Revocamen is a Windows app that runs beside any AI tool that can change your files. It keeps copies of the folders you protect. After each AI task it shows what changed, points out what you didn't ask for, and lets you undo it with one click.

A model on your own PC does the checking, so your files stay with you.

## The problems it solves

| Problem | What Revocamen does |
| --- | --- |
| The AI says "done", and you can't tell what else it touched. | Compares every change with your request and marks it as asked for, needed, not asked for or unsure. |
| An AI tool's own undo often misses files that a command changed or deleted. | Watches the folders themselves, so it doesn't matter how a file was changed. |
| Many of the worst accidents happen outside the project folder. | You choose which folders to protect, including personal ones. |
| Undo can overwrite your own newer work. | Warns you first, and saves the current state so that every undo can be undone. |

## How it works

```mermaid
flowchart LR
    U([You]) -->|request| AI[Any AI tool]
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
2. When an AI task ends, it lists every file that was created, edited, deleted or moved.
3. The checker labels each change. The model can only label; it can't touch files.
4. You decide what to put back.

## What it can't do

It can't bring back online databases, cloud services, sent messages or folders you didn't protect. A program running as your Windows user could also delete the saved copies. The [security notes](SECURITY.md) explain this.

## Find your way around

| Start here | To learn |
| --- | --- |
| [Guide](docs/GUIDE.md) | How to install and use the app, and what to do when something goes wrong |
| [Design](docs/DESIGN.md) | How the parts fit together, and why they are built this way |
| [Milestones](docs/MILESTONES.md) | What works, what's next and how each step is tested |
| [Build log](docs/BUILD_LOG.md) | How the project was made, decision by decision |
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
