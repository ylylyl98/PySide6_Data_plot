"""Update linked reports or republish one layout without launching DPTK."""
from argparse import ArgumentParser
from pathlib import Path
import sys

from ..console import accept_any_text
from .library import ReportLibrary, configuration_path, journal_path, locked
from .project import Report, read_json


def main(argv=None):
    accept_any_text()
    parser = ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("directory", type=Path, nargs="?")
    action.add_argument("--watch", metavar="SESSION", help="Follow a DPTK background session")
    action.add_argument("--sync", action="store_true", help="Catch up all automatic reports once")
    action.add_argument("--nas-link", nargs=2, metavar=("DEVICE", "DIRECTORY"),
                        help="Enroll and publish one linked device to its dedicated NAS directory")
    action.add_argument("--nas-unlink", metavar="DEVICE", help="Stop publishing a device without deleting any files")
    action.add_argument("--nas-sync", metavar="DEVICE", help="Refresh run status and publish without importing plots")
    action.add_argument("--nas-data", nargs=2, metavar=("DEVICE", "DIRECTORY"),
                        help="Publish only results that are complete in this NAS copy of the experiment. "
                             "Use - as the directory to stop checking")
    action.add_argument("--nas-history", nargs="+", metavar=("DEVICE", "REPORT_JSON"),
                        help="Record earlier report.json files from the NAS. Nothing is published")
    action.add_argument("--nas-registrations", nargs=3, metavar=("DEVICE", "JSON", "SHA256"),
                        help="Record which versions the website registered. Nothing is published")
    action.add_argument("--all-backgrounds", metavar="DEVICE",
                        help="Add every saved DRR background to this report from now on. Ask the website first")
    action.add_argument("--nas-folder", metavar="DIRECTORY",
                        help="NAS folder that holds the reports of all samples, for reports created "
                             "automatically. Use - to clear it")
    action.add_argument("--data-folders", nargs="+", metavar="DIRECTORY",
                        help="Create automatic reports only for samples directly in these folders. Use - to clear them")
    parser.add_argument("--wait-for-backup", action="store_true",
                        help="With --nas-data: only check. Another program uploads the files")
    args = parser.parse_args(argv)
    if args.wait_for_backup and not args.nas_data:
        parser.error("--wait-for-backup needs --nas-data.")
    config = configuration_path()
    if args.watch is not None:
        from .watch import supervise
        return supervise(config, args.watch)
    if args.nas_folder or args.data_folders:
        from .automatic import set_folders
        try:
            if args.nas_folder:
                set_folders(ReportLibrary(config), nas="" if args.nas_folder == "-" else args.nas_folder)
            else:
                set_folders(ReportLibrary(config), data=[] if args.data_folders == ["-"] else args.data_folders)
            print("Saved. DPTK applies it within a minute.")
        except (OSError, ValueError) as error:
            print(f"The setting was not changed. {error}", file=sys.stderr)
            return 1
        return 0
    if args.nas_history or args.nas_registrations:
        from .nas import report_id
        from .publication import add_history, add_registrations
        try:
            device, *paths = args.nas_history or args.nas_registrations
            rid = report_id(config, device)
            if args.nas_registrations:
                ledger = add_registrations(config, rid, device, Path(paths[0]), paths[1])
                count = sum(map(len, ledger["registered"].values()))
                print(f"{count} registered versions are on record for {device}.")
                return 0
            count = add_history(config, rid, device, [read_json(Path(path)) for path in paths])
            print(f"{count} published figures are on record for {device}.")
        except (OSError, KeyError, TypeError, ValueError) as error:
            print(f"The history was not recorded. {error}", file=sys.stderr)
            return 1
        return 0
    if args.nas_data:
        from .nas import report_id, set_data_directory
        try:
            device, directory = args.nas_data
            set_data_directory(config, report_id(config, device), None if directory == "-" else Path(directory),
                               upload=not args.wait_for_backup)
            print(f"Updated the NAS data check for {device}.")
        except (OSError, KeyError, ValueError) as error:
            print(f"The setting was not changed. {error}", file=sys.stderr)
            return 1
        return 0
    if args.all_backgrounds:
        from .nas import report_id
        try:
            report, _, message = ReportLibrary(config).run(
                "backgrounds", report_id(config, args.all_backgrounds), {})
            print(report.html, message)
        except (OSError, KeyError, ValueError, RuntimeError) as error:
            print(f"The report was not changed. {error}", file=sys.stderr)
            return 1
        return 0
    if args.nas_link or args.nas_unlink or args.nas_sync:
        from .nas import configure, report_id, sync_report
        try:
            device = args.nas_link[0] if args.nas_link else args.nas_unlink or args.nas_sync
            rid = report_id(config, device)
            if args.nas_unlink:
                configure(config, rid, None)
                print(f"Stopped NAS publishing for {device}.")
                return 0
            if args.nas_link:
                configure(config, rid, Path(args.nas_link[1]))
            # Update run state even when no new export needs to be scanned.
            ReportLibrary(config).run("measurement", rid, {"manual": True})
            print(sync_report(config, rid))
        except (OSError, KeyError, ValueError, RuntimeError) as error:
            print(f"NAS publication failed. {error}", file=sys.stderr)
            return 1
        return 0
    if args.sync:
        library = ReportLibrary(config)
        result = 0
        for rid, info in library.reports().items():
            if info["auto"]:
                try:
                    report, _, message = library.run("startup", rid, {})
                    print(report.html, message)
                    if info.get("nas"):
                        from .nas import sync_report
                        print(sync_report(config, rid))
                except Exception as error:
                    print(info["device"], error, file=sys.stderr)
                    result = 1
        return result
    folder = args.directory.resolve(strict=True)
    catalogs = list(folder.glob("* Report.assets/catalog.json"))
    if len(catalogs) != 1:
        parser.error("Choose a single DPTK report directory containing layout.json.")
    with locked(config):
        report = Report(folder, read_json(catalogs[0])["device"])
        if report.catalog != catalogs[0]:
            parser.error("Unexpected device name in catalog.")
        from .library import _registered_root

        report.journal = journal_path(config)
        report.experiment_root = _registered_root(config, report)
        report.publish(force=True)
    print(report.html)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
