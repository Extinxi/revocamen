# Build log

What was done, why, and what was learned. Newest first.

## 2026-12-23: Milestone 2, restore

- `changes` compares two snapshots and `restore` puts chosen files back. Every restore saves the current state first, so it can be undone in the same way.
- An independent review of milestone 1 found five holes in the vault, after both the author and the lead had approved it. The lead reproduced all five:
  - A vault path ending in a space or dot changed who could open the folder next to it.
  - Folders inside the vault could stay open to other users.
  - Any `vault.db` file or `objects` folder was taken for a vault, and its access was changed.
  - Putting back a private file made it readable for everyone who could open its folder.
  - Two files with the same size and date that swapped names were not noticed. Snapshots now store file IDs.
- All five are closed, each with its own test.
- A protected folder that was deleted completely can be brought back.
- 1,363 rounds of random files, changes, later edits, restores and undos lost no content, and every undo was exact.
- A second independent review, this time of restore, found six problems. The lead reproduced four. One needs a case-sensitive folder, and one doesn't happen on this PC. Fixed, each with its own test:
  - An undo and a redo at the same moment could together remove a file. Only one restore or snapshot of a folder now runs at a time.
  - Undoing a move or a swap could open a private file to others. Snapshots now store each file's own access rules.
  - Files that could not be saved before the task were removed if the task had moved them. Nothing is now removed without a yes in that case.
  - A yes to overwrite also covered versions the user had never seen.
  - `bring_back` said nothing about files it could not put back.
- While checking those fixes, the lead found two more: a file that its owner had made private, before or after the task, could be opened again by an undo. Access rules are now read at every snapshot, and rules changed after the task stay.
- 21 more safety checks were weakened one at a time. The tests missed one, a file that appears after the last check, so it got a test. Nine more were weakened after the second review, and the tests caught all nine.
- Not tested: a disk that is really full, a power cut, real OneDrive folders, network folders and a second real Windows user.
- Known limits: a tiny gap remains between the last check of a file and its replacement. Folder names keep a new letter case. A replaced file loses its hidden flag and alternate data streams. A change to access rules alone is not shown as a change. A folder that is brought back gets its parent's rules, while its files get their own.

## 2026-12-23: Milestone 1, vault and scan

- A second Claude account wrote the code. The lead reviewed every line, ran it on Windows and sent it back once.
- Tests on the target PC: 55 passed. Two symlink tests need a right this account doesn't have, and one test is only for other systems.
- GitHub's Windows machine also passed both symlink tests. Only a 60-second limit on the 10,000-file test failed there (78 s), so the limit is now just a guard against hanging.
- To check the tests themselves, 22 safety checks were weakened one at a time in a copy. A test failed every time.
- Measured on 10,000 files of 2 KB: 18 s for the first snapshot, 0.24 s for the next. Most of the first is reading each file and flushing its copy to disk.
- The review found that `C:\ProgramData` lets every user of the PC read new files. The vault now limits its folder to the current user and SYSTEM, and doesn't open if that fails.
- It also found that choosing a folder with files in it would have changed who can open them. The vault now accepts only a new or empty folder, or an existing vault.
- Known limits: empty folders, read-only flags and alternate data streams aren't saved. An edit that keeps the size and sets the old date back is missed. A real OneDrive cloud-only file hasn't been tried.

## 2026-12-23: Plan

- Started as an undo app for AI agents. Research found more than 20 undo tools, including a close Windows rival (FileSquirrelAI), so the owner chose a new focus: check whether the AI did what was asked, with undo included.
- Collected 88 reported accidents. Treat that as an upper limit, since some reports may repeat.
- Tested copies against hard links on Windows. Copies restored 10,000 of 10,000 files, hard links 9,999, so the vault uses copies.
- Chose the name Revocamen after checking package registries, GitHub and domain records. Trademarks are not checked.
- The owner confirmed the name and chose the logo: one solid raven whose body curves like an undo arrow, black on light and white on dark. Versions made of dots and lines were tried and dropped, because they were harder to recognise and blurred at icon size.
