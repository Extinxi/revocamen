# Guide

Revocamen saves your folders before and after an AI works in them. You see what it changed, and you can undo what you didn't ask for.

## Install

1. Run `Revocamen-…-setup.exe`. It needs no administrator.
2. Windows may warn about an unknown publisher, because the installer isn't signed.
3. Open Revocamen from the Start menu.

## First start

1. **Choose folders.** Pick the folders an AI works in, and others you'd hate to lose. The first copy of a large folder can take some minutes. Files over 500 MB aren't saved.
2. **Connect Claude Code**, if you use it. Revocamen adds a few lines to its settings and keeps a copy of the old file beside it. Start a new Claude Code session afterwards. From then on every request is saved as a task, even when Revocamen is closed.
3. **Local model.** With [Ollama](https://ollama.com) and the model `qwen3.5:4b`, Revocamen can say which changes you asked for. Without it, you still see every change and can undo it.

## Using another AI tool

1. Choose **Paste a request**, paste what you'll ask for, and press **Start**.
2. Let the AI work.
3. Open the task and press **The work is done**.

## Look at a task and undo

1. Open a task. **Check what I asked for** starts the local model. It often takes about a minute.
2. Changes that need your eyes come first. **Show what changed** shows the old and new text.
3. Tick what you want back, and press **Undo the ones I ticked**.
4. Read the plan. Nothing has happened yet. If you changed a file after the task, Revocamen asks before it replaces it.
5. Press the undo button. Your files are saved once more first, so **Undo this undo** brings back what was there.

| Label | What it means |
| --- | --- |
| Asked for | The request asks for it |
| Needed for it | Not mentioned, but the request can't be done without it |
| Not asked for | Nothing in the request explains it |
| Unsure | The checks disagreed, so look yourself |

The local model makes mistakes. Read the list before you undo, and also when everything looks fine.

## Good to know

- **Your own work during a task looks like the AI's.** Revocamen sees that a file changed, not who changed it.
- **Copies take room.** **Settings → Saved copies** shows how much. Old ones go only when you ask.
- **It isn't a backup.** The copies are on the same disk, and any program you run could delete them.
- **It can't undo** what happened online, in sent messages, or in folders you didn't protect.
- **Not saved:** empty folders, files over the size limit, and what you chose to leave out.

## When something is wrong

| What you see | What to do |
| --- | --- |
| A request is missing | Check that Claude Code is connected, then start a new Claude Code session. |
| A task says a folder could not be saved | Changes there are unknown. Claude Code itself was not stopped. |
| "This folder is gone" | Press **Bring it back**. |
| A file could not be undone | Close the program that has it open, and undo again. |
| The model isn't ready | Start Ollama, then press **Look again**. |

`%LOCALAPPDATA%\Revocamen\hook.log` says when the part inside Claude Code failed. It holds no file names.

## Remove it

Uninstall it in Windows settings, under Apps. It first takes its lines out of Claude Code's settings. Then it asks whether to delete the saved copies too. If you're unsure, keep them: they are in `C:\ProgramData\Revocamen`, and a new installation finds them again.
