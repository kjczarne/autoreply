# autoreply

Run a terminal app and answer its prompts automatically.

The app runs in a pseudo-terminal and is shown in your terminal as usual (you can
still type into it). autoreply keeps a virtual copy of the screen; when the visible
screen matches a rule's regex, it types that rule's keys.

macOS, Linux and WSL only.

## Install

```bash
pipx install .        # or: pip install .
```

## Usage

```bash
autoreply --rules rules.json --log autoreply.log -- your-app --its-args
autoreply --rule 'Proceed\?' '<enter>' -- your-app
```

`rules.json`:

```json
[
  {"match": "Allow tool to run\\?", "send": "<down><enter>"},
  {"match": "Overwrite .*\\(y/N\\)", "send": "y<enter>", "delay": 0.3}
]
```

- `match`: Python regex, searched over the visible screen.
- `send`: keys to type. Named keys: `<enter> <tab> <esc> <space> <bs> <up> <down>
  <left> <right> <home> <end> <pgup> <pgdn> <ctrl-a>`…`<ctrl-z>`.
- `delay`: seconds to wait before typing (default 0.15).
- `rearm_after`: re-fire after N seconds if an identical prompt stays on screen.

Use `--dry-run` to log matches without typing anything. Press **Ctrl-]** while
running to toggle auto-replies off/on.
