"""UI-independent Megasweep workflow; numerical routines originate at 2612f6f."""
from pathlib import Path
import numpy as np
from . import DEFAULT_EXPORT_DPI, LEGACY_SCALE_WINDOWS, PAIRS, has_legacy_scale_windows
from . import megasweep_analysis as a
from . import transport_analysis as t
from . import baseline as pl_background
from .peak_maps import TRACK_KEYS, follows_peak, follows_position
from .axis_names import axis_decimals, axis_quantity, axis_text, classify_axis_role, file_token, report_axis
from .spectral_processing import process_spectral_slice


def default_parameters():
    return dict(view='intensity', energy_min=1.247, energy_max=1.428, energy_target=1.3375,
                baseline=595.0, auto_baseline=True, sg_window=31, sg_poly=3, ratio=1.0, tg_is_y=True,
                convention='TG+rBG', transformed=False, cut_type='doping', cut_coordinates='explicit', cut_axis='first', batch_axes='selected', cut_value=0.0,
                epsilon=0.03, min_points=2, exact_coordinates=False, derivative='spectrum',
                derivative_window=9, background_role='custom', background_groups={}, background_average='all_frames', background_scale=1.0, auto_background_scale=False, background_scale_frame=None, background_scale_x=0.0, background_scale_y=0.0, auto_scale_windows=None, background_scale_windows=list(LEGACY_SCALE_WINDOWS),
                x_column='', y_column='', channel='', direction=None, pass_index=None,
                rc_feature='auto', p2p_mode='range', track_energy=None, peak_groups='doping', peak_method='spectrum', cmap='RdBu_r', color_auto=True, vmin=0.0, vmax=1.0, x_auto=True, x_reverse=False, xmin=0.0, xmax=1.0, y_auto=True, y_reverse=False, ymin=0.0, ymax=1.0, export_dpi=DEFAULT_EXPORT_DPI, movie_options={}, movie_ranges={}, movie_colors={})


def _top_gate_axis(x_name, y_name):
    """Resolve the orientation for a requested gate transform of these scan axes."""
    x_role, y_role = a.classify_axis_role(x_name), a.classify_axis_role(y_name)
    if x_role == y_role == 'unknown':
        return 'manual'
    if x_role in ('bg', 'unknown') and y_role in ('tg', 'unknown'):
        return 'y'
    if x_role in ('tg', 'unknown') and y_role in ('bg', 'unknown'):
        return 'x'
    return None


def _params(parameters, dataset=None):
    p = default_parameters(); p.update(parameters or {})
    if dataset is not None and dataset.get('top_gate_axis') in ('x', 'y'):
        p['tg_is_y'] = dataset['top_gate_axis'] == 'y'
    if not pl_background.uses_dark(p): p.pop('pl_background',None)  # Earlier results do not have it, and it does nothing here.
    if p['auto_scale_windows'] is None:
        p['auto_scale_windows'] = has_legacy_scale_windows(p['background_scale_windows'])
    coordinates=p['cut_coordinates']
    if coordinates != 'explicit':
        if coordinates not in ('follow_map','original','transformed'):
            raise ValueError('Unknown cut coordinates: '+str(coordinates))
        transformed=p['transformed'] if coordinates=='follow_map' else coordinates=='transformed'
        if p['cut_axis'] not in ('first','second'): raise ValueError('Unknown cut axis')
        p['cut_type']=('doping' if p['cut_axis']=='first' else 'efield') if transformed else ('x' if p['cut_axis']=='first' else 'y')
    return p


def log_colors(result, parameters):
    """Whether this map or cut has logarithmic colors: only counts of PL can have them."""
    if not parameters.get('color_log') or result['mode']!='PL': return False
    if result['kind']=='slice': return parameters.get('derivative','spectrum')=='spectrum'
    return result['kind']=='map' and parameters['view']=='intensity'


def _check(cancelled):
    if cancelled and cancelled():
        raise InterruptedError('Megasweep operation cancelled')


def load_dataset(path, mode='PL', x_col=None, y_col=None, *, retain_tables=True):
    if mode not in ('PL', 'Reflection', 'Transport'):
        raise ValueError('Unknown measurement mode: ' + str(mode))
    if mode == 'Transport':
        data=t.load_transport_csv(path)
    else:
        if x_col is None or y_col is None:
            import pandas as pd
            start=pd.read_csv(path,nrows=50); columns=list(start.columns)
            metadata,_=a._split_numeric_spectral_columns(columns)
            # The acquisition also writes the columns of axes that it did not scan. They stay empty.
            filled=[name for name in metadata if start[name].notna().any()]
            if len(filled) >= 2: metadata=filled
            gx,gy=a.guess_sweep_axis_columns(metadata or columns[:2])
            x_col=x_col or gx; y_col=y_col or gy
        status=a.validate_axis_selection(x_col,y_col)
        if not status['ok']: raise ValueError(status['message'])
        data=a.load_megasweep_csv(path,x_col,y_col,retain_tables=retain_tables)
        data['axis_validation']=status
        data['top_gate_axis'] = _top_gate_axis(x_col, y_col)
    data['mode'] = mode
    data['source_path'] = str(Path(path).resolve())
    return data


def load_background(paths, wavelength, average='all_frames', cancelled=None, *, role='custom'):
    from .background_roles import inspect_background_roles
    inspect_background_roles(paths,role)
    if not paths: raise ValueError('No background CSV files were selected.')
    if average not in ('all_frames','first_frame','last_frame','file_equal'):
        raise ValueError('Unknown background averaging mode: ' + str(average))
    selected=[]
    for path in paths:
        _check(cancelled)
        data=a.load_spectral_csv(str(path))
        if not a.spectral_axes_match(data['wavelength'], wavelength):
            raise ValueError(f'Background spectral channels do not match: {path}')
        frames=np.asarray(data['Intensity'],float)
        if not len(frames): raise ValueError(f'No usable spectra in background: {path}')
        if average == 'first_frame': frames=frames[:1]
        elif average == 'last_frame': frames=frames[-1:]
        elif average == 'file_equal': frames=np.mean(frames,axis=0,keepdims=True)
        selected.append(frames)
    return np.mean(np.vstack(selected),axis=0)


def _cut_axis_space(data):
    if data.get('top_gate_axis') is not None:
        return 'gate'
    return data.get('axis_space', 'gate')


def _cut(data,p,spectra):
    return a.extract_line_cut(None,data['x_data'],data['y_data'],data['energy'],
        cut_type=p['cut_type'],c_value=float(p['cut_value']),ratio=float(p['ratio']),
        epsilon=float(p['epsilon']),tg_is_y=bool(p['tg_is_y']),convention=p['convention'],
        axis_space=_cut_axis_space(data),x_axis_name=data['x_name'],y_axis_name=data['y_name'],
        exact_coordinates=bool(p['exact_coordinates']),spectra=spectra)


def slice_values(dataset,parameters):
    """Every measured value of the fixed axis. Kept with the dataset, as each step asks again."""
    p=_params(parameters, dataset)
    key=tuple(p[k] for k in ('cut_type','ratio','epsilon','min_points','tg_is_y','convention','exact_coordinates','y_column'))
    known=dataset.setdefault('_slice_values',{})
    if key not in known:
        if len(known) >= 8: known.pop(next(iter(known)))
        known[key]=_slice_values(dataset,p)
    return list(known[key])


def _slice_values(dataset,p):
    if dataset['mode']=='Transport':
        col=p['cut_type'] if p['cut_type'] in dataset['columns'] else p['y_column']
        return sorted(float(x) for x in dataset['df'][col].dropna().unique())
    return a.find_all_cut_values(dataset['x_data'],dataset['y_data'],p['cut_type'],float(p['ratio']),float(p['epsilon']),
        min_points=int(p['min_points']),tg_is_y=bool(p['tg_is_y']),convention=p['convention'],
        axis_space=_cut_axis_space(dataset),x_axis_name=dataset['x_name'],y_axis_name=dataset['y_name'],
        exact_coordinates=bool(p['exact_coordinates']))


def is_gate_scan(dataset):
    """Whether the two scan axes are the bottom and the top gate, which can be turned into doping and E-field."""
    return (dataset['mode']!='Transport' and dataset.get('top_gate_axis') is not None
            and {classify_axis_role(dataset['x_name']),classify_axis_role(dataset['y_name'])}=={'bg','tg'})


def cut_axes(dataset,parameters):
    """What a cut of this map can hold fixed: the first and the second axis of the map, as key, name and unit."""
    p=_params(parameters, dataset)
    if p['transformed'] and dataset.get('top_gate_axis') is not None:
        return [dict(key='doping',name='Doping',unit='V'),dict(key='efield',name='E-field',unit='V')]
    axes=[]
    for key in 'xy':
        column=dataset[key+'_name']; name,unit=axis_quantity(column); role=classify_axis_role(column)
        # A scan of doping and E-field themselves keeps the name under which its cut was chosen.
        axes.append(dict(key=p['cut_type'] if p['cut_type'] in ('doping','efield') and p['cut_type']==role
                         and dataset.get('axis_space')=='transformed' else key,name=name,unit=unit))
    if axes[0]['name']==axes[1]['name']:
        for axis,key in zip(axes,'xy'): axis['name']=a.display_axis_name(dataset[key+'_name'])
    return axes


def match_cut_axis(dataset,values,point=None):
    """A cut holds an axis of its map. Another one is turned into it, through ``point`` or the middle of the cut."""
    if dataset['mode']=='Transport': return
    axes=[axis['key'] for axis in cut_axes(dataset,values)]
    if values['cut_type'] in axes: return
    second=values['cut_type'] in ('y','efield')
    changed=dict(values,cut_type=axes[second])
    try:
        x,y=point or cut_point(dataset,values)
        first=cut_weights(dataset,changed)
        changed['cut_value']=first[0]*x+first[1]*y
    except ValueError:
        changed['cut_value']=0.
    values.update(cut_type=changed['cut_type'],cut_value=float(changed['cut_value']))


def scan_point(dataset,parameters,x,y,transformed):
    """A place on the map in the coordinates of the scan."""
    if not transformed: return float(x),float(y)
    p=_params(parameters, dataset)
    axes=a.compute_transformed_coords(np.array([1.,0.]),np.array([0.,1.]),float(p['ratio']),bool(p['tg_is_y']),p['convention'])
    return tuple(map(float,np.linalg.solve(np.asarray(axes,float),[x,y])))


def map_places(dataset,parameters,x,y):
    """Points of the scan in the coordinates of the map."""
    p=_params(parameters, dataset); x,y=np.asarray(x,float),np.asarray(y,float)
    if not p['transformed'] or dataset.get('top_gate_axis') is None: return x,y
    return a.compute_transformed_coords(x,y,float(p['ratio']),bool(p['tg_is_y']),p['convention'])


def cut_point(dataset,parameters):
    """The measured point in the middle of a cut, in the coordinates of the scan."""
    p=_params(parameters, dataset); spectra=np.empty((len(dataset['x_data']),0))
    cut=_cut(dataset,p,spectra)
    if not len(cut['x_sel']): raise ValueError('No measured points match this slice coordinate.')
    middle=len(cut['x_sel'])//2
    return float(cut['x_sel'][middle]),float(cut['y_sel'][middle])


def cut_definition(p):
    """How doping or E-field is made of the gates, or nothing for another axis."""
    if p['cut_type'] not in ('doping','efield'): return ''
    sign='+' if p['cut_type']=='doping' else '−'
    first,second=('TG','r·BG') if p['convention']=='TG+rBG' else ('r·TG','BG')
    return f"{'D' if p['cut_type']=='doping' else 'E'} = {first} {sign} {second}"


def cut_decimals(values):
    """The same digits for all cuts along one axis, enough to tell each from the next."""
    values=[float(v) for v in values]
    decimals=max(3,axis_decimals(values))
    while decimals < 12 and len({f'{v:.{decimals}f}' for v in values}) < len(set(values)): decimals+=1
    return decimals


def cut_name(axis,value,decimals,kind):
    """The file name of one cut, such as fixed_BG_-2.000V_DRR."""
    unit=''.join(ch for ch in axis['unit'] if ch.isalnum() or ch in '%°')
    text=f'{value:+.{decimals}f}'
    if not float(text): text='+'+text[1:]
    return f"fixed_{file_token(axis['name'])}_{text}{unit}_{kind}"


def cut_kind(dataset,p):
    second=p['derivative']=='second_derivative'
    return ('D2E' if second else 'DRR') if dataset['mode']=='Reflection' else 'PL_D2E' if second else 'PL'


def uses_ratio(dataset,parameters):
    """Whether the lever-arm ratio changes this result."""
    p=_params(parameters, dataset)
    if dataset['mode']=='Transport' or dataset.get('top_gate_axis') is None: return False
    return p['cut_type'] in ('doping','efield') if p['view']=='slice' else bool(p['transformed'])


def slice_point_counts(dataset,parameters,values):
    """How many measured points each of these cuts holds."""
    p=_params(parameters, dataset)
    first,second,_,_=a._line_cut_coordinates(dataset['x_data'],dataset['y_data'],p['cut_type'],float(p['ratio']),bool(p['tg_is_y']),
        p['convention'],_cut_axis_space(dataset),dataset['x_name'],dataset['y_name'])
    fixed=first if p['cut_type'] in ('x','doping') else second
    fixed=np.sort(np.asarray(fixed,float)[np.isfinite(first)&np.isfinite(second)])
    exact=p['cut_type'] in ('x','y') or p['exact_coordinates']
    reach=float(p['epsilon']) if exact else max(float(p['epsilon']),1e-3)
    values=np.asarray(values,float)
    return np.searchsorted(fixed,values+reach+1e-9,side='right')-np.searchsorted(fixed,values-reach-1e-9)


def slice_choices(dataset,parameters):
    """The fixed values worth a picture. Lines through the corners of a gate map hold only a few points.

    The page asks for them with every change of its fields, so those of a loaded scan are kept with it.
    """
    if dataset['mode']=='Transport': return _slice_choices(dataset,parameters)
    p=_params(parameters,dataset)
    key=_cut_key(p)
    known=dataset.setdefault('_slice_choices',{})
    if key not in known:
        if len(known) >= 8: known.pop(next(iter(known)))
        known[key]=tuple(_slice_choices(dataset,p))
    return list(known[key])


def _cut_key(p):
    """What decides where the cuts of a scan are and which points belong to them."""
    return tuple(p[k] for k in ('cut_type','ratio','epsilon','min_points','tg_is_y','convention','exact_coordinates'))


def _slice_choices(dataset,parameters):
    try:
        values=slice_values(dataset,parameters)
    except ValueError:
        return []  # These axes have no such cut.
    if dataset['mode']=='Transport' or not values: return values
    counts=slice_point_counts(dataset,parameters,values)
    return [v for v,n in zip(values,counts) if n >= .2*counts.max()]


def cell_span(places):
    """From the first to the last edge of the cells that a picture draws around these places."""
    places=np.sort(places)
    return float(places[0]-(places[1]-places[0])/2),float(places[-1]+(places[-1]-places[-2])/2)


def measured_channels(dataset):
    """The channels with an energy and with values. A detector can report others, which are empty, or 0 in every spectrum."""
    if '_measured_channels' not in dataset:
        energy,values=dataset['energy'],dataset['Intensity']
        real=np.isfinite(energy)&(energy>0)
        filled=np.zeros(len(energy),bool)
        for start in range(0,len(values),256):   # Most channels are found in the first rows.
            rest=np.flatnonzero(real&~filled)
            if not rest.size: break
            part=values[start:start+256] if rest.size==len(energy) else values[start:start+256][:,rest]
            filled[rest]=(np.isfinite(part)&(part!=0)).any(axis=0)
        dataset['_measured_channels']=filled if filled.any() else real
    return dataset['_measured_channels']


def slice_range(dataset,parameters):
    """The energies of the scan, and the range that all its cuts along this axis take together. Every picture of them can have these axes.

    Kept with the dataset, as each step asks again. None stands for an axis without a range.
    """
    p=_params(parameters,dataset)
    key=_cut_key(p)
    known=dataset.setdefault('_slice_range',{})
    if key not in known:
        energy=np.unique(dataset['energy'][measured_channels(dataset)])
        nothing=np.empty((len(dataset['x_data']),0))
        spans=[cell_span(places) for value in slice_choices(dataset,p)
               if len(places:=_cut(dataset,dict(p,cut_value=value),nothing)['axis_values'])>1]
        spans=[(low,high) for low,high in spans if low<high]
        known[key]=dict(x=cell_span(energy) if len(energy)>1 else None,
                        y=(min(low for low,_ in spans),max(high for _,high in spans)) if spans else None)
    return known[key]


def movie_values(dataset,p):
    """The fixed values of a movie: those of an exported series, or all measured ones between typed ends."""
    from .spectral_movie import select_values
    first,last=p.get('movie_first'),p.get('movie_last')
    typed=first is not None or last is not None
    values=slice_values(dataset,p) if typed else slice_choices(dataset,p) or slice_values(dataset,p)
    return select_values(values,first,last,p.get('movie_stride',1))


def _fixed_axis(dataset,p,cut):
    """Short name and unit of the fixed axis."""
    names={'tg':'TG','bg':'BG','doping':'D','efield':'E','vbias':'Vbias'}
    label=str(cut['fixed_axis_label'])
    role=p['cut_type'] if p['cut_type'] in ('doping','efield') else a.classify_axis_role(label)
    if role in names: return names[role],'V'
    import re
    match=re.fullmatch(r'(.*?)\s*\(([^()]*)\)\s*',label)
    return (a.display_axis_name(match[1]),match[2].strip()) if match else (a.display_axis_name(label),'')


def name_fixed_axis(values,mode):
    """Earlier pages could choose the fixed axis by its place on a map. Say which axis it is, for the same cut."""
    if values['cut_coordinates'] != 'explicit':
        if mode != 'Transport': values['cut_type']=_params(values)['cut_type']
        values['cut_coordinates']='explicit'
    return values


def fixed_axis_unit(dataset,parameters):
    p=_params(parameters, dataset)
    if dataset['mode']=='Transport': return str(dataset.get('units',{}).get(p['cut_type'],'')).strip()
    none=np.empty(0)
    _,_,first,second=a._line_cut_coordinates(none,none,p['cut_type'],float(p['ratio']),bool(p['tg_is_y']),p['convention'],
        _cut_axis_space(dataset),dataset['x_name'],dataset['y_name'])
    return _fixed_axis(dataset,p,dict(fixed_axis_label=first if p['cut_type'] in ('x','doping') else second))[1]


def cut_weights(dataset,parameters,transformed=False):
    """(a, b) so that a·x + b·y is the fixed value at a point of the map, in its original or transformed axes."""
    p=_params(parameters, dataset)
    if dataset['mode']=='Transport':
        return (1.,0.) if p['cut_type']==p['x_column'] else (0.,1.)
    x,y=np.array([1.,0.]),np.array([0.,1.])
    first,second,_,_=a._line_cut_coordinates(x,y,p['cut_type'],float(p['ratio']),bool(p['tg_is_y']),p['convention'],
        _cut_axis_space(dataset),dataset['x_name'],dataset['y_name'])
    weights=np.asarray(first if p['cut_type'] in ('x','doping') else second,float)
    if transformed:
        axes=a.compute_transformed_coords(x,y,float(p['ratio']),bool(p['tg_is_y']),p['convention'])
        weights=np.linalg.solve(np.asarray(axes,float).T,weights)
    weights=np.where(np.abs(weights)<1e-9*np.abs(weights).max(),0.,weights)
    return float(weights[0]),float(weights[1])


def measured_under(dataset):
    """The sample, the point and the conditions of this scan. Kept with the dataset."""
    if '_conditions' not in dataset:
        from .acquisition import scan_conditions
        dataset['_conditions']=scan_conditions(dataset['source_path'])
    return dataset['_conditions']


def _conditions(dataset,p,*shown,background=True):
    """One line for a figure: the sample and point, what it shows, and the conditions it was measured under."""
    scan=measured_under(dataset)
    parts=[scan['sample'],scan['point'],*shown]
    if uses_ratio(dataset,p):
        definition='' if p['convention']=='TG+rBG' else ' (D = r·TG + BG)'
        parts.append(f"r = {float(p['ratio']):.4g}{definition}")
    if p['view']=='slice' and p['derivative']=='second_derivative': parts.append('D2E')
    parts.append(scan['detector'])
    if dataset['mode']=='Reflection' and background:
        parts.append({'p':'P','n':'N','bn':'BN'}.get(p['background_role'],'custom')+' background')
    parts+=[scan['temperature'],scan['field']]
    return ' · '.join(filter(None,parts))


def _slice_labels(dataset,p,cut):
    """The conditions of a cut in one line, and the name of its files."""
    fixed=float(cut['c_value_used'])
    try: decimals=axis_decimals([*slice_values(dataset,p),fixed])
    except ValueError: decimals=axis_decimals([fixed])
    value=axis_text(fixed,decimals)
    name,unit=_fixed_axis(dataset,p,cut)
    title=_conditions(dataset,dict(p,view='slice'),f'{name} = {value} {unit}'.rstrip())
    return title, cut_name(fixed_axis(dataset,p),fixed,cut_decimals([*slice_choices(dataset,p),fixed]),cut_kind(dataset,p))


def fixed_axis(dataset,p):
    """Name and unit of the axis that this cut holds fixed."""
    if p['cut_type'] in ('doping','efield'):
        return dict(name='Doping' if p['cut_type']=='doping' else 'E-field',unit='V')
    name,unit=axis_quantity(dataset[p['cut_type']+'_name'])
    return dict(name=name,unit=unit)


def cut_description(dataset,p,background_paths=()):
    """What the numbers of a cut mean, for its table and its record."""
    fixed=fixed_axis(dataset,p)
    pairs={'x':'y','y':'x','doping':'efield','efield':'doping'}
    varying=fixed_axis(dataset,dict(p,cut_type=pairs[p['cut_type']]))
    gates=uses_ratio(dataset,dict(p,view='slice'))
    return dict(fixed=fixed,varying=varying,definition=cut_definition(p) if gates else '',
                varying_definition=cut_definition(dict(p,cut_type=pairs[p['cut_type']])) if gates else '',
                ratio=float(p['ratio']) if gates else None,background_files=[Path(v).name for v in background_paths])


def slice_table(cut,description):
    """The whole cut as text: one row for each value of the varying axis, one column for each energy.

    The spectra are written with the shortest text that gives back the same single-precision number.
    """
    import csv, io
    from .number_text import text_rows
    with_unit=lambda axis: report_axis(axis['name'])+(f" ({axis['unit']})" if axis['unit'] else '')
    energies,=text_rows(np.asarray(cut['energy'])[None])
    extra={'fixed_axis':with_unit(description['fixed']),'fixed_value':repr(float(cut['c_value_used']))}
    if description['definition']:
        extra.update(definition=f"{description['definition']}; {description['varying_definition']}",ratio=repr(description['ratio']))
    if description['background_files']: extra['background_files']='; '.join(description['background_files'])
    # Readers know the first columns as raw counts. What is shown stands behind them.
    raw=cut['raw_spectra'] if cut.get('processing')=='spectrum' and 'raw_spectra' in cut else None
    extra['signal']=cut['signal_label'] if raw is None else pl_background.RAW
    if cut.get('processing')=='second_derivative': extra['derivative_window']=str(cut['derivative_window'])
    line=io.StringIO(); writer=csv.writer(line,lineterminator='\n')
    writer.writerow(extra); header=line.getvalue(); line.seek(0); line.truncate()
    writer.writerow(extra.values()); tail=line.getvalue()
    behind=['']*len(cut['axis_values'])
    if raw is not None:
        header=header.rstrip('\n')+''.join(f',background_subtracted_{e}' for e in energies.split(','))+'\n'
        tail=tail.rstrip('\n')
        behind=[','+row+'\n' for row in text_rows(cut['spectra'])]
    line.seek(0); line.truncate(); csv.writer(line,lineterminator='').writerow([with_unit(description['varying'])])
    rows=[','.join([line.getvalue(),energies,header])]
    rows+=[','.join([repr(float(value)),row,tail])+more for value,row,more in zip(cut['axis_values'],text_rows(cut['spectra'] if raw is None else raw),behind)]
    return ''.join(rows)


def rc_map_labels(parameters, dip=False):
    """Describe the actual RC calculation for plot titles and compact filenames. ``dip``: a followed position is that of a valley."""
    def energy(key):
        return f"{float(parameters[key]):.6f}".rstrip('0').rstrip('.')

    view = parameters['view']
    if view == 'rc_energy':
        target = energy('energy_target')
        return f"RC at {axis_text(float(parameters['energy_target']), 4)} eV", f'rc_at_{target}eV'
    low, high = energy('energy_min'), energy('energy_max')
    # The file name states the window exactly. A title needs no more than the spectrometer resolves.
    window = '–'.join(axis_text(float(parameters[key]), 4) for key in ('energy_min', 'energy_max'))
    if view == 'rc_p2p':
        if parameters.get('p2p_mode') == 'peak':
            return f'Tracked RC peak-to-peak {window} eV', f'rc_p2p_tracked_{low}-{high}eV'
        return f'RC peak-to-peak {window} eV', f'rc_p2p_{low}-{high}eV'
    feature = str(parameters['rc_feature']).strip().lower()
    if follows_position(parameters):
        if dip: return f'Tracked RC dip position {window} eV', f'rc_position_tracked_dip_{low}-{high}eV'
        return f'Tracked RC peak position {window} eV', f'rc_position_tracked_{low}-{high}eV'
    description = {'peak': 'peak position', 'dip': 'dip position', 'auto': 'feature position (auto)'}[feature]
    return f'RC {description} {window} eV', f'rc_position_{feature}_{low}-{high}eV'


def _estimate_reference_scale(p, sample, background, energy):
    windows = None if p['auto_scale_windows'] else p['background_scale_windows']
    scale, info = a.estimate_background_scale(sample, background, energy, windows)
    p['background_scale_windows'] = info['windows']
    return scale, info


def analyze(dataset,parameters,background_paths=(),cancelled=None):
    p=_params(parameters, dataset); _check(cancelled); mode=dataset['mode']; view=p['view']
    base=dict(source_path=dataset['source_path'],mode=mode,background_paths=[str(Path(v).resolve()) for v in background_paths],diagnostics={},title=view,
              x_label='',y_label='',signal_label='',parameters=p)
    if mode=='Transport':
        x=p['x_column']; y=p['y_column']; channel=p['channel']
        units=dataset.get('units',{})
        def label(name, *, axis=False):
            unit=str(units.get(name,'')).strip()
            text=a.display_axis_name(name) if axis else name
            return f'{text} ({unit})' if unit else text
        base['units']=dict(units)
        signal_label=label(channel,axis=view in ('transport_curve','slice'))
        kw=dict(direction=p['direction'] or None,pass_index=p['pass_index'])
        if view=='transport_curve':
            raw=t.transport_curve(dataset,x,channel,**kw); rows=raw['samples']
            return dict(base,kind='curve',x=rows[x].to_numpy(),values=rows[channel].to_numpy(),x_label=label(x,axis=True),y_label=signal_label,signal_label=signal_label,data=raw)
        raw=t.transport_map(dataset,x,y,channel,**kw)
        if view=='slice':
            cut=t.transport_cut(raw,p['cut_type'],p['cut_value'])
            decimals=axis_decimals([*slice_values(dataset,p),float(p['cut_value'])])
            unit=str(units.get(p['cut_type'],'')).strip()
            base['export_label']='slice'
            base['title']=f"{a.display_axis_name(p['cut_type'])} = {axis_text(p['cut_value'],decimals)} {unit}".rstrip()
            return dict(base,kind='curve',x=cut['coordinates'],values=cut['values'],x_label=label(cut['axis'],axis=True),y_label=signal_label,signal_label=signal_label,data=cut)
        return dict(base,kind='map',x=raw['X2D'],y=raw['Y2D'],z=raw['Z2D'],x_label=label(x,axis=True),y_label=label(y,axis=True),signal_label=signal_label,data=raw)
    tracked=None
    counts=pl_background.pl_counts(dataset,p) if mode=='PL' and view not in ('ibias','resistance') else None
    if counts is not None and counts.dark is not None: base['_dark']=counts.dark
    spectra=dataset['Intensity']; diagnostics={'background_average':p['background_average']} if mode=='Reflection' else {}
    if mode=='Reflection' and view not in ('ibias','resistance'):
        from .background_roles import inspect_background_roles
        provenance=inspect_background_roles(background_paths,p['background_role'])
        diagnostics['background_role']=provenance['role']; diagnostics['background_sources']=provenance['sources']
        base['background_role']=provenance['role']; base['background_sources']=provenance['sources']
        bg=load_background(background_paths,dataset['wavelength'],p['background_average'],cancelled,role=p['background_role'])
        scale=p['background_scale']
        if p['auto_background_scale']:
            if p['background_scale_frame'] is None:
                xs=np.asarray(dataset['x_data'],float); ys=np.asarray(dataset['y_data'],float)
                valid=np.isfinite(xs)&np.isfinite(ys)
                if not np.any(valid): raise ValueError('No finite reflection sweep coordinates')
                indices=np.flatnonzero(valid)
                frame=int(indices[np.argmin((xs[valid]-float(p['background_scale_x']))**2+(ys[valid]-float(p['background_scale_y']))**2)])
            else: frame=int(p['background_scale_frame'])
            if frame < 0 or frame >= len(spectra): raise ValueError('Background scale frame is out of range')
            scale,info=_estimate_reference_scale(p, spectra[frame], bg, dataset['energy'])
            diagnostics.update(background_scale=scale,background_scale_info=info,background_scale_frame=frame)
        diagnostics['background_scale']=float(scale)
        base['_reference']=bg,float(scale)
        if follows_peak(p):
            from .peak_maps import scan_peaks
            tracked=scan_peaks(dataset,bg,p,cancelled),float(scale)
        if view!='slice': spectra=a.compute_rc_spectra(spectra,bg,scale)
    _check(cancelled)
    if '_dark' in base: diagnostics['background']=base['_dark'].about()
    if view=='slice':
        cut=finished_cut(dataset,p,(bg,scale) if mode=='Reflection' else None)
        if not len(cut['axis_values']): raise ValueError('No measured points match this slice coordinate.')
        return slice_result(dataset,p,dict(base,diagnostics=diagnostics),cut)
    if view in PAIRS:
        # The same spectra for both, so the two maps always belong together.
        maps=[]
        for part in PAIRS[view]:
            q=dict(p,view=part)
            if view=='pl_both': q['peak_method']='range'
            if part=='rc_peak' and follows_position(p) and p['track_energy'] is None and p['rc_feature']!='track':
                # Its record names the peak, as Peak and Dip alone look for the strongest one in each spectrum.
                from .peak_maps import tracked_peak
                from .peaks import strongest
                peak=tracked_peak(tracked[0],p)
                q.update(dict(rc_feature='track') if peak is None else dict(track_energy=strongest(tracked[0],peak)))
            maps.append(_analysis_map(dataset,q,dict(base,parameters=q,title=part),spectra,diagnostics,tracked)); _check(cancelled)
        return dict(maps[0],second=maps[1])
    return _analysis_map(dataset,p,base,spectra,diagnostics,tracked)


def finished_cut(dataset,p,reference=None):
    """The spectra of one cut as they are shown. Stepping through cuts needs only the spectra it shows."""
    cut=_cut(dataset,p,dataset['Intensity'])
    if reference is not None: cut['spectra']=a.compute_rc_spectra(cut['spectra'],*reference)
    counts=pl_background.pl_counts(dataset,p) if reference is None else None
    if counts is not None and counts.subtracted:
        cut['raw_spectra']=cut['spectra']
        cut['spectra']=cut['spectra']-counts.dark.background
    cut=process_spectral_slice(cut,p['derivative'],int(p['derivative_window']),is_rc=reference is not None)
    if counts is not None and cut['processing']=='spectrum': cut['signal_label']=counts.label
    return cut


def slice_result(dataset,p,base,cut):
    title,label=_slice_labels(dataset,p,cut)
    x,y=np.meshgrid(cut['energy'],cut['axis_values'])
    return dict(base,title=title,export_label=label,kind='slice',x=x,y=y,z=cut['spectra'],x_label='Energy (eV)',
                y_label=a.display_axis_name(cut['axis_label']),signal_label=cut['signal_label'],data=cut,
                description=cut_description(dataset,p,base.get('background_paths',())))


def _analysis_map(dataset,p,base,spectra,diagnostics,tracked=None):
    view=p['view']; diagnostics=dict(diagnostics); columns={}
    lo=float(p['energy_min']); hi=float(p['energy_max']); energy=dataset['energy']
    if view=='intensity':
        counts=pl_background.pl_counts(dataset,p)
        if counts.dark is not None:
            values,raw_sum,below=pl_background.integrate(dataset,counts,lo,hi); label=pl_background.total(counts.label)
            columns=dict(raw_counts=raw_sum,background_counts=np.full(len(values),below))
            diagnostics['incomplete_points']=int(np.isfinite(dataset['Intensity']).any(axis=1).sum()-np.isfinite(values).sum())
        else:
            baseline=p['baseline']
            if p['auto_baseline']:
                baseline,info=pl_background.flat_baseline(dataset,lo,hi)
                diagnostics.update(baseline=baseline,baseline_info=info)
            diagnostics['baseline']=float(baseline)
            values=a.compute_intensity_map(dataset,lo,hi,baseline); label='Total PL'
    elif view=='peak' and p['peak_method']=='range':
        from .pl_peaks import peak_energy_map
        counts=pl_background.pl_counts(dataset,p)
        values,window=peak_energy_map(energy,counts.rows,lo,hi,int(p['sg_window']),int(p['sg_poly']),kept=counts.kept); label='Peak energy (eV)'
        diagnostics.update(peak_method='local maximum in the energy range',sg_window_used=window,peak_points=int(np.isfinite(values).sum()))
    elif view=='peak': values=a.compute_peak_energy_map(dict(dataset,Intensity=pl_background.pl_counts(dataset,p).rows[:]),int(p['sg_window']),int(p['sg_poly'])); label='Peak energy (eV)'
    elif view in ('rc_p2p','rc_peak') and follows_peak(p):
        from .peak_maps import chosen_side, tracked_values
        from .peaks import strongest
        places,heights,peak=tracked_values(tracked[0],p,tracked[1])
        baseline=view=='rc_p2p' and peak is not None and not tracked[0].direct[peak]
        values,label=(heights,'Tracked RC peak-to-peak'+' (linear baseline)'*baseline) if view=='rc_p2p' else (places,'Tracked RC peak position (eV)')
        shown=tracked[0] if view=='rc_p2p' else chosen_side(tracked[0],p)
        if view=='rc_peak':
            diagnostics['tracked_side']='dip' if peak is not None and shown.dip[peak] or peak is None and p['rc_feature']=='dip' else 'peak'
            if diagnostics['tracked_side']=='dip': label='Tracked RC dip position (eV)'
            both=np.full((2,len(values)),np.nan) if peak is None else tracked[0].sides[:,peak]
            columns=dict(peak_energy_ev=both[0],dip_energy_ev=both[1],shown=np.full(len(values),diagnostics['tracked_side']))
        if view=='rc_p2p': diagnostics['tracked_p2p']='smoothed minus linear baseline' if baseline else 'direct'
        diagnostics.update(tracked_peak_ev=None if peak is None else strongest(shown,peak),
                           tracked_points=int(np.isfinite(values).sum()))
    elif view=='rc_p2p': values=a.compute_rc_peak_to_peak_map(spectra,energy,lo,hi); label='RC peak-to-peak'
    elif view=='rc_energy': values=a.compute_rc_at_energy_map(spectra,energy,float(p['energy_target'])); label='RC'
    elif view=='rc_peak': values=a.compute_rc_peak_position_map(spectra,energy,lo,hi,int(p['sg_window']),int(p['sg_poly']),p['rc_feature']); label='RC peak position (eV)'
    elif view in ('ibias','resistance'):
        current=dataset.get('ibias_data'); voltage=dataset.get('vbias_data')
        if current is None: raise ValueError('Dataset has no Ibias column')
        if view=='resistance':
            if voltage is None: raise ValueError('Dataset has no Vbias column')
            with np.errstate(divide='ignore',invalid='ignore'): values=np.where(current!=0.0,voltage/current,np.nan)
            label='Resistance'
        else: values=current; label='Ibias'
    else: raise ValueError('Unknown analysis view: '+str(view))
    if view in ('rc_p2p', 'rc_energy', 'rc_peak'):
        quantity, base['export_label'] = rc_map_labels(p,diagnostics.get('tracked_side')=='dip')
        if diagnostics.get('tracked_p2p','direct')!='direct': quantity += ' · linear baseline'
    else:
        quantity, base['export_label'] = 'Total PL' if view=='intensity' else label.removesuffix(' (eV)'), view
        if view=='intensity': base['column_label']='PL intensity'  # The table keeps its columns.
        if view=='intensity' or view=='peak' and p['peak_method']=='range':
            window='-'.join(f'{edge:.6f}'.rstrip('0').rstrip('.') for edge in (lo,hi))
            base['export_label']=f"{'pl_intensity' if view=='intensity' else 'peak_energy'}_{window}eV"
            quantity += f", {axis_text(lo,4)}–{axis_text(hi,4)} eV"
    background=view.startswith('rc_')
    base.update(quantity=quantity,title=_conditions(dataset,p,quantity,background=background),
                conditions=_conditions(dataset,p,background=background))
    x,y=dataset['x_data'],dataset['y_data']; xl=dataset['x_name']; yl=dataset['y_name']
    raw=a.build_map_payload(x,y,values)
    if columns: raw['columns']={name:column[raw['idx_flat']] for name,column in columns.items()}  # Both energies at every point.
    if p['transformed']:
        if dataset.get('axis_space') == 'transformed':
            raise ValueError('Input axes are already transformed.')
        if 'top_gate_axis' in dataset and dataset['top_gate_axis'] is None:
            raise ValueError('Select two gate-voltage columns to transform the map.')
        tx,ty=a.compute_transformed_coords(x,y,p['ratio'],p['tg_is_y'],p['convention'])
        raw['x_flat']=np.asarray(tx)[raw['idx_flat']]
        raw['y_flat']=np.asarray(ty)[raw['idx_flat']]
        if np.asarray(raw['X2D']).ndim == 2:
            raw['X2D'],raw['Y2D']=a.compute_transformed_coords(raw['X2D'],raw['Y2D'],p['ratio'],p['tg_is_y'],p['convention'])
        else:
            raw['X2D'],raw['Y2D']=raw['x_flat'],raw['y_flat']
        xl='Doping'; yl='Electric field'
    raw.update(x_name=xl,y_name=yl)
    return dict(base,kind='map',x=raw['X2D'],y=raw['Y2D'],z=raw['Z2D'],x_label=a.display_axis_name(xl),y_label=a.display_axis_name(yl),signal_label=label,diagnostics=dict(diagnostics,grid_kind=raw['grid_kind'],missing_count=raw['missing_count']),data=raw)


def full_spectrum_map(dataset,parameters,cancelled=None):
    """The PL intensity of the whole spectrum at every measured point, in the coordinates of the scan."""
    energy=dataset['energy'][np.isfinite(dataset['energy'])]
    result=analyze(dataset,dict(parameters,view='intensity',transformed=False,**_WHOLE_MAP,energy_min=float(energy.min())-1e-4,energy_max=float(energy.max())+1e-4),(),cancelled)  # Its first and last channel count.
    quantity='Total PL, full spectrum'
    result['diagnostics']['full_spectrum']=True
    return dict(result,quantity=quantity,title=result['title'].replace(result['quantity'],quantity,1),export_label=FULL_SPECTRUM)


FULL_SPECTRUM='pl_intensity_full_spectrum'
_WHOLE_MAP=dict(x_auto=True,y_auto=True)   # Ranges are those of the cuts.
_export_lock = __import__('threading').RLock()


def _json_default(value):
    if isinstance(value, np.ndarray): return value.tolist()
    if isinstance(value, np.generic): return value.item()
    if isinstance(value, Path): return str(value)
    raise TypeError(f'Cannot encode {type(value).__name__}')


def _export_stem(directory, source_path, label):
    source_stem = Path(source_path).stem
    # The desktop workflow already groups artifacts in a folder named for the scan.
    if Path(directory).name.casefold() == source_stem.casefold():
        return label
    return f'{source_stem}_{label}'


class _PictureTitle:
    """The title can be longer than the plot. It uses the whole width, and two lines if one is not enough."""

    def __init__(self, fig, bottom, middle, width, height, dpi):
        self.text = fig.text(0.5, bottom, '', ha='center', va='bottom')
        self._middle, self._width, self._height, self._dpi = middle, width, height, dpi

    def write(self, title):
        from .figure_text import fit_title
        width, middle, dpi = self._width, self._middle, self._dpi
        self.text.set_x(0.5)
        fit_title(self.text, title, (width - 0.16) * dpi, self._height * dpi)
        # A short one stays centered on the plot.
        half = self.text.get_window_extent().width / dpi / 2
        if half <= min(middle, width - middle) - 0.08: self.text.set_x(middle / width)


def _save_result_png(fig, ax, path, dpi):
    """Keep the data rectangle aligned when exported pictures have the same width."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from .figure_text import fit_axis_labels, keep_labels_inside, plain_text

    canvas_width, canvas_height = 4.5, 3.05
    left, bottom, plot_width, plot_height = 0.69, 0.49, 3.0, 2.25

    def rectangle(x, width):
        return (x / canvas_width, bottom / canvas_height,
                width / canvas_width, plot_height / canvas_height)

    fig.set_layout_engine('none')
    fig.set_size_inches(canvas_width, canvas_height, forward=False)
    ax.set_position(rectangle(left, plot_width))
    title_text = ax.get_title()
    ax.set_title('')
    plain_text(fig)
    for item in fig.axes:
        item.tick_params(axis='both', labelsize=8, pad=2, length=3)
        for axis in (item.xaxis, item.yaxis):
            axis.label.set_fontsize(9)
            axis.labelpad = 3
            axis.get_offset_text().set_fontsize(8)
    if len(fig.axes) > 1:
        colorbar = fig.axes[1]
        colorbar.set_box_aspect(None)
        colorbar.set_aspect('auto')
        colorbar.set_position(rectangle(left + plot_width + 0.05, 0.09))
    FigureCanvasAgg(fig)
    fig.set_dpi(dpi)  # Glyphs are measured as they are saved.
    fit_axis_labels(fig)
    keep_labels_inside(fig)
    title = None
    if title_text:
        gap = 3 / 72
        title = _PictureTitle(fig, (bottom + plot_height + gap) / canvas_height, left + plot_width / 2, canvas_width,
                              canvas_height - bottom - plot_height - gap - 1 / 72, dpi)
        title.write(title_text)
    fig.savefig(path, dpi=dpi, bbox_inches=fig.bbox_inches, pad_inches=0)
    return title


def save_slice_png(result,path,p,clim=None,xlim=None,ylim=None):
    """The picture of one cut, the same for a single save and for a whole series."""
    draw_slice_png(result,path,p,clim,xlim,ylim)[0].clear()


def draw_slice_png(result,path,p,clim,xlim,ylim):
    """Save the picture of one cut. Returns its figure and its title, which can show other cuts, too."""
    fig,ax=a.plot_line_cut_spectrogram(result['data'],title=result['title'],z_label=result['signal_label'],cmap=p['cmap'],vmin=clim[0] if clim else None,vmax=clim[1] if clim else None,ylim=ylim,tight_layout=False,log=log_colors(result,p))
    if xlim: ax.set_xlim(xlim)
    ax.xaxis.set_inverted(p['x_reverse'])
    ax.yaxis.set_inverted(p['y_reverse'])
    return fig,_save_result_png(fig,ax,path,int(p['export_dpi']))


def _same_recipe(source, target, unused):
    """Equal metadata, apart from parameters that have no effect on this result."""
    import filecmp, json
    if filecmp.cmp(source, target, shallow=False):
        return True
    if not unused:
        return False
    try:
        first, second = (json.loads(path.read_text(encoding='utf8')) for path in (source, target))
        for recipe in (first, second):
            for key in unused:
                recipe['parameters'].pop(key, None)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False
    return first == second


def export_result(result,directory,*,parameters=None,unused=()):
    """Stage and publish CSV, PNG and provenance as a non-overwriting group."""
    import filecmp, json, os, re, shutil, tempfile
    import pandas as pd
    from matplotlib.figure import Figure
    from core.typography import undisturbed_render
    from .figure_text import write_empty_note
    p=_params(parameters if parameters is not None else result.get('parameters'))
    # Export can override display settings; record the transform actually used for this result.
    for key in ('transformed', 'tg_is_y', 'ratio', 'convention', 'auto_scale_windows', 'background_scale_windows'):
        if key in result.get('parameters', {}):
            p[key] = result['parameters'][key]
    # What a map does not use is not stated. So a map in a fixed range keeps the record that earlier versions wrote.
    if not follows_peak(p):
        for key in TRACK_KEYS: p.pop(key,None)
    elif p['view']=='rc_peak': p.pop('p2p_mode',None)
    if p['view']!='peak' or p['peak_method']!='range': p.pop('peak_method',None)
    if p['view']=='rc_p2p': unused=(*unused,'rc_feature')
    if not log_colors(result,p): p.pop('color_log',None)
    def limits(auto,lo,hi,label):
        if auto: return None
        lo=float(lo); hi=float(hi)
        if not np.isfinite([lo,hi]).all() or lo >= hi: raise ValueError(f'{label} range requires finite min < max')
        return (lo,hi)
    clim=limits(p['color_auto'],p['vmin'],p['vmax'],'Color')
    xlim=limits(p['x_auto'],p['xmin'],p['xmax'],'X')
    ylim=limits(p['y_auto'],p['ymin'],p['ymax'],'Y')
    dpi=int(p['export_dpi'])
    if dpi <= 0 or dpi > 2400: raise ValueError('Export DPI must be between 1 and 2400')
    folder=Path(directory); folder.mkdir(parents=True,exist_ok=True)
    diagnostics=result['diagnostics']
    if result.get('_dark') is not None: diagnostics=dict(diagnostics,background=pl_background.save_table(result['_dark'],folder))
    label = str(result.get('export_label', result['title'])).replace('/', '_').replace('\\', '_')
    stem = _export_stem(folder, result['source_path'], label)
    with tempfile.TemporaryDirectory(prefix='.megasweep-export-',dir=folder) as temporary:
        stage=Path(temporary); csv=stage/'output.csv'; png=stage/'output.png'; metadata=stage/'output.json'
        with undisturbed_render():
            if result['kind']=='slice':
                csv.write_text(slice_table(result['data'],result['description']),encoding='utf-8',newline='')
                fig=None; save_slice_png(result,png,p,clim,xlim,ylim)
            elif result['kind']=='curve':
                pd.DataFrame({result['data'].get('x_name',result['data'].get('axis',result['x_label'])):result['x'],result['data'].get('channel',result['signal_label']):result['values']}).to_csv(csv,index=False)
                fig=Figure(); ax=fig.add_subplot(111); ax.plot(result['x'],result['values']); ax.set_xlabel(result['x_label']); ax.set_ylabel(result['y_label'])
            else:
                raw=result['data']
                if 'samples' in raw: raw['samples'].to_csv(csv,index=False)
                else: pd.DataFrame({raw.get('x_name',result['x_label']):raw['x_flat'],raw.get('y_name',result['y_label']):raw['y_flat'],result.get('column_label',result['signal_label']):raw['z_flat'],**raw.get('columns',{})}).to_csv(csv,index=False)
                fig,ax=a.plot_map(result['x'],result['y'],result['z'],x_label=result['x_label'],y_label=result['y_label'],z_label=result['signal_label'],title=result['title'],cmap=p['cmap'],vmin=clim[0] if clim else None,vmax=clim[1] if clim else None,log=log_colors(result,p))
                write_empty_note(ax,result)
            if fig is not None:
                if xlim: ax.set_xlim(xlim)
                if ylim: ax.set_ylim(ylim)
                ax.xaxis.set_inverted(p['x_reverse'])
                ax.yaxis.set_inverted(p['y_reverse'])
                _save_result_png(fig, ax, png, dpi)
                fig.clear()
        metadata.write_text(json.dumps(dict(source_path=result['source_path'],mode=result['mode'],kind=result['kind'],title=result['title'],background_paths=result.get('background_paths',[]),background_role=result.get('background_role'),background_sources=result.get('background_sources',[]),units=result.get('units',{}),parameters=p,diagnostics=diagnostics),default=_json_default,indent=2,ensure_ascii=False),encoding='utf8')
        with _export_lock:
            version_pattern = re.compile(re.escape(os.path.normcase(stem)) + r'(?:_(\d{3,}))?\.(csv|png|json)')
            versions = set()
            for entry in folder.iterdir():
                match = version_pattern.fullmatch(os.path.normcase(entry.name))
                if match:
                    versions.add(int(match[1] or 1))

            def group_paths(version):
                name = stem if version == 1 else f'{stem}_{version:03d}'
                return [folder / (name + ext) for ext in ('.csv', '.png', '.json')]

            for version in sorted(versions):
                targets = group_paths(version)
                # Check the small recipe first, and reuse only a complete, identical group.
                pairs = ((csv, targets[0]), (png, targets[1]))
                if (all(target.is_file() for target in targets) and _same_recipe(metadata, targets[2], unused)
                        and all(filecmp.cmp(source, target, shallow=False) for source, target in pairs)):
                    return [str(target) for target in targets]
            version = 1
            while version in versions:
                version += 1
            targets = group_paths(version)
            created=[]
            try:
                for source,target in zip((csv,png,metadata),targets):
                    with target.open('xb') as output, source.open('rb') as stream:
                        created.append(target); shutil.copyfileobj(stream,output)
            except BaseException:
                for target in created: target.unlink(missing_ok=True)
                raise
        return [str(target) for target in targets]


class BatchCancelled(InterruptedError):
    def __init__(self, completed_paths):
        super().__init__('Batch cancelled; completed exports were retained.')
        self.completed_paths=list(completed_paths)


def export_batch(dataset,parameters,background_paths,directory,cancelled=None):
    import csv
    import json
    import os
    import tempfile
    p=_params(parameters, dataset); paths=[]
    if dataset['mode']=='Reflection':
        from .background_roles import validate_background_role
        validate_background_role(p['background_role'],background_paths)
    axes=(p['cut_axis'],) if p['batch_axes']=='selected' else ('first','second')
    if p['batch_axes'] not in ('selected','both'): raise ValueError('Unknown batch axes')
    planned=[]
    for axis in axes:
        q=dict(p,cut_axis=axis)
        if p['batch_axes']=='both' and p['cut_coordinates']=='explicit':
            pairs={'x':'y','y':'x','doping':'efield','efield':'doping'}
            q['cut_type']=p['cut_type'] if axis=='first' else pairs[p['cut_type']]
        q=_params(q)
        for value in slice_values(dataset,q):
            planned.append((dict(q,view='slice',cut_value=value), value))
    if not planned: raise ValueError('No measured slices are available for batch export.')
    out=Path(directory); out.mkdir(parents=True,exist_ok=True)
    base=_export_stem(out, dataset['source_path'], 'batch_index')
    index=out/(base+'.csv'); suffix=2
    while index.exists():
        index=out/(f'{base}_{suffix}.csv'); suffix+=1
    rows=[dict(source=str(dataset['source_path']),cut_axis=q['cut_axis'],cut_type=q['cut_type'],
               cut_value=value,cut_unit='',status='pending',exported_files='[]') for q,value in planned]
    def write_index():
        temporary = None
        try:
            with tempfile.NamedTemporaryFile('w', encoding='utf-8-sig', newline='',
                                             dir=out, prefix='.batch-index-', suffix='.tmp',
                                             delete=False) as stream:
                temporary = Path(stream.name)
                writer=csv.DictWriter(stream,fieldnames=['source','cut_axis','cut_type','cut_value','cut_unit','status','exported_files'])
                writer.writeheader(); writer.writerows(rows)
            os.replace(temporary, index)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    write_index()
    paths.append(str(index))
    for i,(q,value) in enumerate(planned):
        try:
            if cancelled and cancelled(): raise InterruptedError()
            result=analyze(dataset,q,background_paths,cancelled)
            if result['kind']=='curve': result['export_label']=f"slice_{q['cut_type']}_{value:.9g}"
            exported=export_result(result,directory,parameters=q)
        except InterruptedError as exc:
            rows[i]['status']='cancelled'; write_index()
            raise BatchCancelled(paths) from exc
        except Exception:
            rows[i]['status']='failed'; write_index()
            raise
        paths.extend(exported)
        if dataset['mode'] == 'Transport':
            column = q['cut_type'] if q['cut_type'] in dataset['columns'] else q['y_column']
            rows[i]['cut_unit'] = str(dataset.get('units', {}).get(column, ''))
        else:
            import re
            label = str(result.get('data', {}).get('fixed_axis_label', ''))
            match = re.search(r'\(([^()]*)\)\s*$', label)
            rows[i]['cut_unit'] = match.group(1) if match else ''
        rows[i]['status']='completed'
        rows[i]['exported_files']=json.dumps([Path(path).name for path in exported],ensure_ascii=False)
        write_index()
    return paths


def export_video(dataset,parameters,background_paths,directory,cancelled=None,*,progress=None):
    from .spectral_movie import MovieOptions, export_movie
    p=_params(parameters, dataset)
    if dataset['mode']=='Transport': raise ValueError('Spectral movies require PL or Reflection data.')
    _check(cancelled)
    if progress:
        progress(0, 0, 'Finding measured slice coordinates')
    values=movie_values(dataset,p)
    _check(cancelled)
    options=MovieOptions(**p['movie_options'])
    class CancelAdapter:
        def is_set(self): return bool(cancelled and cancelled())
    destination=Path(directory)/(Path(dataset['source_path']).stem+'_slices.mp4')
    metadata={'source_path':dataset['source_path'],'mode':dataset['mode'],
              'background_paths':[str(Path(v).resolve()) for v in background_paths], 'parameters':p}
    spectra=np.asarray(dataset['Intensity'])
    if dataset['mode']=='Reflection':
        reference=reflection_preview(dataset,p,background_paths,cancelled)
        if reference['scale_info']:
            p['background_scale_windows'] = reference['scale_info']['windows']
        metadata.update(background_role=reference['background_role'],background_sources=reference['background_sources'],background_scale=reference['scale'],background_scale_info=reference['scale_info'],background_scale_frame=reference['frame'])
        spectra=a.compute_rc_spectra(spectra,reference['background'],reference['scale'])
    def make_cut(value):
        _check(cancelled)
        if dataset['mode']=='PL': return finished_cut(dataset,dict(p,cut_value=value))
        cut=_cut(dataset,dict(p,cut_value=value),spectra)
        return process_spectral_slice(cut,p['derivative'],int(p['derivative_window']),is_rc=dataset['mode']=='Reflection')
    result=export_movie(make_cut,values,destination,options=options,ranges=p['movie_ranges'],
                        colors=p['movie_colors'],metadata=metadata,cancel=CancelAdapter(),progress=progress)
    return [result['path'],result['sidecar']]


def preview_video(dataset,parameters,background_paths=(),cancelled=None,frame_index=0):
    """Return first selected movie frame as PNG bytes; never writes a movie."""
    from io import BytesIO
    from PIL import Image
    from .spectral_movie import MovieOptions,resolve_sequence_view,render_frame,timeline
    from .spectral_preview import preview_dimensions
    from dataclasses import replace
    p=_params(parameters, dataset)
    if dataset['mode']=='Transport': raise ValueError('Spectral movies require PL or Reflection data.')
    values=movie_values(dataset,p)
    options=MovieOptions(**p['movie_options']); options.validate()
    class CancelAdapter:
        def is_set(self): return bool(cancelled and cancelled())
    def cut(value): return analyze(dataset,dict(p,view='slice',cut_value=value),background_paths,cancelled)['data']
    view=resolve_sequence_view(cut,values,p['movie_ranges'],options.color_mode,p['movie_colors'],cancel=CancelAdapter())
    segments=timeline(len(view['values']),options)
    frame_count=sum(count for _,count in segments)
    frame_index=int(frame_index)
    if frame_index < 0 or frame_index >= frame_count: raise ValueError('Movie preview frame is out of range')
    remaining=frame_index
    for index,count in segments:
        if remaining < count: break
        remaining-=count
    value=view['values'][index]
    width,height=preview_dimensions(options)
    image=render_frame(cut(value),view,replace(options,width=width,height=height)); _check(cancelled)
    out=BytesIO(); Image.fromarray(image).save(out,format='PNG')
    return {'png':out.getvalue(),'value':value,'values':view['values'],'frame_index':frame_index,'frame_count':frame_count,'duration':frame_count/options.fps}


def reflection_preview(dataset,parameters,background_paths,cancelled=None):
    """Return raw, reference and RC spectra for the nearest measured sweep point."""
    if dataset['mode'] != 'Reflection': raise ValueError('Reflection data required.')
    p=_params(parameters, dataset); _check(cancelled)
    from .background_roles import inspect_background_roles
    provenance=inspect_background_roles(background_paths,p['background_role'])
    bg=load_background(background_paths,dataset['wavelength'],p['background_average'],cancelled,role=p['background_role'])
    xs=np.asarray(dataset['x_data'],float); ys=np.asarray(dataset['y_data'],float)
    valid=np.isfinite(xs)&np.isfinite(ys)
    if not valid.any(): raise ValueError('No finite reflection sweep coordinates')
    indices=np.flatnonzero(valid)
    frame=p['background_scale_frame']
    if frame is None:
        frame=int(indices[np.argmin((xs[valid]-float(p['background_scale_x']))**2+(ys[valid]-float(p['background_scale_y']))**2)])
    frame=int(frame)
    if frame < 0 or frame >= len(xs): raise ValueError('Background scale frame is out of range')
    scale=float(p['background_scale']); info={}
    if p['auto_background_scale']:
        scale,info=_estimate_reference_scale(p, dataset['Intensity'][frame], bg, dataset['energy'])
    raw=dataset['Intensity'][frame]
    return dict(background_role=provenance['role'],background_sources=provenance['sources'],frame=frame,x=float(xs[frame]),y=float(ys[frame]),energy=dataset['energy'],wavelength=dataset['wavelength'],raw=raw,background=bg,scaled_background=bg*scale,rc=a.compute_rc_spectra(raw,bg,scale),scale=scale,scale_info=info)


def pl_preview(dataset,parameters,frame=None,cancelled=None):
    """One spectrum of a PL scan and the highest one of all, for the page."""
    from .pl_peaks import highest_spectrum
    p=_params(parameters, dataset); energy=dataset['energy']; settings=int(p['sg_window']),int(p['sg_poly'])
    counts=pl_background.pl_counts(dataset,p)
    if dataset.get('_highest',(None,))[0]!=(settings,counts.key):
        dataset['_highest']=(settings,counts.key),*highest_spectrum(energy,counts.rows,*settings,cancelled,counts.kept)
    _,highest,smoothing=dataset['_highest']
    baseline=float(p['baseline'])
    if counts.dark is not None: baseline=None  # It is subtracted already, or there is none.
    elif p['auto_baseline']:  # Each step through the cuts asks again.
        window=float(p['energy_min']),float(p['energy_max'])
        if dataset.get('_baseline',(None,))[0]!=window: dataset['_baseline']=window,pl_background.flat_baseline(dataset,*window)[0]
        baseline=dataset['_baseline'][1]
    xs,ys=np.asarray(dataset['x_data'],float),np.asarray(dataset['y_data'],float)
    if frame is None or not 0 <= frame < len(xs):
        valid=np.isfinite(xs)&np.isfinite(ys)
        if not valid.any(): raise ValueError('No finite sweep coordinates')
        frame=int(np.flatnonzero(valid)[np.argmin(xs[valid]**2+ys[valid]**2)])
    return dict(energy=energy,highest=highest,window=smoothing,baseline=baseline,frame=frame,counts=counts.rows,kept=counts.kept,signal_label=counts.label if counts.dark is not None else 'Intensity')


class MoviePreviewSession:
    """A generation-scoped, bounded movie cache; close when inputs change."""
    def __init__(self,dataset,parameters,background_paths=(),cancelled=None):
        import threading
        from .spectral_movie import MovieOptions,timeline
        from .spectral_preview import SpectralPreviewSession
        self._lock=threading.RLock(); self._cancelled=cancelled; self._closed=False
        self._dataset=dataset; self._params=_params(parameters, dataset); self._background_paths=tuple(background_paths)
        p=self._params
        if dataset['mode']=='Transport': raise ValueError('Spectral movies require PL or Reflection data.')
        self._values=movie_values(dataset,p)
        self._options=MovieOptions(**p['movie_options']); self._options.validate()
        class CancelAdapter:
            def is_set(inner): return bool(self._cancelled and self._cancelled())
        self._cancel=CancelAdapter()
        spectra=np.asarray(dataset['Intensity'])
        if dataset['mode']=='Reflection':
            preview=reflection_preview(dataset,p,self._background_paths,cancelled)
            spectra=a.compute_rc_spectra(spectra,preview['background'],preview['scale'])
        def cut(value):
            _check(self._cancelled)
            if dataset['mode']=='PL': return finished_cut(dataset,dict(p,cut_value=value))
            result=_cut(self._dataset,dict(p,cut_value=value),spectra)
            return process_spectral_slice(result,p['derivative'],int(p['derivative_window']),is_rc=dataset['mode']=='Reflection')
        self._cache=SpectralPreviewSession(cut)
        try:
            prepared=self._cache.prepare(self._values,self._options,p['movie_ranges'],p['movie_colors'],cancel=self._cancel)
            self._view=prepared['view']; self._segments=timeline(len(self._view['values']),self._options)
            self.frame_count=sum(count for _,count in self._segments)
            self.duration=self.frame_count/self._options.fps
        except BaseException:
            self._cache.close(); raise

    @property
    def limits(self):
        """What the frames show, also where it was found automatically."""
        return {key: self._view[key] for key in ('xlim','ylim','clim')}

    def frame_of(self,value):
        """The first frame of the slice nearest to this fixed value."""
        nearest=int(np.argmin(np.abs(np.asarray(self._view['values'])-value))); start=0
        for index,count in self._segments:
            if index==nearest: return start
            start+=count
        return 0

    def frame(self,frame_index=0,cancelled=None):
        with self._lock:
            if self._closed: raise RuntimeError('Movie preview session is closed')
            self._cancelled=cancelled; _check(cancelled)
            frame_index=int(frame_index)
            if frame_index < 0 or frame_index >= self.frame_count: raise ValueError('Movie preview frame is out of range')
            remaining=frame_index
            for index,count in self._segments:
                if remaining < count: break
                remaining-=count
            value=self._view['values'][index]
            png=self._cache.frame(value,self._view,self._options,cancel=self._cancel,as_png=True)
            return {'png':png,'value':value,'values':self._view['values'],
                    'frame_index':frame_index,'frame_count':self.frame_count,'duration':self.duration}

    def close(self):
        with self._lock:
            if not self._closed:
                self._closed=True; self._cache.close()
