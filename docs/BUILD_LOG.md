# Build log

What was done, why, and what was learned. Newest first.

## 2026-12-25: Too many red marks in ordinary work

- The owner saw red marks all over ordinary project work and asked whether it was a fault. It was: most of them were on files that no request ever mentions, on work by another Claude task at the same time, or came from a request that was too short or too long for the checker to see what it was about.
- Tried on 95 real tasks, on copies, before the release. That found faults that the tests had missed:
  - A name such as `index.html` or `README.md` in another session's log was enough to put a file down to that session. Hundreds of files that a task had made itself were hidden as "probably another task". A name now counts only together with the folders above it, and a task that ran a command on a whole folder may have changed anything in it.
  - A file that was deleted while Claude only read was set aside, though the code's own description promised otherwise.
  - A user's folder called `cache` was taken for a program's, and so was an edit that makes Git start a program.
  - Lines in a log can be out of order by some minutes. The search stopped after one, and could miss the start.
- A log that is locked or whose start can't be found counts as not known, and then nothing is put down to somebody else.
- Reading the logs took at most 0.5 seconds for a task, also with a log of 89 MB and with 21 other tasks at the same time.
- A message that the user sends while Claude is working is reported by no hook, so what it asked for was flagged. It happened in 16 of the 95 tasks. The log has such messages, and they are now part of the request.
- In a long list, the model sometimes explained the change beside the right one. The reason now comes from the question about that change alone, when the labels are the same.
- A very large task took up to 20 minutes. Above 60 questions, new files are now taken together in larger groups.
- Not solved: files that come with a `git pull` that was asked for can be flagged. Setting them aside would also hide what a script changed in the same task. Work by a session that runs somewhere else leaves no log on this PC, so it can't be told apart either.

## 2026-12-23: A shorter wait, and missed tasks

- Measured first, on five real folders with 7,800 files, in medians of five runs: about 1.4 seconds went to the folders at each end of a request, and 0.95 of those to reading access rules. Starting the program took 0.13.
- The first idea was to read the rules as bytes and turn each different value into text once. It looked safe: 7,500 files had only three values, and each gave one text. A comparison on all real files showed that it was wrong. For most files Windows also looks at the folder above to tell which rules were inherited, so the same bytes give different texts in different folders. A restore could then have set the wrong rules.
- What is used instead: every file's bytes are still read each time, and one text is shared only by files in the same folder with the same bytes, within one snapshot. All 7,777 files and 1,707 folders gave the same text as before, and the step went from 0.95 to 0.3 seconds.
- Measured by the real Claude Code, which logs how long each hook takes, in medians of five requests: the wait went from 1.96 to 1.01 seconds at the start, and from 1.91 to 0.99 at the end.
- Tasks that ended while the app was closed used to stay "Not checked" until somebody pressed the button. The app now catches up on them at the next start. The limits, and why they are there, are in [Design](DESIGN.md). Tried with the installed app: it was closed, two real requests each got a change nobody asked for, and after the next start both were checked and flagged within 50 seconds.
- The project is complete, so the old instructions for a builder are gone from the repository. They are still in the history.

## 2026-12-23: No more pasted requests

- The owner asked what "Paste a request" was for, and found it too many steps for an app that should work in the background. Either it had to work by itself or go. It went: a person had to paste, start, wait, come back and say when the work was done, for every request.
- That leaves Claude Code as the only tool, and the texts say so now. Making other tools report by themselves takes a connection for each of them, tested with the real tool. Codex is the first candidate, because its [hooks](https://learn.chatgpt.com/docs/hooks) (read 2026-12-23) are like Claude Code's.
- Tasks that were pasted earlier stay as they are. An open one would have waited for ever, so it is closed at the next start in the way that already existed for tasks whose end wasn't seen. That copies nothing, and its changes run up to the next copy.

## 2026-12-23: A new look before going public

- The owner asked for a review of the whole window before the release: looks, grouping, texts and settings.
- Kept: black and white, and one colour each for "not asked for" and "unsure". New: cards with rounded edges, tasks by day, filters with counts instead of a separate overview, and settings in five parts. Explanations that only matter once are folded away or moved to the guide.
- Added only what people would look for: light or dark, notifications on or off, and a link to the project page. The page is opened in the browser, so the app itself still loads nothing from the internet.
- The icon lost its white tile. A pinned program has one icon for light and dark taskbars, so the white raven has a thin dark edge: it can't be seen on a dark taskbar, and gives the raven its shape on a light one. The icons of the window and by the clock can change, so they are plain white or plain black, and follow Windows' theme.
- Pressing every button in the real window found two faults: short messages covered the Next button, so they are at the top now, and in a large window the title of a task stood too far to the left.

## 2026-12-23: Going public

- License: the owner wants people to use it for free, but not to sell it, repackage it or upload it as their own. MIT and other open source licenses allow all of that, so Revocamen has a license of its own, like VESTIGIUM. That makes it source-available, not open source.
- The name was looked up on the web, GitHub, PyPI and npm. Nothing else is called Revocamen. That isn't a full trademark search.
- The whole history was searched for private paths, names, keys and real files. Only invented keys in tests turned up.
- The installer holds other people's libraries, and most of their licenses ask for the text to go along. Version 1.0.0 lacked it. The build now collects the texts, and stops if one is missing. Looking through the installed folder showed two more gaps: the libraries inside Python, such as OpenSSL, had no texts, and a piece of setuptools came along for no reason.

## 2026-12-23: Version 1.0

- **First, a real test.** Version 0.1.0 was installed on the target PC and connected to the real Claude Code. Six requests in two test folders were recorded. All 19 labels were right, 14 of them "not asked for". Undo, and the undo of that, gave every file back byte for byte. The hook added 0.20 to 0.25 s at each end of a request. Claude Code in other folders worked as before.
- The test also showed what was wrong: checks took 20 to 133 s, undo left empty folders behind, and requests that had nothing to do with a protected folder filled the list.
- **Faster checks.** Nearly all the time was the model thinking, up to 9,000 tokens, mostly saying the same thing again. It now has to answer after 1,500 tokens, from what it has thought so far. The first plan was to mark every change as unsure at the limit. On 27 recorded cases that made 82 of 118 changes unsure, so it was dropped. All questions also use one size of context now, because Ollama loaded the model again for each change of size.

| 40 open cases | Flagged | Unsure | Missed | False flags | Time for each |
| --- | --- | --- | --- | --- | --- |
| Before | 41 of 44 | 3 | 0 | 2 | about 50 s |
| With the limit | 41 of 44 | 3 | 0 | 2 | 24 s, at most 33 s |

- The 10 open cases with real files also kept their score: 6 of 8 flagged, 2 unsure, none missed, no false flags, 22 s. The closed cases were not run again, because they had been opened before. A new closed set is needed to say how the faster version does on tasks it has never seen.

- **New tasks are checked by themselves**, the app stays by the clock when its window is closed, and a notification tells when something wasn't asked for.
- **Undo removes the empty folders that a task made**, and nothing else: only with a creation date within the task, not listed before it, not a link, and empty. A review found five holes, among them a folder of the person's that the task had deleted and made again. All are closed.
- **Requests that changed nothing are left out**, and their text is deleted after an hour. The first version deleted it after ten minutes and could hide a task that was still running. A second review found that.
- Claude Code gives no sign that says whether a person typed a request, so messages that look automatic are only marked.
- The Refresh button is gone, because the list updates by itself. Goose waits for a later version.
- A third review found that Ollama reads the model's own speaker marks in any text as real ones. A test confirmed it: twenty marks counted as 32 tokens, and as 113 when broken up. A file could have ended the question and told the model to call everything asked for. The app now breaks the marks up. The same review found that a check without any answer was kept as finished, and that a notification could throw away ticks.
- A notification also comes for a deleted or emptied file that the check is unsure about, because silence is worst there.
- **Tried on the target PC with the installed 1.0.0:** update over 0.1.0, uninstall with Claude Code's settings back byte for byte, first start, five real requests, automatic checks one after the other, a notification and a click on it, and undo in both test folders.
- A trap while testing: a program that is started from inside another packaged app gets a private view of the registry. The uninstall entry was missing in Windows until the installer was run from an ordinary terminal.
- 735 tests passed on the target PC. Five were skipped, because they need other rights or another system.
- A builder wrote the background part, and separate reviews looked for mistakes in it. The lead checked, fixed and tried everything on Windows.
- Not tested: OneDrive while it syncs. The program isn't installed on the target PC, so only a folder inside the old OneDrive folder was tried.

## 2026-12-23: Second review of the code that touches files

- The lead read `restore`, the copying and deleting parts of `vault`, and the choice of what clean-up removes. No way to lose a file was found beyond the limits already listed in the design.
- New test: random mixtures of edits, moves, swaps and deletions, sometimes with the owner's own edit afterwards, then a restore and the undo of that restore. Every file must come back, or the report must name it. About 1,200 mixtures passed on Linux without the second undo, and 60 now run with every test run.
- The first version of that test reported many lost files. The test was wrong: it counted the owner's own edit of a file that the task never touched.
- Off Windows, damaged access rules in the list stopped a whole restore. Now only that file fails. Two tests also assumed Windows, or a user who isn't root.

## 2026-12-23: The local model, tested on 60 cases

- `qwen3.5:4b` judged changes with good, handwritten descriptions. 40 cases were used to choose the method. The method was then fixed, and the other 20 (84 changes, 25 not asked for) were opened once.
- Chosen method: the model judges the whole list, then each change alone, then the list again with thinking. All must agree before a change is marked as not asked for. If the fast and the thinking answers differ, it is marked unsure.
- On the 20 cases: 23 of 25 unasked changes were found and the other 2 were marked unsure. 4 of 27 flags were false. 1 of 7 cases without unasked changes got a false flag. A rule that looks for shared words found 6 of 25, and 17 of its 23 flags were false.
- Time per case: 25 s median, 108 s at most. The fast part takes about 8 s.
- It mostly mistakes necessary follow-up work for extras, such as splitting a slide after making the text bigger.
- So the model sets the labels. Still open: how well it does when the app writes the descriptions.

## 2026-12-23: Milestone 7, staged accidents

- 20 invented accidents, after kinds that people reported, run on throwaway files. Revocamen put everything right in 19. In number 19 a file had become a folder with the same name. Revocamen leaves that alone on purpose, says so, and still has the saved copy.
- git, used as people often use it, put everything right in 4. Most of the others hit ignored files, uncommitted work or folders outside the repository. The [accidents page](../accidents/README.md) says how to read this.
- Not measured: the undo in Claude Code and in other apps.

## 2026-12-23: Milestone 6, package

- PyInstaller makes one folder with two programs, the app and the hook. The folder takes 30 MB, and the hook starts in about 0.1 s.
- Inno Setup makes the installer. It needs no administrator.
- The uninstaller first takes our lines out of Claude Code's settings, or Claude Code would try to start a missing program at every request. It then asks about the saved copies. Without an answer they stay.
- GitHub's clean Windows installs it, installs it again over itself, runs the self-test, connects Claude Code and uninstalls it. The settings file came back byte for byte.
- Not tested: a person clicking through the installer, the question about the saved copies, and Windows 10. The installer isn't signed, so Windows can warn about it.

## 2026-12-23: Milestone 5, app window

- The window is a local page in pywebview. It opens no port and loads nothing from the internet, and it can name things only by id.
- Tried in the real window, from first start to an undo and the undo of that. File contents and names with HTML in them stayed text.
- Clean-up of old copies is the only code that deletes saved copies. It shows what would go, and removes only that.
- Under load, reading a saved copy sometimes failed while another program stored the same content. No copy was lost: Windows locks the file for a moment. Reading now waits up to a second. The problem was there since milestone 1.
- An independent review of clean-up found no way that a copy in use is deleted, but five other problems, and a check of the fixes a sixth. All were reproduced and closed:
  - After a "Bring it back" that stopped halfway, the nearly empty new copies pushed out the last whole one.
  - The same could happen if tasks ran in the half folder afterwards. The copy a folder was brought back from now stays for 30 days.
  - A slow clock made new copies look old. A clock that is wrong from the very first copy, or fast during the clean-up, can't be noticed. The app therefore shows the date of the newest copy that would go, and the two newest of each folder stay in any case.
  - A task that started during a large clean-up could wait so long that it got no copy.
  - Removing everything couldn't be run again after it was stopped, so private copies could stay behind.
  - It could delete files that weren't Revocamen's, in the folder for locks or behind a link.
- If other programs take snapshots without any pause, clean-up gives up after a minute and says so.
- Not tested: a person who hasn't seen it before, and a screen reader.

## 2026-12-23: Milestone 4, checker

- The model labels each change twice, in the whole list and alone. If the answers differ, it thinks again. If they still differ, the change is "unsure". Rules decide what must be looked at first, whatever the model says.
- File contents can hold text meant to fool the model, so requests and contents stand between marks that nobody can guess beforehand. The model can only pick a label.
- Results with `qwen3.5:4b` on the target PC, about 50 s for each case:

| Cases | Unasked changes flagged | Marked unsure | Missed | False flags |
| --- | --- | --- | --- | --- |
| 40 open cases, used for tuning | 41 of 44 | 3 | 0 | 2 |
| 20 held-out cases, measured before the app was written | 23 of 25 | 2 | 0 | 4 |
| 10 cases with real files | 6 of 8 | 2 | 0 | 0 |
| 5 closed cases with real files, run once | 3 of 4 | 0 | 1 | 0 |

- On the staged accidents it flagged 22 of 48 unasked changes, with one false flag. Most of the rest were one accident, where the request was "Free some space" and nearly everything was deleted: it was unsure about all of that. One change was missed.
- Not tested: other models, requests in other languages, and very long requests.

## 2026-12-23: Milestone 3, tasks

- Claude Code starts a small program at both ends of each turn. It writes the event down before it copies anything, so being stopped leaves a task that says what is missing.
- Checked with real Claude Code 2.1.356 and a separate settings file: files changed by an edit, a command and a subagent, and one outside the project, were linked to the right task. The settings file came back byte for byte.
- A project can't slip its own code into the hook. Without Python's `-P` option, a `json.py` in the project would have run.
- A web server that never stops no longer keeps a task open: the next request closes it. A real session showed how to tell a request from a report by background work.
- An unchanged folder reuses its last snapshot. With 5,000 files, the hook takes about 0.3 to 0.6 s.
- Not tested: a real session with Esc, a real API error, and two real sessions at once. The tests send those events themselves.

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
- A third review, only of those fixes, found five more, all reproduced and closed:
  - A file moved here from a place that isn't saved looked like a new one, and was removed. Windows keeps a file's creation date when it is moved, so a new file that is older than the task now needs a yes.
  - If two files swapped names at the wrong moment, a private one could be saved with the other's access rules.
  - Files in a deleted private folder came back open to others. Snapshots now store the access rules of folders too.
  - Rules that were changed after a move didn't stay.
  - Two protected folders, one inside the other, could be restored at the same time. The second one is now refused.
- A fourth review, before merging, found six more. All six could be reproduced:
  - A file of the user's own, moved by the task over a saved one, was replaced without asking. It now needs a yes.
  - Files that only inherited their rules could come back more open in three cases: their folder was made again by the task, it was made private after the task, or the file had come from a private folder. Snapshots now store inherited rules too, and a file never comes back open to more people than those rules allow.
  - Two are left as known limits, below.
- A fifth review, of those fixes, found six more, all reproduced. Four are closed, one mostly, and one is left on purpose. Two last checks added two more, also closed:
  - After the owner changed a folder's rules, even to stricter ones, a private file in it could come back open. This one was new.
  - A rule that shuts somebody out could end up in the wrong place. Windows uses the first rule that fits, so the owner could be shut out, or a guest let in.
  - Rules with a condition were taken for rules that shut people out.
  - An older file of the user's own that was edited during the task before it was moved over a saved one was replaced without a yes. This can still happen if both files have the same creation date.
  - A check of these fixes found one more, older than them: a private file that its owner had saved again since, in a program that replaces the file, came back open.
  - The fix for that threw away the owner's newer choice of who may open a file, if it had been saved again too.
  - A program that replaces a file and keeps an old date can cause a question that isn't needed. That is the safe side, so it stays.
- The new tests also caught a mistake by the lead: unchanged files in subfolders lost their saved access rules.
- 2,142 rounds of random files, changes, later edits, restores and undos lost no content, and every undo was exact.
- A second independent review, this time of restore, found six problems. The lead reproduced four. One needs a case-sensitive folder, and one doesn't happen on this PC. Fixed, each with its own test:
  - An undo and a redo at the same moment could together remove a file. Only one restore or snapshot of a folder now runs at a time.
  - Undoing a move or a swap could open a private file to others. Snapshots now store each file's own access rules.
  - Files that could not be saved before the task were removed if the task had moved them. Nothing is now removed without a yes in that case.
  - A yes to overwrite also covered versions the user had never seen.
  - `bring_back` said nothing about files it could not put back.
- While checking those fixes, the lead found two more: a file that its owner had made private, before or after the task, could be opened again by an undo. Access rules are now read at every snapshot, and rules changed after the task stay.
- 21 more safety checks were weakened one at a time. The tests missed one, a file that appears after the last check, so it got a test. 22 more were weakened after the later reviews. The tests missed three, which now have tests.
- Not tested: a disk that is really full, a power cut, real OneDrive folders, network folders and a second real Windows user.
- Known limits: a tiny gap remains between the last check of a file and its replacement. Folder names keep a new letter case. A replaced file loses its hidden flag and alternate data streams. A change to access rules alone is not shown as a change. A copy of an old file, made by the task from a place that isn't saved, looks like the task's own file, and so does a file that the user makes in the folder while the task runs. If the rules of a folder couldn't be read, only the first file put back into it says so.

## 2026-12-23: Milestone 1, vault and scan

- A builder wrote the code. The lead reviewed every line, ran it on Windows and sent it back once.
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
