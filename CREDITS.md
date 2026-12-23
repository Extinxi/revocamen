# Credits

## Ideas

Ideas and evidence that shaped Revocamen. No code was copied from these projects.

- [unasked](https://pypi.org/project/unasked/): showed that changes can be compared with the request using rules, and published its accuracy.
- [bashback](https://github.com/trouties/bashback) and [unedit](https://github.com/iselur/unedit): saving the current state before every restore.
- [Airbag](https://github.com/a1murt/airbag): undo for AI agents as a simple desktop app on the Mac.
- [Don't Let AI Agents YOLO Your Files](https://arxiv.org/abs/2604.13536): a study of 290 public reports of AI agents misusing files.
- [Vibe Graveyard](https://vibegraveyard.ai): documented accidents on Windows.

## Included in the installer

| Part | What it does | License |
| --- | --- | --- |
| [Python](https://www.python.org) | Runs the app | PSF |
| OpenSSL, Expat, libffi, libmpdec and other libraries inside Python | Used by Python | Apache 2.0, MIT, BSD and others |
| [pywebview](https://pywebview.flowrl.com) | The window | BSD 3-Clause |
| [Python.NET](https://pythonnet.github.io) and clr_loader | Windows Forms from Python | MIT |
| [WebView2](https://developer.microsoft.com/microsoft-edge/webview2/) | Shows the pages in the window | Microsoft's BSD-style license |
| [Bottle](https://bottlepy.org), proxy_tools, typing_extensions, cffi and pycparser | Used by the parts above | MIT, BSD, PSF |
| [PyInstaller](https://pyinstaller.org) | Starts the packed program | GPL 2 with an exception for packed programs |

The full texts are in `licenses.txt` in the installed folder, under `_internal`. [Inno Setup](https://jrsoftware.org/isinfo.php) makes the installer.

The model runs in [Ollama](https://ollama.com). Neither Ollama nor the model is part of Revocamen, and both have licenses of their own.
