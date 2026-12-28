"""Small, dependency-free defaults for Megasweep's separate mode workspaces."""
from core.megasweep import DEFAULT_EXPORT_DPI, LEGACY_SCALE_WINDOWS, PAIRS

DEFAULTS = dict(view='intensity', energy_min=1.247, energy_max=1.428, energy_target=1.3375,
    baseline=595.0, auto_baseline=True, pl_background='', sg_window=31, sg_poly=3, ratio=1.0, tg_is_y=True,
    convention='TG+rBG', transformed=False, cut_type='doping', cut_coordinates='explicit', cut_axis='first', batch_axes='selected', cut_value=0.0,
    epsilon=0.03, min_points=2, exact_coordinates=False, derivative='spectrum',
    derivative_window=9, background_role='custom', background_average='all_frames', background_scale=1.0, auto_background_scale=False, background_scale_frame=None, background_scale_x=0.0, background_scale_y=0.0, auto_scale_windows=True, background_scale_windows=list(LEGACY_SCALE_WINDOWS),
    x_column='', y_column='', channel='', direction=None, pass_index=None,
    rc_feature='auto', p2p_mode='range', track_energy=None, peak_groups='doping', peak_method='spectrum', peak_ranges=[], auto_update=True, auto_ratio=True, ratio_typed=False, save_both_maps=False, _display_states={}, export_dpi=DEFAULT_EXPORT_DPI, cmap='RdBu_r', color_auto=True, vmin=0.0, vmax=1.0, x_auto=True, x_reverse=False, xmin=0.0, xmax=1.0, y_auto=True, y_reverse=False, ymin=0.0, ymax=1.0, y_typed='', color_log=False,
    second_cmap='RdBu_r', second_color_auto=True, second_vmin=0.0, second_vmax=1.0)

# Choices of the page. A saved recipe holds the ratio and the coordinates themselves.
PAGE_KEYS = ('y_typed', 'peak_ranges', 'auto_ratio', 'ratio_typed', 'save_both_maps', 'second_cmap', 'second_color_auto', 'second_vmin', 'second_vmax')

DISPLAY_KEYS = ('cmap','color_auto','vmin','vmax','x_auto','x_reverse','xmin','xmax','y_auto','y_reverse','ymin','ymax','y_typed','export_dpi','color_log')
COLOR_KEYS = DISPLAY_KEYS[:4]

# ``y_typed`` says who chose the heights of a picture without Auto. A cut names the fixed axis they were typed for.
WHOLE, TYPED = 'whole', 'typed'   # of a map


def display_places(values):
    space = '/transformed' if values['transformed'] else '/original'
    return [view + space for view in PAIRS.get(values['view'], (values['view'],))]


def store_display(values):
    """Keep the limits and colors of the shown quantity. Two maps together share their axes and keep their own colors."""
    for place, prefix in zip(display_places(values), ('', 'second_')):
        names = {key: (prefix if key in COLOR_KEYS else '') + key for key in DISPLAY_KEYS}
        values['_display_states'][place] = {key: values[name] for key, name in names.items() if name in values}  # An analysis has no PAGE_KEYS.


def has_whole_heights(values):
    """Whether the picture is shown with the heights of the whole scan. This is how each PL map and each cut opens, until
    somebody types other limits (of a cut: for this fixed axis) or chooses Auto."""
    if values['y_auto']: return False
    return values['y_typed'] != values['cut_type'] if values['view'] == 'slice' else values['y_typed'] == WHOLE


def restore_display(values, defaults):
    if values['view'] == 'slice' and defaults['view'] != 'transport_map': defaults = dict(defaults, y_auto=False)
    for place, prefix in zip(display_places(values), ('', 'second_')):
        saved = values['_display_states'].get(place, {})
        for key in DISPLAY_KEYS if not prefix else COLOR_KEYS:
            values[(prefix if key in COLOR_KEYS else '') + key] = saved.get(key, defaults[key])


def forget_automatic_heights(values):
    """In earlier sessions each cut had its own heights, which nobody chose. Typed ones belong to their fixed axis."""
    if values['view'] != 'slice': values['y_typed'] = ''
    typed = 'slice/transformed' if values['cut_type'] in ('doping', 'efield') else 'slice/original'
    for place, display in ((typed if values['view'] == 'slice' else '', values), *values['_display_states'].items()):
        if place.startswith('slice/'):
            display['y_typed'] = values['cut_type'] if place == typed and not display.get('y_auto', True) else ''
            display['y_auto'] = False


def forget_default_heights(values):
    """Earlier versions showed and saved PL maps from 0 to 1 V, which nobody chose. Other limits were typed."""
    for place, display in ((values['view'] + '/', values), *values['_display_states'].items()):
        if not place.startswith('slice/') and not display.get('y_typed'):
            chosen = display.get('y_auto', True) or (display.get('ymin'), display.get('ymax')) != (0., 1.)
            display['y_typed'] = '' if chosen else WHOLE


def restore_export_resolution(values):
    """Older desktop recipes persisted the old default for each map quantity."""
    for display in (values, *values['_display_states'].values()):
        if display.get('export_dpi') == 300:
            display['export_dpi'] = DEFAULT_EXPORT_DPI


def change_view(values, view, defaults):
    """Show another quantity with its own colors and limits."""
    store_display(values)
    values['view'] = view
    restore_display(values, defaults)


def new_state(mode):
    from copy import deepcopy
    values = deepcopy(DEFAULTS)
    if mode == 'Transport': values['view'] = 'transport_map'
    if mode == 'Reflection': values.update(view='rc_p2p', auto_energy_window=True, auto_energy_target=True, last_map_view='rc_p2p', save_both_maps=True)
    # A PL scan opens with its map, a cut and a spectrum together.
    if mode == 'PL': values.update(view='slice', last_map_view='intensity', cmap='turbo', second_cmap='turbo', y_auto=False, y_typed=WHOLE, pl_background='dark_spectrum')
    return dict(values=values, opens_cut=mode == 'PL', source='', backgrounds=[], background_groups={role: [] for role in ('custom', 'p', 'n', 'bn')}, picker_folder='', experiment_root='', recent_source='', background_folder='', background_folders={role: '' for role in ('custom', 'p', 'n', 'bn')})
