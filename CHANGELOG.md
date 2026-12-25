# Changelog

## 1.3.0

Far fewer false alarms in ordinary project work.

- A new label, **Set aside**, for changes that say nothing about whether the AI did what you asked: files that programs write by themselves, such as caches, installed packages and Git's records, and files where only line breaks or spaces changed. They are still listed and can be undone.
- Work by another Claude task that ran at the same time is set aside too, and so is what you or another program changed while Claude only read. Revocamen finds this in Claude Code's own logs on your PC.
- A short request such as "yes, do it" is now judged together with what was said just before it.
- What you write while Claude is still working is now part of the request.
- In long automatic messages, the checker reads the assignment first, instead of losing it in the middle. It also reads more of a long request.
- A downloaded project counts as one change to judge, not as hundreds.
- After the update, earlier answers are dropped, and up to 20 tasks from the last week are checked again.

## 1.2.0

- Claude Code waits less for Revocamen when your protected folders hold many files. Nothing is checked less: every file's date, size and access rules are still read each time.
- Tasks that ended while Revocamen was closed or being updated are now checked at the next start, newest first: up to 20 from the last week. You get one notification for all of them. This follows the choice "Check new tasks by itself".
- Code that nothing used is gone, and so are the old work instructions.

## 1.1.0

- "Paste a request" is gone. Revocamen works with Claude Code only, and records every request by itself.
- Requests pasted in an earlier version are still listed, and can be checked and undone. One that was never ended is closed when the app starts.
- The settings for Claude Code and the local model are in one part, called Claude Code and model.

## 1.0.1

The first public version. Saving, checking and undoing work as in 1.0.0.

- A license: free to use and change for yourself, not to be sold or uploaded elsewhere. The licenses of all included libraries are in the installed folder.
- The icon is only the raven, without a white box. By the clock and on the window it is white on dark and black on light, and follows Windows by itself.
- Code of conduct, and templates for issues and pull requests.
- A new look, with cards, rounder edges and icons. Tasks are grouped by day, and can be narrowed down to those with something to look at.
- Settings has five parts: General, Folders, AI tools, Saved copies and About.
- New choices: light or dark, and whether to show notifications.
- A whole group of changes can be ticked at once.
- Folders inside a protected one are no longer offered, because they are saved already.

## 1.0.0

New since the first version:

- New tasks are checked by themselves while the app runs, one at a time.
- Closing the window keeps Revocamen running by the clock. A notification says when a change wasn't asked for, or when a deletion is unsure.
- Start with Windows, if you turn it on.
- The list of tasks updates by itself. The Refresh button is gone.
- Undo also removes the empty folders that a task made.
- Requests that changed nothing are left out of the list, and their text is deleted.
- Messages that look automatic are marked.
- Settings shows the version and opens the guide.

## 0.1.0

- Vault and scan: safe copies of a folder, and a list of what was saved and what was left out.
- Restore: compare two snapshots, put chosen files back, undo a restore, and bring back a deleted folder.
- Tasks: link changes to requests in Claude Code or a pasted request.
- Checker: describes each change and labels it with rules and a local model, with 60 test cases.
- App window: tasks, compare, undo, settings and clean-up of old copies.
- Installer, self-test, guide and logo.
