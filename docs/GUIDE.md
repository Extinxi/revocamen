# Guide

Revocamen saves your folders before and after Claude Code works in them. You see what it changed, and you can undo what you didn't ask for.

## Install

1. Run `Revocamen-…-setup.exe`. It needs no administrator.
2. Windows may warn about an unknown publisher, because the installer isn't signed.
3. Open Revocamen from the Start menu.

## First start

1. **Choose folders.** Pick the folders an AI works in, and others you'd hate to lose. The first copy of a large folder can take some minutes. Files over 500 MB aren't saved.
2. **Connect Claude Code.** Revocamen adds a few lines to its settings and keeps a copy of the old file beside it. Start a new Claude Code session afterwards. From then on every request is saved as a task, even when Revocamen is closed.
3. **Local model.** With [Ollama](https://ollama.com) and the model `qwen3.5:4b`, Revocamen can say which changes you asked for. Without it, you still see every change and can undo it.
4. **In the background.** Four switches, which you can change later in **Settings → General**. See below.

## In the background

- **Check new tasks by itself.** When a task ends, the local model looks at its changes, one task at a time. Tasks that ended while Revocamen was closed are checked the next time it starts, newest first: up to 20 from the last week. You get one notification for all of them.
- **Show notifications.** You get one if something wasn't asked for, or if a file was deleted or emptied and the check is unsure about it. Other doubts are only shown on the page of the task. It never names a file or a request, because others may see your screen.
- **Keep running when I close the window.** The raven by the clock stays. Click it to open the window, or right-click and choose **Quit** to end Revocamen.
- **Start with Windows.** Off until you turn it on. Revocamen then starts without a window when you sign in.

Your tasks are saved even when Revocamen isn't running. If the model isn't ready, a task stays "Not checked", and you can check it yourself later.

## Look at a task and undo

1. Open a task. **To look at** above the list shows only those with something to see. If it isn't checked yet, **Check what I asked for** starts the local model. It takes about half a minute, and longer for many changes.
2. Changes that need your eyes come first. **Show what changed** shows the old and new text.
3. Tick what you want back (**Tick all or none** takes a whole group), and press **Undo the ones I ticked**.
4. Read the plan. Nothing has happened yet. If you changed a file after the task, Revocamen asks before it replaces it.
5. Press the undo button. Your files are saved once more first, so **Undo this undo** brings back what was there.

Folders that the task made are removed too, if they are empty after the undo. A folder that was there before, or that holds anything at all, stays. If the task renamed a folder, the empty one with the new name stays too, because Windows still gives it the old date. The same goes if you undo, take that back and undo again. You can delete such a folder yourself.

| Label | What it means |
| --- | --- |
| Asked for | The request asks for it |
| Needed for it | Not mentioned, but the request can't be done without it |
| Not asked for | Nothing in the request explains it |
| Unsure | The checks disagreed, so look yourself |
| Set aside | It says nothing about whether Claude did what you asked: a file that a program writes by itself, a change of line breaks only, or something that came from another task or from you |

The local model makes mistakes. Read the list before you undo, and also when everything looks fine.

## Good to know

- **Your own work during a task can look like the AI's.** Revocamen sees that a file changed. Claude Code's own logs often tell who did it, but not always.
- **Requests that changed nothing aren't in the list.** If you ask Claude Code something and no saved folder changes, the task is left out, and the text of your request is deleted after an hour or at your next request. If Revocamen can't be sure that nothing changed, the task stays.
- **Some tasks look automatic.** Claude Code also sends messages by itself, for example when background work is done. It doesn't say which ones, so Revocamen only marks those that look like it.
- **Two tasks at once see each other's changes.** Revocamen sets aside what it can tell is from the other one, and says so on the page of the task. It can miss some, so look at who did what before you undo.
- **Copies take room.** **Settings → Saved copies** shows how much. Old ones go only when you ask.
- **Reading a file never counts.** Only files that were made, changed, moved or deleted are listed.
- **It isn't a backup.** The copies are on the same disk, and any program you run could delete them.
- **It works with Claude Code only.** What other AI tools do isn't recorded as a task.
- **It can't undo** what happened online, in sent messages, or in folders you didn't protect.
- **Not saved:** files over the size limit, and what you chose to leave out.
- **OneDrive:** folders in it work like others, but syncing and files that are only online haven't been tested. Files that are only online aren't saved, and the task says so.

## When something is wrong

| What you see | What to do |
| --- | --- |
| A request is missing | If it changed nothing, that is normal. Otherwise, check in **Settings → Claude Code and model** that Claude Code is connected, then start a new Claude Code session. |
| Revocamen doesn't start with Windows | Turn it on in **Settings → General**, and look in Windows' own settings under Apps, Startup. |
| It no longer checks new tasks | It must be running. If you started to uninstall it and changed your mind, open it again. |
| No notification came | Look at **Show notifications** in **Settings → General**. Windows also holds them back in Do not disturb. The task still says what was found. |
| A task says a folder could not be saved | Changes there are unknown. Claude Code itself was not stopped. |
| "This folder is gone" | Press **Bring it back** in **Settings → Folders**. |
| A file could not be undone | Close the program that has it open, and undo again. |
| The model isn't ready | Start Ollama, then press **Look again** in **Settings → Claude Code and model**. |

`%LOCALAPPDATA%\Revocamen\hook.log` says when the part inside Claude Code failed. It holds no file names.

## Remove it

Uninstall it in Windows settings, under Apps. It first ends the app, takes its lines out of Claude Code's settings and stops starting with Windows. Then it asks whether to delete the saved copies too. If you're unsure, keep them: they are in `C:\ProgramData\Revocamen`, and a new installation finds them again.
