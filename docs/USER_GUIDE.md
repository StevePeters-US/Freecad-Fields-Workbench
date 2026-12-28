# Fields Workbench — User Guide & Reference

Deeper workflow explanations, mental models, keyboard and mouse tables, command reference, settings reference, and Python scripting guide. For an overview and a first model, see the [README](../README.md). To look inside finished models, open the examples in `Resources/examples/`; each folder holds a `.FCStd` file and a picture of it.

---

## 1. Five Core Concepts for FreeCAD Users

If you are coming from FreeCAD's **Part**, **PartDesign**, or **Sketcher** workbenches, five concepts explain how Fields works:

### 1.1 Implicit Distance Fields, Not B-Rep Faces
Traditional CAD parts store explicit boundary faces, edges, and vertices (`Part.Shape`). An SDF part in Fields stores a **mathematical node graph** (`FieldGraphJson`) that evaluates signed distance at any point in 3D space (`< 0` inside, `0` on the surface, `> 0` outside).
- **What you gain:** Smooth booleans (`k` blend radius) never fail on tangent edges; surface noise, twists, bends, lattices, and sculpting run in real time on the GPU.
- **How to connect to traditional CAD:** Because an SDF part has no B-Rep faces while you are modeling, you don't attach FreeCAD Sketches to SDF faces or apply `Part::Fillet`. Instead, place a **Fields Work Plane** (`W`), use Fields' **Edge Blends** and smooth **Booleans**, and extract native FreeCAD geometry whenever you need it via **SDF Slice** (`BSplineCurve` cross-sections) or **SDF to Shape** (polygon/B-Rep mesh export, experimental).

### 1.2 Parts, Branches, `Subgraphs`, and Live Cutters
- **Creating primitives:** Clicking **Create Box / Sphere / Cylinder / Torus** creates a new SDF part in the Model Tree (or adds a branch when targeting an existing part via the graph/API).
- **3D View click vs. Model Tree click:**
  - Clicking a shape in the **3D view** selects that specific **branch (node)** inside the part — so adding a modifier or material applies to just that shape.
  - Clicking an item in the **Model Tree** selects the **whole part** — so adding a modifier applies across the entire combined part.
- **Two ways whole parts combine:**
  1. **Whole-part `Cut` or `Common` (Live Cutters):** Select target part(s) first and the cutter part last, then click **Cut** or **Common**. No extra object is created: the cutter is hidden and linked live. **Double-click any hole wall** (or select the part and click **Edit Cutter**) to reveal the cutter as a hatched ghost with a transform gizmo and its node graph — moving, scaling, or editing it updates every part it cuts in real time! (If the cutter is a single primitive, its own size-handle tool opens directly.) To modify a cutter, click a modifier (Noise, Twist, …) while its tool is open.
  2. **Whole-part `Fuse` or `XOR` (`Subgraphs`):** Select two or more parts and click **Fuse** or **XOR**. Fields creates a new combined part referencing `Part Instance` nodes and tucks the source parts neatly into a collapsed **`Subgraphs`** folder. Double-click an instance to move/rotate it, or use **Copy Subgraph** on any item in `Subgraphs` to spin off a standalone copy.

### 1.3 Sharp Analytic Rendering vs. Sparse GPU Voxels
- Analytic primitives, booleans, edge blends, extrusions, modifiers, lattices, and noise draw directly from exact GPU formulas with crisp edges at any zoom level and minimal GPU memory.
- Cages, the strokes of voxel sculpt brushes, transmissive glass materials, and very deep graphs automatically bake into **per-part sparse GPU voxel volumes** within your configured **Voxel Memory Budget** (default `4096 MB`). You can tune global resolution in **Fields Settings** or per-part via the object's `VoxelSize` property.
- **Two graphics cards (Linux laptops):** FreeCAD normally runs on the built-in one, and Fields draws a little coarser where that is slow. For large models use the faster card: right-click FreeCAD in the applications menu and choose **Run with NVIDIA GPU** (Cinnamon) or **Launch using Dedicated Graphics Card** (GNOME).

### 1.4 Work Planes, Layer Stacks, and 2D Profiles
- **Curves AND 2D Shapes work everywhere:** Every Curve-to-3D tool (**Fill Curve**, **Extrude**, **Revolve**, **Pipe**, **Loft**) accepts both Bezier **Curves** and parametric **2D Shapes** (`2D Rectangle`, `2D Text`, imported SVGs, etc.).
- **Projection rule:** New points, curves, and 2D shapes project onto your visible **Work Plane** (or active **Workplane Layer Stack** level). Clicking in empty space with no work plane falls back to a plane facing the camera — never an invisible stale plane.
- **2D shapes on a surface:** With no work plane, a 2D shape lies on the surface you click. With one, it is drawn on the selected plane, else the active layer, else the only visible plane.
- **Import SVG:** Each layer of the file becomes one 2D shape on the current work plane (XY when there is none), with the page's lower-left corner at the plane's origin. Curves stay curves, so **2D Fillet**, **2D Trim**, and **Extrude** work on them. Convert text to paths in your drawing program first.
- **2.5D Lock:** Turns the view to face the current work plane and stops it from turning; pan and zoom still work. Press again to unlock.
- **Extrude to either side:** Drag above or below the shape's plane, or type a negative height.
- **Node graph beside a tool:** Click **Edit Graph** on the toolbar or in the right-click menu while a tool is open, on a shape or a cutter. It opens as a tab beside the Tasks panel. The tool stays open and follows your graph edits.

### 1.5 Direct Viewport Grammar (No Modal `G` / `R` / `S`)
Fields never traps you in modal grab/rotate/scale states:
- **Middle Mouse Button (MMB)** *always* orbits/pans the FreeCAD camera, even mid-tool.
- **Universal Gizmo** handles all moves (arrows/planes), rotations (arcs), and scales (cubes; hold **`S`** while dragging the center box for uniform XYZ scale).
- **Type exact numbers mid-drag:** Anytime you are dragging a creation handle or a gizmo axis, just start typing digits (`0`–`9`, `.`, `-`), press **`Tab`** to cycle dimensions (`Width` → `Length` → `Height`), and press **`Enter`** to commit.

---

## 2. Mouse & Keyboard Reference

### 2.1 Global Viewport & Navigation

| Input | Action |
|---|---|
| **Double-click** shape in 3D view | Open the shape's edit tool (**Edit Object**, or **Edit Cage** for a cage) |
| **Double-click** cut hole wall | Open **Edit Cutter** on the hidden live cutter (hatched ghost + gizmo) |
| **Right-click (RMB)** | Open the **Radial Pie** (or List) context menu at cursor; drag-and-release or click |
| **RMB** during gizmo drag / typing | Step back (cancels current drag or typed number without closing the tool) |
| **Hold LMB still (`400 ms`)** | Open the **Pick Pie** to choose among overlapping objects, branches, cutters, or handles |
| **LMB Box Drag (Left → Right)** | Window select (items strictly inside box) |
| **LMB Box Drag (Right → Left)** | Crossing select (items touched by box) |
| **`Shift + LMB` / `Ctrl + LMB`** | Add / toggle branches or parts in selection |
| **`Esc`** (with tool open) | Step back: cancel typed digits → cancel active drag → cancel tool & restore original |
| **`Esc`** (no tool open) | Clear selection |
| **`Enter` / `Return`** | Accept and commit the active tool or typed entry |
| **`MMB`** (click / drag / wheel) | Always passes through to FreeCAD camera pan / orbit / zoom |

### 2.2 Workbench Command Shortcuts

| Key | Command |
|---|---|
| **`W`** | Set Work Plane |
| **`P`** | Create Point |
| **`Ctrl + F`** | Fill Curve (requires 1 closed curve or 2D shape selected) |
| **`S, K`** | Open Sketcher (aligns to selected Work Plane, or facing the camera if none is selected; auto-returns to Fields on close) |
| **`F9`** | Add Note *(only while recording a session)* |

### 2.3 Universal Gizmo & Creation Typing

| Input | Action |
|---|---|
| **Drag arrow / plane / arc / box** | Move along axis/plane, rotate around axis, or scale along axis (only the side you drag moves) |
| **Hold `S` + drag center box** | Uniform XYZ scale |
| **Hold `Ctrl` while dragging** | Snap to grid, angle, scale, or vertex increment |
| **`Ctrl + Mouse Wheel`** | Step the active snap increment up or down (shows new step in status bar) |
| **`0`–`9`, `.`, `-`, `Backspace`** | Enter exact numeric distance / angle / size during a drag or creation stage |
| **`Tab`** | Cycle to the next typed component (e.g., X → Y → Z, or Width → Height) |
| **`RMB → Transform Space`** | Toggle gizmo alignment between **World** and **Local** object axes |
| **`RMB → Transform Space → Mirrored Scaling`** | Make an axis cube move both sides of the shape instead of one |
| **`RMB → Snapping`** | Change grid/angle/scale snap steps, toggle vertex snap, or set surface projection |

### 2.4 Tool-Specific Shortcuts

Every shortcut below also appears on its corresponding slice/row in the tool's **Right-Click Menu**:

| Tool | Key | Operation |
|---|---|---|
| **Cage Editor** | **`E`** | Extrude selected face(s) *(deform cage only; `Enter` commits, `Esc` or `RMB` cancels)* |
| | **`I`** | Inset selected face(s) |
| | **`Ctrl + R`** | Insert edge loop at cursor |
| | **`Del`** | Dissolve selected edge loop |
| | **`M`** | Merge selected vertices |
| | **`Ctrl + D`** | Subdivide cage |
| | **`Alt + Z`** | Toggle Cage X-ray overlay |
| | **`Shift + A`** | Select all cage control points |
| | **Double-click edge** | Select entire edge loop |
| | **RMB on handle** | Set handle continuity (`Linked`, `Aligned`, `Free`) |
| **Curve & Point Editor** | **`Del`** | Delete selected control points *(curves only)* |
| | **`Shift + A`** | Select all curve points *(curves only)* |
| | **RMB on point / segment** | Set handle type (`Auto`, `Vector`, `Aligned`, `Free`) or `Insert Point Here` *(curves only)* |
| **Primitive / Lattice Editor** | **`Shift + A`** | Select all control points |
| | **RMB on Box/Cylinder edge** | `Edge Blend` → `Fillet`, `Bevel`, or `Clear Blend` |
| **Sculpt Brush** | **`[`** / **`]`** | Smaller / Larger brush radius |
| | **RMB → Mode** | Switch between **Deposit**, **Carve**, and **Smooth** |

### 2.5 Node Graph Editor (`Edit Graph`)

| Input | Action |
|---|---|
| **Drag socket → socket** | Connect output to compatible input (`Field`, `Curve`, `Points`, `Shape2D`, `Value`, or `param:*`) |
| **Drag socket → empty canvas** | Open `+ Add Node` menu and auto-connect the chosen node |
| **`Ctrl + Click` / `Ctrl + Drag` input** | Detach an existing wire from an input socket and re-route it |
| **`Ctrl + RMB Drag` (Knife)** | Slice across one or more wires to disconnect them |
| **Double-click node card** | Open that node's interactive 3D tool in the viewport (or enter a `Part Instance` / `Subgraph`) |
| **RMB on Curve card** | **Move Curve into Graph** (embed) or **Edit in 3D View** (release to document tree) |
| **`MMB`, `Alt + LMB`, or `RMB` drag** | Pan canvas (`Mouse Wheel` zooms) |
| **`Ctrl + C / X / V / D`** | Copy, Cut, Paste, or Duplicate selected cards |
| **`Del` / `Backspace`** | Delete selected cards or wires |
| **`Ctrl + Z` / `Ctrl + Shift + Z`** or **`Ctrl + Y`** | Undo / Redo graph edits (each edit is a single FreeCAD undo transaction) |
| **`=VarSet.prop` in number box** | Bind numeric parameter to a FreeCAD expression (`ƒx` indicator; type a plain number to clear) |

---

## 3. Command Reference

The commands, in the order of the **Fields** menu and toolbars. "Shape" means a part, or one branch of it, clicked in the 3D view; "object" means an item selected in the Model Tree. A dash means nothing has to be selected.

### 3.1 Settings

| Command | What to select first | What it does |
|---|---|---|
| **Fields Settings** | — | Opens the settings for display, snapping, rendering, interaction, and diagnostics |
| **About Fields…** (last in the **Fields** menu) | — | Shows the version and the graphics card FreeCAD runs on, and says when a faster card is not in use; **Copy** puts that on the clipboard for a bug report |
| **Import SVG…** | — | Imports an SVG file as 2D shapes, one per layer, on the current work plane (XY when there is none) |
| **Export SVG…** | One or more 2D shapes (or objects with shapes) | Writes the selected shapes to an SVG file |

### 3.2 Look

| Command | What to select first | What it does |
|---|---|---|
| **Lit View** | — | Switches the 3D view between lit and unlit |
| **Light Settings** | — | Sets the sky, sun, brightness, samples, and floor shadow of the lit view, and turns it on |
| **Materials** | Objects (optional) | Picks the material of the selection, and makes, edits, and removes the document's materials; with nothing selected, sets the material new shapes get |
| **New Material** | Shapes (optional) | Makes a material with its own node graph, gives it to the selected shapes, and opens the graph |

### 3.3 2D

| Command | What to select first | What it does |
|---|---|---|
| **Set Work Plane** | — | Places a permanent work plane object |
| **Workplane Layer Stack** | — | Manages the work plane layers and the active Z plane |
| **Toggle 2.5D Lock** | — | Turns the view to face the work plane and stops it turning; pan and zoom still work |
| **Create Curve** | — | Creates a Bezier curve through the points you click; `Enter` finishes it |
| **Create Point** | — | Places a point on the work plane |
| **Convert to Curve** | One or more 2D shapes | Makes editable curves, one per loop, and hides the shape |
| **Open Sketcher** | A work plane (optional) | Creates a sketch on the selected work plane, or facing the camera, and returns to Fields when you close it |
| **2D Rectangle** | — | Draws a rectangle on the active work plane or clicked surface |
| **2D Rounded Rectangle** | — | Draws a rounded rectangle |
| **2D Circle** | — | Draws a circle |
| **2D Ellipse** | — | Draws an ellipse |
| **2D Polygon** | — | Draws a regular polygon |
| **2D Star** | — | Draws a star |
| **2D Text** | — | Places outline or Hershey single-line text |
| **2D Banner** | — | Draws a banner |
| **2D Vine** | — | Draws a vine or scrollwork |
| **2D Offset** | One 2D shape | Offsets the shape |
| **2D Fillet** | One or more 2D shapes | Click a corner, or drag from it to set the radius; click a fillet to remove it |
| **2D Trim** | One or more 2D shapes | Cuts a clicked segment back to where it crosses the selected shapes |
| **2D Fit Curves** | One 2D shape | Fits smooth curves to the shape |

### 3.4 Curves to 3D

| Command | What to select first | What it does |
|---|---|---|
| **Extrude** | A curve or 2D shape; or a path curve and a closed profile | Extrudes straight (to either side), or sweeps the profile along the path |
| **Revolve** | One closed curve or 2D shape | Spins it a full turn about an axis in its plane; move or turn the axis with the gizmo. The axis starts through the middle of a shape that is the same on both sides, so a circle makes a sphere; move it out of the circle for a torus |
| **Loft** | Two or more closed curves or 2D shapes, in order | Makes a solid running through them |
| **Pipe (3D Curve)** | One curve or 2D shape | Makes a round tube along it |
| **Fill Curve** | One closed curve or 2D shape | Fills it with an SDF face |

### 3.5 3D Primitives

| Command | What to select first | What it does |
|---|---|---|
| **Create Box** | — | Draws a new box |
| **Create Sphere** | — | Draws a new sphere |
| **Create Cylinder** | — | Draws a new cylinder |
| **Create Torus** | — | Draws a new torus |

### 3.6 Combine

For **Fuse**, **Cut**, **Common**, and **XOR**, selecting one shape of an existing Boolean of the same kind edits it.

| Command | What to select first | What it does |
|---|---|---|
| **Fuse** | Two shapes, or two or more objects | Joins them; whole objects become a new object with the originals hidden inside `Subgraphs` |
| **Cut** | The shape or objects to keep, then the cutter last | Cuts the last one out of the others; between whole objects the cut stays live |
| **Common** | Two shapes, or two or more objects | Keeps the shared volume; between whole objects, each keeps what it shares with the last |
| **XOR** | Two shapes, or two or more objects | Keeps what is in one or the other but not where they overlap; edges stay sharp |
| **Edit Cutter** | An object that is cut, or its cutter | Shows the hidden cutter as a hatched ghost with the transform gizmo and its graph |
| **Copy Subgraph** | One object in the `Subgraphs` folder | Copies it into a new, independent object |

### 3.7 Modify

Modifiers go on the selected shape, or on the whole of a selected object.

| Command | What to select first | What it does |
|---|---|---|
| **Add Noise Modifier** | A shape or object | Adds procedural noise (`Noise 3D` → `Displace`) to its surface |
| **Add Heightmap Modifier** | A shape or object | Asks for a grayscale image and displaces the surface by it |
| **Add Twist Modifier** | A shape or object | Twists it around an axis |
| **Add Bend Modifier** | A shape or object | Bends it around an axis |
| **Add Lattice Modifier** | A shape or object | Deforms it with a lattice of control points |
| **Add Gravity Well Modifier** | A shape or object | Pulls it toward a point, or pushes it away, fading out at a radius |
| **Add Array Modifier** | A shape or object | Repeats it in a grid or around an axis |
| **Add Panel Modifier** | A shape or object | Cuts it into flat panels along an axis |

### 3.8 Cage

| Command | What to select first | What it does |
|---|---|---|
| **Convert to Deform Cage** | A shape | Wraps it in a cage that deforms it, and opens the cage editor |
| **Cage from Surfaces** | Fills, closed curves of 3 or 4 segments, or open curves that join end to end | Builds an editable cage from them |
| **Edit Cage** | A cage, or a shape with a deform cage | Opens its control net |

### 3.9 Voxel

| Command | What to select first | What it does |
|---|---|---|
| **Sculpt Brush** | A shape | Sculpts it with a 3D brush (`Deposit`, `Carve`, or `Smooth`). **Radius** sets the size of the brush and **Depth** how far a dab stands out or cuts in, in mm: the brush keeps its shape and is moved in or out, and the line across the cross section is the surface. The strokes of **analytic brushes** (all the built-in ones) are formulas, sharp at any size; those of **voxel brushes**, made from your own shapes, are voxels. With **Loft** on, the brush is swept along the stroke, one smooth body; off, every mark stays a shape of its own, **Spacing** apart. **Follow surface normal** (on for all but the Sphere) stands the brush on the surface, pointing along the stroke; off, it keeps the document's axes. A stroke that comes back over itself goes on top of itself (or, carving, deeper). **OK** keeps the strokes, **Cancel** and `Esc` take back all made since the tool was opened (redo brings them back). `Smooth` relaxes all that is under the brush: strokes, the shape and the joins between; **Strength** sets how much one pass does |
| **Convert to SDF Field** | A shape | Turns it into a voxel field you can sculpt |
| **Create SDF Field** | — | Creates an empty voxel field to sculpt |
| **Convert to Brush** | One SDF object | Saves it as a voxel brush in the sculpt brush library |

### 3.10 Inspect & Output

| Command | What to select first | What it does |
|---|---|---|
| **Edit Object** | One SDF part/branch, curve, point, or modifier *(not 2D shapes)* | Edits its points, curve, lattice, or modifier |
| **Edit Graph** | One SDF, curve, point, 2D shape, or material object (or an open tool editing one) | Opens its node graph |
| **SDF Slice** | A shape | Creates cross-section curves where a plane cuts it, with what is cut from it and fused to it |

### 3.11 Recording a session for a bug report

These are in the **Fields → Session** menu and on the Session toolbar.

| Command | What to select first | What it does |
|---|---|---|
| **Record Session** | — | Records what you do in Fields and a copy of your document to a local folder; press again to stop |
| **Add Note** | A recording in progress | Saves a typed note and a screenshot into the recording (`F9`) |
| **Recordings…** | — | Lists the recordings and their notes, and replays one in a new document |

To send one, stop the recording, open **Recordings…**, press **Open Folder**, zip that folder and attach it to an issue at https://github.com/StevePeters-US/Freecad-Fields-Workbench/issues. [Reporting a bug](../README.md#reporting-a-bug) has the steps and says what a recording contains: among other things a copy of your document, pictures of the whole FreeCAD window, file paths and the names of your other open documents. Replay runs only Fields commands and FreeCAD's undo, delete, selection and view commands; it stops at any other.

### 3.12 Experimental commands

These are hidden by default. Turn on **Fields Settings → Diagnostics → Enable Experimental Features** and restart FreeCAD; their icons get a red frame. **Sketch Tool Menu…** is in the **Fields → Session** menu and on the Session toolbar.

| Command | What to select first | What it does |
|---|---|---|
| **SDF to Shape** | One SDF object | Meshes it into a Part solid |
| **Convert B-Rep / CSG to SDF** | One or more Part, PartDesign, or boolean shapes | Converts each into its own SDF object |
| **SDF CNC Toolpath** | One SDF object, or one shape of it | Creates toolpaths in a FreeCAD CAM job: roughing with a flat bit, then smoothing with a ball bit |
| **Sketch Tool Menu…** | A Fields menu shown earlier | Edits a copy of that menu with a live preview, and saves your proposed version |

---

## 4. Fields Settings Quick Reference (`Fields Settings`)

- **Display and Styling:** **Show Wireframe** (`off`), **Show Cage Curves** (`on`), **Cage X-Ray** (`on`), **Line Width** (`3.0`), **Point Size** (`6.0`), **SDF Selection Outline** (`2 px`), **Subtractive Crosshatch** (`8 px`, blue `(0.3, 0.5, 1.0)`, strength `1.0`), and **Ghost Cutters** (`on`).
- **Snapping:** Configure **Grid Step** (`1.0 mm`), **Angle Step** (`15.0°`), **Vertex Snapping** (`on`) and **Pixel Radius** (`12.0 px`), plus snap-guide visual ticks below.
- **SDF Rendering and Meshing:** Choose **Rendering Quality** (`Draft` / `Balanced` [default] / `High` / `Ultra`), **Model Tolerance** (`0.1 mm`, the starting tolerance of SDF Slice and SDF CNC Toolpath, also used when a cage is baked), **Voxel Grid Resolution** (`256`), **Voxel Memory Budget** (`4096 MB`), **Warp Resolution** (`16` / `32` / `64` for cage deformation speed vs. smoothness), and **Cage Patch Type** (`Bilinear Coons`, `Bicubic Coons`, `Gregory-Coons`).
- **Interaction and Dragging:** Choose **Menu Style** (`Radial` pie by default, or `List`), **Pie Radius** (`105 px`), **Picking Radius** (`5.0 mm`), **Simplify Cage Drag** (`on`), **Interactive Throttle** (`0.025 s`), and **Drag Tick Rate** (`30 Hz`).
- **Diagnostics:** **Enable Crash Logs** (`on`, written to `Fields.log` in your FreeCAD user data folder), **Enable Debug Logging** (`off`), **Enable Performance Profiler** (`off`, `[PERF]` timings), and **Enable Experimental Features** (`off`; reveals red-framed `SDF CNC Toolpath`, `SDF to Shape`, `Convert B-Rep / CSG to SDF`, and `Sketch Tool Menu…` after restart).

Additional settings rows:

| Section | Setting | Default | What it does |
|---|---|---|---|
| Snapping | **Show Snap Guides** | `on` | Draws the axis line or plane grid during a snapped drag |
| Snapping | **Guide Line Color / Width / Extent** | light blue `(0.55, 0.75, 1.0)`, `1.5 px`, `600 px` | Look and length of the axis snap guide line |
| Snapping | **Detent Color / Size / Every** | white `(1.0, 1.0, 1.0)`, `5 px`, every `10` steps | The dots marking snap steps; snapping still stops at every step |
| Snapping | **Grid Color / Line Width / Extent** | gray `(0.45, 0.45, 0.5)`, `1.0 px`, `20` steps | Look and size of the plane snap grid |
| Snapping | **Snap Marker Size** | `10 px` | Size of the marker at a snapped point |
| SDF Rendering and Meshing | **Enable GPU Evaluation** | `on` | Uses compute shaders to speed up evaluating shapes and baking voxels |
| SDF Rendering and Meshing | **Normal Sample Spacing** | `0.1` voxels | Lower keeps small features crisper; higher smooths shading and hides banding |
| SDF Rendering and Meshing | **Ray March Resolution** | `2.0 mm` | Cell size the SDF Slice tool works at |
| SDF Rendering and Meshing | **Max SDF Render Size** | `2000 mm` | Larger shapes are clipped in the preview |
| SDF Rendering and Meshing | **Near Clip Distance** | `0` (automatic) | Raise it if nearby geometry disappears when you zoom in |
| SDF Rendering and Meshing | **Heightmap Resolution** | `256x256` | Texture resolution for baking heightmaps on curved surfaces |
| SDF Rendering and Meshing | **Max Bounds** | `10000 mm` | How far an unbounded plane field extends |

### Light Settings

**Light Settings** opens a panel for the lit view (and turns **Lit View** on): **Sky** (`Studio` [default], `Daylight`, or `Evening`), **Sun Direction** (`255°` default, around the vertical axis; `0°` is along `+X`), **Sun Height** (`48°` default; low gives long shadows), **Sun Strength** (`1.0`), **Shadow Softness** (`4.0°`, how large the sun looks), **Brightness** (`1.0`, exposure of the whole picture), **Samples** (`64`, how many frames are averaged while the view stands still), and **Shadow on the floor** (`on`). Every change shows at once; **Cancel** puts the previous values back. These are user preferences, not part of the document.

---

## 5. Python Scripting (`freecad.fields.api`)

`freecad.fields.api` builds, inspects, and edits Fields objects headlessly or in FreeCAD's Python console without viewport clicks. Every function, with its arguments, is in the [Python API reference](API.md); `help(freecad.fields.api)` shows the same text in the console. The functions by area:

- **Primitives & Edge Blends:** `create_box`, `create_sphere`, `create_cylinder`, `create_torus`, `set_edge_blends`
- **Curves, Points & Curves-to-3D:** `create_curve`, `read_curve`, `write_curve`, `create_point`, `embed_curves`, `release_curve`, `extrude_curve`, `pipe_curve`, `revolve_curve`, `sweep_curve`, `loft_curves`, `fill_curve`
- **2D Shapes, Ops & SVG:** `create_shape_2d`, `create_2d_rectangle`, `create_2d_rounded_rectangle`, `create_2d_circle`, `create_2d_ellipse`, `create_2d_polygon`, `create_2d_star`, `create_2d_text`, `create_2d_banner`, `create_2d_vine`, `shape_2d_to_curves`, `add_2d_op`, `offset_2d`, `fillet_2d`, `cutter_paths_2d`, `trim_2d`, `fit_curves_2d`, `import_svg`, `export_svg`
- **Booleans & Whole-Part Combines:** `boolean_op`, `fuse`, `cut`, `common`, `xor`, `combine_parts`, `fuse_parts`, `cut_with_part`, `copy_subgraph`
- **Modifiers, Noise & Color Ramp:** `add_modifier`, `add_heightmap_modifier`, `add_twist_modifier`, `add_bend_modifier`, `add_gravity_well_modifier`, `add_lattice_modifier`, `add_array_modifier`, `add_panel_modifier`, `add_random_per_copy`, `add_noise`, `add_clamp`, `add_displace`, `add_color_ramp`, `add_noise_modifier`
- **Cages:** `create_cage`, `add_deform_cage`, `create_cage_mesh`, `create_box_cage`, `create_sphere_cage`, `lathe_cage`, `describe_cage`, `edit_cage`, `edit_deform_cage`
- **Voxel & Sculpting:** `create_voxel_field`, `convert_to_voxel_field`, `convert_to_brush`, `sculpt`
- **Materials:** `add_material`, `add_library_material`, `edit_material`, `set_material`
- **Graph, Transforms & Workplanes:** `create_sdf_graph`, `create_geometry_graph`, `describe_part`, `edit_node`, `delete_node`, `remove_wire`, `delete_part`, `part_output_scale`, `group_nodes`, `edit_group`, `ungroup_nodes`, `set_part_placement`, `set_part_output_scale`, `move_instance`, `create_workplane`
- **Slice, CAM & Mesh Export:** `slice_sdf`, `cam_profile_sdf`, `cam_cleanout`, `cam_smooth`, `sdf_to_shape`, `convert_shape_to_sdf`
- **Recording & Logging** (for bug reports): `start_recording`, `stop_recording`, `is_recording`, `set_logging`

### Noise & Displace Examples

A noise node outputs a spatial value, not a shape; **Displace** pushes a surface by that value.

A bumpy sphere (3D noise varies with depth, so it wraps the curved surface):

```python
import FreeCAD
from freecad.fields import api

doc = FreeCAD.newDocument()
sdf, sphere = api.create_sphere(radius=10.0, doc=doc, recompute=False)
noise = api.add_noise(sdf, dims=3, noise_type="Perlin", scale=6.0, amplitude=1.0)
api.add_displace(sdf, sphere, value=noise, strength=2.0, recompute=False)
doc.recompute()

# The signed distance at a point on the original sphere stays within strength * amplitude.
print(sdf.Proxy.get_sdf_field(sdf).evaluate(FreeCAD.Vector(10.0, 0.0, 0.0)))
```

The same surface sliding along all three axes (wire the `Vector` output instead of `Value`):

```python
import FreeCAD
from freecad.fields import api

doc = FreeCAD.newDocument()
sdf, sphere = api.create_sphere(radius=10.0, doc=doc, recompute=False)
noise = api.add_noise(sdf, dims=3, noise_type="Simplex", scale=8.0, seed=3)
api.add_displace(sdf, sphere, vector=noise, strength=1.5, recompute=False)
doc.recompute()
```

A 2D pattern stamped straight through a box (2D noise is constant along its direction, `-Z` by default):

```python
import FreeCAD
from freecad.fields import api

doc = FreeCAD.newDocument()
sdf, box = api.create_box(size=(30.0, 30.0, 30.0), doc=doc, recompute=False)
stamp = api.add_noise(sdf, dims=2, noise_type="Voronoi", mode="F1", scale=8.0)
api.add_displace(sdf, box, value=stamp, strength=1.0, recompute=False)
doc.recompute()
```
