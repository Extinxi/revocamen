# Milestones

Each one is done when its check passes on Windows, not when the code is written.

1. **Vault and scan (built, in review).** Copy, list and read back a folder. *Check:* 10,000 files, empty files, long paths, non-English names, read-only and locked files, and a junction to another folder all behave as designed; every hash matches.
2. **Restore (built, in review).** Plan, conflicts, undo of an undo. *Check:* every kind of change is reversed exactly, a restore interrupted halfway loses nothing, and paths outside the folder are refused.
3. **Tasks.** Claude Code hooks and pasted requests. *Check:* a file changed only by a command, one changed by a subagent and one outside the project are all linked to the right task.
4. **Checker.** Rules, local model, test set. *Check:* on hidden cases, it beats the path-words rule on both finding unrequested changes and false alarms.
5. **App window.** Timeline, task page, compare, restore, settings. *Check:* someone who hasn't seen it can undo a task without help.
6. **Package.** Installer, guide, logo. *Check:* installs, runs and uninstalls on a clean Windows account, and uninstalling asks before removing the vault.
7. **Accident test.** About 20 staged accidents on throwaway files, with rival tools run the same way. *Check:* one command reproduces the published scores.

Going public needs the owner's yes, a trademark check on the name and a chosen license.
