# Fields Workbench

[![Patreon](https://img.shields.io/badge/Support-Patreon-F96854?style=flat&logo=patreon)](https://www.patreon.com/cw/AttackPotato)

> [!WARNING]
> **Active Development:** This workbench is an experimental work in progress. Tools, underlying data structures, and file storage formats are subject to change. **Backwards compatibility is not guaranteed** across updates.

**Fields** is an implicit modeling workbench for FreeCAD based on Signed Distance Fields (SDF). Where FreeCAD's standard workbenches store parts as boundary faces and edges (`Part.Shape`) or triangle meshes, Fields stores each part as a node graph that evaluates signed distance in 3D space and renders it on the GPU. That representation handles operations where boundary representations struggle — blended booleans across tangent seams, surface displacement from noise or heightmaps, spatial warps (twist, bend, lattice, deform cages), and 3D brush sculpting — while **SDF Slice** extracts cross-sections back to standard FreeCAD `BSplineCurve` geometry.

![A jeweled hammered-brass goblet on a lapis lazuli tile, shown in Lit View](docs/images/hero.png)

## Tools

### Work Planes & Layer Stack

**Set Work Plane** (`W`) places a construction plane in 3D space or aligned to a clicked surface. **Workplane Layer Stack** manages Z-offset planes for multi-layer 2.5D layouts, and **Toggle 2.5D Lock** turns the view to face the active plane and stops it turning so drawing stays flat.

![A work plane placed on the surface of a sphere](docs/images/tools_work_plane.png)

### Points, Curves & 2D Shapes

Place 3D **Points** (`P`), draw 2D or 3D Bezier **Curves**, or open FreeCAD's **Sketcher** (`S, K`) aligned to the selected work plane (or the camera plane when none is selected). **2D Shapes** draw **Rectangle**, **Rounded Rectangle**, **Circle**, **Ellipse**, **Polygon**, **Star**, **Text** (outline or single-line Hershey fonts), **Banner**, and **Vine** profiles on a work plane or a clicked 3D surface, with **2D Offset**, **2D Fillet**, **2D Trim**, **2D Fit Curves**, and **Convert to Curve** for editing paths. **Import SVG…** loads each SVG layer as a 2D shape, and **Export SVG…** writes selected shapes to a file.

![Parametric 2D shapes on a work plane: an offset rounded rectangle, a 6-point star, a ribbon banner, outline text reading FIELDS, and an ivy vine](docs/images/tools_2d_shapes.png)

![Six points placed at different positions in 3D space](docs/images/tools_point.png)

![A 3D curve passing through five control points in space](docs/images/tools_curve.png)

### Curves & 2D Shapes to 3D

Build 3D SDF solids from Bezier curves or 2D shapes:
- **Fill Curve** (`Ctrl+F`): Fills a closed loop with a flat slab or domed SDF surface of adjustable thickness and tension.
- **Extrude**: Extrudes a closed profile straight to either side of its plane, or sweeps a profile (or another solid's cross-section) along a 3D path curve with mitered corners, scale, and twist.
- **Revolve**: Spins a closed profile around an axis in its plane.
- **Pipe (3D Curve)**: Sweeps a round tube along an open or closed curve or 2D shape.
- **Loft**: Connects two or more closed curves or 2D shapes in selection order into one solid.

![Curves and 2D shapes turned into 3D solids: an extruded brass star, a revolved oak ring, a bent steel pipe, and a jade loft that changes section from bottom to top](docs/images/tools_curves_to_3d.png)

![A closed curve filled with a flat SDF face on a work plane](docs/images/tools_fill_curve.png)

### 3D Primitives & Booleans

Create **Box**, **Sphere**, **Cylinder**, and **Torus** SDF parts by dragging in the 3D view or typing dimensions, and combine shapes with **Fuse**, **Cut**, **Common**, and **XOR**:
- **Blend radius (`k` in mm):** Rounds Fuse, Cut, and Common seams by a radius in millimeters. On a Cut, `k` fillets the inside of the cavity while keeping the outer rim sharp; XOR seams stay sharp.
- **Branches and live cutters:** Combining two branches inside one part adds a Boolean node to that part's graph. Cutting one part with another links the second part as a hidden **live cutter**; double-click a cut wall or run **Edit Cutter** to show it as a hatched ghost, move or scale it, or add modifiers to it. Fusing separate parts places the sources in a `Subgraphs` folder and references them as instances (**Copy Subgraph** makes a standalone copy).

![Analytical SDF primitives: box, sphere, cylinder, and torus](docs/images/tools_primitives.png)

![Editing a live cutter on a brushed-steel block: the hidden compound cutter appears as a hatched ghost with the universal transform gizmo while filleting the cut live](docs/images/tools_live_cutter.png)

### Edge Blends

Fillets or bevels individual edges of a box or cylinder, each with its own mode and radius. Open **Edit Object** (or double-click the shape), select one or more edges (`Shift`-click to add), and choose **Right-click → Edge Blend → Fillet**, **Bevel**, or **Clear Blend**, or drag the blend arrow.

![A box in Edit Object showing filleted top edges and the red drag arrow for sizing an edge blend](docs/images/tools_edge_blends.png)

### Surface Displacement: Noise & Heightmap

- **Add Noise Modifier:** Offsets a surface by a 2D or 3D noise function (Perlin, Ridged, Hybrid, Hetero, Simplex, Value, Voronoi, or Wave), oriented with the gizmo and wired in the graph as `Noise 2D` / `Noise 3D`, `Clamp`, and `Displace` nodes.
- **Add Heightmap Modifier:** Offsets a surface along an axis from a grayscale image (image paths are stored relative to the `.FCStd` folder on save).

![A vase with wave noise adding horizontal ribs around its body](docs/images/tools_noise.png)

### Spatial Deformers & Pattern Modifiers

Modifiers apply either to a selected branch (clicked in the 3D view) or to the whole part (selected in the Model Tree):
- **Twist** and **Bend**: Rotate or arc a solid along an axis.
- **Gravity Well**: Pull or push a surface around a 3D point within a falloff radius.
- **Lattice**: Warp a solid inside a 3D grid of control points.
- **Array**: Repeat a shape in a 3D linear grid or a polar ring.
- **Panel**: Divide a solid into parallel flat boards of a set thickness and gap.

![A square-bodied vase twisted about its vertical axis so its faces spiral](docs/images/tools_twist.png)

![A vase bent 40 degrees, seen in profile, so its neck leans to one side](docs/images/tools_bend.png)

![A sphere inside its lattice of control points, with one corner point pulled out so the sphere stretches toward it](docs/images/tools_lattice.png)

![A brass gear built with polar arrays of teeth and spokes around a hub, cut live by a keyed bore and mounted on a steel shaft](docs/images/tools_array.png)

![A sphere divided into seven stacked flat boards with gaps between them](docs/images/tools_panel.png)

### Control Cages

**Convert to Deform Cage** wraps an SDF shape in a 3D control cage that deforms the enclosed solid; **Cage from Surfaces** builds a patch cage from filled faces and boundary curves. **Edit Cage** supports face extrude (`E`), inset (`I`), loop cut (`Ctrl+R`), edge dissolve (`Del`), vertex merge (`M`), and subdivision (`Ctrl+D`).

![A sphere with one top face of its deform cage extruded outward, and a cage vertex selected on the right with the transform gizmo on it](docs/images/tools_cage.png)

### Voxel Fields & 3D Sculpting

**Create SDF Field** makes an empty voxel grid, and **Convert to SDF Field** bakes an analytic part into one. **Sculpt Brush** (`[` / `]` to resize) adds, carves, or smooths material (**Deposit**, **Carve**, **Smooth**) with optional surface-normal alignment and a **Depth** setting in mm. Built-in brushes evaluate strokes analytically (Sphere, Cube, Cylinder, Torus, Clay Strip, Crease, Flatten, Rock, Bark, Scale, Leaf, Stud), and **Convert to Brush** saves any SDF part as a custom brush.

![A vase sculpted with the voxel brush: a raised ridge built up on one side and a scoop carved out of the other](docs/images/tools_sculpt.png)

### Materials & Lit View

**Materials** and **New Material** assign viewport presets, custom node-graph materials, or 63 library materials (including Oak, Brushed Steel, Clear Glass, Jade, and Lava). Material graphs include **Image Texture** and **Mapping** nodes (box, flat, cylindrical, and spherical projection) as well as **Subsurface**, **Transmission**, and **Emission**. **Lit View** and **Light Settings** enable sky lighting, sun shadows, reflections, caustics, and refraction.

![Three glass potion bottles on a wooden tray in Lit View, showing green and amber liquid refraction, glowing pink emission, leather and linen wraps, wax seals, and soft shadows](docs/images/tools_lit_view.png)

### Node Graph & Driven Expressions

**Edit Graph** opens the node graph of an SDF part, curve, point, 2D shape, or material, and can dock beside an open tool. Nodes can be grouped into foldable frames, wired by dragging sockets (`Ctrl+Right-drag` cuts wires), and double-clicked to open their 3D viewport tool. Numeric fields on primitives, Boolean blend radius (`k`), modifiers, and offsets accept FreeCAD `VarSet` expressions (for example `=VarSet.wall * 2`, marked `ƒx`), and **Color** nodes drive tint and transparency (`alpha < 0.95`).

![The node graph editor showing Box and Sphere Primitive cards with material selectors feeding a Cut Boolean node, Twist modifier, root Fuse Boolean, and Field Output](docs/images/tools_edit_graph.png)

### Slice SDF

**SDF Slice** intersects a part with a single plane or a stack of parallel planes (or uses a **Panel** modifier's board planes) and outputs FreeCAD `BSplineCurve` cross-sections for use in Sketcher, Part, DXF/SVG export, or CAM.

![Fourteen horizontal slices through a vase, shown as stacked cross-section curves with the inner ring of the opening included](docs/images/tools_sdf_slice.png)

## Requirements

- **FreeCAD:** 26.3 or newer (Python 3.11+)
- **Graphics:** OpenGL 4.3+ GPU (Linux and Windows supported; macOS is not supported because Apple caps OpenGL at 4.1 without compute shaders)
- **Laptops with two graphics cards:** FreeCAD usually starts on the slower built-in one. Fields works there, but the NVIDIA or AMD card is several times faster on large models. To use it:
  - **Fields → About Fields…** shows which card FreeCAD is running on.
  - **Linux:** right-click FreeCAD in the applications menu and choose **Run with NVIDIA GPU** (Cinnamon) or **Launch using Dedicated Graphics Card** (GNOME). To make it permanent, add the line `PrefersNonDefaultGPU=true` to FreeCAD's `.desktop` file.
  - **Windows:** in **Settings → System → Display → Graphics**, add FreeCAD and set it to **High performance**.
- **Python packages:** `scipy` and `shapely` (`numpy` is bundled with FreeCAD). If `shapely` is missing on first launch, Fields displays setup instructions for FreeCAD's Python environment.

## Installation

### Manual install

**1. Open your FreeCAD `Mod` folder.** For FreeCAD 26.3 it is usually:

| System | Folder |
| --- | --- |
| Windows | `%APPDATA%\FreeCAD\v26-3\Mod` (paste this into the File Explorer address bar) |
| Linux | `~/.local/share/FreeCAD/v26-3/Mod` |

If it isn't there (other versions, Flatpak and Snap use different paths), open **View → Panels → Python console** in FreeCAD and run this to print the correct path:

```python
import os; print(os.path.join(App.getUserAppDataDir(), "Mod"))
```

Create the `Mod` folder if it doesn't exist.

**2. Put Fields in it**, using either method.

- **Download:** get the [ZIP file](https://github.com/StevePeters-US/Freecad-Fields-Workbench/archive/refs/heads/main.zip), extract it into `Mod`, and rename the extracted `Freecad-Fields-Workbench-main` folder to `Fields`.
- **Git:** open a terminal in `Mod` and run:

  ```sh
  git clone https://github.com/StevePeters-US/Freecad-Fields-Workbench.git Fields
  ```

The result should be `Mod/Fields/package.xml`. If Windows extraction gave you a folder inside a folder, move the inner one up into `Mod`.

**3. Restart FreeCAD** and choose **Fields** from the workbench selector. If Fields reports that `shapely` is missing, follow the instructions it displays.

**To update:** run `git pull` in the `Fields` folder, or delete the folder and repeat step 2 with a new ZIP. Then restart FreeCAD.

## Quick start

Example scenes are included in `Resources/examples/` inside your Fields installation folder. Open any `.FCStd` file and switch to the **Fields** workbench (each folder holds the document and a preview image):

- **Fields:** one part for each of the main tools; start here.
- **gear** and **barrel:** arrays and live cutters.
- **chalice**, **potions** and **fountain:** glass, water and glow; turn on **Lit View**.
- **dragon:** cages and 3D sculpting.
- **materials:** every material in the library.

Double-click any model in the 3D view to edit it.

![The five parts of the Fields example: a brass box with a smooth cut, a marble block with waves, a jade pinwheel made by an array, an oak sphere sliced into panels, and a terracotta sphere stretched by a cage](docs/images/quickstart_example.png)

To build your first part:

1. Create a new document (`Ctrl+N`) and switch to the **Fields** workbench.
2. Click **Create Box**, click once in the 3D view to place its base, drag out the footprint (or type `40` and press `Tab` to enter exact mm dimensions), click, and drag up the height (`Enter` to accept).
3. Click **Create Sphere**, place an overlapping sphere on one corner of the box, and press `Enter`.
4. Select the Box first and `Shift`-click the Sphere second, then click **Cut** (or **Fuse**). Set **Global Cutter Radius (mm)** (or **Global Blend Radius (mm)** for Fuse) to `4 mm` in the task panel to round the seam, then press `Enter`.
5. **Interact in the 3D view:**
   - **Double-click** a shape (or a cut wall) to edit it or its live cutter; `Enter` commits, `Esc` cancels.
   - **Right-click** to open the **Radial Pie** menu (drag-and-release toward a slice, or click); active tool shortcuts are shown on its entries.
   - **Hold left-click still (400 ms)** over overlapping shapes or handles to open the **Pick Pie** selector.
   - **Drag the gizmo** to move, rotate, or scale (`Hold S` + drag center box for uniform scale; `Hold Ctrl` to snap; `Ctrl + Wheel` to change the snap step; type digits `0`–`9` mid-drag for exact values).

For the full keyboard, mouse, command, node-editor, and settings reference, see [docs/USER_GUIDE.md](docs/USER_GUIDE.md). To build parts from Python, see the [Python API reference](docs/API.md).

## Known issues

- Active development: tools, underlying data structures, and file formats may change between releases. Backwards compatibility is not guaranteed across updates.
- **SDF CNC Toolpath**, **SDF to Shape**, **Convert B-Rep / CSG to SDF**, and **Sketch Tool Menu…** are experimental and hidden by default. Enable them in **Fields Settings → Diagnostics → Enable Experimental Features** and restart FreeCAD (experimental icons appear with a red frame).
- macOS is unsupported due to the OpenGL 4.3 compute shader requirement.
- To report a bug, see [Reporting a bug](#reporting-a-bug).

## Reporting a bug

Open an issue at https://github.com/StevePeters-US/Freecad-Fields-Workbench/issues. A recording shows exactly what happened, so it is the most useful thing to attach:

1. Press **Record Session** (the red button on the Session toolbar, or **Fields → Session**). The status bar shows **● Recording**.
2. Repeat the problem. Press `F9` at the moment it goes wrong to add a note and a screenshot.
3. Press **Record Session** again to stop.
4. Open **Fields → Session → Recordings…**, select the recording and press **Open Folder**.
5. Zip that folder and drag the ZIP into the issue.

Also paste the text from **Fields → About Fields… → Copy**, which names your versions and graphics card.

A recording stays on your computer until you attach it, but an issue is public, so know what is in it:

- **A copy of your document** as it was when you pressed the button, and each change you made to its node graph.
- **A picture of the whole FreeCAD window** for each note, with anything lying over it.
- Your mouse and key input in the 3D view, the menus and panel values you used, and the text you typed into notes and panels.
- Undo steps, warnings and errors. These can hold **file paths, which often contain your user name**.
- The names of your other open documents.

If your model is private, close your other documents and record in a small new one. Look through the folder before you attach it.

If you can't record it, describe the steps and attach the relevant lines of `Fields.log` (in your FreeCAD user data directory) and a small `.FCStd` file. The log can hold file paths too.

Replay only recordings from people you trust, as you would open their documents.

## Support

If you find this workbench useful, consider supporting its development on [Patreon](https://www.patreon.com/cw/AttackPotato).

## License

CC BY-NC-SA 4.0 — see [LICENSE](LICENSE).

Foundational signed-distance primitive and smooth-boolean formulations draw on the published work of **Inigo Quilez** ([iquilezles.org](https://iquilezles.org/)).

The single-line engraving fonts are in the style of the **Hershey fonts**, created by Dr. A. V. Hershey at the U.S. National Bureau of Standards.
