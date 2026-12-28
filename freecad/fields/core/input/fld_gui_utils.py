# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""UI utilities and custom widgets for the Fields workbench."""

from PySide import QtCore, QtGui, QtWidgets
from freecad.fields.core import fld_logger
from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip, set_param_key


class _ExpressionBoxMixin:
    """A number box that also accepts `=<expression>` text.

    "=" alone is still being typed (Intermediate); "=" and a name is a finished expression
    (Acceptable), so Enter reaches editingFinished. `valueFromText` keeps the typed text in
    `_typed_expr` and returns the current value, so Qt does not replace the text with a number;
    the owner reads `_typed_expr` in its editingFinished handler and clears it. Any other text is
    parsed as a number as usual.

    Expression API (shared by `DynamicLimitSlider` and any binder): `expressionTyped(text)` on
    finishing an "=" text (no `valueChanged`); while driven, a plain number emits
    `expressionCleared(v)` before `valueChanged(v)` and frees the box; `setDriven`/`isDriven`.
    The box handles its own signals only; an owner that reads `_typed_expr` (a graph card's
    `_field_spin`) keeps its own editingFinished path and does not connect to these signals.
    """

    expressionTyped = QtCore.Signal(str)
    expressionCleared = QtCore.Signal(float)

    _expr_action = None   # FreeCAD's f(x) action while driven; see show_driven
    _typed_expr = None    # the "=" text Qt is about to replace; read by the owner's finished()
    _expr_pending = False  # an "=" text parsed and not yet reported by expressionTyped
    _driven = False
    _user_edit = False    # set while a typed number or a step is being applied
    _free_tip = ""        # the tooltip to restore when no longer driven
    _lock_when_driven = False   # True: a driven box ignores stepBy (a graph card's boxes)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Connected first, so these run before any owner's slots on the same signals.
        self.valueChanged.connect(self._on_value_changed)
        self.editingFinished.connect(self._on_editing_finished)

    def isDriven(self):
        """True while an expression drives the value."""
        return self._driven

    def setDriven(self, text, value=None):
        """Mark the box driven by `text` showing `value`, or (falsy `text`) free again.

        The box stays editable (the only place to change the expression). Emits nothing.
        """
        if text:
            if not self._driven:
                self._free_tip = self.toolTip()
            show_driven(self, text)
        elif self._driven:
            # Freeing a box that was never driven leaves its mark and tooltip alone.
            show_driven(self, None)
            self.setToolTip(self._free_tip)
        self._driven = bool(text)
        if value is not None:
            self.blockSignals(True)
            try:
                self.setValue(self._box_value(value))
            finally:
                self.blockSignals(False)

    def _box_value(self, value):
        """`value` as this box takes it (the float box: as is)."""
        return value

    def _on_value_changed(self, v):
        user, self._user_edit = self._user_edit, False
        if self._driven and user:
            # Only a user edit frees the box; a programmatic setValue keeps the expression.
            # The binder hears the expression go before it hears the number.
            self.expressionCleared.emit(float(v))
            self.setDriven(None)

    def _on_editing_finished(self):
        # Qt has already replaced an "=" text by the box's value; valueFromText kept the text.
        self._user_edit = False   # a parse that changed nothing must not arm the next setValue
        if self._expr_pending:
            self._expr_pending = False
            text = self._typed_expr
            if text and text.startswith("="):
                self.expressionTyped.emit(text)

    def validate(self, text, pos):
        # "=" alone is still being typed; "=" and a name is a finished expression,
        # Acceptable so that Enter reaches editingFinished.
        stripped = text.lstrip()
        if stripped.startswith("="):
            state = (QtGui.QValidator.Acceptable if stripped[1:].strip()
                     else QtGui.QValidator.Intermediate)
            return (state, text, pos)
        return super().validate(text, pos)

    def fixup(self, text):
        if text.lstrip().startswith("="):
            return text
        return super().fixup(text)

    def valueFromText(self, text):
        if text.lstrip().startswith("="):
            self._typed_expr = text.strip()
            self._expr_pending = True
            return self.value()
        self._user_edit = True   # a typed number; a programmatic setValue never parses text
        return super().valueFromText(text)

    def stepBy(self, steps):
        if self._driven and self._lock_when_driven:
            return   # driven means locked: the wheel and arrows leave it alone
        self._user_edit = True   # arrows, wheel and Up/Down keys
        try:
            super().stepBy(steps)
        finally:
            self._user_edit = False


class ExpressionDoubleSpinBox(_ExpressionBoxMixin, QtWidgets.QDoubleSpinBox):
    """The float number box; see `_ExpressionBoxMixin`."""

    expressionTyped = QtCore.Signal(str)
    expressionCleared = QtCore.Signal(float)


class ExpressionSpinBox(_ExpressionBoxMixin, QtWidgets.QSpinBox):
    """The integer number box; `expressionCleared` carries `float(v)`."""

    expressionTyped = QtCore.Signal(str)
    expressionCleared = QtCore.Signal(float)

    def _box_value(self, value):
        # QSpinBox.setValue refuses a float under PySide6; an evaluated expression is a float.
        return int(round(value))


def show_driven(spin, text):
    """Mark `spin` driven by `text` (FreeCAD's bound-expression icon at the trailing edge, tooltip
    "=text"), or clear the mark when `text` is falsy. Idempotent: one icon action at most."""
    action = getattr(spin, "_expr_action", None)
    if text:
        spin.setToolTip(f"={text}")
        if action is None:
            spin._expr_action = spin.lineEdit().addAction(
                QtGui.QIcon(":/icons/bound-expression.svg"), QtWidgets.QLineEdit.TrailingPosition)
    else:
        spin.setToolTip("")
        if action is not None:
            spin.lineEdit().removeAction(action)
            action.deleteLater()
            spin._expr_action = None


class _DynamicLimitSliderBase(QtWidgets.QWidget):
    """Shared body of `DynamicLimitSlider` (float) and `DynamicLimitIntSlider`
    (int) -- displays a spinbox on the left representing the lower limit, a
    slider in the middle representing the current value, a spinbox on the
    right representing the upper limit, and a bold value spinbox at the far
    left. Changing the limit spinboxes updates the slider's range in real
    time. The value spinbox is where a value is typed; it ignores the limits.

    Subclasses set `_is_int` and declare their own `valueChanged`/
    `limitsChanged` Qt Signal -- a Signal's element type is fixed at class
    definition and can't be parameterized here, so that part alone stays
    per-subclass. Everything else -- layout, both spinboxes, the
    QSlider, and every handler -- lives in this base.

    `_is_int` branches in exactly two places that are a real algorithmic
    difference, not just formatting: the float slider maps a fixed
    `0.._STEPS` virtual range proportionally into `[min, max]` (so a float
    range's granularity doesn't depend on its span), while the int slider's
    QSlider range IS `[min, max]` directly (so a value step is one QSlider
    position) -- see `_update_slider_position`/`_on_slider_moved`.
    `_on_slider_pressed`/`_on_slider_released` are the same for both.
    """

    _STEPS = 1000
    _is_int = False
    # A drag of the slider handle, press to release: a panel opens one undo step on the
    # first and closes it on the second (see `FldSdfModifierToolBase._wire_drag_steps`).
    dragStarted = QtCore.Signal()
    dragFinished = QtCore.Signal()
    # Expression mode (`expressions=True`): the value box took `=<text>` / a plain number
    # replaced a driven value (emitted before `valueChanged`).
    expressionTyped = QtCore.Signal(str)
    expressionCleared = QtCore.Signal(float)

    def __init__(self, value, min_val, max_val, step, decimals=3, parent=None, expressions=False,
                 *, key=None):
        # QtWidgets.QWidget may resolve to `object` itself under a headless
        # test stub that mocks PySide out entirely; object.__init__() takes no
        # args, so passing `parent` there would raise.
        if QtWidgets.QWidget is not object:
            super().__init__(parent)
        else:
            super().__init__()
        if key is not None:
            set_param_key(self, key)
        self._value = int(value) if self._is_int else value
        self._updating = False

        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)

        self._step = step
        self._decimals = decimals

        self._min_spin = self._make_limit_spin(
            min_val,
            rich_tooltip(
                "_DynamicLimitSliderBase",
                QT_TRANSLATE_NOOP(
                    "_DynamicLimitSliderBase",
                    "Lowest value the slider reaches. Values below it are clamped.",
                ),
            ),
            width=52, buttons=False,
        )

        self._slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        if not self._is_int:
            self._slider.setRange(0, self._STEPS)

        self._max_spin = self._make_limit_spin(
            max_val,
            rich_tooltip(
                "_DynamicLimitSliderBase",
                QT_TRANSLATE_NOOP(
                    "_DynamicLimitSliderBase",
                    "Highest value the slider reaches. Values above it are clamped.",
                ),
            ),
            width=52, buttons=False,
        )

        self._value_spin = self._make_limit_spin(
            self._value,
            rich_tooltip(
                "_DynamicLimitSliderBase",
                QT_TRANSLATE_NOOP(
                    "_DynamicLimitSliderBase",
                    "Current value. Type any number; it may lie outside the limits.",
                ),
            ),
            spin_cls=((ExpressionSpinBox if self._is_int else ExpressionDoubleSpinBox)
                      if expressions else None),
        )
        self._value_spin.setKeyboardTracking(False)
        f = self._value_spin.font()
        f.setBold(True)
        self._value_spin.setFont(f)
        if key:
            # The inner controls get their own names, so a script finds them by key.
            for suffix, inner in (("value", self._value_spin), ("min", self._min_spin),
                                  ("max", self._max_spin)):
                inner.setObjectName(f"fld_{key}_{suffix}")
                inner.setAccessibleName(f"{key} {suffix}")

        self._slider.setMinimumWidth(60)
        lay.addWidget(self._value_spin)
        lay.addSpacing(6)
        lay.addWidget(self._min_spin)
        lay.addWidget(self._slider, 1)
        lay.addWidget(self._max_spin)

        # Initialize value and slider position
        self._update_slider_position()

        self._slider.valueChanged.connect(self._on_slider_moved)
        self._slider.sliderPressed.connect(self._on_slider_pressed)
        self._slider.sliderReleased.connect(self._on_slider_released)
        self._min_spin.valueChanged.connect(lambda v: self._on_limit_changed(True, v))
        self._max_spin.valueChanged.connect(lambda v: self._on_limit_changed(False, v))
        self._value_spin.valueChanged.connect(self._on_value_typed)
        if expressions:
            # The box does the expression work; the slider forwards it and locks the handle.
            self._value_spin.expressionTyped.connect(self._on_box_typed)
            self._value_spin.expressionCleared.connect(self._on_box_cleared)

    def isDriven(self):
        """True while an expression drives the value (handle and limits locked)."""
        return self._value_spin.isDriven()

    def setDriven(self, text, value=None):
        """Mark the slider driven by `text` showing `value`, or (falsy `text`) free again.

        Driven: the value box shows `value` with the f(x) icon (`_ExpressionBoxMixin.setDriven`),
        and the handle and both limit boxes are disabled. Free: the mark goes and they are
        enabled. Emits nothing.
        """
        self._value_spin.setDriven(text)
        self._lock_handle(bool(text))
        if value is not None:
            self.setValue(value)

    def _lock_handle(self, locked):
        for w in (self._slider, self._min_spin, self._max_spin):
            w.setEnabled(not locked)

    def _on_box_typed(self, text):
        self.expressionTyped.emit(text)

    def _on_box_cleared(self, v):
        self._lock_handle(False)
        self.expressionCleared.emit(v)

    def _make_limit_spin(self, initial_value, tooltip, width=72, buttons=True, spin_cls=None):
        if spin_cls is None:
            spin_cls = QtWidgets.QSpinBox if self._is_int else QtWidgets.QDoubleSpinBox
        spin = spin_cls()
        spin.setRange(-999999, 999999)
        spin.setValue(int(initial_value) if self._is_int else initial_value)
        spin.setSingleStep(int(self._step) if self._is_int else self._step)
        if not self._is_int:
            spin.setDecimals(self._decimals)
        spin.setFixedWidth(width)
        if not buttons:
            spin.setButtonSymbols(QtWidgets.QAbstractSpinBox.NoButtons)
        spin.setToolTip(tooltip)
        return spin

    def _format_tooltip(self):
        return f"Value: {self._value}" if self._is_int else f"Value: {self._value:.3f}"

    def _update_slider_position(self):
        """Updates the slider's handle position based on self._value and current limits."""
        min_v = self._min_spin.value()
        max_v = self._max_spin.value()
        self._slider.blockSignals(True)
        if self._is_int:
            self._slider.setRange(min_v, max_v)
            self._slider.setValue(max(min_v, min(max_v, self._value)))
        else:
            if max_v <= min_v:
                pos = 0
            else:
                pos = int(round((self._value - min_v) / (max_v - min_v) * self._STEPS))
                pos = max(0, min(self._STEPS, pos))
            self._slider.setValue(pos)
        self._slider.blockSignals(False)
        self._slider.setToolTip(self._format_tooltip())
        self._sync_value_spin()

    def _sync_value_spin(self):
        self._value_spin.blockSignals(True)
        self._value_spin.setValue(self._value)
        self._value_spin.blockSignals(False)

    def _on_value_typed(self, v):
        """Callback when a value is typed into the value spin box; ignores the limits."""
        if self._updating:
            return
        self._updating = True
        try:
            self._value = int(v) if self._is_int else v
            self._update_slider_position()
            self.valueChanged.emit(self._value)
        except Exception as e:
            fld_logger.error(f"Error in {type(self).__name__}._on_value_typed: {e}")
        finally:
            self._updating = False

    def _on_slider_moved(self, pos):
        """Callback when the QSlider is dragged."""
        if self._updating:
            return
        self._updating = True
        try:
            if self._is_int:
                self._value = pos
            else:
                min_v = self._min_spin.value()
                max_v = self._max_spin.value()
                self._value = min_v + (max_v - min_v) * pos / self._STEPS
            self._slider.setToolTip(self._format_tooltip())
            self._sync_value_spin()
            self.valueChanged.emit(self._value)
        except Exception as e:
            fld_logger.error(f"Error in {type(self).__name__}._on_slider_moved: {e}")
        finally:
            self._updating = False

    def _on_slider_pressed(self):
        self.dragStarted.emit()
        try:
            from freecad.fields.core.render.fld_scene_voxel_renderer import FldSceneVoxelRenderer, _RS_INTERACTIVE
            FldSceneVoxelRenderer.get_instance()._render_state = _RS_INTERACTIVE
        except Exception as e:
            fld_logger.debug(f"Failed to set interactive render state: {e}")

    def _on_slider_released(self):
        try:
            from freecad.fields.core.render.fld_scene_voxel_renderer import FldSceneVoxelRenderer, _RS_QUALITY
            FldSceneVoxelRenderer.get_instance()._render_state = _RS_QUALITY
            import FreeCADGui
            view = FreeCADGui.activeView()
            if view:
                view.redraw()
        except Exception as e:
            fld_logger.debug(f"Failed to restore quality render state: {e}")
        finally:
            self.dragFinished.emit()

    def _on_limit_changed(self, is_min, new_val):
        """Callback when either limit spinbox is modified; enforces min <= max
        by dragging the other spinbox along, then re-derives the slider position."""
        if self._updating:
            return
        self._updating = True
        try:
            if is_min:
                min_v, max_v = new_val, self._max_spin.value()
                if max_v < min_v:
                    self._max_spin.blockSignals(True)
                    self._max_spin.setValue(min_v)
                    self._max_spin.blockSignals(False)
                    max_v = min_v
            else:
                min_v, max_v = self._min_spin.value(), new_val
                if min_v > max_v:
                    self._min_spin.blockSignals(True)
                    self._min_spin.setValue(max_v)
                    self._min_spin.blockSignals(False)
                    min_v = max_v

            self._update_slider_position()
            self.limitsChanged.emit(min_v, max_v)
        except Exception as e:
            fld_logger.error(f"Error in {type(self).__name__}._on_limit_changed: {e}")
        finally:
            self._updating = False

    def value(self):
        """Returns the current value of the slider."""
        return self._value

    def setValue(self, v):
        """Sets the current value of the slider.

        This sets the value regardless of the current limits.
        """
        try:
            self._value = int(v) if self._is_int else v
            self._update_slider_position()
        except Exception as e:
            fld_logger.error(f"Error in {type(self).__name__}.setValue: {e}")

    def setLimits(self, min_v, max_v):
        """Sets the min and max limits of the slider."""
        try:
            self._updating = True
            self._min_spin.blockSignals(True)
            self._min_spin.setValue(int(min_v) if self._is_int else min_v)
            self._min_spin.blockSignals(False)

            self._max_spin.blockSignals(True)
            self._max_spin.setValue(int(max_v) if self._is_int else max_v)
            self._max_spin.blockSignals(False)
            self._updating = False

            self._update_slider_position()
        except Exception as e:
            fld_logger.error(f"Error in {type(self).__name__}.setLimits: {e}")

    def blockSignals(self, b):
        """Blocks or unblocks signals for this widget and all child widgets."""
        super().blockSignals(b)
        self._min_spin.blockSignals(b)
        self._max_spin.blockSignals(b)
        self._value_spin.blockSignals(b)
        self._slider.blockSignals(b)


class DynamicLimitSlider(_DynamicLimitSliderBase):
    """A custom float slider with adjustable endpoints.

    This widget displays a spinbox on the left representing the lower limit,
    a slider in the middle representing the current value, a spinbox on the
    right representing the upper limit, and a bold value spinbox at the far
    left where a value can be typed (it ignores the limits). Changing the
    limit spinboxes updates the slider's range in real time.
    """

    valueChanged = QtCore.Signal(float)
    limitsChanged = QtCore.Signal(float, float)
    _is_int = False

    def __init__(self, value, min_val, max_val, step=0.1, decimals=3, parent=None,
                 expressions=False, *, key=None):
        """Initializes the DynamicLimitSlider.

        Args:
            value (float): The initial value of the slider.
            min_val (float): The initial lower limit (left spinbox).
            max_val (float): The initial upper limit (right spinbox).
            step (float): The step size for spinboxes.
            decimals (int): Number of decimals for spinbox display.
            parent (QWidget, optional): Parent widget.
            expressions (bool): The value box accepts `=<expression>`; see `setDriven`.
        """
        super().__init__(value, min_val, max_val, step, decimals=decimals, parent=parent,
                         expressions=expressions, key=key)


class DynamicLimitIntSlider(_DynamicLimitSliderBase):
    """A custom integer slider with adjustable endpoints.

    This widget displays a spinbox on the left representing the lower limit,
    a slider in the middle representing the current value, a spinbox on the
    right representing the upper limit, and a bold value spinbox at the far
    left where a value can be typed (it ignores the limits). Changing the
    limit spinboxes updates the slider's range in real time.
    """

    valueChanged = QtCore.Signal(int)
    limitsChanged = QtCore.Signal(int, int)
    _is_int = True

    def __init__(self, value, min_val, max_val, step=1, parent=None, expressions=False, *,
                 key=None):
        super().__init__(value, min_val, max_val, step, parent=parent, expressions=expressions,
                         key=key)


class NumericLineEdit(QtWidgets.QLineEdit):
    """A plain (unitless) line edit whose value can be nudged with the mouse wheel."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.step = 0.1
        self._text = str(args[0]) if args else ""

    def setText(self, val):
        self._text = str(val)
        try:
            super().setText(str(val))
        except Exception as exc:  # safe: base setText may fail in headless/mock
            fld_logger.debug(f"[fld_gui_utils] setText failed: {exc}")
            pass

    def text(self):
        try:
            t = super().text()
            if isinstance(t, str):
                return t
        except Exception as exc:  # safe: base text() may fail in headless/mock; falls back to _text
            fld_logger.debug(f"[fld_gui_utils] text query failed: {exc}")
            pass
        return getattr(self, "_text", "")

    def wheelEvent(self, event):
        try:
            dy = event.angleDelta().y()
        except AttributeError:
            dy = event.delta()
        if dy == 0:
            event.ignore()
            return
        try:
            val = float(self.text())
            val += self.step if dy > 0 else -self.step
            self.setText(f"{val:.3f}")
            self.editingFinished.emit()
        except Exception as e:
            fld_logger.debug(f"NumericLineEdit.wheelEvent: Failed to apply wheel step: {e}")
        event.accept()



class CompactVector3Widget(QtWidgets.QWidget):
    """A compact horizontal layout widget for entering 3D coordinates (X, Y, Z)."""
    valuesChanged = QtCore.Signal(float, float, float)

    def __init__(self, step=0.1, decimals=3, parent=None, *, key=None, label="", suffix=""):
        """`label` names each axis input for accessibility ("<label> X"). `suffix` (e.g. " mm")
        is shown as a small label after each input; the line edits stay plain numbers."""
        super().__init__(parent)
        if key is not None:
            set_param_key(self, key)
        self.step = step
        self.decimals = decimals
        self.label = label
        self.suffix = suffix
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)

        self.x_input = NumericLineEdit()
        self.x_input.step = step
        self.y_input = NumericLineEdit()
        self.y_input.step = step
        self.z_input = NumericLineEdit()
        self.z_input.step = step

        for lbl_text, inp in [("X:", self.x_input), ("Y:", self.y_input), ("Z:", self.z_input)]:
            lbl = QtWidgets.QLabel(lbl_text)
            lbl.setStyleSheet("font-weight: bold; color: palette(text);")
            lay.addWidget(lbl)
            lay.addWidget(inp, 1)
            if suffix:
                lay.addWidget(QtWidgets.QLabel(suffix.strip()))
            if label:
                inp.setAccessibleName(f"{label} {lbl_text.rstrip(':')}")
            inp.editingFinished.connect(self._on_editing_finished)

    def _on_editing_finished(self):
        try:
            x, y, z = self.values()
            self.valuesChanged.emit(x, y, z)
        except Exception as e:
            fld_logger.debug(f"CompactVector3Widget._on_editing_finished: {e}")

    @staticmethod
    def _parse_float(text):
        try:
            return float(text or 0.0)
        except ValueError:
            return 0.0

    def values(self):
        return (self._parse_float(self.x_input.text()),
                self._parse_float(self.y_input.text()),
                self._parse_float(self.z_input.text()))

    def setValues(self, x, y, z):
        self.x_input.blockSignals(True)
        self.y_input.blockSignals(True)
        self.z_input.blockSignals(True)
        self.x_input.setText(f"{float(x):.{self.decimals}f}")
        self.y_input.setText(f"{float(y):.{self.decimals}f}")
        self.z_input.setText(f"{float(z):.{self.decimals}f}")
        self.x_input.blockSignals(False)
        self.y_input.blockSignals(False)
        self.z_input.blockSignals(False)

    def blockSignals(self, b):
        super().blockSignals(b)
        self.x_input.blockSignals(b)
        self.y_input.blockSignals(b)
        self.z_input.blockSignals(b)


class CollapsibleSection(QtWidgets.QWidget):
    """A custom widget representing a collapsible section with a form layout."""

    def __init__(self, title="", parent=None, expanded=True, *, key=None):
        super().__init__(parent)

        # Main vertical layout
        self.main_layout = QtWidgets.QVBoxLayout(self)
        self.main_layout.setContentsMargins(0, 0, 0, 8)
        self.main_layout.setSpacing(0)

        # Toggle button
        self.toggle_button = QtWidgets.QToolButton()
        # In QToolButton text, '&' is interpreted as an accelerator mnemonic. Escape it to display as '&'.
        display_title = title.replace("&", "&&") if "&&" not in title else title
        self.toggle_button.setText(display_title)
        if key is not None:
            set_param_key(self.toggle_button, key)
        self.toggle_button.setCheckable(True)
        self.toggle_button.setChecked(True)
        self.toggle_button.setToolButtonStyle(QtCore.Qt.ToolButtonTextBesideIcon)
        self.toggle_button.setArrowType(QtCore.Qt.DownArrow)
        self.toggle_button.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Preferred)

        self.toggle_button.setStyleSheet("""
            QToolButton {
                background-color: rgba(128, 128, 128, 40);
                border: 1px solid palette(mid);
                border-radius: 4px;
                font-weight: bold;
                padding: 6px;
                text-align: left;
            }
            QToolButton:hover {
                background-color: palette(highlight);
                color: palette(highlighted-text);
                border-color: palette(highlight);
            }
            QToolButton:checked {
                border-bottom-left-radius: 0px;
                border-bottom-right-radius: 0px;
                background-color: rgba(128, 128, 128, 60);
            }
        """)

        # Content widget
        self.content_area = QtWidgets.QWidget()
        self.content_area.setObjectName("content_area")
        self.content_area.setStyleSheet("""
            QWidget#content_area {
                background-color: transparent;
                border: 1px solid palette(mid);
                border-top: none;
                border-bottom-left-radius: 4px;
                border-bottom-right-radius: 4px;
            }
        """)

        self.content_layout = QtWidgets.QFormLayout(self.content_area)
        self.content_layout.setContentsMargins(12, 10, 12, 10)
        self.content_layout.setSpacing(8)

        self.main_layout.addWidget(self.toggle_button)
        self.main_layout.addWidget(self.content_area)

        self.toggle_button.clicked.connect(self.toggle)
        if not expanded:
            self.setExpanded(False)

    def toggle(self, checked=None):
        if checked is None:
            checked = self.toggle_button.isChecked()
        if checked:
            self.toggle_button.setArrowType(QtCore.Qt.DownArrow)
            self.content_area.setVisible(True)
        else:
            self.toggle_button.setArrowType(QtCore.Qt.RightArrow)
            self.content_area.setVisible(False)

    def setExpanded(self, expanded):
        self.toggle_button.setChecked(expanded)
        self.toggle(expanded)

    def addRow(self, label, widget):
        self.content_layout.addRow(label, widget)
