# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.render.mesh_scene

Ordinary FreeCAD geometry for the lit view: the triangles FreeCAD itself draws,
read from the 3D view's scene graph as one world-space vertex array.

Reading what is drawn, not the shapes, gives placements, links, assemblies and visibility
without a rule of our own for each, and costs no tessellation. A see-through object is left
out: FreeCAD goes on drawing it over the picture.
"""
import numpy as np

from freecad.fields.core import fld_logger

#: Floats per vertex: position, normal, colour (linear), roughness, metallic.
VERTEX_FLOATS = 11
#: Edges sharper than this stay sharp where a mesh shares its points between faces, degrees.
CREASE = 40.0

_triangles = {}     # (node, its and its points' change ids) -> (positions, normals, triangles per part)


def _linear(rgb):
    c = np.clip(np.asarray(rgb, dtype=np.float64), 0.0, 1.0)
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def _node_key(node):
    return int(node.this)


def triangle_soup(points, index):
    """(positions, normals), both (3 n, 3): the triangles of a face set's `index` (vertex
    numbers with -1 between faces; a face of more corners is a fan) with a normal per corner,
    averaged over the triangles around the point that turn less than CREASE from this one."""
    index = np.asarray(index, dtype=np.int64)
    ends = np.flatnonzero(index < 0)
    if len(index) and index[-1] >= 0:
        ends = np.append(ends, len(index))
    starts = np.concatenate([[0], ends[:-1] + 1])
    sizes = ends - starts
    tris = [np.stack([index[starts[sizes > k + 2]], index[starts[sizes > k + 2] + k + 1],
                      index[starts[sizes > k + 2] + k + 2]], axis=1)
            for k in range(max(int(sizes.max(initial=0)) - 2, 0))]
    if not tris:
        return np.zeros((0, 3)), np.zeros((0, 3))
    if len(tris) > 1:                       # back into face order: parts are counted in it
        order = np.argsort(np.concatenate([np.flatnonzero(sizes > k + 2) for k in range(len(tris))]),
                           kind="stable")
        tri = np.concatenate(tris)[order]
    else:
        tri = tris[0]
    pos = np.asarray(points, dtype=np.float64)[tri]
    face = np.cross(pos[:, 1] - pos[:, 0], pos[:, 2] - pos[:, 0])       # length = twice the area
    unit = face / np.maximum(np.linalg.norm(face, axis=1, keepdims=True), 1e-30)
    # Corner by corner: every pair (this corner, a corner at the same point).
    at = tri.ravel()
    order = np.argsort(at, kind="stable")
    count = np.bincount(at, minlength=len(points))
    first = np.concatenate([[0], np.cumsum(count)[:-1]])
    many = count[at]                                        # corners at each corner's point
    mine = np.repeat(np.arange(len(at)), many)
    nth = np.arange(len(mine)) - np.repeat(np.cumsum(many) - many, many)
    other = order[np.repeat(first[at], many) + nth]
    near = np.sum(unit[mine // 3] * unit[other // 3], axis=1) > np.cos(np.radians(CREASE))
    mine, other = mine[near], other[near]
    normal = np.stack([np.bincount(mine, weights=face[other // 3, k], minlength=len(at))
                       for k in range(3)], axis=1)
    size = np.linalg.norm(normal, axis=1, keepdims=True)
    flat = np.repeat(unit, 3, axis=0)
    return pos.reshape(-1, 3), np.where(size > 1e-30, normal / np.maximum(size, 1e-30), flat)


def _coordinates(path, coin):
    """The SoCoordinate3 in effect at the tail of `path`: the last one before it, looking up
    through the groups the path goes through."""
    def last_in(group, before):
        for i in range(before - 1, -1, -1):
            node = group.getChild(i)
            if node.isOfType(coin.SoCoordinate3.getClassTypeId()):
                return node
            if (node.isOfType(coin.SoGroup.getClassTypeId())
                    and not node.isOfType(coin.SoSeparator.getClassTypeId())
                    and not node.isOfType(coin.SoSwitch.getClassTypeId())):
                hit = last_in(node, node.getNumChildren())
                if hit is not None:
                    return hit
        return None
    for depth in range(path.getLength() - 2, -1, -1):
        node = path.getNode(depth)
        if node.isOfType(coin.SoGroup.getClassTypeId()):
            hit = last_in(node, path.getIndex(depth + 1))
            if hit is not None:
                return hit
    return None


def _owners(doc):
    """{root node: view object} of the objects of `doc`, and of the documents it links to, whose
    faces the lit view draws: not Fields' own (their faces are handles and previews)."""
    from freecad.fields.core.objects.fld_view_provider import FldViewProvider
    import FreeCAD
    out = {}
    docs = {doc.Name: doc}
    for obj in doc.Objects:
        linked = obj.getLinkedObject(True) if hasattr(obj, "getLinkedObject") else obj
        if linked is not None and linked.Document.Name not in docs:
            docs[linked.Document.Name] = linked.Document
    for d in docs.values():
        for obj in FreeCAD.getDocument(d.Name).Objects:
            vobj = getattr(obj, "ViewObject", None)
            if (vobj is None or isinstance(getattr(vobj, "Proxy", None), FldViewProvider)
                    or not (hasattr(obj, "Shape") or hasattr(obj, "Mesh"))):
                continue
            look = vobj
            linked = obj.getLinkedObject(True) if hasattr(obj, "getLinkedObject") else obj
            if linked is not None and linked is not obj and not getattr(vobj, "OverrideMaterial", False):
                look = getattr(linked, "ViewObject", None) or vobj       # a link looks like its source
            try:
                out[_node_key(vobj.RootNode)] = look
            except Exception as e:
                fld_logger.render_debug(f"mesh_scene: {obj.Name} has no scene node: {e}")
    return out


def _appearance(vobj, triangles_per_part):
    """(colours (triangles, 3) linear, roughness), or None for a see-through object."""
    looks = list(getattr(vobj, "ShapeAppearance", None) or ())
    if looks:
        if max(m.Transparency for m in looks) > 0.02:
            return None
        colors = [m.DiffuseColor[:3] for m in looks]
        rough = float(np.clip(1.0 - 0.75 * looks[0].Shininess, 0.15, 0.9))
    else:
        if getattr(vobj, "Transparency", 0) > 2:
            return None
        colors, rough = [tuple(getattr(vobj, "ShapeColor", (0.8, 0.8, 0.8)))[:3]], 0.5
    counts = triangles_per_part
    if len(colors) > 1 and len(colors) == len(counts):
        return np.repeat(_linear(colors), counts, axis=0), rough
    return np.repeat(_linear(colors[:1]), int(np.sum(counts)), axis=0), rough


def collect(doc, scene_graph):
    """(n, VERTEX_FLOATS) float32: every triangle's three vertices, in world millimetres."""
    from pivy import coin
    search = coin.SoSearchAction()
    search.setType(coin.SoIndexedFaceSet.getClassTypeId(), True)
    search.setInterest(coin.SoSearchAction.ALL)
    search.setSearchingAll(False)                   # hidden objects sit behind switches
    search.apply(scene_graph)
    paths = search.getPaths()
    owners = _owners(doc)
    region = coin.SbViewportRegion(100, 100)
    out, live = [], set()
    for i in range(paths.getLength()):
        path = paths[i]
        owner = None
        for k in range(path.getLength()):
            owner = owners.get(_node_key(path.getNode(k)), owner)
        node = path.getTail()
        coords = _coordinates(path, coin) if owner is not None else None
        if coords is None or node.coordIndex.getNum() < 3:
            continue
        key = (_node_key(node), node.getNodeId(), coords.getNodeId())
        live.add(key)
        if key not in _triangles:
            points = np.array([p.getValue() for p in coords.point.getValues()], dtype=np.float64)
            pos, norm = triangle_soup(points, node.coordIndex.getValues())
            parts = getattr(node, "partIndex", None)
            counts = (np.array(parts.getValues(), dtype=np.int64) if parts is not None and parts.getNum()
                      else np.array([len(pos) // 3]))
            if counts.sum() != len(pos) // 3:
                counts = np.array([len(pos) // 3])
            _triangles[key] = (pos, norm, counts)
        pos, norm, counts = _triangles[key]
        look = _appearance(owner, counts)
        if look is None or not len(pos):
            continue
        action = coin.SoGetMatrixAction(region)
        action.apply(path)
        m = np.array(action.getMatrix().getValue(), dtype=np.float64)       # row vectors
        turn = np.linalg.inv(m[:3, :3]).T
        colors, rough = look
        block = np.zeros((len(pos), VERTEX_FLOATS), dtype=np.float32)
        block[:, 0:3] = pos @ m[:3, :3] + m[3, :3]
        n = norm @ turn
        block[:, 3:6] = n / np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-30)
        block[:, 6:9] = np.repeat(colors, 3, axis=0)
        block[:, 9] = rough
        out.append(block)
    for key in set(_triangles) - live:
        del _triangles[key]
    return np.concatenate(out) if out else np.zeros((0, VERTEX_FLOATS), dtype=np.float32)
