---
name: create-avatar
description: Design an original animated Doppio desktop companion, export its version 1 vector JSON, and validate and preview it in the SwiftUI renderer. Use for Doppio custom avatars and their animation states.
---

# Create a Doppio avatar

Produce one importable JSON design and a preview. The app animates each layer using its assigned part. Keep the silhouette distinctive and the eyes and mouth legible at the 28-point size used during work. Give the face, body and accessories enough contrast against both pale blue and dark gray.

Start from [Basil](assets/basil.json) for the file structure. Draw the requested original character in a new file. Choose a unique name and save under the user's requested path, or under `var/avatars/` in a Doppio checkout. Preserve previous versions unless the user requests a replacement.

## Format

- Use exactly three root fields. Set `version` to 1, `name` to 1 to 28 letters, numbers, spaces or hyphens, and `layers` to an array of 3 to 48 objects in back-to-front order. Use no leading or trailing spaces. Reserve the built-in names Doppio and Night Roast.
- Use an opaque `#RRGGBB` string for `fill`. Optional `stroke` uses the same format and requires a `width` from 0.25 to 6. Include `part` and `shape` on every layer.
- Draw inside a 100 × 100 canvas with the origin at the upper left. Leave some margin for motion. An `ellipse` or `rect` takes `bounds` in the order left, top, width, height. The two dimensions must each be at least 0.25. A `rect` accepts a `radius` up to half the shorter side. A `polygon` takes `points`, an array of 3 to 32 [x, y] pairs.
- An optional `states` array restricts visibility to a nonempty list of distinct state IDs. Available IDs are `idle`, `listening`, `thinking`, `working`, `speaking`, `review` and `paused`. Omitting the field includes all states. Every state needs a visible `shell`, `eye` and `mouth`.
- Keep the JSON under 32 KiB and include only supported keys. The format is entirely self-contained.

| Part | Motion |
|---|---|
| `fixed` | Remains still. Useful for a ground shadow. |
| `shell` | Follows head tilt and lift. Use for body and static face detail. |
| `ear` | Responds to the microphone level during listening. |
| `eye` | Blinks, glances, looks up to think and down to work. |
| `mouth` | Opens with speech playback. |
| `hand` | Taps during work. |
| `pointer` | Moves and pivots with the hand. |
| `light` | Pulses while the character is awake. |

## Verify and deliver

In a macOS Doppio checkout, substitute the new path and run the same parser and renderer used by the app.

```sh
DOPPIO_AVATAR="$PWD/var/avatars/my-avatar.json" \
DOPPIO_AVATAR_PREVIEW="$PWD/var/avatars/my-avatar.png" \
swift test --package-path mac --filter AvatarTests/testRenderAvatar
```

Inspect the third row of the rendered sheet across all seven states. The first two rows show the built-ins for scale. Correct clipping, hidden eyes and limbs covering the face. Revalidate the final file. If the Swift renderer is unavailable, check the JSON and report that the native preview remains unverified.

Return the design and preview paths. The user can select **Doppio → Settings → Avatar → Import…** and choose the JSON. Import stores a local copy and pauses an active session. Leave the user's settings unchanged unless they request installation.
