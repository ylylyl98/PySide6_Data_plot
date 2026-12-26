"""Bounded caches for interactive slice playback; preview never encodes video."""
from dataclasses import replace
from .spectral_cache import SpectralSliceCache

from .spectral_movie import (_check_cancel, MovieFrameRenderer, resolve_sequence_view,
                            timeline)


def preview_dimensions(options):
    scale = min(1., 960 / max(options.width, options.height))
    return tuple(max(2, round(value * scale / 2) * 2) for value in (options.width, options.height))


class SpectralPreviewSession(SpectralSliceCache):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.renderer = MovieFrameRenderer()

    def close(self):
        self.renderer.close()
        super().close()

    def frame(self, value, view, options, cancel=None, *, as_png=False):
        _check_cancel(cancel)
        width, height = preview_dimensions(options)
        key = (float(value), width, height, tuple(view['xlim']), tuple(view['ylim']),
               tuple(view['clim']) if view['clim'] is not None else None,
               options.cmap, options.x_reverse, options.y_reverse, view.get('title_precision', 6), view.get('title_reference'))
        def render():
            image = self.renderer.render(self.get_cut(value), view, replace(options, width=width, height=height))
            _check_cancel(cancel)
            return image
        image = self.cached_frame(key, render, as_png=as_png)
        _check_cancel(cancel)
        return image

    def prepare(self, values, options, ranges, colors, progress=None, cancel=None):
        options.validate()
        view = resolve_sequence_view(self.get_cut, values, ranges, options.color_mode, colors,
                                     progress, cancel, self.statistics)
        value = view['values'][timeline(len(view['values']), options)[0][0]]
        image = self.frame(value, view, options, cancel)
        return dict(session=self, view=view, options=vars(options), image=image, value=value)
