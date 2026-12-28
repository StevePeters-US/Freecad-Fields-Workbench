# Changelog

All notable changes to the FreeCAD Fields workbench will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).
Releases are named by their release date as `YYYY.MM.DD` (e.g. `2026.11.16`), used for the manifest `<version>`, git tag, and changelog heading.
Releases `9-26` and `10-26` used month-year names and `YY.M.D` manifest versions; earlier releases used semantic versioning.

## [2026.12.27] - 2026-12-27

Version 2026.12.27.

> **Breaking:** documents saved in 10-26 (26.10.20) and earlier do not load in this release, and there is no conversion. Curves, points and shapes are now stored as node graphs.

### Added
- **Node graphs:** every curve, point and shape is a node graph, and one document holds many parts, with instances and subgraphs.
- **Graph editor:** **Edit Graph** shows a part's nodes and edits them directly.
- **Undo everywhere:** every action is one named undo step, and `Esc` or Cancel reverts an open tool.
- **Radial menu** (Settings → Interaction → Menu Style), and a long press picks between shapes that overlap.
- **Editable primitive points:** drag a primitive's handles or type its dimensions.
- **2D shapes:** 2D Rectangle, 2D Rounded Rectangle, 2D Circle, 2D Ellipse, 2D Polygon, 2D Star, 2D Text, 2D Banner and 2D Vine, drawn on the work plane or on the surface you click.
- **2D tools:** 2D Offset, 2D Fillet, 2D Trim, 2D Fit Curves and Convert to Curve.
- **SVG:** Import SVG… makes one 2D shape per layer on the current work plane; Export SVG… writes the selected 2D shapes.
- **Workplane Layer Stack** and **Toggle 2.5D Lock**, which turns the view to face the plane and stops it turning.
- **Curves to 3D:** one Extrude tool, straight (to either side of the profile) or along a path; Revolve, which spins a closed curve about an axis (a circle about its middle makes a sphere); and Loft through two or more sections. Curves and 2D shapes work in all of them, and in Fill Curve and Pipe (3D Curve).
- **XOR** and **Add Gravity Well Modifier**.
- **Live cutters:** Cut and Common between whole objects keep the cutter, hidden, and Edit Cutter changes every cut it makes. A click on a hole's wall picks its cutter, and a cutter takes modifiers.
- A cutter that is one box, sphere, cylinder or torus is edited with that shape's own tool; a shape made of one primitive opens it on a double-click in the tree too.
- **Edge blends:** a fillet or bevel on each edge of a box or cylinder, picked and sized in Edit Object.
- **Per-axis scale** on every shape, Move, Rotate and Scale fields for primitives, and a scale cube that sets a straight Extrude's height.
- **VarSet expressions** drive node values, modifier sliders, Boolean blend radius and primitive sizes. Array copies can each differ.
- **Materials:** per-node materials with their own node graphs (Materials, New Material), image textures placed by a Mapping node, and Pattern and Surface nodes.
- **Material library:** 63 ready-made materials: wood, stone, metal, crafted, creature, subsurface, clear and glowing ones.
- **Glass, water and glow:** materials have Transmission, Refraction, Color Depth and Emission. The Lit View bends light through clear shapes, tints it, and shows the light they gather in their shadow.
- **Lit View** switches the 3D view between lit (sun, sky, shadows, reflections) and the even shading for modeling; Light Settings sets the light.
- **Sculpt brushes:** Sphere, Cube, Cylinder, Torus, Crease, Clay Strip, Flatten, Scale, Rock, Stud, Bark and Leaf; brushes follow the surface normal (an option, on for all but the Sphere) and can jitter, and a **Smooth** mode relaxes all that is under the brush: strokes, the shape and the joins between. The strokes of the built-in brushes are formulas, not voxels: they stay sharp at any size and zoom, and Deposit and Carve strokes share one **Sculpt Strokes** node. **Depth** sets how far a dab stands out or cuts in: the brush keeps its shape and is moved in or out, and a line across its cross section shows where the surface runs. **Loft** sweeps the brush along the stroke, one smooth body instead of a row of marks. A stroke that comes back over itself goes on top of itself. Voxel brushes, made from your own shapes, are listed apart and paint voxels.
- **Record Session:** records what you do in Fields to a folder you can attach to a bug report. See Reporting a bug in the README.
- **Groups and curves in the graph editor:** frame nodes under a name and fold them into one card (Tidy keeps them together); **Move Curve into Graph** and **Edit in 3D View** move a curve in and out of a part.
- **Python API:** `freecad.fields.api` creates, edits, describes and deletes shapes and materials, and `api.sculpt` draws sculpt strokes. `create_cage_mesh`, `create_box_cage`, `create_sphere_cage` and `lathe_cage` make cages; `edit_cage` and `edit_deform_cage` run extrude, inset, loop cut, merge, subdivide, move and other steps as one undo step. `start_recording`, `stop_recording` and `set_logging` help with bug reports. `docs/API.md` describes every function.
- **About Fields…**, last in the Fields menu, shows the version and which graphics card FreeCAD is running on.
- **Examples:** eight finished models in `Resources/examples/`, each with a picture: Fields, barrel, chalice, dragon, fountain, gear, materials and potions.

### Changed
- Add, Subtract and Intersection are now **Fuse**, **Cut** and **Common**. Every new shape is its own object.
- Primitives, with their modifiers, noise, lattices, Booleans and sculpting, are drawn from their formulas: edges stay sharp at any zoom and take much less graphics memory. Voxels, with Voxel Resolution and Voxel Size, are for voxel fields, cages, clear materials and very complex shapes.
- Noise is rebuilt: Add Noise Modifier adds a Noise 3D node and a Displace node, with Noise 2D, Clamp and more pattern types in the graph.
- Fill Curve makes a solid slab, set by **Thickness** and **Centred**.
- Materials and Lit View take the place of Matcap Shading.
- Pipe (3D Curve) and Add Heightmap Modifier are no longer experimental.
- Six toolbars with dropdown buttons and new icons, a Combine section on right-click, tool prompts in the status bar, and search in the node editor's Add Node menu.
- A gizmo's scale cube moves only its own side of the shape; **Mirrored Scaling** on right-click moves both.
- The graph editor opens as a tab beside the Tasks panel, leaving the 3D view its size. Double-clicking a node card opens that node's tool.
- Extrude, Revolve, Loft, Pipe and Fill hide the 2D shape they were made from. Select it in the tree and press **Space** to show it.
- A cage's blue edge lines show only while that cage is selected.
- SDF CNC Toolpath (experimental) adds roughing and smoothing operations to a FreeCAD CAM job.

### Removed
- The Prism and old Revolve primitives. The new Revolve spins a closed curve.

### Security
- Opening a document made by someone else is safer: it can't make Fields open files on another computer, or read and write sculpt data outside its own folder, and it refuses voxel grids over 512 a side, sculpt files whose contents don't match their stated size, SVG files over 20 MB, and formulas that would never finish. A crafted file can still be slow to open. A picture or font on a network share opens only when the document is on that share.
- Replaying a recording made by someone else runs only Fields commands and FreeCAD's undo, delete, selection and view commands, and reads only files in the recording.

### Fixed
- Turning and panning is several times faster with big, detailed or tapered shapes, and long shapes and cages appear much sooner.
- Cutting, undoing and editing shapes with cages or sculpting is much faster, as is clicking a shape with many swept parts.
- Dragging stays responsive on slower graphics cards, and thin, flat parts no longer use up the graphics memory budget.
- Shapes made of very many pieces, and rough, scaly or thin ones, no longer lose pieces in the view.
- Shapes no longer go missing on graphics cards that refuse very large textures, such as built-in Intel ones; the view gets a little coarser instead.
- The first shape no longer freezes FreeCAD for up to half a minute on Intel graphics.
- Local turns the gizmo of an extruded cutter to the axes of the shape it was made from.
- A cutter flush with a face no longer leaves a flickering skin.
- A shape that can't be drawn shows red in the tree also when FreeCAD's notification area is on.
- Drawing out a new shape no longer leaves a copy of it in the view, and takes much less memory.
- Uniform scale (hold **S**, drag the middle box) no longer moves a sphere, or any shape with a point at its origin.
- A profile extruded along a path with sharp corners has clean mitered corners.
- Closing a document while a tool is open ends the tool cleanly, and undoing a modifier with its panel open no longer raises an error.
- A lattice as big as its shape no longer puffs it up and softens its edges.
- Cages with curved or concave patches no longer read inside points as outside, a gizmo drag no longer forgets sharp edges, and Subdivide keeps the shape. Deformed parts no longer show banding.
- Held keys and mouse buttons release when FreeCAD loses focus or you switch workbenches, so plain clicks no longer keep adding to the selection.
- `Ctrl`-drag snaps to surfaces where you point, and gizmo picking is no longer offset vertically.
- Meshing, picking and other calculations on the graphics card read a voxel or sculpted grid of an odd width askew.
- The sculpt brush stays on the surface you started on instead of climbing its own marks, never lands on another object, and leaves no gaps in a fast stroke. The sculpted layer no longer shifts while you paint near the edge of a shape.
- SDF Slice and SDF CNC Toolpath work on the shape as you see it, with what is cut from it and fused to it, also when you clicked the wall of a hole.
- A shape you just drew stays selected, so the Materials window gives it the material you pick.
- Cancel in the Sculpt Brush takes back the strokes made since it was opened, as in other tools; redo brings them back.
- Sculpting stays quick on noisy and heavily sculpted shapes: a shape whose formula is too slow to draw is drawn from voxels, and a new layer no longer stops FreeCAD while its shader compiles: it is made while you hover.
- Painting with a voxel brush on a moved or turned shape redraws the right place, and what is painted on a smoothed place has the shape's own material.
- Slicing a smoothed or sculpted shape no longer gives stray loops, and the first calculation on the graphics card for a shape with several sculpted grids is right.
- Built-in sculpt brushes can't be overwritten by accident.

### Known issues
- SDF CNC Toolpath, SDF to Shape and Convert B-Rep / CSG to SDF are experimental and hidden by default.
- The view may look unlit for a few seconds the first time after an update.
- macOS is not supported: it lacks OpenGL 4.3.

## [10-26] - 2026-10-20

Version 26.10.20.

> **Breaking:** documents saved in 9-26 that depend on removed backward-compatibility shims will not load, and preferences from previous releases are not carried over. Sculpt layer sidecars are renamed from `.dmsculpt` to `.fldsculpt`.

### Security
- Formulas saved in documents (the Noise `Formula` and Array `*Formula` properties) could execute arbitrary Python code when a document opened. All formula evaluation sites are now strictly AST-validated via `safe_compile` before compilation.

### Added
- **Universal Transform Gizmo:** interactive axis, plane, rotation, and uniform scale handles for primitive creators, work plane, noise, heightmap, array, slicer, cage, and curve editors.
- **Context Menu Tree:** tool operations and shortcuts accessible via right-click in the viewport with visible shortcut keys.
- **Materials:** built-in and custom materials (base color, metallic, roughness) with a live preview; the same material shows in the lit and the unlit view. A material's node graph takes noise and image textures, laid on by projection (Box, Flat, Cylinder, Sphere) and placed with a Mapping node, and subsurface light.
- **Panel Modifier:** parametric wooden board panel modifier (`Fields_Panel`) filling part bounds with automatic or typed count and spacing.
- **Slice on Panel:** slicing tool integration directly referencing panel plane layout.
- **Typed Numeric Values:** direct numeric entry for sliders and gizmo drag dimensions with readout display.
- **Noise Node Editor & Graph:** visual nodal formula editor for procedural noise with world-space node vocabulary (Part, Direction Transform, Origin, Polar, Vector Math, Surface Normal, Front Face) and strict AST-validated sandboxing.

### Changed
- Preferences moved to one group named after the package: `User parameter:BaseApp/Preferences/fields` (keymap under `fields/Keymap`). Values in the old `Preferences/Mod/Fields` and `FCFields` groups are not carried over.
- Sculpt layer sidecar directory renamed from `.dmsculpt` to `.fldsculpt`.
- Shader debug dump files are only written when the `render` debug category is enabled and are placed beside `Fields.log`.

### Fixed
- Fixed torus primitive reload anchor height so tori reload at their drawn height resting on the workplane.
- Populated `ControlNodes` property immediately upon curve object creation.

### Removed
- Backward-compatibility shims for old documents: the `IsSubtractive` → `Group`
  migration, the `patch_assembly` field type, the `VoxelData` → sidecar migration, the
  Array `Linear`/`Radial` mode and `Radial*`/`OverlapSafe` properties, and the
  `fld_object.FldObjectProxy` import alias. Documents that still depend on these no
  longer load.

## [9-26] - 2026-09-27

Version 26.9.27.

### Changed
- Renamed workbench from **Direct Modeling** to **Fields** (`FieldsWorkbench`).
- Python package root moved from `freecad.directmodeling` to `freecad.fields`.
- Class prefix renamed from `DM` to `Fld` (`FldObjectProxy`, `FldViewProvider`, etc.).
- Module file prefix renamed from `dm_` to `fld_`.
- **Breaking:** documents saved by the old **Direct Modeling** workbench do not
  restore under this release. Scripted objects persist their `Proxy` by module
  path, and saved documents still name `freecad.directmodeling.*`, which no
  longer exists — FreeCAD reports `ModuleNotFoundError` per object on load and
  the parts come back with dead proxies.
- Preferences parameter groups migrated: `Mod/DirectModeling` -> `Mod/Fields` (ray-march
  and tolerance settings) and the separate top-level `FCDirectModeling` -> `FCFields`
  (crash log and debug categories). Both migrate on first read.
- Crash log renamed from `DirectModeling.log` to `Fields.log`.
- Toolbar icons with FreeCAD-generic names (`CreateBox`, `MakeAdd`, `EditTool`,
  etc.) renamed with a `Fields_` prefix so they cannot collide with other
  addons in FreeCAD's global icon search path.
- `FreeCADGui.addIconPath()` moved out of module scope into `Initialize()`, so
  the workbench no longer affects icon lookup unless it is activated.
- Added explicit `__init__.py` to the two packages that previously relied on
  implicit PEP 420 namespace packages (`freecad.fields.core.sdf` and
  `freecad.fields.core.sdf.sdf`).

### Removed
- Dead `Resources/resources.qrc` (never loaded by any code path, and stale —
  it still referenced a pre-rename icon file).
- `Resources/icons/SketcherWorkbench.svg` and `Resources/icons/OpenSketcher.svg`,
  which duplicated/shadowed a built-in FreeCAD icon and were never referenced,
  respectively.

## [1.0.0] - 2026-08-11

### Added
- Real-time NURBS and BRep direct modeling driven by GPU-accelerated signed distance fields (SDF).
- Cage-based deformation with half-edge subdivision topology.
- GPU voxel scene renderer with incremental region rebake.
- SDF-to-mesh export, marching-squares slicer, and CAM-ready profile export.
- Addon manifest `package.xml`.
