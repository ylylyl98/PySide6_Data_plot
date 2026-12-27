"""Draw only the axes of a page that changed. The result is the picture that a whole draw gives with the same layout.

What moves with each click, such as a point or the line of a cut, lies over the page. The page below it is kept, so
that these artists move without drawing any axes. A picture for a file never comes from here.
"""
from contextlib import contextmanager
from functools import partial
from math import ceil, floor

_ROOM = 1  # Pixels around an artist, for its soft edges.


def _meet(first, second):
    return any(a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3] for a in first for b in second)


@contextmanager
def _same_ticks(axes):
    """Measuring and drawing an axis asks five times where its ticks are. Meanwhile nothing moves them."""
    known, held = {}, [axis for each in axes for axis in (each.xaxis, each.yaxis) if '_update_ticks' not in axis.__dict__]

    def once(axis, find):
        if axis not in known: known[axis] = find()
        return known[axis]
    for axis in held: axis._update_ticks = partial(once, axis, axis._update_ticks)
    try: yield
    finally:
        for axis in held: del axis._update_ticks


class PartialDraw:
    """Belongs to one canvas. ``over`` returns pairs of axes and an artist that is drawn over the page."""

    def __init__(self, canvas, over):
        self.canvas, self._over = canvas, over
        self._base, self._boxes, self._beside, self._numbers = None, {}, set(), {}
        self._whole, self._changed = True, set()
        self.count = 0  # Draws that left at least one of the axes alone.

    def want(self, changed):
        self._changed.update(changed)

    def want_whole(self):
        """The layout is calculated again, too."""
        self._whole = True

    def _items(self):
        figure = self.canvas.figure
        return [item for item in (*figure.axes, *figure.texts) if item.get_visible()]

    def _areas(self, item, renderer):
        """Boxes with all pixels of this item, also of what the layout leaves out. Several, as a long name leaves much free beside it."""
        from matplotlib.transforms import Bbox
        if not hasattr(item, 'dataLim'): boxes = [item.get_window_extent(renderer)]
        else:
            locator = item.get_axes_locator()
            item.apply_aspect(locator(item, renderer) if locator else None)
            boxes = [item.bbox.padded(renderer.points_to_pixels(5))]  # With the ticks.
            for axis in (item.xaxis, item.yaxis):
                if axis.get_visible(): boxes += self._axis_boxes(item, axis, renderer)
            item._update_title_position(renderer)
            boxes += [text.get_window_extent(renderer) for text in (item.title, *item.texts) if text.get_visible() and text.get_text()]
            boxes += [line.get_window_extent(renderer) for line in item.lines if line.get_visible() and not line.get_clip_on()]
            if legend := item.get_legend(): boxes.append(legend.get_window_extent(renderer))
        return [(floor(box.x0) - _ROOM, floor(box.y0) - _ROOM, ceil(box.x1) + _ROOM, ceil(box.y1) + _ROOM)
                for box in boxes if box is not None and box.width and box.height]

    def _axis_boxes(self, axes, axis, renderer):
        """The numbers, and the name. They stay where they are while the limits do. A whole draw looks again."""
        name = axis.label
        state = (axes.bbox.bounds, tuple(axis.get_view_interval()), axis.get_scale(), axis.get_major_formatter(), name.get_visible(),
                 name.get_text(), name.get_fontsize())
        if self._numbers.get(axis, (None,))[0] != state:
            name.set_visible(False)
            try: boxes = [axis.get_tightbbox(renderer)]
            finally: name.set_visible(state[4])
            if name.get_visible() and name.get_text():
                axis._update_label_position(renderer)
                boxes.append(name.get_window_extent(renderer))
            self._numbers[axis] = state, boxes
        return self._numbers[axis][1]

    @contextmanager
    def _without(self, artists):
        for artist in artists: artist.set_animated(True)
        try: yield
        finally:
            for artist in artists: artist.set_animated(False)

    def _pixels(self, renderer):
        import numpy as np
        return np.asarray(renderer.buffer_rgba())

    def _finish(self, renderer, over):
        self._base = self._pixels(renderer).copy()
        for axes, artist in over:
            if axes.get_visible() and artist.get_visible(): artist.draw(renderer)
        self._whole, self._changed = False, set()

    def draw(self, whole):
        """``whole`` draws and lays out the figure."""
        from matplotlib.backend_bases import DrawEvent
        wanted = not self._whole and self._base is not None and self._asked
        self._asked = False
        over = list(self._over())
        hidden = [artist for _, artist in over]
        if wanted:
            renderer = self.canvas.get_renderer()
            with self._without(hidden): drawn = self._draw_changed(renderer)
            if drawn:
                self._finish(renderer, over)
                self.count += 1
                DrawEvent('draw_event', self.canvas, renderer)._process()
                return
        # The handlers of this draw may ask for the next one.
        self._whole = False
        with self._without(hidden): whole()
        again, changed = self._whole, set(self._changed)
        renderer = self.canvas.get_renderer()
        if over: self._measure(renderer)
        self._finish(renderer, over)
        self._whole = again or not over
        if again: self._changed = changed

    _asked = False

    def ask(self, changed):
        self._asked = True
        self.want(changed)

    def _measure(self, renderer):
        self._numbers = {}
        self._boxes = {item: self._areas(item, renderer) for item in self._items()}
        self._beside = self._pairs(self._boxes)

    @staticmethod
    def _pairs(boxes):
        """The items that have their room partly in common."""
        items = list(boxes)
        return {frozenset((a, b)) for i, a in enumerate(items) for b in items[i + 1:] if _meet(boxes[a], boxes[b])}

    def _draw_changed(self, renderer):
        """False if the changed axes no longer fit into this layout."""
        with _same_ticks(self.canvas.figure.axes): return self._put(renderer)

    def _put(self, renderer):
        from core.typography import apply_figure_font
        pixels, items = self._pixels(renderer), self._items()
        if pixels.shape != self._base.shape or set(items) != set(self._boxes): return False
        changed = [item for item in items if item in self._changed]
        for item in changed: apply_figure_font(item)
        boxes = {**self._boxes, **{item: self._areas(item, renderer) for item in changed}}
        height, width = pixels.shape[:2]
        beyond = lambda areas: max(max(-left, -bottom, right - width, top - height) for left, bottom, right, top in areas)
        if any(beyond(boxes[item]) > max(_ROOM, beyond(self._boxes[item])) for item in changed): return False
        if self._pairs(boxes) - self._beside: return False
        # What shares pixels with a changed item is drawn again with it.
        redrawn, waiting, areas = set(), list(changed), []
        while waiting:
            item = waiting.pop()
            if item in redrawn: continue
            redrawn.add(item)
            own = [*self._boxes[item], *boxes[item]]
            areas += own
            waiting += [other for other in items if other not in redrawn and _meet(own, boxes[other])]
        pixels[:] = self._base
        blank = self._blank(renderer)
        for left, bottom, right, top in set(areas):
            pixels[max(0, height - top):max(0, height - bottom), max(0, left):max(0, right)] = blank
        for item in sorted((item for item in items if item in redrawn), key=lambda item: item.zorder): item.draw(renderer)
        self._boxes = boxes
        return True

    def _blank(self, renderer):
        """The color of the page as the renderer writes it."""
        from matplotlib.backends.backend_agg import RendererAgg
        import numpy as np
        color = self.canvas.figure.get_facecolor()
        if getattr(self, '_paper', (None,))[0] != color:
            small = RendererAgg(8, 8, renderer.dpi)
            context = small.new_gc()
            from matplotlib.path import Path
            from matplotlib.transforms import IdentityTransform
            context.set_linewidth(0)
            small.draw_path(context, Path([(-9, -9), (99, -9), (99, 99), (-9, 99), (-9, -9)]), IdentityTransform(), color)
            self._paper = color, np.asarray(small.buffer_rgba())[4, 4].copy()
        return self._paper[1]
