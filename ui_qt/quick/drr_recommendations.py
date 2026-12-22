"""Explicit display suggestions; never alter processing or source measurements."""
from dataclasses import replace


class DrrRecommendationsMixin:
    def _init_recommendations(self):
        self._recommend_strength = 1
        self._recommend_status = {}
        self._preview_geometry_edited = False
        self._preview_auto_regions = False

    def _recommendation_snapshot(self, state):
        loaded = not self._closed and self._raw is not None
        state['choices']['recommendStrength'] = dict(
            index=self._recommend_strength, enabled=loaded, visible=True,
            options=[dict(text=name, enabled=True) for name in
                     ('Gentle', 'Standard', 'Strong', 'Maximum')],
            accessibleName='Weak feature contrast',
            tooltip='Choose contrast, then click Weak features. Stronger contrast saturates more signal.')
        state['actions']['recommend.x'] = dict(
            text='Trim empty X edges', enabled=loaded,
            tooltip='Suggest an energy range from the full data. Keeps all scan rows and fixed limits; Auto X restores the full extent.')
        for product in ('raw', 'second'):
            enabled = loaded and (product == 'raw' or self._second is not None)
            for side in (None, 'left', 'middle', 'right'):
                suffix = product + ('.' + side if side else '')
                for mode, label in (('overall', 'Overall'), ('weak', 'Weak features')):
                    state['actions']['recommend.' + mode + '.' + suffix] = dict(
                        text=label, enabled=enabled,
                        tooltip=('Apply suggested color limits to this region. Retains Fix and the selected colormap.'
                                 + (' Uses background contrast and turns Center Zero off.' if mode == 'weak' else '')))
        for key, message in self._recommend_status.items():
            state['texts']['recommend.' + key] = dict(text=message, visible=bool(message))

    def _preview_geometry_available(self):
        memory = self._memory
        return (not self._closed and not self.editing and not self._figure_mode
                and self._raw is not None and self._second is not None
                and not self._choices['regionCount'] and not self._flags['memory.lock_x']
                and not self._preview_geometry_edited and memory.pending is None
                and ('choices', 'regionCount') not in memory.borrowed
                and not any(self._flags.get('fix.' + key)
                            or key in memory.protected and key not in memory.preview_trimmed
                            for key in memory.GEOMETRY))

    def apply_preview_trim(self) -> bool:
        """Narrow only empty outer energy margins shared by both products."""
        memory = self._memory
        if not self._preview_geometry_available() or memory.viewport or memory.preview_trimmed:
            return False
        from core.display_recommendations import recommend_x_range

        limits = self._preview_statistic("trim", lambda: recommend_x_range((self._raw, self._second)))
        if limits is None:
            return False
        low = max(self._numbers['axis.xmin'], self._quantize('axis.xmin', limits[0]))
        high = min(self._numbers['axis.xmax'], self._quantize('axis.xmax', limits[1]))
        if low >= high or (low, high) == (self._numbers['axis.xmin'], self._numbers['axis.xmax']):
            return False
        for key, value in (('axis.xmin', low), ('axis.xmax', high)):
            if value != self._numbers[key]:
                memory._borrow('numbers', key, value, origin='preview')
                memory.preview_trimmed.add(key)
        self.refresh()
        return True

    def apply_lit_range(self, limits) -> bool:
        """Leave out both steep raw-intensity edges, also from a remembered range.

        Fixed limits, locked axes and region boundaries are never overridden.
        """
        memory = self._memory
        if (limits is None or self._closed or self.editing or self._figure_mode or self._raw is None
                or self._flags['memory.lock_x'] or memory.pending is not None):
            return False
        low, high = self._numbers['axis.xmin'], self._numbers['axis.xmax']
        if not self._flags['fix.axis.xmin']:
            low = max(low, self._quantize('axis.xmin', limits[0]))
        if not self._flags['fix.axis.xmax']:
            high = min(high, self._quantize('axis.xmax', limits[1]))
        boundaries = [self._numbers[f'boundary.x{i}'] for i in range(self._choices['regionCount'])]
        if low >= high or any(not low < value < high for value in boundaries):
            return False
        changed = False
        for key, value in (('axis.xmin', low), ('axis.xmax', high)):
            if value != self._numbers[key]:
                remembered = key in memory.protected and key not in memory.preview_trimmed
                memory._borrow('numbers', key, value, origin='preview')
                if not remembered:
                    memory.preview_trimmed.add(key)
                changed = True
        view = memory.viewport.get('xlim')
        if view is not None:
            clipped = max(view[0], low), min(view[1], high)
            if clipped[0] < clipped[1] and clipped != tuple(view):
                memory.viewport['xlim'] = clipped
                changed = True
        if changed:
            self.refresh()
        return changed

    def apply_preview_regions(self) -> tuple[float, ...]:
        """Borrow a D2E-derived layout until the next selection or explicit edit."""
        memory = self._memory
        if (not self._preview_geometry_available() or self._flags['log'] or not self._second_auto_scale
                or any(self._flags.get('fix.' + key) or key in memory.protected for key in memory.RANGE_NUMBERS)):
            return ()
        from core.display_recommendations import recommend_d2e_regions

        xlim = memory.viewport.get('xlim', (self._numbers['axis.xmin'], self._numbers['axis.xmax']))
        ylim = memory.viewport.get('ylim', (self._numbers['axis.ymin'], self._numbers['axis.ymax']))
        proposed = self._preview_statistic(("regions", tuple(xlim), tuple(ylim)),
            lambda: recommend_d2e_regions(self._second, xlim=xlim, ylim=ylim))
        boundaries = {f'boundary.x{i}': self._quantize(f'boundary.x{i}', value)
                      for i, value in enumerate(proposed)}
        if not boundaries:
            return ()
        # Both products share region geometry. Validate rounding before
        # borrowing anything.
        from core.plotting import resolve_split_boundary

        cuts = tuple(boundaries.values())
        low = max(min(xlim), self._numbers['axis.xmin'])
        high = min(max(xlim), self._numbers['axis.xmax'])
        try:
            for cube in (self._raw, self._second):
                snapped = [resolve_split_boundary(cube.energy, cut)[1] for cut in cuts]
                if any(a >= b for a, b in zip([low, *snapped], [*snapped, high])):
                    return ()
        except ValueError:
            return ()
        memory._borrow('choices', 'regionCount', len(cuts), origin='preview')
        for key, value in boundaries.items():
            memory._borrow('numbers', key, value, origin='preview')
        self._preview_auto_regions = True
        # A newly visible band can still carry limits from a previous scan.
        self._auto_product('raw', all_regions=True, stale_only=True)
        self.refresh()
        return cuts

    def apply_region_preset(self, items) -> tuple[float, ...]:
        """Use boundaries a person confirmed, or one region. For automatic saves."""
        from core.drr_region_presets import choose

        memory = self._memory
        for key in ('x0', 'x1'):
            memory._borrow('flags', 'fix.boundary.' + key, False, origin='preview')
        memory._borrow('choices', 'regionCount', 0, origin='preview')
        cubes = [cube for cube in (self._raw, self._second) if cube is not None]
        xlim = memory.viewport.get('xlim', (self._numbers['axis.xmin'], self._numbers['axis.xmax']))
        cuts = choose(items, xlim, [cube.energy for cube in cubes]) if items and cubes else ()
        cuts = tuple(self._quantize(f'boundary.x{i}', value) for i, value in enumerate(cuts))
        if cuts:
            memory._borrow('choices', 'regionCount', len(cuts), origin='preview')
            memory._borrow('flags', 'boundary.show', True, origin='preview')
            for i, value in enumerate(cuts):
                memory._borrow('numbers', f'boundary.x{i}', value, origin='preview')
        self.refresh()
        return cuts

    def apply_preview_contrast(self) -> int:
        """Scale visible D2E regions without making manual edits."""
        if self._closed or self.editing or self._second is None or self._figure_mode:
            return 0
        sides = ((None,), ('left', 'right'), ('left', 'middle', 'right'))[self._choices['regionCount']]
        if sides == (None,) and not self._second_auto_scale:
            return 0
        updated = 0
        for side in sides:
            try:
                updated += self._recommend_colors('overall', 'second', side, preview=True)
            except (ValueError, IndexError):
                # A fully fixed or empty region need not block its neighbours.
                continue
        if updated:
            self.refresh()
        return updated

    def _recommend_colors(self, mode, product, side=None, *, preview=False):
        import numpy as np
        from core.display_recommendations import _selection, overall_limits, recommend_color_bounds
        from core.plotting import split_region_slices

        cube = self._raw if product == 'raw' else self._second
        if cube is None:
            return False
        xlim, ylim = self._color_view(product, live=not preview)
        count = self._choices['regionCount'] + 1
        if side is not None:
            sides = ('left', 'right') if count == 2 else ('left', 'middle', 'right')
            if count == 1 or side not in sides:
                return False
            slices, _ = split_region_slices(cube.energy, self._split_scale(product),
                                           (self._numbers['axis.xmin'], self._numbers['axis.xmax']))
            section = slices[sides.index(side)]
            cube = replace(cube, energy=cube.energy[section], Z=cube.Z[:, section])
        elif count > 1:
            return False  # A split view uses explicit per-region commands.
        prefix = product + '.' + (side + '_' if side else '')
        keys = (prefix + 'vmin', prefix + 'vmax')
        unlocked = [key for key in keys if not self._flags.get('fix.' + key, False)
                    and not (preview and key in self._memory.protected)]
        if not unlocked:
            raise ValueError('Both color limits are fixed. Release a Fix to apply a recommendation.')
        _, _, visible = _selection(cube, xlim, ylim)
        finite = visible[np.isfinite(visible)]
        if self._flags['log']:
            finite = finite[finite > 0]
        if not finite.size:
            raise ValueError('No usable values in this visible region for a color recommendation.')
        if mode == 'overall':
            # Use exactly the same visible samples for limits and clipping.
            low, high = overall_limits(finite, log_scale=self._flags['log'], overwrite_input=True)
        else:
            suggestion = recommend_color_bounds(cube, xlim=xlim, ylim=ylim, mode=mode,
                strength=(.5, 1., 2., 4.)[self._recommend_strength], log_scale=self._flags['log'])
            if suggestion is None:
                raise ValueError('No usable values in this visible region for a color recommendation.')
            low, high = suggestion.low, suggestion.high
        if (preview and self._preview_auto_regions and side is not None
                and not self._flags['log'] and len(unlocked) == 2 and finite.size >= 2000):
            # Short branches can occupy well below 1% of a band. Widen the
            # automatic scale to retain them without using a single extreme.
            body, tail = np.percentile(np.abs(finite), [99.5, 99.9])
            limit = max(abs(low), abs(high), body, .6 * tail)
            low, high = -limit, limit
        if mode == 'overall' and self._flags['zero'] and not self._flags['log']:
            low, high = -max(abs(low), abs(high)), max(abs(low), abs(high))
        low, high = self._color_pair(keys, (low, high), unlocked)
        if high <= low or (self._flags['log'] and low <= 0):
            raise ValueError('The recommendation conflicts with a fixed color limit. Adjust or release its Fix.')
        for key, value in zip(keys, (low, high)):
            if key not in unlocked:
                continue
            self._numbers[key] = value
            if not preview:
                self._memory.edited('numbers', key)
        if product == 'second' and side is None and not preview:
            # Recommendations belong to this view, not future measurements.
            self._second_auto_scale = True
        if mode == 'weak' and not self._flags['log'] and self._flags['zero']:
            self._flags['zero'] = False
            self._memory.edited('flags', 'zero')
        fraction = np.mean((finite < low) | (finite > high)) if finite.size else 0.
        message = f'Applied {low:.5g} to {high:.5g}; {fraction:.1%} saturated.'
        if len(unlocked) < 2:
            message += ' Fixed endpoint retained.'
        if mode == 'weak':
            message += (' Log scale uses positive percentiles.' if self._flags['log'] else ' Center Zero off; colormap retained.')
        self._recommend_status[product + ('.' + side if side else '')] = message
        return True

    def _recommend_x(self):
        import numpy as np
        from core.display_recommendations import recommend_x_range

        cubes = tuple(cube for cube in (self._raw, self._second) if cube is not None)
        limits = recommend_x_range(cubes)
        if limits is None:
            self._recommend_status['x'] = 'No reliable empty edges found. X range unchanged; Auto X shows the full extent.'
            return True
        lo, hi = limits
        # Keep existing region geometry usable; trimming must not silently move
        # a boundary (including a fixed boundary) through a spectral feature.
        x = np.sort(np.asarray(self._raw.energy))
        count = self._choices['regionCount'] + 1
        for key in ('boundary.x0', 'boundary.x1')[:count - 1]:
            b = self._numbers[key]
            index = int(np.searchsorted(x, b))
            margin = 2 * 10 ** -self._decimals('axis.xmin')
            lo = min(lo, float(x[max(0, index - 2)]) - margin)
            hi = max(hi, float(x[min(len(x) - 1, index + 1)]) + margin)
        values = dict(self._numbers)
        unlocked = [key for key in ('axis.xmin', 'axis.xmax') if not self._flags['fix.' + key]]
        if not unlocked:
            raise ValueError('Both X limits are fixed. Release a Fix to apply the suggested range.')
        for key, value in (('axis.xmin', lo), ('axis.xmax', hi)):
            if key in unlocked:
                values[key] = self._quantize(key, value)
        if values['axis.xmax'] <= values['axis.xmin']:
            raise ValueError('The suggested X range conflicts with a fixed endpoint.')
        self._split_scale('raw', values=values, validate=True)
        for key in unlocked:
            self._numbers[key] = values[key]
            self._memory.edited('numbers', key)
        self._recommend_status.clear()
        self._recommend_status['x'] = (f"Applied X {values['axis.xmin']:.6g} to {values['axis.xmax']:.6g} eV. "
            'Y, color limits and region boundaries retained. Auto X restores the full extent (except Fix).')
        return True

    def _invoke_recommendation(self, key):
        try:
            if key == 'recommend.x':
                result = self._recommend_x()
            else:
                parts = key.split('.')
                if len(parts) not in (3, 4) or parts[1] not in ('overall', 'weak') or parts[2] not in ('raw', 'second'):
                    return False
                result = self._recommend_colors(parts[1], parts[2], parts[3] if len(parts) == 4 else None)
        except (ValueError, IndexError) as error:
            self._set_error(key, str(error))
            return False
        if result:
            self._set_error(key, '')
            self.actionRequested.emit(key)
            self._changed(key, True)
        return result
