"""Reuse saved DRR group matrices without resolving or reprocessing raw files."""
import json
import os
import stat as _stat
import threading
from pathlib import Path
from dataclasses import replace


def _metadata(path):
    payload=json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if not isinstance(payload,dict) or payload.get('operation')!='DR/R':
        raise ValueError('Not a saved DRR group.')
    processing=payload.get('processing',{})
    # Unknown/derived products cannot safely be interpreted as a raw DRR map.
    if not isinstance(processing,dict) or 'derivative_order' not in processing or processing['derivative_order'] not in (None,0):
        raise ValueError('This product is not an underived DRR matrix.')
    return payload


_VALID_MAX=4096
_valid_lock=threading.Lock()
_valid_cache={}  # str(path) -> ((size, mtime_ns), is_valid_underived_drr)


def _is_valid_group(path,entry=None):
    """Cached _metadata() validity keyed on file signature (stat is needed anyway).

    A directory entry already holds that signature for a regular file.
    """
    try:
        st=os.stat(path) if entry is None else entry.stat()
    except OSError:
        return False
    if not _stat.S_ISREG(st.st_mode):
        try:_metadata(path);return True
        except (OSError,UnicodeError,ValueError):return False
    key=str(path);sig=(st.st_size,st.st_mtime_ns)
    with _valid_lock:
        hit=_valid_cache.get(key)
    if hit is not None and hit[0]==sig:return hit[1]
    try:
        _metadata(path);valid=True
    except ValueError:
        valid=False
    except (OSError,UnicodeError):
        return False  # transient/unreadable: do not cache
    with _valid_lock:
        if len(_valid_cache)>=_VALID_MAX and key not in _valid_cache:
            _valid_cache.clear()
        _valid_cache[key]=(sig,valid)
        _valid_state['dirty']=True
    return valid


_VALID_FILE='drr-saved-groups-v1.json'
_valid_state={'dirty':False,'loaded':set()}


def load_group_verdicts(directory):
    """Reuse an earlier session's verdicts for files whose signature still holds."""
    directory=Path(directory)
    with _valid_lock:
        if directory in _valid_state['loaded']:return
        _valid_state['loaded'].add(directory)
    try:
        stored=json.loads((directory/_VALID_FILE).read_text(encoding='utf-8'))
        if type(stored) is not dict or stored.get('schema')!=1 or type(stored.get('files')) is not dict:return
        known={key:((row[0],row[1]),row[2]) for key,row in stored['files'].items()
               if type(key) is str and type(row) is list and len(row)==3
               and type(row[0]) is int and type(row[1]) is int and type(row[2]) is bool}
    except (OSError,ValueError,TypeError,RecursionError):return
    with _valid_lock:
        for key,value in known.items():
            if len(_valid_cache)>=_VALID_MAX:break
            # Never replace what this process has already read itself.
            _valid_cache.setdefault(key,value)


def store_group_verdicts(directory):
    """Keep the verdicts read in this session for the next one."""
    import tempfile
    directory=Path(directory)
    with _valid_lock:
        if not _valid_state['dirty']:return
        _valid_state['dirty']=False
        files={key:[sig[0],sig[1],valid] for key,(sig,valid) in _valid_cache.items()}
    temporary=None
    try:
        directory.mkdir(parents=True,exist_ok=True)
        with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir=directory,suffix='.tmp',delete=False) as handle:
            temporary=Path(handle.name)
            json.dump({'schema':1,'files':files},handle,ensure_ascii=False,separators=(',',':'))
        os.replace(temporary,directory/_VALID_FILE)
    except (OSError,TypeError,ValueError):pass
    finally:
        if temporary is not None:
            try:temporary.unlink(missing_ok=True)
            except OSError:pass


def discover_group_entries(folder):
    """List saved groups as (metadata path, directory entry of the matrix).

    The entry is None when the matrix was found without its directory listing.
    One listing per directory answers what a query per file would.
    """
    from core.drr_inventory import metadata_file_entries
    root=Path(folder)
    if root.name.casefold()=='drr' and root.parent.name.casefold()=='processed data':history=root
    elif root.name.casefold()=='processed data':history=root/'DRR'
    else:history=root/'Processed Data'/'DRR'
    # The order of sorted paths, from the listed names alone.
    order=(lambda item:item[0].path.lower().split('\\')) if os.sep=='\\' else (lambda item:item[0].path.split(os.sep))
    found=sorted(((entry,siblings) for _parts,entry,siblings in metadata_file_entries(history)),key=order)
    groups=[]
    for entry,siblings in found:
        try:
            if not _is_valid_group(entry.path,entry):continue
            name=entry.name.removesuffix('.metadata.json')+'.dat'
            matrix=siblings.get(os.path.normcase(name))
            if matrix is not None:
                if matrix.is_file():groups.append((Path(entry.path),matrix))
            elif Path(entry.path).with_name(name).is_file():groups.append((Path(entry.path),None))
        except (OSError,UnicodeError,ValueError):continue
    return groups


def discover_groups(folder):
    return [path for path,_matrix in discover_group_entries(folder)]


def load_group(metadata_path):
    from core.loader import load_dat
    from core.drr_analysis_workspace import create_dataset
    path=Path(metadata_path).resolve();payload=_metadata(path)
    dat=path.with_name(path.name.removesuffix('.metadata.json')+'.dat')
    cube=load_dat(dat);processing=payload['processing']
    sources=payload.get('sources',payload.get('inputs',[]))
    def files(role):
        return [str(item.get('source_path') or item.get('name') or item.get('path'))
                for item in sources if isinstance(item,dict) and item.get('role')==role and (item.get('source_path') or item.get('name') or item.get('path'))]
    provenance={'measurement_files':files('measurement'),'background_files':files('background'),
        'background_mode':processing.get('baseline_selection','Saved processed group'),
        'background_frame':processing.get('baseline_which',''),'processed_dat':str(dat),
        'metadata_path':str(path),'saved_processing':processing,'saved_sources':sources}
    dataset=create_dataset(cube,dat.stem,provenance)
    # Saved preprocessing may use degree 1/window 3; the analysis preview also
    # computes a second derivative and its controls require degree >=2/window >=5.
    window=max(5,min(1001,int(processing.get('savgol_window') or 21)))
    poly=max(2,min(10,int(processing.get('savgol_polyorder') or 2)))
    window=max(window,poly+1)
    if window%2==0:window+=1
    dataset.settings=replace(dataset.settings,sg_window=window,sg_polyorder=poly)
    return dataset
