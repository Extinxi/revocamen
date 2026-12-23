# Milestones

Each one is done when its check passes on Windows, not when the code is written.

1. **Vault and scan (done).** Copy, list and read back a folder. *Check:* 10,000 files, empty files, long paths, non-English names, read-only and locked files, and a junction to another folder all behave as designed; every hash matches.
2. **Restore (done).** Plan, conflicts, undo of an undo. *Check:* every kind of change is reversed exactly, a restore interrupted halfway loses nothing, and paths outside the folder are refused.
3. **Tasks (done).** Claude Code hooks and pasted requests. *Check:* a file changed only by a command, one changed by a subagent and one outside the project are all linked to the right task.
4. **Checker (built).** Rules, local model, test set. *Check:* on hidden cases, it beats the path-words rule on both finding unrequested changes and false alarms.
5. **App window (built).** Timeline, task page, compare, restore, settings. *Check:* someone who hasn't seen it can undo a task without help.
6. **Package (built).** Installer, guide, logo. *Check:* installs, runs and uninstalls on a clean Windows account, and uninstalling asks before removing the vault.
7. **Accident test (built).** About 20 staged accidents on throwaway files, with rival tools run the same way. *Check:* one command reproduces the published scores.

Still to do by hand: someone who hasn't seen the app undoes a task without help (5), a person clicks through the installer (6), and other tools' own undo runs on the accidents (7).

Going public needs the owner's yes, a trademark check on the name and a chosen license.
