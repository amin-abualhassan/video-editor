# Kinetic-text presets (montage)

`template.html` + `textfx.js` + `presets.json` form one HyperFrames project template, driven by composition variables. Render with `tools/montage/text_render.py`. It adds the font from `library/fonts/` and local GSAP, and sets the canvas size, fps and duration.

| preset | look |
|---|---|
| word-pop | words pop in one by one (scale overshoot); `times` syncs words to beats or lyrics |
| slam | whole phrase slams in from 2.4× with a short shake |
| stagger | words rise in with a slight rotation, staggered |
| typewriter | characters appear one by one, with a blinking cursor |
| outline-fill | outlined text, then a left-to-right fill wipe |
| word-color | phrase in; each word flips to the accent colour on its time (karaoke) |

Per-event overrides: `text dur times color accent size weight x y maxWidth align tracking lineHeight upper shadow font`.
- Default position is centred at 42% height with 76% max width, which keeps text inside Instagram's safe area (not the top 14%, the bottom 25% or the right 12%).
- `_test/` holds the 2 s self-test renders and snapshots (`--selftest`).
