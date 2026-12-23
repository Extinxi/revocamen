# Security

Revocamen stores copies of your files, so its vault is as private as the files themselves.

- **The vault can contain secrets**, such as passwords in `.env` files. It stays on your PC, and contents are never written to logs.
- **The vault is not tamper-proof.** Any program running as your Windows user can delete it. Keep a separate backup of anything you can't lose.
- **The checker's model has no tools.** File contents may try to give it instructions, so its answer can only set a label. It can't delete or restore anything.
- **The app opens no port.** Its window is a local page that may load nothing from the internet. The page can only name things by an id, never by a path.
- **The checker talks only to Ollama on this PC.** File contents go nowhere else.
- **The hook runs at every Claude Code request**, as your Windows user. It writes to the vault and to a small log without file names or request texts.

These points describe the design. The [milestones](docs/MILESTONES.md) show which parts exist.

## Reporting a problem

Email **extinxi@proton.me** with the details, and leave out private file contents. Please don't open a public issue for a security problem first.
