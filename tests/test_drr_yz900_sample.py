"""The whole YZ900 folder as Auto Save meets it. Synthetic spectra with its records and point counts."""
from __future__ import annotations

import json
from time import time
import unittest

from PySide6.QtCore import QSettings

from core import drr_auto_ledger as ledger
from tests import test_drr_auto_process as process
from tests.drr_dual_detector_helpers import dual_run

PA = {"TGonly": 151, "BGonly": 151, "nBackground": 49, "pBackground": 49}


class Yz900Tests(unittest.TestCase):
    """Helpers of the Auto Save tests, without running those again."""
    setUpClass = classmethod(process.AutoSaveTests.setUpClass.__func__)
    for _name in ("setUp", "bridge", "restarted", "wait", "settle", "save_by_hand", "review_wait", "wait_plot"):
        locals()[_name] = getattr(process.AutoSaveTests, _name)

    def name(self, path):
        return path.relative_to(self.root).as_posix()

    def start(self):
        """The updated app starts for the first time: Auto Save is on, everything here is older."""
        bridge = self.restarted(since=time())
        self.wait(lambda: bridge._auto_folder)
        self.settle(bridge)
        return bridge, {e["files"][0]: e for e in ledger.read(self.root).values()}

    def kinds(self, entries, paths):
        return {key: (entries[self.name(p)]["default"], set(entries[self.name(p)]["results"]))
                for key, p in paths.items() if self.name(p) in entries}

    def test_first_start_after_the_update(self):
        initial, exports = self.root / "Initial Data", self.root / "Processed Data/DRR"
        p1 = {**dual_run(self.root, "run-p1-ab", ["TGonly", "BGonly"], points=151, hours_ago=5),
              **dual_run(self.root, "run-p1-c", ["TG−1BG=0"], points=301, hours_ago=4)}
        bridge = self.bridge()
        bridge._auto_enabled = False
        for (_, detector), path in p1.items():
            self.save_by_hand(bridge, path, "self-first" if detector == "andor_ingaas" else "self")
        bridge.close()
        p2 = dual_run(self.root, "run-p2", ["TG−1BG=0"], points=301, sample="YZ900_p2", hours_ago=3)
        pa = dual_run(self.root, "run-pa", list(PA), points=PA, sample="YZ900_pa", hours_ago=2)
        # A preview of one spectrum has its own records and no scan.
        (initial / "preview.experiment.events.jsonl").write_text(json.dumps(dict(
            event="export", run_id="preview", experiment_id="preview", utc="2026-01-02T22:00:00Z")) + "\n", encoding="utf-8")
        (initial / "preview.experiment.metadata.json").write_text(json.dumps(dict(
            experiment_type="spectrum_preview", run_id="preview", experiment_id="preview", status="completed",
            started_utc="2026-01-02T22:00:00Z", completed_utc="2026-01-02T22:00:01Z",
            acquisitions=dict(count=0), files=[])), encoding="utf-8")
        record = json.loads((initial / "run-pa.experiment.metadata.json").read_text(encoding="utf-8"))
        self.assertEqual((record["summary"]["completed_points"], record["acquisitions"]["count"]), (400, 0))
        self.assertEqual([json.loads(line)["event"] for line in
                          (initial / "run-pa.experiment.events.jsonl").read_text(encoding="utf-8").splitlines()],
                         ["plan_requested"])
        raw = {p: p.read_bytes() for p in initial.rglob("*") if p.is_file()}
        manual = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in exports.iterdir()
                  if p.suffix in (".png", ".dat") or p.name.endswith(".metadata.json")}

        bridge, entries = self.start()
        self.assertEqual((bridge._auto_error, bridge.snapshot["drrAuto"]["skipped"]), ("", 0))
        self.assertEqual({p: (p.read_bytes(), p.stat().st_mtime_ns) for p in manual}, manual)
        self.assertEqual({p: p.read_bytes() for p in raw}, raw)
        own = {p.name for p in manual}
        self.assertFalse(ledger.automatic(self.root) & own)

        frames = {"self", "self-first"}
        self.assertEqual(self.kinds(entries, p1), {
            key: ("self-first" if key[1] == "andor_ingaas" else "self", frames) for key in p1})
        for path in p1.values():  # Only the frame that was not saved by hand is new.
            new = [n for r in entries[self.name(path)]["results"].values() for n in r["metadata"] if n not in own]
            self.assertEqual(len(new), 2, path.name)
        p2_kinds = self.kinds(entries, p2)
        self.assertEqual({key: kinds for key, (_, kinds) in p2_kinds.items()}, dict.fromkeys(p2, frames))
        # Both references fit both scans of pa. They are never processed as samples.
        pa_kinds = self.kinds(entries, pa)
        self.assertEqual({key: kinds for key, (_, kinds) in pa_kinds.items()},
                         {(scan, d): {"n", "p"} for scan in ("TGonly", "BGonly") for d in ("pixis", "andor_ingaas")})
        self.assertEqual(len(entries), 12)
        for (scan, detector), path in pa.items():
            for kind, row in entries[self.name(path)]["results"].items() if self.name(path) in entries else ():
                self.assertEqual(row["source"], self.name(pa[f"{kind}Background", detector]))
                self.assertEqual(len(row["metadata"]), 2)

        # Nothing is left to do, also after another start.
        files = {p: p.read_bytes() for p in exports.iterdir() if not p.name.startswith(".")}
        self.assertEqual(len([p for p in files if p.suffix == ".dat"]), 12 + 12 + 8 + 16)  # by hand, p1, p2, pa: raw and D2E of each
        bridge.close()
        self.start()
        self.assertEqual({p: p.read_bytes() for p in exports.iterdir() if not p.name.startswith(".")}, files)


if __name__ == "__main__":
    unittest.main()
