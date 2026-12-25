# Security

Revocamen stores copies of your files, so its vault is as private as the files themselves.

- **The vault can contain secrets**, such as passwords in `.env` files. It stays on your PC, and contents are never written to logs.
- **The vault is not tamper-proof.** Any program running as your Windows user can delete it. Keep a separate backup of anything you can't lose.
- **The checker's model has no tools.** File contents may try to give it instructions, so its answer can only set a label, and marks that would let a text speak as somebody else are broken up. It can't delete or restore anything.
- **The app opens no port.** Its window is a local page that may load nothing from the internet. The page can only name things by an id, never by a path.
- **The checker talks only to Ollama on this PC.** File contents go nowhere else.
- **The hook runs at every Claude Code request**, as your Windows user. It writes to the vault and to a small log without file names or request texts.
- **Your requests are saved with the tasks**, because the checker needs them. Every Claude Code session on this PC is included, also outside your protected folders. If a request changed nothing, its text is deleted after an hour, or at the next request in that session. The hook does this when it runs, and so does the app. If something couldn't be saved or seen, the request stays, so that you can find the task.
- **It reads Claude Code's logs** of the sessions that a task ran in or beside, to tell who changed a file and what a short request points back to. It never changes them and keeps nothing from them but the answer. The local model sees the end of the message before a short request.
- **Notifications name nothing.** They say how many changes weren't asked for, without a file name or your request.
- **Starting with Windows is off** until you turn it on. It is one value for your user only, and uninstalling removes it.

These points describe the design. The [milestones](docs/MILESTONES.md) show which parts exist.

## Reporting a problem

Email **extinxi@proton.me** with the details, and leave out private file contents. Please don't open a public issue for a security problem first.
