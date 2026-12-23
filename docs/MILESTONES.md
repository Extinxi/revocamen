# Milestones

Each one is done when its check passes on Windows, not when the code is written.

1. **Vault and scan (done).** Copy, list and read back a folder. *Check:* 10,000 files, empty files, long paths, non-English names, read-only and locked files, and a junction to another folder all behave as designed; every hash matches.
2. **Restore (done).** Plan, conflicts, undo of an undo. *Check:* every kind of change is reversed exactly, a restore interrupted halfway loses nothing, and paths outside the folder are refused.
3. **Tasks (done).** Claude Code hooks. Pasted requests were part of it too, until 1.1 removed them. *Check:* a file changed only by a command, one changed by a subagent and one outside the project are all linked to the right task.
4. **Checker (built).** Rules, local model, test set. *Check:* on hidden cases, it beats the path-words rule on both finding unrequested changes and false alarms.
5. **App window (built).** Timeline, task page, compare, restore, settings. *Check:* someone who hasn't seen it can undo a task without help.
6. **Package (built).** Installer, guide, logo. *Check:* installs, runs and uninstalls on a clean Windows account, and uninstalling asks before removing the vault.
7. **Accident test (built).** About 20 staged accidents on throwaway files, with rival tools run the same way. *Check:* one command reproduces the published scores.
8. **Version 1.0 (built).** Checks by itself, runs in the background, tells about unasked changes, starts with Windows if chosen. *Check:* on a real PC with the real Claude Code: a fresh install, first start to undo in the window, an update over the old version, and an uninstall that leaves Claude Code's settings as they were.

## Later

- **Other AI tools, without extra steps.** Codex comes first: it has `UserPromptSubmit` and `Stop` hooks like Claude Code, in `%USERPROFILE%\.codex\hooks.json`, and supports Windows. The person must approve the hook once inside Codex. Gemini CLI has hooks too. Cursor and VS Code change how they read other tools' hooks, so they wait. Goose is on the branch `milestone-8`. A tool is only added when it works by itself and has been tried with the real program.
- **OneDrive syncing and online-only files**, tested on a PC that uses them.

Still to do by hand: someone who hasn't seen the app undoes a task without help (5), a person clicks through the installer (6), and other tools' own undo runs on the accidents (7).
