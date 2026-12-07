# Human Typer

Human Typer is a **Windows auto typer** for text and code. Paste a draft, choose a typing profile, and have the app type it into another Windows application at your chosen speed.

[Get started](#run) · [Screenshots](#screenshots) · [Supported apps](#background-compatibility) · [AI training](#ai-training-and-assessment-workflows)

- **Background mode** sends text to a compatible window, such as Notepad, while you work in another app.
- **Focus mode** sends real keystrokes to your chosen window and pauses when focus leaves it.
- **Typing profiles** let you adjust speed, pauses, rhythm, and simulated typos. Preview a run inside Human Typer before sending any keys.
- **Global hotkeys** let you start, pause, resume, or stop a run. A separate code input mode handles indentation.

## AI training and assessment workflows

Preparing for the [DataAnnotation Starter Assessment](https://www.dataannotation.tech/faqs) or a [Handshake AI assessment](https://ai-support.joinhandshake.com/articles/41129932721431)? Draft your own practice responses, then use Human Typer to rehearse text entry in a local editor at a pace you choose.

For AI training work such as data annotation or model evaluation, Human Typer can type feedback, annotation notes, and written evaluations you have drafted into compatible text fields. Use automated text entry on live tasks and assessments only when their instructions explicitly allow it.

## Screenshots

### Typing workspace

![Human Typer drafting sample text for Notepad in Background mode, with a typing profile selected](docs/screenshots/typing-workspace.png)

### Typing profiles

![Human Typer's Natural typing profile with a rhythm chart and controls for speed, variability, and key holds](docs/screenshots/typing-profiles.png)

## Run

Human Typer runs on Windows and requires the Microsoft Edge WebView2 Runtime. Use the source commands below to run it from a checkout. To create `HumanTyper.exe`, follow the [build instructions](#development). If you already have a built copy, double-click the executable to launch it.

Only one copy of Human Typer can run on a Windows system at a time, including
copies with different executable names or version numbers. Launch it again to
reopen the existing window in your Windows session. If startup fails, the
error dialog points to the log in `%LOCALAPPDATA%\HumanTyper\startup.log`.

From source (Python 3.10+):

```
pip install -r requirements.txt
python -m humantyper
```

## How to use

1. Paste, type, open or drop your text into the editor.
2. Pick a profile on the left. Fine-tune it on the right and **Save changes**, or save it as a new profile.
   Choose **Input → Normal text** for prose, or **Code** for code. In Background mode, Code sends the source literally, preserving its leading spaces; each line break still presses Enter and may submit in a chat app. In Focus mode, Code accounts for the previous line’s inherited indentation: same-depth lines receive no extra Tabs; deeper lines receive only the needed Tabs; dedents use Shift+Tab. This fixes accumulating indentation in editors that preserve the previous line’s prefix and insert two spaces per Tab. Four source spaces therefore need two Tabs. Blank lines receive Enter only, and dedents happen before the next statement. Start in an empty editor with basic auto-indent enabled; disable smart/language indentation, automatic brackets/quotes, suggestions and format-on-type. Code mode does not inspect caret text or require accessibility support. Spaces inside code and strings stay unchanged. Configured letter/symbol mistakes are corrected with Backspace in both delivery modes. The legacy Skip leading indentation option is ignored for code.
3. Choose **Focus mode · real keys** to type into the window you focus during the countdown; no target picker is needed. For **Background text**, choose exactly one **Target window** above the editor. The list of open windows updates automatically every two seconds while idle, when you return to Human Typer, and when you open the picker. Click the intended text field in that app once, then return to Human Typer.
4. Press **Start typing** or **F9**. In Focus mode, click the destination during the countdown. Compatible Background text targets receive messages while you work in other applications.
5. **F9** pauses and resumes. **F10** stops. **F8** shows or hides Human Typer, including from the tray. All three work from any app and can be changed under **Settings → Keyboard shortcuts**. Stop before changing a background target.

The target picker displays application icons beside each window and beside your selection. Use the arrow keys to navigate the list, Enter to select, and Escape to close it.

In-app notifications show a clear title, message and an icon and color for information, success, warnings or errors. You can dismiss each notification. Messages stay visible longer and pause their dismissal timer while hovered or focused; errors stay until dismissed. Completion notifications include the destination, character count and elapsed time.

While typing, the Windows taskbar icon shows progress even when Human Typer is minimized. Waiting/countdown uses an animated indicator; paused typing shows paused progress. Finishing or stopping clears the bar. A Windows desktop notification with the system notification sound announces successful completion, subject to your Windows notification settings. In background mode it asks you to check the destination for the result. Canceled runs, errors and previews do not announce successful completion.

## System tray

The window’s **Close (X)** button hides Human Typer to the system tray. Typing, completion notifications and global shortcuts keep running. Press **F8** (editable in Settings), click the tray icon or right-click it and choose **Open Human Typer** to restore the window. The visibility shortcut also hides the app again; if minimized it restores the app. Choose **Exit** from the tray menu to stop typing, release shortcuts, save settings and quit completely. Windows may put the icon inside the tray overflow (the up arrow). If the tray cannot be created, closing the window exits normally so the app cannot become inaccessible.

## Background compatibility

Background mode sends text and Enter directly to the selected input window. Each explicit line break presses Enter. In a chat that sends on Enter, add a line break after each message you want to submit. The target is fixed for the session, including after pause/resume. Closing the target or its input control ends delivery with an error. Targets must be selected again after restarting the app.

This works with compatible native text controls. Human Typer reports **Background input sent** when it finishes sending input to the selected window. Keep the target window open.

**Jump Desktop:** In Background mode, first select the Jump Desktop session in Human Typer, then click the destination field in that session once before starting. Human Typer queues key-down and key-up messages to that session's captured Windows input window. Keep the viewer open and unminimized, and use matching keyboard layouts. Try a short sample in an empty editor to confirm that your version of Jump Desktop forwards the keys.

**AnyDesk:** Background typing through AnyDesk is unsupported. Use a compatible local app as the Background mode target.

**VMware Workstation and Player:** To type into the guest, select **Start VMware Focus run** and click the guest’s text field during the countdown. Choose **Focus mode · real keys** in the mode picker to start future runs with the configured shortcut while the VM has focus.

**Discord and Chromium:** Click the composer once, then start in **Background text**. Keep the same conversation or tab selected. Use a separate app while it runs, as another window from the same Chromium process can share the target’s input queue. You can minimize Human Typer while it types. If you minimize the destination, restore it from the taskbar to continue from the pending character.

**Chrome Remote Desktop:** Select the Chrome window with the connected session and click the input field on the remote desktop before starting. Background mode sends key presses through the session for characters your local layout can type directly. It leaves a short gap between keys and holds Space a little longer to give the remote connection time to process it. Match the local and remote keyboard layouts so key positions produce the intended characters.

**LDPlayer:** Choose the emulator window and click the Android text field once. Human Typer routes text through LDPlayer’s console and sends Enter through the selected VM’s keyboard, with Android Debug Bridge available as a fallback. The Android app decides how to handle Enter.

**Telegram Desktop:** Click the chat composer once, then start in **Background text**. This route supports Enter and still excludes tabs and characters such as 🎉.

Background mode preserves natural timing, including configured deliberate typos and delayed Backspace corrections. It does not support Shift+Enter. Physical typing in other apps does not pause background delivery. Do not edit the destination field at the same time.

For other applications requiring actual keyboard input, select **Focus mode · real keys**. Click the destination text field during the countdown; the focused window is captured automatically for that run. Switching applications pauses typing, and resume waits for the same window. Closed or replaced windows require a new session.

Windows input reference: [SendInput](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-sendinput), [WM_CHAR](https://learn.microsoft.com/en-us/windows/win32/inputdev/wm-char), and [why posted messages are not equivalent to keyboard input](https://devblogs.microsoft.com/oldnewthing/20250319-00/?p=110979/).

To change these shortcuts, go to **Settings → Keyboard shortcuts → Change** and press the new keys.
- Function keys, Pause, Scroll Lock and Insert work on their own.
- Any other key needs Ctrl, Alt or Win, so the shortcut can't block normal typing.
- If Windows or another app already uses a combination, you get a message and your old shortcut stays.

**Preview** types the text inside the app with a live keystroke-rhythm chart, so you can tune a profile without sending any keys.

## Profile values and actual speed

**Base typing speed** controls the pace before pauses, difficulty and corrections. It is not a promise of the same overall WPM: 200 WPM with word, sentence and thinking pauses will finish slower. The Profiles page shows the estimated overall WPM and duration for your current text. Estimates use the same mode policy and transformed code keystrokes as delivery and include key holds, repeated-key release and overlap constraints; Windows scheduling, keyboard-layout modifier work and destination processing can add time.

**Rhythm variability** sets random key-gap variation relative to its mean. Zero removes that jitter. **Speed drift and warm-up** at zero disables drift, warm-up and burst delays, including after resume. **Key hold time** is the nominal hold with natural per-key variation; spaces are slightly shorter and shifted characters slightly longer. A 20 ms ordinary-key setting averages 20 ms instead of being clipped upward. **Between words** is the average extra pause; **After sentences** is the average sentence-boundary pause, with longer line/paragraph breaks and shorter clause pauses. Closing quotes and leading code indentation no longer hide a boundary. **Thinking pauses** is the chance per eligible word; hard words get longer pauses. **Typo rate** is an approximate rate for eligible letters/shifted symbols, with difficulty and correction cooldown affecting the observed rate. **Notice delay** is the average extra characters before correction, shortened near line ends.

Both delivery modes use the configured typo rate and notice delay; simulated mistakes are corrected without clearing lines. Preview, rhythm and estimates use the same profile policy. Slider edits are sent immediately for the next Start/F9; an already running session keeps the settings captured when it started.

## What makes it human

- **Warm-up:** it starts slower and a little hesitant, then settles into its pace. After a pause it warms up again.
- **Muscle memory:** common words ("the", "what", "because") come out as quick bursts. Long, rare or awkward words are slower and get a short planning pause first.
- **Hard keys:** everyday punctuation is nearly free. Numbers, shifted and rare symbols (`@ # { } | ~`) take time to find. A symbol you just used is found faster. The **Hard keys & words** slider sets how much.
- **Keyboard geometry:** alternating hands is quick, same-finger reaches are slow, and common letter pairs roll off the fingers.
- **Rhythm:** every key has natural jitter. Speed drifts over time, words come in bursts with micro-pauses, and there are longer pauses after sentences and paragraphs. Occasional thinking pauses are more likely before hard words.
- **Key overlap:** at speed the next key goes down before the previous one is released, as fast typists do. Keys with Shift, Enter and Unicode characters never overlap.
- **Personal fingerprint:** each profile has its own consistent quick and slow letter pairs, so its rhythm stays recognisably the same.
- **Word shape and endurance:** the first letter of a word takes a moment longer, and long hard words get a small hesitation in the middle. On long texts it tires slightly and takes an occasional short break after a sentence.
- **Mistakes:**
  - neighbouring keys
  - swapped, doubled or skipped letters
  - Shift held too long ("THe")
  - Shift forgotten on a symbol ("1" for "!")

  In real-key mode, each simulated mistake is noticed a few keys later and corrected with Backspace. The engine's corrected stream matches the normalized source; destination behavior such as autocomplete can still alter the result.

## Reliability

- **Real-key mode:** characters use Win32 `SendInput` with the captured window's keyboard layout. Caps Lock is taken into account. Emoji and accented characters can use Unicode key events.
- **Focus checks in real-key mode:** switching windows pauses typing. Resume only in the window captured for that run. Windows foreground input cannot provide an atomic focus-and-send guarantee; use background mode for isolated delivery to compatible controls.
- **VMware Workstation and Player:** Focus mode can handle Human Typer shortcuts before VMware's keyboard grab when Windows receives the key. If the guest owns the keyboard directly, start the run from Human Typer and focus the VM during the countdown.
- **Modifier keys in real-key mode:** typing waits while you hold Ctrl, Alt, Win or Shift, then rechecks focus before continuing.
- **Shift+Enter for new lines:** for chat apps where Enter sends the message.
- **Code input:** matches the reported destination’s basic auto-indent and two-column Tab stops. It types indentation differences only, with no caret/accessibility checks or line deletion. Blank lines are left to the editor. Editors using other Tab widths or different auto-indent rules require corresponding behavior; there is no universal way to infer those settings using keystrokes alone. Literal source tabs represent four source columns.
- **Skip leading indentation:** legacy Normal text option that removes all source indentation; use Code input for nested code.
- **Admin apps:** to type into an app running as administrator, run Human Typer as administrator too.

Profiles, settings and your last text are kept in `%APPDATA%\HumanTyper\profiles.json`.

## Development

```
python -m unittest discover -s tests   # tests
python build.py                        # rebuild HumanTyper.exe (needs pyinstaller)
```
