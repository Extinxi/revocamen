# Build log

What was done, why, and what was learned. Newest first.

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
