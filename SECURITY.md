# Security

Revocamen stores copies of your files, so its vault is as private as the files themselves.

- **The vault can contain secrets**, such as passwords in `.env` files. It stays on your PC, and contents are never written to logs.
- **The vault is not tamper-proof.** Any program running as your Windows user can delete it. Keep a separate backup of anything you can't lose.
- **The checker's model has no tools.** File contents may try to give it instructions, so its answer can only set a label. It can't delete or restore anything.
- **The app's local server** accepts connections from this PC only and requires a random token.

These points describe the design. The [milestones](docs/MILESTONES.md) show which parts exist.

## Reporting a problem

Email **extinxi@proton.me** with the details, and leave out private file contents. Please don't open a public issue for a security problem first.
