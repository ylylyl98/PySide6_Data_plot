"""Titles, axis names and legends of Megasweep figures: names from files as they are, and titles that fit."""
import textwrap

from core.typography import FONT_FAMILY


def plain_text(figure):
    """Show every title, axis name and legend as written. A "$" in a file name does not start a formula."""
    texts = [figure._suptitle, *figure.texts]
    for ax in figure.axes:
        legend = ax.get_legend()
        texts += [ax.title, ax.xaxis.label, ax.yaxis.label, *ax.texts, *(legend.get_texts() if legend else ())]
    for text in filter(None, texts):
        text.set_parse_math(False)


def in_lines(title, count):
    """The conditions of a title in this many lines of similar length."""
    parts = title.split(' · ')
    if count < 2:
        return title
    if len(parts) < 2:
        width = -(-len(title) // count)
        while len(lines := textwrap.wrap(title, width, break_on_hyphens=False)) > count: width += 1
        return '\n'.join(lines)
    choices = [(' · '.join(parts[:i]), ' · '.join(parts[i:])) for i in range(1, len(parts))]
    first, rest = min(choices, key=lambda c: max(len(c[0]) * (count - 1), len(c[1])))
    return first + '\n' + in_lines(rest, count - 1)


def fit_title(text, title, width, height=float('inf'), size=9, smallest=7, lines=2):
    """Write ``title`` as large as it fits in these pixels, in more lines before it gets hard to read."""
    text.set(parse_math=False, linespacing=1.05, fontfamily=[FONT_FAMILY, 'DejaVu Sans'])
    renderer = text.figure.canvas.get_renderer()

    def fits(value, points):
        text.set(text=value, fontsize=points)
        box = text.get_window_extent(renderer)
        return box.width <= width and box.height <= height
    for count in range(1, lines + 1):
        value, points = in_lines(title, count), size
        while points >= (smallest if count > 1 else .9 * size):
            if fits(value, points): return
            points -= .5
    # Nothing is cut off, however long a name is.
    while points > 1 and not fits(value, points): points *= .95


def fit_axis_labels(figure, size=None, smallest=7, lines=2):
    """Break the name of a vertical axis or color scale that is longer than its axis. It can be called again after a resize."""
    for ax in figure.axes:
        label = ax.yaxis.label
        whole, broken, usual = getattr(label, '_before_fit', (None, None, None))
        if label.get_text() != broken:
            whole, usual = label.get_text(), size or label.get_fontsize()
        if not whole: continue
        fit_title(label, whole, float('inf'), ax.bbox.height, size=usual, smallest=smallest, lines=lines)
        label._before_fit = whole, label.get_text(), usual


def keep_labels_inside(figure):
    """Move vertical names that leave the picture beside long tick labels. If this is not enough, shrink first the numbers, then both."""
    renderer = figure.canvas.get_renderer()
    for ax in figure.axes:
        axis = ax.yaxis
        points = [tick.label1.get_fontsize() for tick in axis.get_major_ticks()[:1]] or [0]
        for _ in range(30):
            box = axis.get_tightbbox(renderer) if axis.label.get_text() else None
            if box is None or box.x0 >= 1 and box.x1 <= figure.bbox.width - 1: break
            if axis.labelpad > 1:
                axis.labelpad = 1
                continue
            points[0] *= .95
            axis.set_tick_params(labelsize=points[0])
            if points[0] < 6: axis.label.set_fontsize(.95 * axis.label.get_fontsize())


def empty_note(result):
    """What to say about a map that follows a peak which is nowhere in the energy range, or nothing."""
    if result.get('diagnostics', {}).get('tracked_points') != 0: return ''
    chosen = result.get('parameters', {}).get('track_energy') is not None
    return 'The chosen peak was not found in this range' if chosen else 'No peak was found in this range'


def write_empty_note(ax, result):
    if note := empty_note(result):
        ax.text(.5, .5, in_lines(note, 2), transform=ax.transAxes, ha='center', va='center', color='#172b4d')
