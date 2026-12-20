# Unreal Camera for Blender

Unreal Engine–style viewport navigation for Blender, with a flight HUD, view bookmarks, walk mode, camera path recording, and glowing beacons that mark important objects.

Tested on Blender 5.3 (should work on 3.6 and newer).

## Flying

Hold the **right mouse button** in the 3D viewport:

| Input | Action |
|---|---|
| Mouse | Look around |
| W A S D | Move forward / left / back / right |
| Q / E | Move down / up (in walk mode: lower / raise eye height) |
| Mouse wheel | Change fly speed |
| Shift + wheel | Change look sensitivity |
| Shift / Ctrl (held) | Fly faster / slower |
| Z / C (held) | Zoom in / out — eases back when released |
| 1–9 | Glide to a view bookmark |
| Ctrl + 1–9 | Save the current view as a bookmark |
| F | Glide to the beacon nearest your crosshair |
| G | Toggle walk mode |
| T | Toggle auto speed |
| R | Start / stop recording a camera path |
| Esc | Stop |

- A quick right-click without moving still opens Blender's normal context menu.
- **Shift + right-click:** drag to orbit (uses your Blender orbit settings, including *Orbit Around Selection*), tap to place the 3D cursor.
- In camera view with **Lock Camera to View** on, you fly the scene camera itself (Ctrl+Z undoes the move).
- In Sculpt, Vertex Paint and Texture Paint, right-click is left to Blender while a stencil texture or the clone brush is in use.
- All flight keys only work while the right mouse button is held, so they never clash with Blender's own shortcuts.

### Flight HUD

While flying, a HUD shows your speed (with a gauge and your actual current speed), look sensitivity, which keys are held, whether you're flying the view or the camera, and tags for walk mode, auto speed, zoom and recording. Scrolling flashes the new value under the crosshair. Turn it off in the add-on preferences to get plain header text instead.

### Walk mode (G)

Keeps you a set eye height above whatever is below you (default 1.8), and W/A/S/D move level with the ground — good for checking scale at player height. Q/E change the eye height.

### Auto speed (T)

Scales your speed with the distance to the nearest surface: slow near detail, fast over open space. You fly at your normal speed at the *Auto Speed Distance* (default 10).

### Camera path recording (R)

Press R while flying to start, R again (or let go of the right mouse button) to stop. The flight becomes a new camera, keyed on every frame starting at the current frame, in an **Unreal Camera Paths** collection. Zooming during the recording is keyed on the lens too. Ctrl+Z removes it.

## View bookmarks

Save up to 9 views. While flying, Ctrl+1–9 saves and 1–9 glides back. The **View Bookmarks** panel in the sidebar lists them with go, rename, update and delete buttons, plus *Save Current View*. Bookmarks are saved in the .blend file.

## Beacons

Mark objects with small glowing icons so you can find them in big scenes.

- Add them from the **Unreal Camera** sidebar tab (N panel) with **+**, or right-click an object → **Add as Unreal Camera Beacon**.
- Each beacon has its own name, icon (diamond, circle, star, pin, flag, square, triangle, cross), colour and show/hide toggle.
- **Ring Radius** draws a distance ring around the object — handy for zones and spawn areas. It shows faintly through terrain and stronger where it's visible.
- The magnifier button glides the view to that object; F does the same while flying.
- Names fade in when a beacon is near the centre of the view (or turn on *Always Show Names*).
- While flying, beacons pulse gently and off-screen ones show as arrows on the edge of the screen.
- Beacons hide when viewport overlays are off or the object is hidden, and are saved in the .blend file.

## Install

1. Download **`unreal_camera-1.4.0.zip`** from the [latest release](../../releases/latest) (don't unzip it).
2. In Blender 4.2 or newer: **Edit → Preferences → Get Extensions**, open the **▾** menu at the top right, choose **Install from Disk** and pick the zip.
3. The add-on enables itself. Hold the right mouse button in the 3D viewport to fly.

To update, install the newer zip the same way.

## Settings

Speed, sensitivity, invert Y, movement smoothing, the Shift/Ctrl multipliers, walk mode, eye height, auto speed, the HUD and the tab position are in the add-on's preferences. The most-used ones are also in the sidebar tab.

**Put Tab at the Top:** Blender lists sidebar tabs in the order add-ons load, and add-ons can't set a tab position directly. With this on, the add-on re-registers other add-ons' sidebar panels once at startup, so the Unreal Camera tab sits right after Blender's own tabs. Only panel order changes; no other add-on's data or settings are touched. Turn it off if you'd rather leave tab order alone.

## Notes

- Right-click-select users: rebind **Unreal Camera** in the Keymap preferences.
- On Linux with Wayland the cursor can't be warped, so mouse-look may stop at the screen edge.

## License

Unreal Camera is free software, released under the [GNU General Public License v3.0 or later](LICENSE). You can use, change and share it; if you share a modified version, it must stay under the same license.

Made by Swade.
