"""Native PL/DRR source picker: cached inventory, history and explicit selection."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from os.path import dirname
from pathlib import Path
import re
from threading import Event
from time import perf_counter

from core.load_cancellation import LoadCancellation

from PySide6.QtCore import QAbstractListModel,QModelIndex,QObject,Property,Qt,Signal,Slot,QUrl,QFileSystemWatcher,QTimer


class _CatalogCancellation(LoadCancellation):
    """Keep partial inspection work while an explicitly chosen file loads.

    Pause between files instead of discarding the inspection or holding a CSV
    open during a foreground load. Ordinary cancellation checks never wait for a resume.
    A process-pool batch already dispatched may finish, but no further files
    are dispatched until the load finishes. Cancellation always releases it.
    """
    def __init__(self):
        super().__init__()
        self._resumed=Event();self._resumed.set()

    def pause(self):
        if not self.cancelled:self._resumed.clear()

    def resume(self):
        self._resumed.set()

    def cancel(self):
        super().cancel();self.resume()

    def checkpoint(self):
        super().check()
        while not self._resumed.is_set():
            self._resumed.wait(.1)
            super().check()


class CatalogModel(QAbstractListModel):
    EntryRole=int(Qt.ItemDataRole.UserRole)+1
    def __init__(self,parent=None):
        super().__init__(parent);self.rows=[]
        self._positions = {}
    def roleNames(self):return {self.EntryRole:b"entry"}
    def rowCount(self,parent=QModelIndex()):return 0 if parent.isValid() else len(self.rows)
    def data(self,index,role=Qt.ItemDataRole.DisplayRole):
        return self.rows[index.row()] if role==self.EntryRole and index.isValid() and 0<=index.row()<len(self.rows) else None
    @Slot(str,result=int)
    def indexOfId(self,identity):
        return self._positions.get(identity, (-1,))[0]

    def _index_rows(self):
        # Two directory aliases can refer to the same file. Mark both rows.
        self._positions = {}
        for index, row in enumerate(self.rows):
            self._positions.setdefault(row["id"], []).append(index)

    def update_marks(self, identities, selected, focused):
        for identity in identities:
            for index in self._positions.get(identity, ()):
                row = self.rows[index]
                checked, active = identity in selected, identity == focused
                if row["selected"] != checked or row["focused"] != active:
                    self.rows[index] = dict(row, selected=checked, focused=active)
                    cell = self.index(index)
                    self.dataChanged.emit(cell, cell, [self.EntryRole])

    def replace_chosen(self, rows):
        # Ordinary edits should retain the other delegates and keyboard focus.
        count = len(self.rows)
        if len(rows) == count + 1 and rows[:count] == self.rows:
            self.beginInsertRows(QModelIndex(), count, count)
            self.rows = rows
            self._index_rows()
            self.endInsertRows()
        elif len(rows) == count - 1:
            index = next((i for i, row in enumerate(rows) if row != self.rows[i]), len(rows))
            if self.rows[index + 1:] != rows[index:]:
                self.replace(rows)
                return
            self.beginRemoveRows(QModelIndex(), index, index)
            self.rows = rows
            self._index_rows()
            self.endRemoveRows()
        else:
            self.replace(rows)

    def replace(self,rows,grow=False):
        """``grow`` adds and removes rows without moving a list that was complete before."""
        if rows==self.rows:return
        if [row["id"] for row in rows]==[row["id"] for row in self.rows]:
            changed=[index for index,(old,new) in enumerate(zip(self.rows,rows)) if old!=new]
            self.rows=rows
            if changed:
                first=last=changed[0]
                for index in changed[1:]:
                    if index==last+1:last=index;continue
                    self.dataChanged.emit(self.index(first),self.index(last),[self.EntryRole]);first=last=index
                self.dataChanged.emit(self.index(first),self.index(last),[self.EntryRole])
        elif not (grow and self._insert_new(rows)):
            self.beginResetModel();self.rows=rows;self._index_rows();self.endResetModel()

    def _insert_new(self, rows):
        """Add the few rows that are new, take out the few that are gone and leave all others as they are on the screen."""
        wanted = {row["id"] for row in rows}
        gone = [index for index, row in enumerate(self.rows) if row["id"] not in wanted]
        known = {row["id"] for row in self.rows}
        runs = []
        for index, row in enumerate(rows):
            if row["id"] not in known:
                if runs and runs[-1][1] == index - 1:
                    runs[-1][1] = index
                else:
                    runs.append([index, index])
        kept = [row["id"] for row in rows if row["id"] in known]
        if (not kept or len(runs) + len(gone) > 20 or len(wanted) != len(rows)
                or kept != [row["id"] for row in self.rows if row["id"] in wanted]):
            return False
        for index in reversed(gone):
            self.beginRemoveRows(QModelIndex(), index, index)
            self.rows = [*self.rows[:index], *self.rows[index + 1:]]
            self._index_rows()
            self.endRemoveRows()
        for first, last in runs:
            self.beginInsertRows(QModelIndex(), first, last)
            self.rows = [*self.rows[:first], *rows[first:last + 1], *self.rows[first:]]
            self._index_rows()
            self.endInsertRows()
        self.replace(rows)
        return True


def _saved_drr_inventory(root):
    from core.load_cancellation import check_load_cancelled
    history=(root if root.name.casefold()=="drr" and root.parent.name.casefold()=="processed data"
             else root/"DRR" if root.name.casefold()=="processed data" else root/"Processed Data"/"DRR")
    from os.path import normcase
    from core.drr_inventory import metadata_file_entries
    # Sizes and times come from the directory listings: an experiment with many
    # saved results otherwise needs two stat calls per result on every check.
    prefix=history.relative_to(root).parts
    found=sorted(metadata_file_entries(history,check_load_cancelled),key=lambda item:[normcase(part) for part in item[0]])
    rows=[]
    for parts,metadata,siblings in found:
        data=metadata.name.removesuffix(".metadata.json")+".dat"
        for name,entry in ((metadata.name,metadata),(data,siblings.get(normcase(data)))):
            if entry is None:continue
            try:stat=entry.stat()
            except FileNotFoundError:continue
            rows.append(["/".join((*prefix,*parts[:-1],name)),stat.st_size,stat.st_mtime_ns])
    return rows


def _drr_filename_groups(rows):
    """Group filename hints for browsing only, before reading any CSVs."""
    from datetime import datetime
    from core.drr_inventory import measurement_group_key
    from core.load_cancellation import check_load_cancelled
    groups = {}
    for row in rows:  # newest first
        check_load_cancelled()
        name = measurement_group_key(row["name"])
        session = datetime.fromtimestamp(row["modified"]).date().isoformat() if row["modified"] else "Unknown date"
        key = f"preview|{session}|{row['kind']}|{name}"
        if key not in groups:
            groups[key] = dict(id=key, name=name, session=session, members=[], modified=row["modified"],
                background=row["background"], kind=row["kind"], processedCount=0, count=0,
                complete=False, status="checking", detail="Checking acquisition grids…")
        groups[key]["members"].append(row["id"])
        groups[key]["count"] += 1
    return list(groups.values())


def _filename_preview(root, workflow, records):
    """Build a selectable first list without opening inputs or reading history."""
    from core.load_cancellation import check_load_cancelled
    if workflow == "drr":
        from core.drr_inventory import is_background_name
    elif workflow in {"pl", "cmp"}:
        from core.pl_sources import classify_pl_source
    rows = []
    for source, size, modified_ns in records:
        check_load_cancelled()
        path = root / source
        saved = path.suffix.casefold() == ".dat"
        if workflow == "cmp" and saved:
            continue
        if workflow == "drr":
            background = is_background_name(path.name)
            kind = "background" if background else path.suffix[1:].upper()
        elif workflow == "megasweep":
            from core.megasweep.scan_table import is_no_scan, planned_size
            # Until its rows are checked, only a name that announces a map is shown as one.
            kind, background = "Optical" if planned_size(path.name) and not is_no_scan(source) else "Other", False
        else:
            kind = classify_pl_source(source)
            background = kind == "REF"
        rows.append(dict(id=str(path), source=source, name=path.name, kind=kind,
                         status="saved" if saved else "checking", saved=saved,
                         modified=modified_ns / 1e9, size=size, processedAt="",
                         background=background, detail="Checking file details…"))
    rows.sort(key=lambda row: (-row["modified"], row["source"].casefold()))
    groups = _drr_filename_groups(rows) if workflow == "drr" else []
    return dict(files=rows, groups=groups, sources=(), provisional=True)


def _drr_membership_preview(folder, previous, inventory):
    """Show newly discovered names without discarding existing file details."""
    catalog, signature = previous
    old = {name for name, _, _ in signature if name.lower().endswith((".csv", ".xlsx"))}
    current = {row[0]: row for row in inventory if row[0].lower().endswith((".csv", ".xlsx"))}
    if old == current.keys():
        return None
    root = Path(folder)
    removed = {str(root / name) for name in old - current.keys()}
    rows = [row for row in catalog["files"] if row["id"] not in removed]
    known = {row["id"] for row in rows}
    added = _filename_preview(root, "drr", [current[name] for name in current.keys() - old
                                           if str(root / name) not in known])
    rows.extend(added["files"])
    rows.sort(key=lambda row: (-row["modified"], row["source"].casefold()))
    groups = []
    for group in catalog["groups"]:
        if removed.isdisjoint(group["members"]):
            groups.append(group)
        else:
            members = [path for path in group["members"] if path not in removed]
            if members:
                groups.append(dict(group, members=members, count=len(members), status="checking",
                                   complete=False, detail="Checking acquisition grids…"))
    groups.extend(added["groups"])
    groups.sort(key=lambda group: -group["modified"])
    return dict(files=rows, groups=groups, sources=(), membership_preview=True)


def _catalog_inventory(folder,workflow,include_all=False,*,publish_initial=None):
    """Track only inputs which can change this picker, excluding its own cache."""
    from core.load_cancellation import check_load_cancelled
    root=Path(folder).resolve()
    if workflow=="megasweep":
        from core.megasweep_catalog import inventory
        rows=inventory(root, recursive=include_all)
    elif workflow=="drr":
        from core.drr_inventory import drr_source_rows
        rows=drr_source_rows(root,include_all=include_all,missing_ok=True)
    else:
        from core.pl_sources import list_pl_source_files
        stats={}
        sources=list_pl_source_files(str(root),stats=stats)
        rows=[[name,stats[name].st_size,stats[name].st_mtime_ns] for name in sources]
    if publish_initial and rows:
        publish_initial(_filename_preview(root,workflow,rows))
    if workflow=="drr":
        rows.extend(_saved_drr_inventory(root))
    elif workflow in {"pl","cmp"}:
        for mode in (("PL","Compare") if workflow=="cmp" else ("PL",)):
            for path in (root/"Processed Data"/mode).rglob("*.metadata.json"):
                check_load_cancelled()
                try:stat=path.stat()
                except FileNotFoundError:continue
                rows.append([path.relative_to(root).as_posix(),stat.st_size,stat.st_mtime_ns])
    return sorted(rows)


def _saved_drr_rows(root,cancellation=None):
    import os
    from stat import FILE_ATTRIBUTE_REPARSE_POINT,S_ISREG
    from core.drr_processed_groups import discover_group_entries
    rows=[];parents={}
    for metadata,entry in discover_group_entries(root):
        if cancellation:cancellation.check()
        path=metadata.with_name(metadata.name.removesuffix(".metadata.json")+".dat")
        resolved=None
        if entry is not None:
            # The listing gives a regular file's size, time and true name; its
            # final path is its directory's plus that name.
            try:
                leaf=entry.stat(follow_symlinks=False)
                if S_ISREG(leaf.st_mode) and not getattr(leaf,"st_file_attributes",0)&FILE_ATTRIBUTE_REPARSE_POINT:
                    directory=os.path.dirname(entry.path)
                    if directory not in parents:parents[directory]=Path(directory).resolve()
                    stat,resolved=leaf,parents[directory]/entry.name
            except OSError:pass
        if resolved is None:
            try:stat=path.stat()
            except OSError:continue
            resolved=path.resolve()
        rows.append(dict(id=str(resolved),source=path.relative_to(root).as_posix(),name=path.name,kind="DAT",status="saved",saved=True,
            modified=stat.st_mtime,size=stat.st_size,processedAt="",background=False,detail="Saved processed DRR matrix"))
    return rows


# Relative, already normalized names: no drive, no empty, "." or ".." segment.
_PORTABLE_NAME=re.compile(r"(?!\.{1,2}(?:/|$))[^/\\:]+(?:/(?!\.{1,2}(?:/|$))[^/\\:]+)*")


def _drr_catalog_rows(root,sources,saved=()):
    from core.drr_sources import group_drr_sources
    from ui_qt.quick.catalog_summary import source_catalog_detail,group_catalog_detail
    # Portable names below the root need no path arithmetic for each file.
    import os
    base=str(root);plain=os.sep=="\\" and not base.endswith(os.sep)
    paths={source.source:(base+os.sep+source.source.replace("/",os.sep)
                          if plain and _PORTABLE_NAME.fullmatch(source.source) else str(root/source.source))
           for source in sources}
    rows=[]
    for source in sources:
        rows.append(dict(id=paths[source.source],source=source.source,name=source.filename,
            kind=source.classification,status="processed" if source.processed else "new",saved=False,
            modified=source.modified_time,size=source.size_bytes,processedAt="",background=source.is_background,
            detail=source_catalog_detail(source),
            linkedBackgrounds=list(source.linked_backgrounds),savedModes=list(source.saved_baseline_modes)))
    groups=[]
    from collections import Counter
    from datetime import datetime
    grouped=group_drr_sources(sources)
    repeated=Counter((group.title,group.is_background) for group in grouped)
    def detail(group):
        text=group_catalog_detail(group)
        if repeated[group.title,group.is_background]<2 or not group.modified_time:return text
        # Batches of one condition share a name, so their times tell them apart.
        times=[datetime.fromtimestamp(source.modified_time) for source in group.files]
        first,last=min(times),max(times)
        span=f"{first:%m-%d %H:%M}"+("" if first==last else f"–{last:%H:%M}" if first.date()==last.date() else f"–{last:%m-%d %H:%M}")
        return " · ".join(value for value in (span,text) if value)
    for group in grouped:
        groups.append(dict(id=group.key,name=group.title,session=group.session_date,
            members=[paths[source.source] for source in group.files],modified=group.modified_time,
            background=group.is_background,kind=group.classification,processedCount=group.processed_count,
            count=len(group.files),complete=group.grid_complete,detail=detail(group)))
    return dict(files=sorted([*rows,*saved],key=lambda row:(-row["modified"],row["source"].casefold())),groups=groups,sources=tuple(sources))


_COMPARE_DEFAULTS=dict(grouping=dict(power_tolerance_fraction=.05,in_k_angle=0.,in_kp_angle=45.,out_k_angle=0.,out_kp_angle=45.,
    tolerance=15.,rot1_is_output=False),vp=False,wanted=("KK","KKp"),sourceFilter="pl")


def _compare_catalog_rows(root,files,options,cancellation=None):
    """Layer coherent Compare groups over the shared PL source inventory."""
    from core.compare_groups import compare_group_rows,read_compare_records
    from core.processing import group_compare_sources
    options={**_COMPARE_DEFAULTS,**(options or {})}
    check=cancellation.check if cancellation else None
    rows=[dict(row,status="unknown",processedAt="",channel="",detail="No Compare channel recognized in the filename")
          for row in files if not row["saved"] and Path(row["id"]).suffix.casefold() in {".csv",".xlsx"}]
    candidates=[row["id"] for row in rows if options["sourceFilter"]=="all" or row["kind"]=="PL"]
    described=compare_group_rows(str(root),candidates,read_compare_records(root,check),{row["id"]:row["modified"] for row in rows},
        vp=bool(options["vp"]),wanted=tuple(options["wanted"]),groups=group_compare_sources(candidates,**options["grouping"]))
    lookup={row["id"]:row for row in rows};groups=[]
    for group in described:
        if check:check()
        # The picker badge has no "mixed" tone; saved single panels are partial.
        status="partial" if group["status"]=="mixed" else group["status"]
        channels={name:key for key,name in group["mapping"].items()}
        for name in group["sources"]:
            row=lookup.get(name)
            if row is not None:
                row.update(status=status,channel=channels.get(name,""),detail=group["label"]+(" · "+channels[name] if name in channels else " · channel not assigned"))
        # The group label already lists its channels; only add what it omits.
        detail=("Duplicate channel files: "+", ".join(sorted(group["duplicates"])) if group["duplicates"]
                else "" if len(group["mapping"])>=2 else "Fewer than two channels recognized")
        groups.append(dict(id=group["key"],name=group["label"],session=group["modifiedText"],members=list(group["sources"]),
            modified=group["modified"],background=False,kind="Compare",processedCount=0,count=len(group["sources"]),
            complete=len(group["mapping"])>=2,detail=detail,status=status))
    return dict(files=rows,groups=groups,sources=())


def scan_catalog(folder,workflow,*,include_all=False,cache_path=None,cancellation=None,force=False,_uncached=False,
                 publish_cached=None,publish_inventory=None,compare_options=None,parallel_inspection=True,
                 preview_history=True,defer_write=None,rows=None):
    from core.load_cancellation import load_scope
    root=Path(folder).resolve()
    with load_scope(cancellation):
        if workflow=="cmp":
            # Compare lists the same raw files as PL, so it reads PL's cached
            # inventory instead of keeping a second index of the folder.
            base=scan_catalog(root,"pl",include_all=include_all,cache_path=cache_path,cancellation=cancellation,force=force)
            return _compare_catalog_rows(root,base["files"],compare_options,cancellation)
        if workflow=="megasweep":
            from core.megasweep_catalog import scan
            return scan(root, cancellation, recursive=include_all, rows=rows,
                        cache_path=Path(cache_path).with_suffix(".tables.json") if cache_path is not None else None,
                        publish=publish_inventory)
        if workflow=="pl" and not _uncached and cache_path is not None:
            from core.source_catalog_cache import SourceCatalogCache
            cache=SourceCatalogCache(str(root),workflow+"-"+str(int(include_all)),cache_root=Path(cache_path).parent/"inventory")
            return cache.refresh(lambda:scan_catalog(root,workflow,include_all=include_all,cache_path=cache_path,cancellation=cancellation,_uncached=True),force=force,publish_cached=publish_cached)
        if workflow=="pl":
            from core.pl_sources import list_pl_source_files,classify_pl_source,discover_pl_processing_status
            stats={}
            paths=list_pl_source_files(str(root),stats=stats);ambiguous=set()
            status=discover_pl_processing_status(root,paths,ambiguous_sources=ambiguous)
            rows=[]
            for source in paths:
                if cancellation:cancellation.check()
                path=root/source
                stat=stats[source]
                saved=path.suffix.casefold()==".dat"
                kind=classify_pl_source(source)
                state="saved" if saved else "processed" if source in status else "unknown" if source in ambiguous else "new"
                rows.append(dict(id=str(path),source=source,name=path.name,kind=kind,status=state,saved=saved,
                    modified=stat.st_mtime,size=stat.st_size,processedAt=status.get(source,""),background=kind=="REF",
                    detail=("REF raw preview · no background subtraction" if kind=="REF" else "History unknown · legacy metadata matches multiple files" if state=="unknown" else "")))
            return dict(files=sorted(rows,key=lambda row:(-row["modified"],row["source"].casefold())),groups=[],sources=())
        from core.drr_inventory import shared_metadata_listings
        with shared_metadata_listings():
            return _scan_drr_catalog(root,include_all,cache_path,cancellation,force,publish_cached,publish_inventory,
                parallel_inspection,preview_history,defer_write)


def _scan_drr_catalog(root,include_all,cache_path,cancellation,force,publish_cached,publish_inventory,
                      parallel_inspection,preview_history,defer_write):
    from core.drr_sources import DrrSourceCache
    from core.drr_catalog import load_drr_catalog
    from core.drr_inventory import fresh_metadata_listings
    from core.source_catalog_cache import SourceCatalogCache
    cache_root=Path(cache_path).parent/"inventory" if cache_path is not None else None
    saved_seen=[]
    def saved_inventory():
        # Only the first look may share the listing taken as this check began.
        if saved_seen:fresh_metadata_listings()
        saved_seen.append(_saved_drr_inventory(root))
        return saved_seen[-1]
    saved_cache=SourceCatalogCache(str(root),"quick-DRR-saved-v1",cache_root=cache_root,inventory_provider=saved_inventory)
    def saved_rows():
        if cache_root is None:return _saved_drr_rows(root,cancellation)
        from core.drr_processed_groups import load_group_verdicts,store_group_verdicts
        # Which results are plain DR/R matrices is read from each file once.
        load_group_verdicts(cache_root)
        rows=_saved_drr_rows(root,cancellation)
        if defer_write is None:store_group_verdicts(cache_root)
        else:defer_write(lambda:store_group_verdicts(cache_root))
        return rows
    saved=saved_cache.refresh(saved_rows,force=force,defer_write=defer_write)
    prepared_sources=prepared_rows=None
    def prepare(sources):
        nonlocal prepared_sources,prepared_rows
        if sources is not prepared_sources:
            prepared_sources,prepared_rows=sources,_drr_catalog_rows(root,sources,saved)
        return prepared_rows
    if saved and publish_cached is not None:publish_cached(prepare(()))
    cache=DrrSourceCache(cache_path,load_on_init=False)
    sources=load_drr_catalog(root,cache,force=force,include_all=include_all,parallel_inspection=parallel_inspection,cache_root=cache_root,
        # A caller already showing this folder's list needs no second copy
        # of it; a stale snapshot is then rejected without being decoded.
        publish_cached=(lambda sources:publish_cached(prepare(sources))) if publish_cached is not None and preview_history else None,
        publish_inventory=(lambda sources:publish_inventory(prepare(sources))) if publish_inventory is not None else None,
        defer_write=defer_write)
    if cancellation:cancellation.check()
    result=prepare(sources)
    # Saved exports can change while a cold raw inspection is still busy.
    # Revalidate their small inventory before certifying the final catalog.
    # The rows above stand if their inventory held while they were read
    # and still holds; only then is reading the snapshot back unnecessary.
    checked=list(saved_seen)
    fresh_metadata_listings()
    if checked and all(rows==checked[0] for rows in checked[1:]) and _saved_drr_inventory(root)==checked[0]:
        current_saved=saved
    else:
        current_saved=saved_cache.refresh(saved_rows,defer_write=defer_write)
    if cancellation:cancellation.check()
    if current_saved!=saved:
        result={**result,"files":sorted([row for row in result["files"] if not row["saved"]]+current_saved,
            key=lambda row:(-row["modified"],row["source"].casefold()))}
    return result


class SourceCatalogBridge(QObject):
    snapshotChanged=Signal()
    selectionAccepted=Signal(str,object)
    dialogRequested=Signal(str,bool)
    statusMessage=Signal(str)
    operationCompleted=Signal(str,float)
    _completed=Signal(int,object,str,float,object)
    _previewed=Signal(int,object)
    _watch_checked=Signal(int,object)
    _trusted=Signal(int,object)
    _grown=Signal(int,bool)
    # The last session's list may be used while the same files are rechecked.
    _trust_stored_list=True

    def __init__(self,*,settings,parent=None):
        super().__init__(parent)
        self.settings=settings
        self._workflow,self._folder,self._query="pl","",""
        self._type=str(settings.value("quick/catalog/plType","PL"))
        self._megasweep_type="All"
        self._megasweep_mode="PL";self._megasweep_scope="folder";self._megasweep_experiment=""
        self._compare_options=None;self._compare_status="all"
        self._status_filter=str(settings.value("pl/source_filter","all"))
        self._saved_only=self._include_all=self._include_backgrounds=False
        self._only_new=str(settings.value("drr/source_unprocessed_only",True)).lower() in {"true","1","yes","on"}
        self._selected=[];self._explicit_selected=set();self._selected_group="";self._focused=""
        self._reopen_group_pending=False
        self._loaded_positions={}
        self._pending_load_position=None
        self._catalog=dict(files=[],groups=[],sources=())
        self._catalog_validated=False
        self._preserve_catalog=False
        self._indexed_catalog=None;self._lookup={};self._counts={status:0 for status in ("new","processed","unknown")}
        self._marked_paths, self._marked_focus = set(), ""
        self._file_filter = None
        self._visible_order = {}
        self._visible_group = None
        self._busy,self._closed,self._generation=False,False,0
        self._quiet=self._calm=False
        self._dialog_open=self._foreground_busy=self._prepare_pending=False
        self._status,self._error="Choose an experiment folder.",""
        self._cancel=None;self._future=None
        self._scan_scope=None
        self._executor=ThreadPoolExecutor(max_workers=1,thread_name_prefix="dptk-source-catalog")
        self._groups,self._files,self._chosen=CatalogModel(self),CatalogModel(self),CatalogModel(self)
        self._completed.connect(self._finish)
        self._previewed.connect(self._preview)
        self._watch_checked.connect(self._finish_watch_check)
        self._trusted.connect(self._trust)
        self._watcher=QFileSystemWatcher(self)
        self._watch_timer=QTimer(self);self._watch_timer.setSingleShot(True);self._watch_timer.setInterval(350)
        self._watch_timer.timeout.connect(self._watch_refresh)
        self._watcher.directoryChanged.connect(self._directory_changed)
        self._refresh_pending=self._watch_active=self._watch_probe_running=False
        self._watch_serial=0;self._watch_cancel=None
        self._check_requested=False
        self._watch_signature=None
        self._watch_candidate=None;self._watch_candidate_since=0.
        self._watch_settle_ms=3000
        self._growth_timer=QTimer(self);self._growth_timer.setSingleShot(True);self._growth_timer.setInterval(3000)
        self._growth_timer.timeout.connect(self._check_growth)
        self._grown.connect(self._finish_growth)
        self._order_stale=False
        self._resort=False
        self._quiet_before=None
        self._prepare_timer=QTimer(self);self._prepare_timer.setSingleShot(True);self._prepare_timer.setInterval(150)
        self._prepare_timer.timeout.connect(self._prepare_refresh)

    @Property(QObject,constant=True)
    def groupsModel(self):return self._groups
    @Property(QObject,constant=True)
    def filesModel(self):return self._files
    @Property(QObject,constant=True)
    def chosenModel(self):return self._chosen
    def _quiet_active(self):
        """A validated list is being rechecked because known files changed.

        The same files and groups remain listed, so the picker stays usable
        instead of blocking on a live acquisition every time it is reopened.
        """
        return self._quiet and self._busy

    @Property("QVariantMap",notify=snapshotChanged)
    def snapshot(self):
        quiet=self._quiet_active();busy=self._busy and not quiet;validated=self._catalog_validated or quiet
        return dict(workflow=self._workflow,folder=self._folder,query=self._query,type=self._type,megasweepType=self._megasweep_type,megasweepScope=self._megasweep_scope,megasweepMode=self._megasweep_mode,experimentRoot=self._megasweep_experiment,scanFolder=self._active_scan_scope()[1],statusFilter=self._status_filter,
            savedOnly=self._saved_only,includeAll=self._include_all,includeBackgrounds=self._include_backgrounds,onlyNew=self._only_new,
            selected=list(self._selected),compareStatus=self._compare_status,selectedGroup=self._selected_group,focused=self._focused,reopenPositionPending=self._reopen_group_pending,busy=busy,status=self._status,error=self._error,
            counts=dict(self._counts),canAccept=bool(self._selected) and (validated or set(self._selected)<=self._explicit_selected),
            canAddGroup=not busy and validated,
            # Repeats are matched on inspected grids, which a stored list lacks.
            canAddRepeats=not busy and validated and bool(self._catalog["sources"]),detail=self._lookup.get(self._focused,{}).get("detail",""))

    @Slot(str,str,"QVariantList",bool)
    def open(self,workflow,folder,selected,saved_only=False):
        if self._configure(workflow,folder,selected,saved_only,restore_position=True):
            self._dialog_open=True
            self._prepare_pending=False;self._prepare_timer.stop()
            self._watch_active=True
            scope=self._active_scan_scope()
            self._resort=True
            # Opening a picker changes selection, not its source inventory.
            # Reuse an ongoing inspection or the last validated list; a small
            # asynchronous inventory probe catches changes while it was hidden.
            if self._busy and self._scan_scope==scope:
                if not self._foreground_busy:self._cancel.resume()
                return
            if self._catalog_validated:
                self._sync_watches()
                self._check_on_open()
            else:self.refresh()

    def _active_scan_scope(self):
        if self._workflow == "megasweep":
            root=self._megasweep_experiment if self._megasweep_scope=="experiment" else self._folder
            return (self._workflow,root,self._megasweep_scope!="folder",self._megasweep_mode,self._megasweep_scope)
        if self._workflow=="cmp":return (self._workflow,self._folder,False,repr(self._compare_options))
        return (self._workflow,self._folder,self._include_all)

    def openCompare(self,folder,selected,options):
        """Open with Compare's coherent groups for its current angle settings."""
        if self._closed:return
        folder=str(Path(folder).resolve())
        options={**options,"grouping":dict(sorted(options["grouping"].items())),"wanted":tuple(options["wanted"])}
        if options!=self._compare_options and (self._workflow,self._folder)==("cmp",folder):
            # Groups depend on these settings; the file inventory stays cached.
            self._reset_megasweep_scope()
        self._compare_options=options
        self.open("cmp",folder,selected,False)

    def openMegasweep(self,folder,experiment_root,mode,selected):
        """Open at a measurement folder with a mode-specific search scope."""
        if self._closed:return
        mode=str(mode)
        if mode not in {"PL","Reflection","Transport"}:raise ValueError("Unknown Megasweep mode")
        folder=str(Path(folder).resolve()); experiment=str(Path(experiment_root or folder).resolve())
        scope=str(self.settings.value("quick/catalog/megasweepScope/"+mode,"experiment"))
        if scope not in {"folder","subfolders","experiment"}:scope="experiment"
        changed=(self._workflow!="megasweep" or folder!=self._folder or experiment!=self._megasweep_experiment
                 or mode!=self._megasweep_mode or scope!=self._megasweep_scope)
        self._megasweep_mode,self._megasweep_experiment,self._megasweep_scope=mode,experiment,scope
        self._query="";self._megasweep_type="Transport" if mode=="Transport" else "Optical"
        if changed and (self._workflow,self._folder)==("megasweep",folder):
            self._reset_megasweep_scope()
        self.open("megasweep",folder,selected,False)
        if self._selected and self._focused != self._selected[-1]:
            self._focused = self._selected[-1]
            self._refresh_selection()

    def _reset_megasweep_scope(self):
        self._prepare_timer.stop();self._prepare_pending=False
        if self._cancel:self._cancel.cancel()
        self._generation+=1;self._busy=False;self._scan_scope=None
        self._stop_watches();self._catalog=dict(files=[],groups=[],sources=())
        self._catalog_validated=False;self._watch_signature=None;self._order_stale=False

    @Slot(str,str)
    def prepare(self,workflow,folder):
        """Warm the active folder without opening or changing a picker draft."""
        if self._closed or workflow not in {"pl","drr","megasweep"} or not folder:return
        folder=str(Path(folder).resolve())
        if (workflow,folder)!=(self._workflow,self._folder):
            self._dialog_open=False
            if not self._configure(workflow,folder,[],False):return
        self._watch_active=True
        self._sync_watches()
        if self._busy:return
        if self._catalog_validated:
            if not self._watch_probe_running and not self._watch_timer.isActive():self._watch_timer.start(350)
        elif not self._prepare_pending:
            self._prepare_pending=True
            self._prepare_timer.start()

    def _prepare_refresh(self):
        if self._closed or not self._prepare_pending or self._foreground_busy:return
        self._prepare_pending=False
        if not self._busy:self.refresh()

    @Slot(bool)
    def setForegroundBusy(self,busy):
        """Yield source inspection while an explicitly requested load runs."""
        busy=bool(busy)
        if self._closed or busy==self._foreground_busy:return
        self._foreground_busy=busy
        if self._foreground_busy:
            self._watch_timer.stop();self._cancel_watch_check()
            self._refresh_pending=True
        if self._cancel:
            if self._foreground_busy:self._cancel.pause()
            else:self._cancel.resume()
        if not self._foreground_busy and self._prepare_pending:self._prepare_timer.start(0)
        elif not self._foreground_busy and self._refresh_pending and self._watch_active:self._watch_timer.start(0)

    def _configure(self,workflow,folder,selected,saved_only=False,*,restore_position=False):
        if self._closed or workflow not in {"pl","drr","megasweep","cmp"}:return
        folder=str(Path(folder or Path.cwd()).resolve())
        changed=(workflow,folder)!=(self._workflow,self._folder)
        if changed or bool(saved_only)!=self._saved_only:
            self._focused="";self._selected_group=""
        self._workflow,self._folder,self._saved_only=workflow,folder,bool(saved_only)
        loaded = self._loaded_positions.get((workflow, folder, bool(saved_only))) if restore_position else None
        # Reopening the exact successful selection uses its canonical paths.
        # The loader still revalidates inputs when the user accepts the draft.
        selected = tuple(selected)
        if loaded is not None and selected == loaded[0]:
            self._selected = list(loaded[0])
        else:
            self._selected=[str(Path(path).resolve()) for path in selected]
        self._explicit_selected=set(self._selected)
        # Incoming sources are a fallback until a successful load is recorded.
        # Clear, canceled drafts and failed selections cannot replace that load.
        if self._selected and self._focused not in self._selected:self._focused=self._selected[-1]
        if loaded is not None:
            self._focused=loaded[1]
            self._selected_group=""
        self._reopen_group_pending=bool(restore_position and workflow=="drr" and not saved_only and self._focused)
        if changed:
            self._prepare_timer.stop();self._prepare_pending=False
            if self._cancel:self._cancel.cancel()
            self._generation+=1;self._busy=False;self._scan_scope=None
            self._stop_watches()
            self._selected_group="";self._catalog=dict(files=[],groups=[],sources=());self._catalog_validated=False
            self._watch_signature=None
        self._refresh_models()
        return True

    @Slot(str,str,"QVariantList")
    def recordLoaded(self,workflow,folder,files):
        """Bookmark a successful measurement load, separately from picker drafts."""
        if self._closed or workflow not in {"pl","drr","megasweep"}:return
        paths=tuple(str(Path(path).resolve()) for path in files)
        if not paths:return
        scope=(workflow,str(Path(folder or Path.cwd()).resolve()),all(Path(path).suffix.casefold()==".dat" for path in paths))
        previous=self._loaded_positions.get(scope)
        pending=self._pending_load_position
        if pending is not None and pending[:2]==(scope,paths):
            target=pending[2]
            self._pending_load_position=None
        elif previous is not None and previous[0]==paths:
            # Reprocessing the same loaded selection must not move its bookmark.
            target=previous[1]
        else:target=paths[-1]
        self._loaded_positions[scope]=(paths,target)

    @Slot(str,str,"QVariantList",bool)
    def refreshCurrent(self,workflow,folder,selected,force=False):
        if self._configure(workflow,folder,selected,False):self.refresh(force)

    def _scan_catalog(self,folder,workflow,**options):
        return scan_catalog(folder,workflow,**options)

    def _scan_options(self):
        return dict(compare_options=self._compare_options) if self._workflow=="cmp" else {}

    def _source_inventory(self,folder,workflow,include_all=False,*,publish_initial=None):
        return _catalog_inventory(folder,workflow,include_all,publish_initial=publish_initial)

    def _scan_inventory(self, folder, workflow, include_all, publish_initial, *, previous=None):
        """Return the watch signature and any metadata reusable by this scan."""
        inventory = self._source_inventory(folder,workflow,include_all,
            publish_initial=None if previous else publish_initial)
        if workflow == "drr":
            if previous and publish_initial:
                update = _drr_membership_preview(folder, previous, inventory)
                if update is not None:
                    publish_initial(update)
            # Windows worker startup costs more than serial validation for
            # typical detector folders. Avoid even the pool's extra stat pass.
            csv_bytes = sum(size for name, size, _ in inventory if name.lower().endswith(".csv"))
            return inventory, dict(parallel_inspection=csv_bytes >= 128 * 1024**2)
        return inventory, dict(rows=inventory) if workflow == "megasweep" else {}

    def _display_cache(self,folder,workflow,include_all,cache_path):
        from core.source_catalog_cache import SourceCatalogCache
        # This snapshot is a display aid, never a validated inventory or source
        # inspection. A live acquisition can prevent the certified raw/history
        # caches from being written for hours; its last list is still useful.
        namespace=f"quick-picker-display-v1-{type(self).__name__}-{workflow}-{int(include_all)}"
        return SourceCatalogCache(folder,namespace,cache_root=Path(cache_path).parent/"inventory",
            inventory_provider=lambda:[])

    @staticmethod
    def _display_snapshot(result):
        if not isinstance(result,dict) or not isinstance(result.get("files"),list) or not isinstance(result.get("groups"),list):return None
        required={"id","source","name","kind","status","saved","modified","processedAt","background","detail"}
        if not all(isinstance(row,dict) and required<=row.keys() for row in result["files"]):return None
        required={"id","name","session","members","modified","background","kind","processedCount","count","complete","detail"}
        if not all(isinstance(row,dict) and required<=row.keys() for row in result["groups"]):return None
        return dict(files=result["files"],groups=result["groups"],sources=())

    @Slot()
    @Slot(bool)
    def refresh(self,force=False,*,quiet=False):
        if self._closed:return
        from hashlib import sha256
        # A quiet recheck may itself be replaced; its list is still the last
        # validated one.
        validated=self._catalog_validated or self._quiet_active()
        if self._cancel:self._cancel.cancel()
        cancellation=self._cancel=_CatalogCancellation()
        if self._foreground_busy:cancellation.pause()
        self._prepare_timer.stop();self._prepare_pending=False
        self._generation+=1;generation=self._generation
        self._watch_timer.stop();self._refresh_pending=False
        self._cancel_watch_check()
        self._watch_candidate=None;self._watch_candidate_since=0.
        active=self._active_scan_scope()
        workflow,folder,include_all=active[:3]
        same_scope = self._scan_scope == active
        self._scan_scope=active
        from PySide6.QtCore import QSettings,QStandardPaths
        base=Path(self.settings.fileName()).parent if self.settings.format()==QSettings.IniFormat else Path(QStandardPaths.writableLocation(QStandardPaths.CacheLocation))
        cache_base=base/"quick-source-catalog"
        if workflow=="megasweep":cache_base=cache_base/("megasweep-v2-"+sha256(repr(active).encode()).hexdigest())
        cache=cache_base/(sha256(folder.casefold().encode()).hexdigest()+".json")
        self._preserve_catalog=validated
        self._quiet=bool(quiet and not force and validated and same_scope and workflow in {"drr","pl","megasweep","cmp"})
        # Unlike a stored list that is trusted later, this one changes nothing on the screen until it is checked.
        self._calm=self._quiet
        cold = not self._catalog["files"]
        previous = ((self._catalog, self._watch_signature) if self._preserve_catalog and
                    same_scope and workflow == "drr" and self._watch_signature is not None else None)
        unchanged=self._calm and not self._error
        self._busy=True;self._catalog_validated=False;self._error=""
        if not self._quiet:
            self._status=("Source inventory is available; checking acquisition grids and processing history…"
                          if self._preserve_catalog else "Inspecting sources and saved processing history…")
        if not unchanged:self.snapshotChanged.emit()
        extra=self._scan_options()
        preserve=self._preserve_catalog
        trust_scope=self._trust_stored_list and workflow in {"drr","pl"}
        trust=trust_scope and not force
        def run():
            start=perf_counter()
            inventory=None
            # Snapshots certified by this check are saved once its list is shown.
            pending=[]
            try:
                from core.load_cancellation import load_scope,check_load_checkpoint
                preview=lambda value:self._previewed.emit(generation,value) if not self._closed and generation==self._generation else None
                with load_scope(cancellation):
                    check_load_checkpoint()
                    display_cache=self._display_cache(folder,workflow,include_all,cache)
                    stored=display_cache.read_with_inventory() if cold else None
                    cached=self._display_snapshot(stored[1]) if stored is not None else None
                    if cached is not None:preview(cached)
                    # Capture the pre-scan signature after the optimistic list
                    # was published. A change during inspection must still be
                    # found by the post-scan watch probe.
                    initial = preview if previous or cold and not (cached and cached["files"]) else None
                    inventory, inputs=self._scan_inventory(folder,workflow,include_all,initial,previous=previous)
                    check_load_checkpoint()
                    if (cached is not None and cached["files"] and stored[0] and trust
                            and [row[0] for row in stored[0]]==[row[0] for row in inventory]):
                        # The folder holds exactly the files this list was
                        # checked for, so it is usable while they are rechecked.
                        if not self._closed and generation==self._generation:self._trusted.emit(generation,cached)
                if workflow=="drr" and (preserve or cached is not None and cached["files"]):
                    # The picker keeps the list it shows until the checked one
                    # arrives; do not rebuild the previous session's copy.
                    inputs=dict(inputs,preview_history=False)
                # The first DRR list already includes browsable groups. Avoid a
                # second preview that opens every header before full inspection.
                inventory_preview = None if workflow == "drr" and initial else preview
                if workflow=="drr":inputs=dict(inputs,defer_write=pending.append)
                result=self._scan_catalog(folder,workflow,include_all=include_all,cache_path=cache,cancellation=cancellation,force=bool(force),
                    publish_cached=preview,publish_inventory=inventory_preview,**extra,**inputs)
                cancellation.checkpoint()
                snapshot=self._display_snapshot(result)
                # Remember which files the list describes; a later session
                # may show it at once if the same files are still there.
                if snapshot is not None:pending.append(lambda:display_cache.store(inventory if trust_scope else [],snapshot))
                # Collect parent directories once on the worker. A warm reopen
                # only needs to check those directories, not every source.
                directories = {dirname(row["id"]) for row in result["files"]}
                directories.update(result.get("watch_dirs", ()))
                result = dict(result, watch_dirs=directories)
                error=""
            except Exception as failure:result,error=None,"" if cancellation.cancelled else str(failure)
            if not self._closed and generation==self._generation:
                self._completed.emit(generation,result,error,(perf_counter()-start)*1000,inventory)
            for save in pending:
                # A failed save only means the next session inspects again.
                try:save()
                except Exception:pass
        self._future=self._executor.submit(run)

    @Slot(int,object)
    def _preview(self,generation,result):
        if self._closed or generation!=self._generation or not self._busy or self._calm:return
        if result.get("membership_preview"):
            self._catalog=result
            self._refresh_models()
            return
        if result.get("provisional") and self._catalog["files"]:return
        if not self._quiet:self._status="Source inventory is available; checking acquisition grids and processing history…"
        # A saved-results-only or filename-only preview is useful on a cold
        # open. It must not replace a validated list during a warm refresh.
        saved_preview=result["files"] and all(row["saved"] for row in result["files"])
        have_raw=any(not row["saved"] for row in self._catalog["files"])
        if saved_preview and have_raw and self._catalog.get("provisional"):
            # Saved results may arrive between the filename and grouped previews.
            self._catalog = dict(self._catalog, files=[*self._catalog["files"], *result["files"]])
            self._refresh_models()
        elif self._preserve_catalog or saved_preview and have_raw:self.snapshotChanged.emit()
        else:
            self._catalog=result;self._catalog_validated=False
            self._refresh_models()

    @Slot(int,object)
    def _trust(self,generation,listed):
        if self._closed or generation!=self._generation or not self._busy or self._catalog is not listed:return
        self._quiet=self._preserve_catalog=True
        self._status=f"{len(listed['files'])} files · {len(listed['groups'])} acquisition groups"
        self._refresh_models()

    @Slot(str)
    def refreshFolder(self,folder):
        if self._folder and Path(folder).resolve()==Path(self._folder).resolve():self.refresh()

    @Slot(int,object,str,float,object)
    def _finish(self,generation,result,error,elapsed,inventory):
        if self._closed or generation!=self._generation:return
        quiet=self._quiet_active() and self._calm
        self._quiet_before=self.snapshot if quiet else None
        self._busy=self._quiet=self._calm=False;self._error=error
        self._order_stale=False
        if quiet and result is not None and not self._resort:result=self._in_place(result)
        if result is not None:self._catalog=result;self._catalog_validated=True;self._watch_signature=inventory
        if result is not None:self._sync_watches()
        self._status=error or f"{len(self._catalog['files'])} files · {len(self._catalog['groups'])} {'measurement' if self._workflow=='cmp' else 'acquisition'} groups"
        if self._workflow=="megasweep" and not error:
            shown=sum(self._megasweep_type in ("All",row["kind"]) for row in self._catalog["files"])
            self._status=f"{shown} file{'s'*(shown!=1)}"
        self._refresh_models()
        self._quiet_before=None
        if self._dialog_open and not quiet:self.statusMessage.emit(self._status)
        self.operationCompleted.emit("catalog",elapsed)
        # A file may have changed while the first scan had no directory watches
        # yet. Recheck its inventory without re-entering the visible busy state.
        self._refresh_pending=False
        if self._watch_active and result is not None:self._watch_timer.start(350)

    def _rechecks_quietly(self):
        """Whether files that come or go change the list without a busy picker."""
        return self._workflow in {"megasweep","pl","drr","cmp"}

    def _in_place(self,result):
        """The new list in the order that is on the screen. A growing scan does not move, a new one is added."""
        old={row["id"]:row for row in self._catalog["files"]}
        found={row["id"]:row for row in result["files"]}
        def shown(row):return {key:value for key,value in row.items() if key not in ("modified","size")}
        for identity,row in old.items():
            if identity in found and shown(found[identity])==shown(row):found[identity]=row
        files,moved=self._merged([found[row["id"]] for row in result["files"]],old)
        groups,regrouped=self._merged(result["groups"],[row["id"] for row in self._catalog["groups"]])
        self._order_stale=moved or regrouped
        return dict(result,files=files,groups=groups)

    @staticmethod
    def _merged(rows,old):
        """``rows`` with the ones listed before in their ``old`` order, and whether that differs from their own."""
        found={row["id"]:row for row in rows}
        if len(found)!=len(rows):return list(rows),False  # Two aliases of one file.
        kept=[identity for identity in old if identity in found]
        known=set(kept)
        moved=kept!=[row["id"] for row in rows if row["id"] in known]
        if not moved and all("group" not in row for row in rows):return list(rows),False
        order=list(kept)
        rank={row["id"]:index for index,row in enumerate(rows)}
        for row in rows:
            identity=row["id"]
            if identity in known:continue
            # Tables of one scan stay next to each other, all others go above the first row that belongs
            # below them. A file that was written again can still stand far below its place.
            index=None if row.get("group") is None else next(
                (i for i,other in enumerate(order) if found[other].get("group")==row["group"]),None)
            if index is None:index=next((i for i,other in enumerate(order) if rank[other]>rank[identity]),len(order))
            order.insert(index,identity)
        return [found[identity] for identity in order],moved

    def _concerns_list(self,inventory):
        """Whether a change of the files can add, remove or reclassify a Megasweep."""
        from core.megasweep.scan_table import is_no_scan
        old,new=({row[0]:tuple(row[1:]) for row in rows} for rows in (self._watch_signature or (),inventory))
        root=Path(self._scan_scope[1])
        for name in old.keys()|new.keys():
            if old.get(name)==new.get(name) or is_no_scan(name) and self._megasweep_type!="All":continue
            if name not in old or name not in new:return True
            # A scan that has begun is recognized once it holds enough points. After that it only grows.
            row=self._lookup.get(str(root/name))
            if row is None or row["kind"] not in {"Optical","Transport"}:return True
        return False

    def _sync_watches(self):
        if not self._watch_active:return
        # Watch only the active experiment and discovered source directories.
        root=Path(self._active_scan_scope()[1])
        paths={str(root),*self._catalog.get("watch_dirs",())}
        if self._workflow=="megasweep" and len(paths)>65:
            # Adding hundreds of network folders would block the window. The newest
            # scans are watched, and every opening of the picker checks all folders.
            paths=set(list(dict.fromkeys([str(root),*(dirname(row["id"]) for row in self._catalog["files"])]))[:65])
        if self._workflow!="megasweep":
            paths.update(str(path) for path in (root/"Initial Data",root/"Initial Data"/"REF",root/"Processed Data",root/"Processed Data"/self._workflow.upper()))
        # QFileSystemWatcher drops removed directories. Only stat new watch
        # targets here, so reopening doesn't visit every acquisition directory.
        current=set(self._watcher.directories())
        if current-paths:self._watcher.removePaths(list(current-paths))
        added = [path for path in paths-current if Path(path).is_dir()]
        if added:self._watcher.addPaths(added)

    def _undecided(self):
        """Tables of the last hour that hold too few points to tell whether they are a Megasweep."""
        from core.megasweep.scan_table import is_no_scan
        from core.megasweep_catalog import is_recent
        rows=[row for row in self._catalog["files"] if row["kind"] not in {"Optical","Transport"}
              and is_recent(row["modified"]) and not is_no_scan(row["source"])]
        return sorted(rows,key=lambda row:-row["modified"])[:20]

    def _follow_growth(self):
        """Windows reports new files of a watched folder, but not that one grows. Ask for the few that matter."""
        if self._workflow=="megasweep" and self._watch_active and self._undecided():self._growth_timer.start()

    def _check_growth(self):
        if self._closed or not self._watch_active:return
        if self._busy or self._watch_probe_running or self._watch_timer.isActive():return  # Its end asks again.
        sizes={row["id"]:row["size"] for row in self._undecided()};serial=self._watch_serial
        def check():
            grown=False
            for path,size in sizes.items():
                try:grown=grown or Path(path).stat().st_size!=size
                except OSError:pass
            if not self._closed:self._grown.emit(serial,grown)
        if sizes:self._executor.submit(check)

    @Slot(int,bool)
    def _finish_growth(self,serial,grown):
        if self._closed or not self._watch_active or serial!=self._watch_serial:return
        if grown:self._watch_timer.start(0)
        else:self._follow_growth()

    def _stop_watches(self):
        self._growth_timer.stop()
        self._watch_active=self._refresh_pending=False
        self._cancel_watch_check()
        self._watch_candidate=None;self._watch_candidate_since=0.
        self._watch_timer.stop()
        if self._watcher.directories():self._watcher.removePaths(self._watcher.directories())

    def _cancel_watch_check(self):
        self._watch_serial+=1
        self._check_requested=False
        if self._watch_cancel:self._watch_cancel.cancel()
        self._watch_cancel=None;self._watch_probe_running=False

    @Slot(str)
    def _directory_changed(self,path):
        if self._watch_active and not self._closed:
            if self._check_requested:
                # An event received during the probe may be newer than its
                # directory snapshot. Recheck after it returns.
                if self._watch_probe_running:self._refresh_pending=True
            else:self._watch_timer.start(350)

    def _check_on_open(self):
        """Check now, even if a delayed post-scan or acquisition check is queued."""
        if self._watch_probe_running:self._cancel_watch_check()
        self._check_requested=True
        self._watch_timer.start(0)

    def _watch_refresh(self):
        if self._closed or not self._watch_active:return
        if self._busy or self._foreground_busy or self._watch_probe_running:
            self._refresh_pending=True
            return
        from core.load_cancellation import LoadCancellation
        self._watch_probe_running=True
        self._watch_serial+=1;serial=self._watch_serial
        active=self._active_scan_scope()
        workflow,folder,include_all=active[:3]
        cancellation=self._watch_cancel=LoadCancellation()
        def check():
            try:
                from core.load_cancellation import load_scope
                with load_scope(cancellation):inventory=self._source_inventory(folder,workflow,include_all)
            except Exception:inventory=None
            if not self._closed and serial==self._watch_serial:self._watch_checked.emit(serial,inventory)
        self._executor.submit(check)

    @Slot(int,object)
    def _finish_watch_check(self,serial,inventory):
        if self._closed or not self._watch_active or serial!=self._watch_serial:return
        self._watch_probe_running=False;self._watch_cancel=None
        explicit,self._check_requested=self._check_requested,False
        pending,self._refresh_pending=self._refresh_pending,False
        megasweep=self._workflow=="megasweep" and self._catalog_validated and self._watch_signature is not None
        self._resort=explicit
        if megasweep and inventory is not None and not explicit and not self._concerns_list(inventory):
            self._watch_signature=inventory;self._order_stale=True
        if inventory is None or inventory==self._watch_signature and not (explicit and self._order_stale):
            # A failed probe is not evidence of changed sources. Do not create
            # a scan -> failed post-scan probe -> scan feedback loop.
            self._watch_candidate=None;self._watch_candidate_since=0.
            if pending:self._watch_timer.start(350)
            else:self._follow_growth()
            return
        # The quiet period protects continuous writes to an existing sweep.
        # New/removed files and explicit reopens can be inspected immediately.
        membership=(self._watch_signature is None or len(inventory)!=len(self._watch_signature)
                    or any(a[0]!=b[0] for a,b in zip(inventory,self._watch_signature)))
        if explicit or membership:
            # Recheck behind the list that is already shown. Someone who opens the
            # picker of PL, DR/R or Compare sees the names of new files at once.
            named=explicit and self._workflow!="megasweep"
            self.refresh(quiet=not membership or self._rechecks_quietly() and not named)
            return
        now=perf_counter()
        # A running scan never settles, but its next points can make it a map.
        if self._watch_candidate is None or inventory!=self._watch_candidate and not megasweep:
            self._watch_candidate=inventory;self._watch_candidate_since=now
        remaining=self._watch_settle_ms-(now-self._watch_candidate_since)*1000
        if remaining>0:
            # Acquisition appends can arrive seconds apart. Keep the validated
            # list usable until the inventory settles, using metadata probes
            # only; a manual Refresh still inspects immediately.
            self._watch_timer.start(max(1,int(remaining)+1))
        else:self.refresh(quiet=True)

    def _pinned_file(self, row):
        # Compare and Megasweep keep explicitly selected files visible even
        # outside the current type. Only those exceptions affect filtering.
        if self._workflow == "megasweep":
            return self._megasweep_type != "All" and row["kind"] not in {self._megasweep_type, "CSV"}
        if self._workflow == "cmp":
            return (self._compare_options or _COMPARE_DEFAULTS)["sourceFilter"] != "all" and row["kind"] != "PL"
        return False

    def _refresh_models(self):
        if self._indexed_catalog is not self._catalog:
            if (self._workflow == "drr" and self._selected_group.startswith("preview|")
                    and not self._catalog.get("provisional")):
                # Never transfer a group choice across a grid split or merge.
                old = next((row for row in self._groups.rows if row["id"] == self._selected_group), None)
                members = set(old["members"]) if old else set()
                self._selected_group = next((row["id"] for row in self._catalog["groups"]
                    if len(row["members"]) == len(members) and members == set(row["members"])), "")
            self._indexed_catalog=self._catalog
            self._file_filter = None
            self._lookup={row["id"]:row for row in self._catalog["files"]}
            self._counts={status:sum(row["status"]==status for row in self._catalog["files"] if not row["saved"] and self._workflow!="megasweep") for status in ("new","processed","unknown")}
        terms=self._query.casefold().replace("−","-").split()
        pinned = frozenset(path for path in self._selected if path in self._lookup and self._pinned_file(self._lookup[path]))
        filters = (self._workflow, self._saved_only, tuple(terms), self._include_backgrounds, self._only_new,
                   self._type, self._status_filter, self._megasweep_type, self._compare_status,
                   (self._compare_options or _COMPARE_DEFAULTS)["sourceFilter"], pinned)
        if self._file_filter == filters:
            self._show_filtered_files()
            return
        groups=[]
        visible_ids={}
        for row in self._catalog["files"]:
            if row["saved"]!=self._saved_only:continue
            if terms:
                searchable = (row["source"]+" "+row["detail"]).casefold().replace("−","-")
                if any(term not in searchable for term in terms):continue
            if not self._saved_only:
                if self._workflow in {"pl","shg"}:
                    if self._workflow=="pl" and self._type!="All" and row["kind"]!=self._type:continue
                    if self._status_filter!="all" and row["status"]!={"unprocessed":"new"}.get(self._status_filter,self._status_filter):continue
                elif self._workflow in {"megasweep", "cmp"}:
                    if self._pinned_file(row) and row["id"] not in pinned:continue
                    if self._workflow=="cmp" and self._compare_status!="all" and row["status"]!=self._compare_status:continue
                elif self._workflow=="drr":
                    if row["background"] and not self._include_backgrounds:continue
                    if self._only_new and row["status"] not in {"new","checking"}:continue
            visible_ids[row["id"]] = len(visible_ids)
        for group in self._catalog["groups"]:
            if any(path in visible_ids for path in group["members"]):groups.append(group)
        self._groups.replace(groups,grow=self._quiet_before is not None)
        self._file_filter = filters
        self._visible_order = visible_ids
        self._visible_group = None
        self._show_filtered_files()

    def _show_filtered_files(self):
        if self._reopen_group_pending:
            target=next((group for group in self._groups.rows if self._focused in group["members"] and self._focused in self._visible_order),None)
            if target is not None:
                self._selected_group=target["id"];self._reopen_group_pending=False
            elif self._catalog_validated or self._quiet_active():self._reopen_group_pending=False
        index = -1 if self._saved_only else self._groups.indexOfId(self._selected_group)
        if self._visible_group == index:
            self._refresh_selection()
            return
        self._visible_group = index
        paths = self._visible_order
        if index >= 0:
            # Acquisition order can differ from the file list's sort order.
            members = self._groups.rows[index]["members"]
            paths = sorted(self._visible_order.keys() & members, key=self._visible_order.get)
        self._show_files(self._lookup[path] for path in paths)

    def _show_files(self, rows):
        selected=set(self._selected)
        self._files.replace([{**row,"selected":row["id"] in selected,"focused":row["id"]==self._focused} for row in rows],
                            grow=self._quiet_before is not None)
        self._refresh_selection()

    def _chosen_paths(self):
        return self._selected

    def _described(self, row):
        return row

    def _refresh_selection(self):
        selected = set(self._selected)
        changed = self._marked_paths ^ selected
        if self._marked_focus != self._focused:
            changed.update((self._marked_focus, self._focused))
        self._marked_paths, self._marked_focus = selected, self._focused
        self._files.update_marks(changed, selected, self._focused)
        chosen = []
        for path in self._chosen_paths():
            row = self._lookup.get(path)
            if row is None:
                row = dict(id=path, name=Path(path).name, source=path, status="external", detail="Selected external file")
            chosen.append(dict(self._described(row), selected=True))
        self._chosen.replace_chosen(chosen)
        if self._quiet_before is None or self.snapshot!=self._quiet_before:self.snapshotChanged.emit()

    @Slot(str,"QVariant")
    def setParameter(self,key,value):
        self._reopen_group_pending=False
        if key=="query":self._query=str(value)
        elif key=="megasweepScope" and self._workflow=="megasweep" and value in {"folder","subfolders","experiment"}:
            value=str(value)
            if value==self._megasweep_scope:return
            self._megasweep_scope=value;self.settings.setValue("quick/catalog/megasweepScope/"+self._megasweep_mode,value)
            self._query="";self._reset_megasweep_scope();self._watch_active=True;self.refresh();return
        elif key=="megasweepType" and value in {"All","Optical","Transport"}:
            self._megasweep_type=str(value)
            # References and point records were not followed while they were hidden.
            if value=="All" and self._order_stale and self._watch_active:self._check_on_open()
        elif key=="type":self._type=str(value);self.settings.setValue("quick/catalog/plType",self._type)
        elif key=="compareStatus" and value in {"all","new","processed","partial","unknown"}:self._compare_status=str(value)
        elif key=="statusFilter":self._status_filter=str(value);self.settings.setValue("pl/source_filter",self._status_filter)
        elif key=="selectedGroup":
            self._selected_group=str(value)
            if self._workflow=="cmp":
                # A coherent group is the unit Compare loads: choosing it
                # replaces the draft with exactly its channel files.
                index = self._groups.indexOfId(self._selected_group)
                group = self._groups.rows[index] if index >= 0 else next(
                    (group for group in self._catalog["groups"] if group["id"] == self._selected_group), None)
                if group:
                    self._selected=list(group["members"])
                    if self._focused not in self._selected:self._focused=self._selected[0] if self._selected else ""
        elif key=="focused":self._focused=str(value);self._refresh_selection();return
        elif key=="savedOnly":self._saved_only=bool(value);self._selected_group=""
        elif key=="includeBackgrounds":self._include_backgrounds=bool(value)
        elif key=="onlyNew":self._only_new=bool(value);self.settings.setValue("drr/source_unprocessed_only",self._only_new)
        elif key=="includeAll":self._include_all=bool(value);self.refresh()
        else:return
        self._refresh_models()

    @Slot()
    def cancelReopenPosition(self):
        self._reopen_group_pending=False

    def _selects_one_file(self):
        return self._workflow in {"pl","megasweep"} or self._saved_only

    @Slot(str,bool)
    def selectFile(self,path,selected):
        self._reopen_group_pending=False
        path=str(Path(path).resolve())
        if selected:
            if self._selects_one_file():self._selected=[path]
            elif path not in self._selected:self._selected.append(path)
            self._focused=path
            self._explicit_selected.add(path)
        elif path in self._selected:self._selected.remove(path);self._explicit_selected.discard(path)
        self._refresh_selection()

    @Slot("QVariantList")
    def addExternal(self,urls):
        paths=[]
        for value in urls:
            url=value if isinstance(value,QUrl) else QUrl(str(value))
            paths.append(str(Path(url.toLocalFile() if url.isLocalFile() else str(value)).resolve()))
        if not paths:return
        self._selected=paths[-1:] if self._selects_one_file() else list(dict.fromkeys([*self._selected,*paths]))
        self._focused=paths[-1];self._explicit_selected.update(paths)
        self._refresh_selection()

    @Slot(str)
    def invoke(self,action):
        if action=="refresh":self.refresh();return
        if action=="browse":self.dialogRequested.emit("catalog",self._workflow in {"drr","cmp"} and not self._saved_only);return
        if action=="clear":
            self._selected=[];self._explicit_selected.clear()
            if self._workflow=="cmp":self._selected_group=""
        elif action=="add-group":
            if not self.snapshot["canAddGroup"]:return
            group=next((group for group in self._catalog["groups"] if group["id"]==self._selected_group),None)
            if group:
                self._selected=list(dict.fromkeys([*self._selected,*group["members"]]))
                if group["members"] and self._focused not in group["members"]:self._focused=group["members"][0]
        elif action=="compatible" and self._selected:
            if not self.snapshot["canAddRepeats"]:return
            from core.drr_sources import compatible_drr_repeats
            root=Path(self._folder)
            source = self._lookup.get(self._selected[0], {}).get("source")
            if source is None:  # External selections can use a directory alias.
                source=next((source.source for source in self._catalog["sources"] if str((root/source.source).resolve())==self._selected[0]),"")
            self._selected=list(dict.fromkeys([*self._selected,*(str((root/path).resolve()) for path in compatible_drr_repeats(self._catalog["sources"],source))]))
        elif action=="accept":
            if self.snapshot["canAccept"]:
                paths=tuple(self._selected)
                scope=(self._workflow,self._folder,all(Path(path).suffix.casefold()==".dat" for path in paths))
                target=self._focused if self._focused in paths else paths[-1]
                self._pending_load_position=(scope,paths,target)
                self._dialog_open=False
                if self._workflow=="megasweep":self._stop_watches()
                self.setForegroundBusy(True)
                self.selectionAccepted.emit(self._workflow,list(self._selected))
            return
        elif action=="cancel":
            self._dialog_open=False
            # The next opening looks again. Until then the disk belongs to the measurement.
            if self._workflow=="megasweep":self._stop_watches()
        self._refresh_models()

    def next_unprocessed(self,completed):
        from core.pl_sources import classify_pl_source
        completed=Path(completed).resolve();kind=classify_pl_source(completed)
        if completed.suffix.casefold()==".dat":return None
        return next((row["id"] for row in self._catalog["files"] if row["kind"]==kind and row["status"]=="new" and not row["saved"] and Path(row["id"])!=completed),None)

    @Slot()
    def close(self):
        if self._closed:return
        self._closed=True;self._generation+=1;self._busy=False;self._refresh_pending=False
        self._prepare_timer.stop();self._prepare_pending=False
        self._stop_watches()
        if self._cancel:self._cancel.cancel()
        # A cancelled inventory can still be unwinding an atomic cache write.
        # Wait for its handles to close before the owner releases its folder.
        self._executor.shutdown(wait=True,cancel_futures=True)
