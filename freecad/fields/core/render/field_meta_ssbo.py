# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/render/field_meta_ssbo.py

The FieldMeta table: one row per surface id carrying that surface's box,
appearance and selection state, uploaded as an SSBO at binding point 3.

Both the march (voxel_march_shader) and the composite pass (_FRAG_COMP) read
these rows, and they read the same upload -- SSBO binding points are context
state, not program state, so the composite never re-uploads. That is also why
the outline colour is per object and there is no palette uniform or lookup
texture beside this buffer: a runtime-indexed uniform ARRAY is the one thing
that must not come back (NVIDIA register spill).

Beside it goes the table of material programs (`MatBlock`, `material_vm`), which rows point into.

Row layout, 60 floats:

    [ 0: 3]  bmin.xyz, material_alpha
    [ 4: 7]  bmax.xyz, vis_alpha
    [ 8:11]  the node's tint as picked (a ghost's colour), is_subtractive
    [12:15]  the unlit view: number of its studio or readout (`studio_light.light_index`),
             is_readout, specular, ao_bypass
    [16:19]  selected, selection_colour.rgb
    [20:23]  colour stops of its Color Ramp (0 = none), material program: first vec4 and
             number of vec4s (0 = none), roughness
    [24:55]  8 x (r, g, b, position)
    [56:59]  base colour (linear light; a tint when there is a program), metallic
"""
import ctypes

import numpy as np

from freecad.fields.core import fld_logger
from freecad.fields.core.render.material_images import MaterialImages
from freecad.fields.core.render.material_vm import MATERIAL_BINDING
from freecad.fields.core.render.render_label import object_label
from freecad.fields.core.render.studio_light import ENVIRONMENTS

GL_SHADER_STORAGE_BUFFER = 0x90D2
GL_DYNAMIC_DRAW          = 0x88E8

#: Floats per row. Must match the FieldMeta struct in both shaders.
ROW_FLOATS = 60
RAMP_AT = 20
LOOK_AT = 56

#: The sentinel a field's root carries when it has no surface id of its own.
NO_SURFACE_ID = 65535

#: SSBO binding point, shared by the march and the composite pass.
BINDING_POINT = 3


def collect_surface_ids(field_obj):
    """Every surface id one field owns, as a set.

    A field may report ids explicitly through `collect_surface_ids()`, carry a
    base id plus a count, or both -- a boolean tree does the first, a primitive
    the second, and a cage with children does both.
    """
    sids = field_obj.collect_surface_ids() if hasattr(field_obj, "collect_surface_ids") else set()
    sid = getattr(field_obj, "surface_id", NO_SURFACE_ID)
    if sid < NO_SURFACE_ID:
        sids.update(range(sid, sid + field_obj.surface_count()))
    return sids


class FieldMetaBuffer:
    """Owns the GL buffer holding the FieldMeta table and decides when to repack.

    `dirty` is set by anything that changes a row's contents -- a selection
    change, an appearance refresh, a rebuild. The table is also repacked
    whenever it has outgrown the allocation, because a grown table cannot be
    written with glBufferSubData.
    """

    def __init__(self):
        self.buf_id = 0
        self.mat_id = 0         # the material programs' buffer
        self.images = MaterialImages()      # the pictures they use
        self.capacity = 0
        self.dirty = True
        #: Row count uploaded most recently. The composite pass bounds-checks
        #: g-buffer ids against it, so it follows the fields drawn -- delete a
        #: field and the table shrinks while a clean volume keeps its ids, and
        #: a stale id must then read nothing rather than a stale row.
        self.count = 0
        self._counted = None        # the field objects `count` was taken from
        #: Labels already reported as having no id, so the report view gets one
        #: line per label rather than one per frame.
        self._no_id_reported = set()

    def table_size(self, fields):
        """One past the highest surface id in `fields`, and a report for any
        field that has no id at all.

        The table is keyed by surface id and by nothing else. A field whose root
        carries no id has no row and is not drawn with its own appearance --
        there is no second key to fall back to, because a fallback here is what
        put two different numbers into one table and made a solid render with
        another field's colour.
        """
        max_sid = -1
        for cf in fields:
            sids = collect_surface_ids(cf.field_obj)
            if not sids:
                if cf.label not in self._no_id_reported:
                    self._no_id_reported.add(cf.label)
                    fld_logger.error(
                        f"FieldMeta: {cf.label} has no surface id; "
                        f"its appearance cannot be uploaded")
                continue
            self._no_id_reported.discard(cf.label)
            max_sid = max(max_sid, max(sids))
        return max_sid + 1

    @staticmethod
    def programs(fields):
        """Every material program `fields` use, each once."""
        found = {}
        for cf in fields:
            for look in getattr(cf, "surface_looks", {}).values():
                if look.program is not None:
                    found.setdefault(look.program.key, look.program)
        return list(found.values())

    @staticmethod
    def program_rows(prog, layer_of):
        """The vec4 rows of MaterialProgram `prog`, its pictures named by their texture layers."""
        rows = prog.rows
        if prog.images:
            rows = rows.copy()
            for i, ref in prog.images:
                rows[i, 1] = layer_of(ref)
        return rows

    @classmethod
    def pack_programs(cls, fields, layer_of=lambda ref: -1):
        """(vec4 rows, {program key: (first row, rows)}) of the programs `fields` use.
        `layer_of` gives the texture layer of a picture's ImageRef. Never empty: a zero-sized
        buffer can't be bound."""
        tables, where, at = [], {}, 0
        for prog in cls.programs(fields):
            rows = cls.program_rows(prog, layer_of)
            where[prog.key] = (at, len(rows))
            tables.append(rows)
            at += len(rows)
        return (np.concatenate(tables) if tables else np.zeros((1, 4), dtype=np.float32)), where

    @staticmethod
    def pack(fields, selected_labels, table_size, selected_sids=frozenset(), programs=None):
        """The (table_size, ROW_FLOATS) float32 array to upload.

        Rows for ids no field claims stay zero, which reads as a black,
        fully transparent, unselected surface -- nothing marches into them.
        An id looks as `cf.surface_looks` says, else as `cf.default_look`; the rest of the
        row is the field's.
        `selected_sids` holds (document name, surface id) pairs of selected nodes:
        the row of such an id reads as selected even when its object is not.
        `programs` is the second result of `pack_programs`.
        """
        meta_arr = np.zeros((table_size, ROW_FLOATS), dtype=np.float32)
        for cf in fields:
            doc_name = object_label(cf.label).split(".", 1)[0]
            row = [
                cf.bbox_min.x, cf.bbox_min.y, cf.bbox_min.z, 1.0,
                cf.bbox_max.x, cf.bbox_max.y, cf.bbox_max.z, float(cf.vis_alpha),
                1.0, 1.0, 1.0, 1.0 if cf.is_subtractive else 0.0,
                0.0, 0.0, 0.0, 0.0,
                # flags: .x selected, .yzw this object's own outline colour,
                # read by the composite pass.
                1.0 if object_label(cf.label) in selected_labels else 0.0,
                cf.selection_color[0], cf.selection_color[1], cf.selection_color[2],
            ]
            for s_i in collect_surface_ids(cf.field_obj):
                if 0 <= s_i < table_size:
                    meta_arr[s_i] = 0.0
                    meta_arr[s_i, :RAMP_AT] = row
                    stops = getattr(cf, "surface_ramps", {}).get(s_i, ())
                    meta_arr[s_i, RAMP_AT] = len(stops)
                    for k, (pos, rgb) in enumerate(stops):
                        at = RAMP_AT + 4 + 4 * k
                        meta_arr[s_i, at:at + 4] = (*rgb, pos)
                    look = cf.surface_looks.get(s_i, cf.default_look)
                    meta_arr[s_i, 3] = look.alpha
                    meta_arr[s_i, 8:11] = look.tint
                    # A readout (normals, zebra, curvature) darkened by SSAO or covered by
                    # the cutter hatch reads as data that isn't there, so it flags itself.
                    readout = 1.0 if look.light >= len(ENVIRONMENTS) else 0.0
                    meta_arr[s_i, 12:16] = (look.light, readout, look.specular, readout)
                    if look.program is not None:
                        meta_arr[s_i, RAMP_AT + 1:RAMP_AT + 3] = programs[look.program.key]
                    meta_arr[s_i, RAMP_AT + 3] = look.roughness
                    meta_arr[s_i, LOOK_AT:] = (*look.color, look.metallic)
                    if (doc_name, s_i) in selected_sids:
                        meta_arr[s_i, 16] = 1.0
        return meta_arr

    def upload_and_bind(self, gl, fields, selected_labels, selected_sids=frozenset()):
        """Repack if needed, then bind the buffer at BINDING_POINT.

        `gl` supplies glGenBuffers / glBindBuffer / glBufferData /
        glBindBufferBase as attributes, and glBufferSubData is resolved here.
        Returns the selection snapshot that was baked into this upload, or None
        when nothing was repacked -- Pass 4's `u_any_selected` gate must reflect
        the state the march saw, not the state as of the composite frame, and
        the two can differ by one selection event.
        The snapshot holds object labels and (document, surface id) pairs; its
        only reader tests it for emptiness.
        """
        from freecad.fields.core.gl.gl_texture3d import _loader

        if not self.buf_id:
            buf_id_val = ctypes.c_uint(0)
            gl.glGenBuffers(1, ctypes.byref(buf_id_val))
            self.buf_id = buf_id_val.value
            self.capacity = 0

        # The ids are gathered from every field's tree, so only when the fields are others.
        objs = [cf.field_obj for cf in fields]
        if (self.dirty or self._counted is None or len(objs) != len(self._counted)
                or any(a is not b for a, b in zip(objs, self._counted))):
            self.count = self.table_size(fields)
            self._counted = objs
        table_size = self.count

        snapshot = None
        if table_size > 0 and (self.dirty or table_size > self.capacity):
            self.images.ensure(ref for prog in self.programs(fields) for _i, ref in prog.images)
            table, programs = self.pack_programs(fields, self.images.layer_of)
            meta_arr = self.pack(fields, selected_labels, table_size, selected_sids, programs)
            if not self.mat_id:
                mat_id = ctypes.c_uint(0)
                gl.glGenBuffers(1, ctypes.byref(mat_id))
                self.mat_id = mat_id.value
            gl.glBindBuffer(GL_SHADER_STORAGE_BUFFER, self.mat_id)
            gl.glBufferData(GL_SHADER_STORAGE_BUFFER, table.nbytes, table.ctypes.data, GL_DYNAMIC_DRAW)

            gl.glBindBuffer(GL_SHADER_STORAGE_BUFFER, self.buf_id)
            glBufferSubData = _loader.get("glBufferSubData",
                [ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_ssize_t, ctypes.c_void_p], None)
            if table_size <= self.capacity and glBufferSubData:
                glBufferSubData(GL_SHADER_STORAGE_BUFFER, 0, meta_arr.nbytes, meta_arr.ctypes.data)
            else:
                gl.glBufferData(GL_SHADER_STORAGE_BUFFER, meta_arr.nbytes,
                                meta_arr.ctypes.data, GL_DYNAMIC_DRAW)
                self.capacity = table_size
            self.dirty = False
            snapshot = frozenset(selected_labels) | frozenset(selected_sids)

        self.bind(gl)
        return snapshot

    def bind(self, gl):
        """Bind both buffers at their binding points, and the materials' pictures."""
        gl.glBindBufferBase(GL_SHADER_STORAGE_BUFFER, BINDING_POINT, self.buf_id)
        if self.mat_id:
            gl.glBindBufferBase(GL_SHADER_STORAGE_BUFFER, MATERIAL_BINDING, self.mat_id)
        if self.images.tex_id:
            self.images.bind()

    def destroy(self, gl):
        """Delete the buffers and pictures and forget them. Needs a current GL context.

        `gl` is the renderer's buffer-function table (`r._gl_buf`). The next upload
        allocates and packs a fresh buffer.
        """
        for name in (self.buf_id, self.mat_id):
            if name:
                gl.glDeleteBuffers(1, ctypes.byref(ctypes.c_uint(name)))
        self.images.destroy()
        self.buf_id = self.mat_id = 0
        self.capacity = 0
        self.dirty = True

    def forget_gl(self):
        """Drop the buffer id without deleting it.

        Called when the GL context is re-initialised, where the id no longer
        names anything this process can delete. It does leak the old buffer on
        the driver side if the context is in fact still alive -- that is the
        behaviour this replaced, kept deliberately rather than changed as a
        side effect of moving the code.
        """
        self.images.forget_gl()
        self.buf_id = self.mat_id = 0
        self.capacity = 0
