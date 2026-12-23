# The README quickstart as a GIF of less than 60 seconds. See README.md in this folder.
# "Wait" waits for the prompt, so that the tape does not type while a command runs.
# It needs "evalpin" on the PATH and the repository evalpin in the folder of the run.
Output quickstart.gif

Require evalpin

Set Shell "bash"
Set Width 1120
Set Height 960
Set Padding 24
Set FontFamily "JetBrains Mono"
Set FontSize 20
Set LineHeight 1.0
Set Theme { "name": "evalpin", "background": "#0d1117", "foreground": "#e6edf3", "cursor": "#e6edf3", "selection": "#264f78", "black": "#484f58", "red": "#ff7b72", "green": "#3fb950", "yellow": "#d29922", "blue": "#58a6ff", "magenta": "#58a6ff", "cyan": "#39c5cf", "white": "#b1bac4", "brightBlack": "#6e7681", "brightRed": "#ffa198", "brightGreen": "#56d364", "brightYellow": "#e3b341", "brightBlue": "#79c0ff", "brightMagenta": "#d2a8ff", "brightCyan": "#56d4dd", "brightWhite": "#ffffff" }
Set Framerate 15
Set TypingSpeed 35ms
Set WaitTimeout 20s

# evalpin draws its picture only in a terminal with 24-bit color.
Env COLORTERM "truecolor"

Type "# 1. Check the example: 4 cases and a fake provider. No API key." Enter
Wait
Type "cp -r evalpin/examples/quickstart demo" Enter
Wait
Type "cd demo" Enter
Wait
Type 'evalpin check; echo "exit code: $?"' Enter
Wait+Screen /exit code: \d+/
Sleep 4s

Hide
Type "clear" Enter
Wait
Show
Type "# 2. Change the prompt. The recordings are now stale." Enter
Wait
Type "sed -i.bak 's/Answer briefly/Answer in one word/' prompts/qa.yaml" Enter
Wait
Type 'evalpin check; echo "exit code: $?"' Enter
Wait+Screen /exit code: \d+/
Sleep 7s

Hide
Type "clear" Enter
Wait
Show
Type "# 3. Record again. The fake provider costs nothing." Enter
Wait
Type 'evalpin record; echo "exit code of record: $?"' Enter
Wait+Screen /exit code of record: \d+/
Sleep 6s

Hide
Type "clear" Enter
Wait
Show
Type "# 4. Check again." Enter
Wait
Type 'evalpin check; echo "exit code: $?"' Enter
Wait+Screen /exit code: \d+/
Sleep 5s
