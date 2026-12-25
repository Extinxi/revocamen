# Milestones

The project is complete. These are the steps it was built in. Each one counted as done when its check passed on Windows, not when the code was written. Parts of a check that nobody has made say "not tried".

1. **Vault and scan (done).** Copy, list and read back a folder. *Check:* 10,000 files, empty files, long paths, non-English names, read-only and locked files, and a junction to another folder all behave as designed; every hash matches.
2. **Restore (done).** Plan, conflicts, undo of an undo. *Check:* every kind of change is reversed exactly, a restore interrupted halfway loses nothing, and paths outside the folder are refused.
3. **Tasks (done).** Claude Code hooks. Pasted requests were part of it too, until 1.1 removed them. *Check:* a file changed only by a command, one changed by a subagent and one outside the project are all linked to the right task.
4. **Checker (done).** Rules, local model, test set. *Check:* on hidden cases, it beats the path-words rule on both finding unrequested changes and false alarms.
5. **App window (built).** Timeline, task page, compare, restore, settings. *Check:* someone who hasn't seen it can undo a task without help. Not tried with a new person; the whole way was tried in the real window.
6. **Package (done).** Installer, guide, logo. *Check:* installs, runs and uninstalls on a clean Windows account, and uninstalling asks before removing the vault. Passed on GitHub's clean Windows. Not tried: a person clicking through the installer.
7. **Accident test (done for Revocamen).** About 20 staged accidents on throwaway files, with rival tools run the same way. *Check:* one command reproduces the published scores. Passed for Revocamen. Not tried: other tools' own undo.
8. **Version 1.0 (done).** Checks by itself, runs in the background, tells about unasked changes, starts with Windows if chosen. *Check:* on a real PC with the real Claude Code: a fresh install, first start to undo in the window, an update over the old version, and an uninstall that leaves Claude Code's settings as they were.

9. **Version 1.2 (done).** A shorter wait in Claude Code, and catching up on tasks that ended while the app was closed. *Check:* access rules read the fast way are the same as before for every file in real folders, and a missed task is checked at the next start.

10. **Version 1.3.** Fewer false alarms in ordinary project work. *Check:* the tasks of a real PC, checked again, show far fewer red marks, and the staged accidents and test cases score no worse.

## Ideas, not planned

- **Other AI tools, without extra steps.** Codex would come first: it has `UserPromptSubmit` and `Stop` hooks like Claude Code, in `%USERPROFILE%\.codex\hooks.json`, and supports Windows. The person must approve the hook once inside Codex. Gemini CLI has hooks too. Cursor and VS Code change how they read other tools' hooks. A tool is only added when it works by itself and has been tried with the real program.
- **OneDrive syncing and online-only files**, tested on a PC that uses them.
