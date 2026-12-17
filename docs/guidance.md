# Interactive guidance on the Mac

Use the companion to explain a visible tool while you stay in control. The overlay is a transparent, click-through Mac panel. It never becomes part of your document. Teaching, labels and drawings work with **Run routine actions** off.

## Getting guidance

Bring the relevant window forward and check the sharing badge. With **Run routine actions** enabled, you can name an app for Doppio to bring forward. For view-only guidance, select the window yourself. See [window routing](windows.md).

Ask where to find a control or how to complete a step. Doppio uses the current view to place a mark. Click through it to use the underlying control. Clicking, scrolling or switching focus clears the guide. A follow-up question uses the new view, including any dialog you just opened. Turn off automatic hints to set your own pace.

## Drawing and text

You can change a label’s text color, background, position or opacity independently. An arrow attached to a label follows its edge. Removing the label clears its attached arrows and leaves unrelated marks in place. Use [live captions](captions.md) for replies that should follow the conversation. A silent one-off annotation leaves future speech settings unchanged.

The **On screen** section in Settings provides position, size and colors when marks exist. It reports the scene sent to the renderer. Physical visibility needs a separate observation. On-screen words are plain text. The Mac wraps them and caps long labels at four lines. Increase Contrast and Reduce Transparency can override fades.

## Geometry and checks

- One retained scene holds up to 24 ordinary marks, independent of the reserved subtitle. Each overlay may create or replace up to 16 named marks, edit fields by ID, remove named objects or clear ordinary marks. An invalid edit rejects the entire operation.
- A label, check and ring use a center. An arrow goes to an explicit endpoint, points at its anchor when the endpoint is omitted or attaches to a label by ID. Lines and boxes have two endpoints. A path has a start and up to 64 further vertices. Coordinates are fractions of the window from its top left. Size is 12 to 120 points and stroke width is 1 to 14 points.
- Foreground and box colors accept `#RRGGBB` or cream, white, black, navy, red, blue, green, yellow, orange, purple, pink, teal, cyan, gray and brown. The box can also be `auto` or `transparent`. Whole-object and background opacity are separate values from zero to one.
- For a single unattached ring or arrow in a captured view, the provider builds a full overview and a magnified detail from the same in-memory pixels. The highlighted point stays aligned even at an edge. A fresh Terra request sees the proposed label as a hypothesis and can only return an observation and status. A miss or unclear target stops the step. Jev evaluates a hit against the user's request, proposed words, style, prior marks and safety policy. Abstract drawings use the regular scene review. No inspection has desktop input authority.
- Window changes, dialogs and resizes clear stale marks while retaining independent subtitles. For a window on one display the companion filters capture to that specific window and crops to its actual on-screen rectangle. This avoids scaling an entire parent window into a modal's coordinate space. A window spanning displays uses independent window capture with a size check. If closing a dialog ends its stream first, the client revokes the old scope immediately and checks for a different permitted window after 120 ms. Changes within a window can invalidate guidance without changing the window identity. Recheck the control before clicking. A lesson is conversational. It does not continuously track every icon as a panel scrolls.

## Verification

Use `make test-mac` for local geometry and lifecycle checks. For a supervised check, ask Doppio to mark a real control in a non-sensitive document. Check the mark against the target, open its dialog and ask about a different control. Verify the next mark uses the new window geometry. Changing focus or acting in the app should clear stale guidance without hiding independently enabled captions. See [release checks](acceptance.md).
