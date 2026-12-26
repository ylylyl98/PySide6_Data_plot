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
