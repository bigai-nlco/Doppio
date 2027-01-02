# App interaction

This opt-in suite runs installed applications in disposable sessions. It has its own entry point, results and failure criteria. It is excluded from common tasks and default device-free CI.

## Blender

Use a private desktop. Allow a new window to open for each case. Avoid operating the test window during a run. The installed binary must support `--enable-event-simulate`.

```sh
.venv/bin/python -m benchmark.app_interaction --list
make app-interaction
make live-app-interaction
.venv/bin/python -m benchmark.app_interaction --live --tasks blender.selection blender.compound
```

The first make target validates the fixture with reference inputs. The live target uses the configured decision and reasoning APIs and can incur charges. Only the temporary Blender view and, in reference cases, the requested offline diagram are provided to the models. The model receives the current instruction and a screenshot through the normal typed session. It never sees the reference keys, scene data or assertions. The launch task starts with a logical desktop and one locally bound additional application.

| Task | Independent checks |
|---|---|
| `blender.launch` | A new process displays the factory scene and returns a readable image. |
| `blender.selection` | A click clears selection. A second request selects the original cube and only that cube. |
| `blender.translate` | Move the cube by two units on global X. Preserve Y, Z, rotation and scale. |
| `blender.scale` | Double all three scale components without moving or rotating. |
| `blender.rotate` | Rotate 90 degrees around global Z while preserving other components. |
| `blender.mode` | Enter mesh edit mode and switch back on the next turn. |
| `blender.compound` | Translate and scale in one request. Preserve both results during the subsequent rotation. |
| `blender.reference` | Start with a Chrome diagram on the right. Verify a read, switch to the other window, match the randomized massing dimensions and preserve the source. |
| `blender.reference_update` | Reverse the positions and start with Blender in front. Read the covered source, return to Blender, then refresh the diagram and update the committed object in a second turn. |

The reference cases use Node, Playwright and a disposable offline Chrome page. The test adapter simulates window positions and target receipts, renders the reference through Chrome and checks the resulting geometry inside the installed Blender process. Its positive control validates the scene checker independently of the controller. The optional signed Live `--window-check` separately launches private Chrome and Blender processes. It exercises actual placement, foreground selection, background reading and fresh capture without provider calls. It retains only stage codes. Use a private desktop and close the active Live session first.

Each process starts offline with factory settings, private user directories, automatic file scripts disabled, a fixed test harness and no project file. Only the harness can send bounded viewport clicks and unmodified transform or mode keys, plus a bounded decimal during an active transform, through Blender’s own window event simulator. It never posts global events, runs model code, uses menu automation, writes a project or attaches to an existing window. The local checker samples the original cube, selection, active mode, pending transform, mesh counts and other object matrices. A change that still awaits confirmation fails. The snapshot and exchange files live only in a private temporary directory. The harness closes its own process and cleans up on exit.

A blocked or failed turn skips its dependent follow-ups. `proposals` lists action types, `actions` lists delivered inputs and `scene_errors` records discrepancies. Check `counts`, `model_ms` and `outcome` separately. This measures the Doppio controller and real application state through a test adapter. It does not certify macOS Accessibility routing, system mouse ownership, microphone input, the signed app or screen capture permission. A reference success never replaces a live failure.
