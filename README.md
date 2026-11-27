# Reshape Tools (QGIS 3.44 – 4.x)

Reshape with topology: one reshape line changes the features of **all line and
polygon layers in edit mode**, and boundaries they share move together, like
ArcGIS Pro's Reshape tool with map topology. Built on QGIS core only (no
third-party libraries).

The standard QGIS Reshape Features tool changes one layer only, and with
topological editing on it just adds vertices to the neighbours. Reshape Tools
moves the shared boundary in every layer.

## Install
Plugins > Manage and Install Plugins > Install from ZIP > `reshape_tools.<version>.zip`.
The **Reshape (multi-layer)** button appears in its own toolbar (one icon with a
drop-down arrow, like the Vertex Tool button). Click the icon to switch the tool
on and off; click the arrow **▾** for the settings:

- **Mode ▸** – *Topological* or *Independent* (see below).
- **Layers** – shows how many line/polygon layers are in edit mode; all of them
  take part.
- **Options ▸** – *Reshape lines with a single intersection*, *Pull
  neighbouring polygons along*, *Refuse new gaps
  and overlaps within a layer*, *Show preview while drawing*, and the
  *Shared-edge tolerance*.
- **Help…**

## Use
1. Toggle editing on every layer that should change (lines and/or polygons).
2. Switch the tool on and draw the reshape line: left click adds a vertex,
   **right click** or **Enter** applies, **Backspace** removes the last vertex,
   **Esc** cancels. Snapping and the Advanced Digitizing panel work as with the
   QGIS digitizing tools.
3. While you draw, the stretch that will be replaced (dashed orange), the new
   boundary (magenta) and the area in between (shaded) are shown. An info box
   next to the cursor names the layers and the number of features that will
   change, or, in orange, why the reshape would be refused.
4. Where there is another possible result (see the polygon rules below), the
   box shows "Result 1 of 2": **Tab** / **Shift+Tab** switches to the other one.
5. Undo with Ctrl+Z (one edit command per changed layer; QGIS undo is per layer).

## Reshape rules (as ArcGIS Pro)
- The feature takes the shape of the reshape line **between the first and the
  last place where the line crosses or touches it**. The rest of the line is
  ignored, so you can start and end a little beyond the boundary.
- **Polygons** need two contacts. Where the line runs **outside** the polygon,
  the polygon grows. Where it runs **inside**, the polygon is cut and the piece
  with the **greatest perimeter** is kept. Tab shows the other result (ArcGIS:
  "choose result on finish").
- **Lines** touched twice or more: the part between the first and last contact
  is replaced. Touched **once** (option *Reshape lines with a single
  intersection*, on by default): the **shorter side** of the line is replaced by
  the longer tail of the reshape line. Start the reshape line on a line's end
  to **extend** it.

## Topological mode (default)
- The feature the reshape line spans the furthest is reshaped by the rules
  above. If features are **selected** (in layers in edit mode), only they are
  considered for this, as in ArcGIS Pro. Otherwise features of the **active
  layer** come first, then polygons, the **smaller polygon** first (a large
  background polygon is rarely the one meant), then growing results. Tab
  switches to the other candidates.
- The same boundary in the other layers in edit mode moves with it: polygons
  lying on the **same side** (e.g. the same polygon in a layer on top) and lines
  running along the boundary.
- **Neighbours on the other side** of the boundary keep their shape, as in
  ArcGIS Pro. This can leave a gap or an overlap with them.
- With the option **Pull neighbouring polygons along** (Options menu, off by
  default; independent of QGIS topological editing), the neighbours on the other side move too (one grows, its
  neighbour shrinks), so shared boundaries stay identical, and the nodes below
  apply.
- **Nodes** (option *Pull neighbouring polygons along* on): where a neighbour's shared part ends partway along the stretch, or
  a line ends on or crosses it at a vertex, that point moves onto the new
  boundary at the same relative position along the stretch (e.g. at 40 % of
  the old stretch → at 40 % of the new one). The connected edges stretch from
  there and stay connected. ArcGIS Pro's help only says that shared edges
  "update and remain contiguous", so this rule is the plugin's own choice.
- Features in layers **not** in edit mode never change. If they share the
  stretch, they are named in the message bar.
- Features that the reshape line crosses but that do not share the replaced
  boundary stay as they are; the info box counts them. The Independent mode
  reshapes them.

## Independent mode
Every feature of the layers in edit mode that the reshape line crosses is
reshaped on its own, by the rules above, as if the standard Reshape tool were
used in each layer (only the selected ones, if features are selected). Use it
for layers on top of each other that do not share their boundaries.

As in Topological mode, a polygon on the **other side** of the replaced
boundary (the neighbour) keeps its shape unless *Pull neighbouring polygons
along* is ticked. Which side is reshaped follows the same order (selection, active layer,
smaller polygon first); **Tab** switches to the other side.

## Safety rules
- Nothing is written if a changed geometry would become invalid, or would fold
  back onto itself (a spike of zero width).
- With *Refuse new gaps and overlaps within a layer* (on by default) and *Pull
  neighbouring polygons along* on, nothing is written if a polygon would get a new
  overlap with another polygon of its layer, or leave a new enclosed gap.
  Without that option the neighbours are left alone on purpose, so this
  check is not made.
- All or nothing across layers: if writing fails in one layer, the layers
  already written are taken back.
- A feature changed or deleted between preview and writing is not overwritten.

## Z/M, curve layers and CRSs
- **Z/M values** are kept. Existing vertices keep their own values; new vertices
  get values interpolated along the feature's original boundary.
- **Curve layers** (CompoundCurve, CurvePolygon, MultiCurve, MultiSurface) are
  supported if the feature has only straight segments; it is written back as the
  layer's curve type. Features with real arcs are not changed.
- Layers may use different CRSs. The reshape line is transformed into each
  layer's CRS. Only layers with the **same CRS** share boundaries with each other.

## Current limitations
- In Topological mode, the reshape line must start and end on the boundary of
  one feature (the one it spans the furthest). A line that runs from one
  feature's edge to another feature's edge is not routed through the boundary
  network.
- A polygon is reshaped on one ring (exterior or hole) per reshape line.
- Features with arcs (circular strings) are not supported.

## Tests
From the plugin folder, with the Python of QGIS (the core tests also run with
any Python 3; the QGIS tests are then skipped):

    "C:\Program Files\QGIS 3.44.x\bin\python-qgis-ltr.bat" -m unittest discover -s tests
    "C:\Program Files\QGIS 4.x\bin\python-qgis.bat" -m unittest discover -s tests

The `tests` folder is not included in the release ZIP.

## License
Author: Rasa.H. MIT License. No third-party code included.
