# Human Typer

[![Windows tests](https://github.com/RajashekarRJ/human-typer/actions/workflows/windows-tests.yml/badge.svg?branch=master)](https://github.com/RajashekarRJ/human-typer/actions/workflows/windows-tests.yml)

Human Typer is a **Windows auto typer** for text and code. Give it a draft, choose a typing pace, and send the draft as keystrokes to another Windows app.

[See it in action](#screenshots) · [Run on Windows](#run) · [Supported apps](#background-compatibility) · [AI training](#ai-training-and-assessment-workflows)

## Screenshots

### Send a draft to another app

![Human Typer showing a workshop draft, Notepad as the target, and the Start typing button](docs/screenshots/typing-workspace.png)

1. Paste or open your draft and choose a typing profile.
2. Select a **Target window** for Background mode, or choose **Focus mode** and click the destination during the countdown.
3. Click **Start typing** or press **F9**. Press **F9** again to pause or resume, **F10** to stop, or **F8** to show or hide Human Typer.

### Preview the run

![Typing preview with sample evaluation notes, a keystroke timing chart, completion status, and WPM](docs/screenshots/typing-preview.png)

Use **Preview** to see how your draft will appear at the selected pace before sending it to a target window.

### Adjust the typing profile

![Profiles screen showing a keystroke rhythm chart and sliders for typing speed, variability, and key holds](docs/screenshots/typing-profiles.png)

Start with a preset, then adjust speed, rhythm, pauses, and optional typo corrections.

### Type indented code

![Code input in Focus mode showing a Python function with an indented return statement](docs/screenshots/code-input.png)

Choose **Input → Code** for snippets. See the [editor settings for Code mode](docs/usage.md#code-input).

## AI training and assessment workflows

Use your own drafts to practice for the [DataAnnotation Starter Assessment](https://www.dataannotation.tech/faqs) or a [Handshake AI assessment](https://ai-support.joinhandshake.com/articles/41129932721431). Try entering sample annotation notes, model evaluations, or written feedback in a local editor. Use automated text entry on live tasks or assessments only when their instructions explicitly allow it.

## Run

Human Typer requires Windows and the [Microsoft Edge WebView2 Runtime](https://developer.microsoft.com/en-us/microsoft-edge/webview2/#download-section). If you already built `HumanTyper.exe`, double-click it to launch.

To run from source, open PowerShell with Git and Python 3.10 or later installed. Create a project-local virtual environment so installing Human Typer does not change the packages used by your other Python projects.

```powershell
git clone https://github.com/RajashekarRJ/human-typer.git
cd human-typer
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m humantyper
```

### Check your setup in Notepad

1. Open a blank Notepad tab and enter a short test draft in Human Typer, such as `Hello from Human Typer.`
2. Choose **Focus mode** and click **Start typing**. Click the blank Notepad document during the countdown.
3. Confirm the text appears in Notepad. Press **F10** if you need to stop the run.

If nothing appears, make sure the Notepad document has focus and try again. Once the local test works, check the [compatibility guide](docs/usage.md#background-compatibility) before choosing a different target.

## Background compatibility

**Background mode** works with compatible input fields while you use another app. Select the target window and click its text field before starting. Each newline sends Enter, which may submit text in a chat app.

**Focus mode** sends keystrokes to the window you focus and pauses if you switch away. Use it for VMware Workstation and Player.

See the [compatibility guide](docs/usage.md#background-compatibility) for Notepad, browsers, remote desktop viewers, and other targets. The guide also covers [shortcuts](docs/usage.md#keyboard-shortcuts), [tray behavior](docs/usage.md#system-tray), and [typing settings](docs/usage.md#profile-values-and-actual-speed).

## Development

After completing the source setup, run the tests from the repository root on Windows with the same Python environment.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests
```

### Build the Windows executable

After completing the source setup, run these commands from the repository root on Windows.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt PyInstaller
.\.venv\Scripts\python.exe build.py
```

The build creates `dist/HumanTyper.exe`. Launch it on a Windows machine with the [Microsoft Edge WebView2 Runtime](https://developer.microsoft.com/en-us/microsoft-edge/webview2/#download-section) installed.
