"""Real shell regression: Compare opens the shared picker and loads a chosen group."""
from __future__ import annotations
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CHANNELS = ("KK", "KKp", "KpK", "KpKp")


class CompareShellPickerTests(unittest.TestCase):
    def test_file_button_opens_grouped_picker_and_loads_the_group(self):
        with tempfile.TemporaryDirectory(prefix='dptk-compare-picker-') as temporary:
            env = dict(os.environ, QT_QPA_PLATFORM='offscreen', QT_QUICK_BACKEND='software',
                       MPLBACKEND='agg', MPLCONFIGDIR=temporary, XDG_CONFIG_HOME=temporary,
                       XDG_CACHE_HOME=temporary, PYTHONIOENCODING='utf-8')
            run = subprocess.run([sys.executable, __file__, '--child', temporary], cwd=ROOT,
                                 env=env, capture_output=True, text=True, timeout=180)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)


def child(tmp):
    sys.path.insert(0, str(ROOT))
    import time
    import numpy as np
    from PySide6.QtCore import QObject, QSettings, QUrl, Qt, QMetaObject, QEvent, QCoreApplication, qInstallMessageHandler
    from PySide6.QtGui import QGuiApplication, QFont, QFontDatabase
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtQuickControls2 import QQuickStyle
    from PySide6.QtTest import QTest
    from ui_qt.quick.application_bridge import QuickApplicationBridge
    from ui_qt.quick.plot_surface import register_plot_surface

    base = Path(tmp).resolve()
    experiment = base / 'experiment'
    experiment.mkdir()
    energy = np.linspace(1.7, 2.7, 41)
    gate = np.linspace(-2, 2, 9)
    samples = {}
    for offset, sample in enumerate(('alpha', 'beta')):
        samples[sample] = []
        for index, channel in enumerate(CHANNELS):
            path = experiment / f'{sample}_PL_{channel}.csv'
            intensity = (100 + (index + offset) * 14 + (gate[:, None] + 2) * (index + 1) * 7
                         + 80 * np.exp(-((energy[None, :] - 2.15 - index * .025) / .1) ** 2))
            table = np.column_stack((gate, gate * .3 + 1, np.zeros_like(gate), intensity))
            header = 'Vbg,Vtg,Vbias,' + ','.join(f'{1240 / value:.12g}' for value in energy)
            np.savetxt(path, table, delimiter=',', header=header, comments='', encoding="utf-8")
            samples[sample].append(str(path.resolve()))

    QQuickStyle.setStyle('Basic')
    app = QGuiApplication([])
    if sys.platform == 'win32':
        QFontDatabase.addApplicationFont('C:/Windows/Fonts/segoeui.ttf')
        app.setFont(QFont('Segoe UI', 9))
    errors = []

    def handler(kind, context, message):
        if any(x in message for x in ('ReferenceError', 'TypeError', 'Binding loop', 'Cannot assign', 'Unable to assign')):
            errors.append(message)
    old_handler = qInstallMessageHandler(handler)
    settings = QSettings(str(base / 'settings.ini'), QSettings.IniFormat)
    bridge = QuickApplicationBridge(settings=settings)
    register_plot_surface()
    engine = QQmlApplicationEngine()
    engine.setInitialProperties({'appBridge': bridge})
    engine.load(QUrl.fromLocalFile(str(ROOT / 'ui_qt/quick/qml/Application.qml')))
    assert engine.rootObjects(), 'shell failed to load'
    window = engine.rootObjects()[0]
    window.setWidth(1100)
    window.setHeight(760)

    def wait(predicate, label, timeout=40):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            app.processEvents()
            if predicate():
                app.processEvents()
                return
            time.sleep(.01)
        raise AssertionError(label)

    def find(name):
        def walk(item):
            if item.objectName() == name:
                return item
            for obj in item.childItems() if hasattr(item, 'childItems') else item.children():
                found = walk(obj)
                if found is not None:
                    return found
        result = walk(window.contentItem()) or window.findChild(QObject, name)
        assert result is not None, name
        return result

    def click(name):
        obj = find(name)
        assert obj.isVisible() and obj.isEnabled(), name
        point = obj.mapToScene(obj.boundingRect().center()).toPoint()
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, point)
        app.processEvents()

    try:
        bridge.selectWorkflow('cmp')
        compare = bridge.workflowBridge
        catalog = bridge.sourceCatalogBridge
        bridge.setSourcePath(str(experiment))
        wait(lambda: not compare.snapshot['catalogBusy'] and not compare.snapshot['busy'] and not compare._pending, 'compare catalog')

        click('app_open_file')
        wait(lambda: find('quick_source_catalog').property('visible'), 'source picker')
        wait(lambda: catalog.snapshot['canAddGroup'], 'compare groups')
        assert catalog.snapshot['workflow'] == 'cmp', catalog.snapshot
        assert find('source_catalog_groups').property('visible')
        assert len(catalog.groupsModel.rows) == 2, catalog.groupsModel.rows

        beta = next(group for group in catalog.groupsModel.rows if set(group['members']) == set(samples['beta']))
        catalog.setParameter('selectedGroup', beta['id'])
        app.processEvents()
        assert sorted(catalog.snapshot['selected']) == sorted(samples['beta'])
        output = ROOT / 'build/compare/picker'
        output.mkdir(parents=True, exist_ok=True)
        assert window.grabWindow().save(str(output / 'picker.png'))

        click('source_catalog_load')
        wait(lambda: not find('quick_source_catalog').property('visible'), 'picker closes on load')
        wait(lambda: not compare.snapshot['busy'] and not compare._pending and bool(compare._cubes), 'compare load')
        assert compare.snapshot['error'] == '', compare.snapshot['status']
        assert sorted(compare.snapshot['assignments'].values()) == sorted(samples['beta']), compare.snapshot['assignments']

        # Channel pickers list the loaded measurement, not every file in the folder.
        fields = [field for group in compare.snapshot['parameterGroups'] for field in group['fields']]
        options = next(field for field in fields if field.get('key') == 'channel.KK')['options']
        offered = {option['value'] for option in options if option['value']}
        assert offered == set(samples['beta']), offered

        # The sidebar steps to the neighbouring group without reopening the picker.
        assert find('compare_picker_status') is not None
        group_field = next(field for field in fields if field.get('key') == 'selectedGroup')
        assert group_field['type'] == 'summary' and 'beta' in group_field['value'], group_field
        other = 'previous-group' if catalog.groupsModel.rows[0]['id'] != beta['id'] else 'next-group'
        bridge.invoke(other)
        wait(lambda: not compare.snapshot['busy'] and not compare._pending and bool(compare._cubes), 'neighbour group load')
        assert sorted(compare.snapshot['assignments'].values()) == sorted(samples['alpha']), compare.snapshot['status']
        bridge.invoke('next-group' if other == 'previous-group' else 'previous-group')
        wait(lambda: not compare.snapshot['busy'] and not compare._pending and bool(compare._cubes), 'return to group')
        assert sorted(compare.snapshot['assignments'].values()) == sorted(samples['beta']), compare.snapshot['status']

        # Alt+PgUp / Alt+PgDown step groups from the keyboard.
        position = lambda: next(field for group in compare.snapshot['parameterGroups'] for field in group['fields']
                                if field.get('key') == 'selectedGroup')['value']
        before = position()
        assert 'Group ' in before and ' of 2' in before, before
        key = Qt.Key_PageUp if 'Group 2' in before else Qt.Key_PageDown
        # Stepping swaps the plot in place: the paired view keeps the workflow
        # navigation hidden throughout instead of flashing it per load.
        rail, seen = find('app_workflow_rail'), []
        bridge.snapshotChanged.connect(lambda: seen.append(bridge.snapshot['railVisible']))
        assert not bridge.snapshot['railVisible'] and not rail.isVisible()
        QTest.keyClick(window, key, Qt.AltModifier)
        wait(lambda: sorted(compare.snapshot['assignments'].values()) == sorted(samples['alpha']), 'shortcut steps group')
        wait(lambda: not compare.snapshot['busy'] and not compare._pending and bool(compare._cubes), 'shortcut load')
        wait(lambda: bool(seen), 'shell published')
        assert not any(seen), seen
        # Once the user reopens the navigation it stays open across groups.
        bridge.setRailVisible(True)
        wait(lambda: rail.isVisible(), 'rail reopened')
        del seen[:]
        QTest.keyClick(window, Qt.Key_PageDown if key == Qt.Key_PageUp else Qt.Key_PageUp, Qt.AltModifier)
        wait(lambda: sorted(compare.snapshot['assignments'].values()) == sorted(samples['beta']), 'shortcut steps back')
        wait(lambda: not compare.snapshot['busy'] and not compare._pending and bool(compare._cubes), 'shortcut load back')
        wait(lambda: bool(seen), 'shell published again')
        assert all(seen) and rail.isVisible(), seen
        bridge.invoke('clear-files')
        wait(lambda: not compare.snapshot['assignments'], 'cleared')
        bridge.invoke('next-group')
        wait(lambda: not compare.snapshot['busy'] and not compare._pending and bool(compare._cubes), 'reload after clear')
        assert all(seen) and rail.isVisible(), seen
        # Color limits follow the Display section instead of leading the sidebar.
        display, colors_block = find('app_parameter_group_view'), find('color_range_sidebar')
        assert colors_block.mapToScene(colors_block.boundingRect().topLeft()).y() > display.mapToScene(display.boundingRect().topLeft()).y()
        end = time.monotonic() + .5
        while time.monotonic() < end:
            app.processEvents()
            time.sleep(.01)
        assert window.grabWindow().save(str(output / 'sidebar.png'))

        # Reopening starts from the loaded measurement.
        click('app_open_file')
        wait(lambda: find('quick_source_catalog').property('visible'), 'source picker reopens')
        assert sorted(catalog.snapshot['selected']) == sorted(samples['beta'])
        QMetaObject.invokeMethod(find('quick_source_catalog'), 'reject')
        app.processEvents()
        assert not errors, errors
    finally:
        bridge.close()
        window.close()
        engine.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        app.processEvents()
        qInstallMessageHandler(old_handler)


if __name__ == '__main__':
    if '--child' in sys.argv:
        child(sys.argv[-1])
    else:
        unittest.main()
