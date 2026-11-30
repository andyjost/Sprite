# Sprite avatar — handoff

These seven files are the animated Sprite avatar for the README. They live in `docs/images/`. Wire them into the README from here; this note is the integration guide.

The animated WebP files are the primary asset. They use a transparent background, so the gold-dust burst sits directly on GitHub light (`#ffffff`), GitHub dark (`#0d1117`), dark dimmed (`#212830`), and the high-contrast themes. The GIFs are fallbacks for clients that do not animate WebP. GIF only has 1-bit alpha, so each GIF is matted against its theme color to keep the circle edges smooth.

Recommended display size is 200×200. The files themselves are 240×240. Change `width` and `height` together if you want another size.

## Files

| File | Role |
| --- | --- |
| `sprite-avatar-light.webp` | Primary animation, transparent background |
| `sprite-avatar-dark.webp` | Same transparent animation, for a dark-theme source path |
| `sprite-avatar-light.gif` | Fallback animation, matted on `#ffffff` |
| `sprite-avatar-dark.gif` | Fallback animation, matted on `#0d1117` |
| `sprite-avatar-light.png` | Static first frame, transparent (quiet start of the loop) |
| `sprite-avatar-dark.png` | Same first-frame still, for a dark-theme path |
| `sprite-avatar-burst.png` | Static mid-burst still, transparent — clearer when animation is off |

Light and dark WebP are byte-identical, as are the two first-frame PNGs. The art is transparent, so one file works on every GitHub background. Separate names exist so markup can pick a theme path, and so a later light-only or dark-only tweak is easy.

The first-frame PNGs show the quiet start of the 9.2s loop, when the dust is faint (especially on white). Prefer `sprite-avatar-burst.png` for a stronger still in reduced-motion or un-animated contexts. GitHub READMEs cannot honor `prefers-reduced-motion` without extra CSS, which GitHub will not allow, so a still has to be chosen on purpose.

## Recommended `<picture>` markup

The first matching `<source>` wins, so the dark WebP source is listed before the dark GIF, and the light WebP source is listed before the `<img>` GIF fallback. Paths are from the repository root.

```html
<picture>
  <source
    media="(prefers-color-scheme: dark)"
    srcset="docs/images/sprite-avatar-dark.webp"
    type="image/webp">
  <source
    media="(prefers-color-scheme: dark)"
    srcset="docs/images/sprite-avatar-dark.gif"
    type="image/gif">
  <source
    srcset="docs/images/sprite-avatar-light.webp"
    type="image/webp">
  <img
    src="docs/images/sprite-avatar-light.gif"
    alt="Sprite logo: a gold-dust burst"
    width="200"
    height="200">
</picture>
```

`prefers-color-scheme` follows the visitor’s operating-system theme. It does not follow a GitHub appearance setting that disagrees with the OS (GitHub dark on a light OS, for example). On github.com, use the fragment alternative below.

## `#gh-light-mode-only` / `#gh-dark-mode-only`

GitHub shows or hides an `<img>` according to the GitHub theme when the URL ends in `#gh-light-mode-only` or `#gh-dark-mode-only`. This is the reliable option on github.com. Modern browsers play animated WebP through GitHub’s camo proxy, so the GIF fallback is usually unnecessary here.

```html
<img
  src="docs/images/sprite-avatar-light.webp#gh-light-mode-only"
  alt="Sprite logo: a gold-dust burst"
  width="200"
  height="200">
<img
  src="docs/images/sprite-avatar-dark.webp#gh-dark-mode-only"
  alt="Sprite logo: a gold-dust burst"
  width="200"
  height="200">
```

Point these at the GIFs to avoid WebP, or mix formats. The fragments are honored on `<img src>`. They are not a substitute for `type` on `<source>`.

## Caveats

- Animation: 182 frames, 240×240, infinite loop, 9.2 seconds (181 frames at 50 ms and a 150 ms hold on frame 114). Timing is preserved in the WebP and GIF files.
- The dark GIF is matted to `#0d1117`. On dark dimmed (`#212830`) or high-contrast (near-black) a faintly different 240×240 square can show behind the particles. The transparent WebP has no such box and is the better choice on those backgrounds.
- Do not scale the GIFs up much. The 1-bit alpha and the matte are tuned for this size.
